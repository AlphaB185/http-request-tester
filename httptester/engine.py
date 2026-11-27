"""Moteur de test asynchrone : requêtes HTTP réelles (httpx), sans navigateur.

- un client httpx par « route » (connexion directe ou un proxy) ;
- un pool de N workers asyncio (N = tâches simultanées max) ;
- un limiteur de débit global (requêtes par seconde) ;
- résultats consultables en temps réel via un journal de mises à jour.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import math
import secrets
import ssl
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Iterator

import certifi
import httpx

from .criteria import SuccessCriterion
from .errors import ERROR_LABELS, classify
from .proxies import Proxy
from .redact import MASK, redact

log = logging.getLogger("httptester.engine")

SENSITIVE_REQUEST_HEADERS = {"proxy-authorization"}
MAX_TOTAL_REQUESTS = 100_000
MAX_CONCURRENCY = 2_000


@dataclass
class TestConfig:
    __test__ = False  # pas une classe de test pytest

    url: str
    method: str = "GET"
    headers: list[tuple[str, str]] = field(default_factory=list)
    follow_redirects: bool = True
    max_redirects: int = 10
    total_requests: int = 10
    concurrency: int = 10
    rate_limit: float = 0.0  # requêtes/seconde, 0 = illimité
    timeout: float = 10.0  # secondes
    verify_tls: bool = True
    keep_alive: bool = True
    proxy_mode: str = "rotate"  # "rotate" : répartir | "compare" : N requêtes par route
    include_direct: bool = False
    body_preview_bytes: int = 4096
    max_body_bytes: int = 5 * 1024 * 1024
    # Scénario en deux étapes : `url` initialise la session, `url2` est la requête vérifiée.
    url2: str | None = None
    # Critère de réussite appliqué à la réponse de la dernière étape.
    success_status: str = "2xx"
    success_json: str | None = None  # texte JSON, ex. '{"success": true}'

    def public(self) -> dict:
        data = asdict(self)
        data["headers"] = [[k, _mask_header(k, v)] for k, v in self.headers]
        return data


@dataclass
class Route:
    id: str
    label: str
    proxy: Proxy | None = None

    @classmethod
    def direct(cls) -> "Route":
        return cls(id="direct", label="Direct (sans proxy)")

    @classmethod
    def from_proxy(cls, proxy: Proxy) -> "Route":
        return cls(id=proxy.id, label=proxy.display(), proxy=proxy)


def _mask_header(name: str, value: str) -> str:
    """Masque les secrets d'un en-tête : identifiants proxy et valeurs de cookies."""
    lname = name.lower()
    if lname in SENSITIVE_REQUEST_HEADERS:
        return MASK
    if lname == "cookie":
        return "; ".join(f"{n}={MASK}" for n in cookie_names(value))
    if lname == "set-cookie":
        first, sep, rest = value.partition(";")
        return f"{first.split('=', 1)[0].strip()}={MASK}{sep}{rest}"
    return value


def cookie_names(cookie_header: str | None) -> list[str]:
    """Noms des cookies d'un en-tête `Cookie` (jamais les valeurs)."""
    if not cookie_header:
        return []
    return [part.split("=", 1)[0].strip() for part in cookie_header.split(";") if part.strip()]


def _set_cookie_parts(raw: str) -> tuple[str, str]:
    first = raw.split(";", 1)[0]
    name, _, value = first.partition("=")
    return name.strip(), value.strip()


def scrub_cookie_values(text: str | None, values: set[str]) -> str | None:
    """Retire les valeurs de cookies connues d'un texte (aperçu de corps, message d'erreur)."""
    if not text or not values:
        return text
    for value in sorted(values, key=len, reverse=True):
        if value in text:
            text = text.replace(value, MASK)
    return text


def _headers_list(headers: httpx.Headers | None) -> list[list[str]]:
    if headers is None:
        return []
    return [[k, _mask_header(k, v)] for k, v in headers.multi_items()]


class RateLimiter:
    """Espacement régulier des départs : au plus `rate` démarrages par seconde."""

    def __init__(self, rate: float) -> None:
        self.interval = 1.0 / rate if rate and rate > 0 else 0.0
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        if not self.interval:
            return
        loop = asyncio.get_running_loop()
        async with self._lock:
            now = loop.time()
            if self._next < now:
                self._next = now
            wait = self._next - now
            self._next += self.interval
        if wait > 0:
            await asyncio.sleep(wait)


SUMMARY_FIELDS = (
    "id",
    "route_id",
    "proxy",
    "state",
    "status_code",
    "reason",
    "elapsed_ms",
    "ttfb_ms",
    "final_url",
    "redirect_count",
    "body_bytes",
    "error_type",
    "error_label",
    "started_at",
    "success",
    "success_reason",
    "failed_step",
    "step1_status_code",
)


def status_matches(task: dict, status_filter: str | None) -> bool:
    """Filtre de statut partagé (API, export) : all, 2xx..5xx, error, running, ou code exact."""
    if not status_filter or status_filter == "all":
        return True
    code = task.get("status_code")
    if status_filter == "error":
        return task.get("state") == "error"
    if status_filter == "running":
        return task.get("state") == "running"
    if status_filter == "response":
        return code is not None
    if len(status_filter) == 3 and status_filter.endswith("xx") and status_filter[0].isdigit():
        return code is not None and str(code)[0] == status_filter[0]
    if status_filter.isdigit():
        return code == int(status_filter)
    if status_filter.startswith("err:"):
        return task.get("error_type") == status_filter[4:]
    if status_filter in ("true", "false"):
        return task.get("success") is (status_filter == "true")
    if status_filter in ("step1", "step2"):
        return task.get("failed_step") == int(status_filter[-1])
    return True


class TestRun:
    __test__ = False  # pas une classe de test pytest

    def __init__(self, config: TestConfig, routes: list[Route], log_requests: bool = False):
        if not routes:
            raise ValueError("Aucune route (direct ou proxy) sélectionnée")
        self.id = "t_" + time.strftime("%Y%m%d-%H%M%S") + "_" + secrets.token_hex(2)
        self.config = config
        self.criterion = SuccessCriterion(config.success_status, config.success_json)
        self.urls = [config.url] + ([config.url2] if config.url2 else [])
        self.routes = routes
        self.log_requests = log_requests
        self.state = "pending"  # pending, running, stopping, stopped, finished, failed
        self.created_at = time.time()
        self.started_at: float | None = None
        self.finished_at: float | None = None
        self.tasks: list[dict] = []
        self.updates: list[int] = []  # journal des ids de tâches modifiées
        if config.proxy_mode == "compare":
            self.planned = config.total_requests * len(routes)
        else:
            self.planned = config.total_requests
        self._stop = asyncio.Event()
        self._workers: list[asyncio.Task] = []
        self._runner: asyncio.Task | None = None
        self._summary_cache: tuple[float, int, dict] | None = None
        self._limiter: RateLimiter | None = None

    # ------------------------------------------------------------------ jobs
    def _jobs(self) -> Iterator[Route]:
        if self.config.proxy_mode == "compare":
            # Entrelacé : route1, route2, ..., route1, route2 ... (comparaison équitable)
            for _ in range(self.config.total_requests):
                yield from self.routes
        else:
            yield from itertools.islice(itertools.cycle(self.routes), self.config.total_requests)

    def _ssl_context(self) -> ssl.SSLContext:
        """Contexte TLS partagé par tous les clients (créer un contexte par client est coûteux)."""
        if self.config.verify_tls:
            return ssl.create_default_context(cafile=certifi.where())
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx

    def _make_client(self, route: Route, ssl_ctx: ssl.SSLContext) -> httpx.AsyncClient:
        """Un client par worker et par route : chaque tâche simultanée a sa propre connexion.

        C'est nettement plus rapide qu'un pool partagé de plusieurs centaines de
        connexions, et cela reflète le comportement « une tâche = une connexion ».
        """
        cfg = self.config
        limits = httpx.Limits(
            max_connections=1,
            max_keepalive_connections=1 if cfg.keep_alive else 0,
            keepalive_expiry=30.0 if cfg.keep_alive else 0.0,
        )
        return httpx.AsyncClient(
            proxy=route.proxy.url() if route.proxy else None,
            verify=ssl_ctx,
            timeout=httpx.Timeout(cfg.timeout),
            limits=limits,
            max_redirects=cfg.max_redirects,
            trust_env=False,  # « direct » signifie vraiment direct
        )

    # --------------------------------------------------------------- runtime
    def start(self) -> asyncio.Task:
        self._runner = asyncio.create_task(self.run())
        return self._runner

    async def run(self) -> None:
        self.state = "running"
        self.started_at = time.time()
        log.info(
            "Test %s démarré : %s %s | %d requêtes | %d simultanées | %s req/s | routes=%s",
            self.id,
            self.config.method,
            self.config.url,
            self.planned,
            self.config.concurrency,
            self.config.rate_limit or "∞",
            [r.label for r in self.routes],
        )
        ssl_ctx = self._ssl_context()
        limiter = self._limiter = RateLimiter(self.config.rate_limit)
        jobs = self._jobs()

        async def worker() -> None:
            clients: dict[str, httpx.AsyncClient] = {}
            try:
                while not self._stop.is_set():
                    try:
                        route = next(jobs)
                    except StopIteration:
                        return
                    await limiter.acquire()
                    if self._stop.is_set():
                        return
                    client = clients.get(route.id)
                    if client is None:
                        client = clients[route.id] = self._make_client(route, ssl_ctx)
                    await self._execute(route, client)
            finally:
                await asyncio.gather(*(c.aclose() for c in clients.values()), return_exceptions=True)

        try:
            n_workers = max(1, min(self.config.concurrency, self.planned))
            self._workers = [asyncio.create_task(worker()) for _ in range(n_workers)]
            await asyncio.gather(*self._workers, return_exceptions=True)
        except Exception:
            log.exception("Test %s : erreur interne", self.id)
            self.state = "failed"
        finally:
            self.finished_at = time.time()
            if self.state != "failed":
                self.state = "stopped" if self._stop.is_set() else "finished"
            s = self.summary(force=True)["totals"]
            log.info(
                "Test %s %s : %d terminées, %d réponses, %d erreurs, %d non lancées, %.1fs",
                self.id,
                self.state,
                s["completed"],
                s["responses"],
                s["errors"],
                s["not_started"],
                s["duration_s"],
            )

    def stop(self) -> None:
        if self.state in ("running", "pending"):
            self.state = "stopping"
        self._stop.set()
        for w in self._workers:
            w.cancel()

    # ------------------------------------------------------------ une tâche
    def _touch(self, task: dict) -> None:
        self.updates.append(task["id"])

    # Champs de la dernière étape recopiés au niveau de la tâche (tableau, export, filtres)
    _MIRRORED = (
        "status_code", "reason", "http_version", "ttfb_ms", "final_url", "redirect_count",
        "redirects", "request_headers", "final_request_headers", "response_headers",
        "body_preview", "body_bytes", "body_truncated", "body_binary", "content_type",
    )

    @staticmethod
    def _new_step(number: int, url: str) -> dict[str, Any]:
        return {
            "step": number,
            "url": url,
            "status_code": None,
            "reason": None,
            "http_version": None,
            "elapsed_ms": None,
            "ttfb_ms": None,
            "final_url": None,
            "redirect_count": 0,
            "redirects": [],
            "request_headers": [],
            "final_request_headers": None,
            "response_headers": [],
            "body_preview": None,
            "body_bytes": None,
            "body_truncated": False,
            "body_binary": False,
            "content_type": None,
            "cookies_sent": [],  # noms seulement
            "cookies_set": [],  # noms seulement
            "error_type": None,
            "error_label": None,
            "error_detail": None,
            "note": None,
        }

    def _mirror(self, task: dict, step: dict) -> None:
        for key in self._MIRRORED:
            task[key] = step[key]
        if step["note"]:
            task["note"] = step["note"]

    async def _execute(self, route: Route, client: httpx.AsyncClient) -> None:
        """Une tâche = une session : étape 1 (initialisation) puis étape 2 (vérifiée)."""
        cfg = self.config
        task: dict[str, Any] = {
            "id": len(self.tasks) + 1,
            "route_id": route.id,
            "proxy": route.label,
            "state": "running",
            "method": cfg.method,
            "url": cfg.url,
            "url2": cfg.url2,
            "started_at": time.time(),
            "elapsed_ms": None,
            "success": None,  # True / False une fois la tâche terminée
            "success_reason": None,
            "failed_step": None,  # 1 ou 2 si une erreur réseau a empêché une étape d'aboutir
            "step1_status_code": None,
            "steps": [],
            "cookies": [],  # cookies de la session : noms et attributs, jamais les valeurs
            "error_type": None,
            "error_label": None,
            "error_detail": None,
            "note": None,
        }
        for key in self._MIRRORED:
            task.setdefault(key, None)
        task["redirect_count"], task["redirects"] = 0, []
        self.tasks.append(task)
        self._touch(task)

        # Session propre à la tâche : le client du worker n'est utilisé que par une tâche
        # à la fois, on lui donne un nouveau jar de cookies vide.
        client.cookies = httpx.Cookies()
        cookie_values: set[str] = set()
        two_steps = len(self.urls) > 1
        t0 = time.perf_counter()
        try:
            for number, url in enumerate(self.urls, start=1):
                last = number == len(self.urls)
                step = self._new_step(number, url)
                task["steps"].append(step)
                ok, body, complete = await self._run_step(
                    route, client, step, last and self.criterion.needs_body, cookie_values
                )
                self._scrub_step(step, client, cookie_values)
                self._mirror(task, step)
                if number == 1:
                    task["step1_status_code"] = step["status_code"]
                self._touch(task)
                if not ok:
                    prefix = f"Étape {number} : " if two_steps else ""
                    task.update(
                        state="error",
                        success=False,
                        failed_step=number,
                        error_type=step["error_type"],
                        error_label=prefix + (step["error_label"] or ""),
                        error_detail=step["error_detail"],
                        success_reason=f"{prefix}{step['error_label']} — aucune réponse exploitable",
                    )
                    break
                if last:
                    success, reason = self.criterion.evaluate(step["status_code"], body, complete)
                    task.update(state="done", success=success,
                                success_reason=scrub_cookie_values(reason, cookie_values))
        except asyncio.CancelledError:
            task.update(state="cancelled", success=None, error_type="cancelled",
                        error_label=ERROR_LABELS["cancelled"])
            raise
        finally:
            task["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            task["cookies"] = [
                {
                    "name": c.name,
                    "domain": c.domain,
                    "path": c.path,
                    "secure": bool(c.secure),
                    "http_only": c.has_nonstandard_attr("HttpOnly"),
                    "expires": c.expires,
                }
                for c in client.cookies.jar
            ]
            self._touch(task)
            if self.log_requests:
                log.info(
                    "[%s #%d] %s %s -> %s (%.0f ms)",
                    self.id,
                    task["id"],
                    route.label,
                    " puis ".join(self.urls),
                    {True: "true", False: "false"}.get(task["success"], task["state"]),
                    task["elapsed_ms"],
                )

    @staticmethod
    def _scrub_step(step: dict, client: httpx.AsyncClient, values: set[str]) -> None:
        values.update(c.value for c in client.cookies.jar if c.value and len(c.value) >= 4)
        for key in ("body_preview", "error_detail"):
            step[key] = scrub_cookie_values(step[key], values)

    async def _run_step(
        self,
        route: Route,
        client: httpx.AsyncClient,
        step: dict,
        need_body: bool,
        cookie_values: set[str],
    ) -> tuple[bool, bytes | None, bool]:
        """Exécute une étape. Retourne (aboutie, corps complet si demandé, corps lu en entier)."""
        cfg = self.config
        if step["step"] > 1 and self._limiter:
            # La limite de débit porte sur les requêtes HTTP : l'étape 1 a déjà
            # obtenu son créneau dans le worker, les étapes suivantes attendent le leur.
            await self._limiter.acquire()
        t0 = time.perf_counter()
        try:
            request = client.build_request(cfg.method, step["url"], headers=cfg.headers)
            step["request_headers"] = _headers_list(request.headers)
            step["cookies_sent"] = cookie_names(request.headers.get("cookie"))
            # httpx applique `timeout` à chaque phase ; ce plafond borne la durée de l'étape.
            body, complete = await asyncio.wait_for(
                self._send(client, request, step, t0, need_body, cookie_values), timeout=cfg.timeout + 0.25
            )
            if route.proxy and step["status_code"] == 407:
                step["note"] = "Le proxy a refusé l'authentification (407 Proxy Authentication Required)"
            return True, body, complete
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - on veut tout classer
            code, label, detail = classify(exc)
            if step["status_code"] is not None:
                label = f"Réponse incomplète : {label}"
            elif route.proxy and code in ("connection_refused", "connect_timeout", "dns") and not step["redirects"]:
                label = f"{label} (proxy ou cible)"
            step.update(error_type=code, error_label=label, error_detail=detail)
            return False, None, False
        finally:
            step["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 1)

    async def _send(
        self,
        client: httpx.AsyncClient,
        request: httpx.Request,
        step: dict,
        t0: float,
        need_body: bool,
        cookie_values: set[str],
    ) -> tuple[bytes | None, bool]:
        cfg = self.config
        # Le jar du client enregistre les Set-Cookie de chaque réponse, y compris des
        # redirections intermédiaires, et calcule l'en-tête Cookie de chaque requête
        # (domaine, chemin, Secure) : on ne touche jamais aux cookies à la main.
        response = await client.send(request, stream=True, follow_redirects=cfg.follow_redirects)
        try:
            step["ttfb_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            step["status_code"] = response.status_code
            step["reason"] = response.reason_phrase
            step["http_version"] = response.http_version
            step["final_url"] = str(response.url)
            step["response_headers"] = _headers_list(response.headers)
            step["content_type"] = response.headers.get("content-type")
            chain, set_names = [], []
            for hop in [*response.history, response]:
                hop_set = []
                for raw in hop.headers.get_list("set-cookie"):
                    name, value = _set_cookie_parts(raw)
                    hop_set.append(name)
                    if len(value) >= 4:
                        cookie_values.add(value)
                set_names.extend(n for n in hop_set if n not in set_names)
                if hop is response and not (300 <= hop.status_code < 400 and hop.headers.get("location")):
                    continue
                chain.append(
                    {
                        "status_code": hop.status_code,
                        "url": str(hop.url),
                        "location": hop.headers.get("location"),
                        "followed": hop is not response,
                        "cookies_sent": cookie_names(hop.request.headers.get("cookie")),
                        "cookies_set": hop_set,
                    }
                )
            step["redirects"] = chain
            step["redirect_count"] = len(response.history)
            step["cookies_set"] = set_names
            if response.history:
                step["request_headers"] = _headers_list(response.history[0].request.headers)
                step["final_request_headers"] = _headers_list(response.request.headers)
                step["cookies_sent_final"] = cookie_names(response.request.headers.get("cookie"))

            if cfg.method == "HEAD":
                step["body_bytes"] = 0
                return None, True
            preview = bytearray()
            full = bytearray() if need_body else None
            total = 0
            complete = True
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if len(preview) < cfg.body_preview_bytes:
                    preview.extend(chunk[: cfg.body_preview_bytes - len(preview)])
                if full is not None:
                    full.extend(chunk)
                if total >= cfg.max_body_bytes:
                    step["body_truncated"] = True
                    complete = False
                    break
            step["body_bytes"] = total
            if total > len(preview):
                step["body_truncated"] = True
            step["body_binary"] = b"\x00" in preview
            encoding = response.encoding or "utf-8"
            try:
                step["body_preview"] = preview.decode(encoding, errors="replace")
            except LookupError:
                step["body_preview"] = preview.decode("utf-8", errors="replace")
            return (bytes(full) if full is not None else None), complete
        finally:
            await response.aclose()

    # --------------------------------------------------------------- lecture
    def summary_row(self, task: dict) -> dict:
        return {k: task.get(k) for k in SUMMARY_FIELDS}

    def changes_since(self, cursor: int) -> tuple[int, list[dict]]:
        cursor = max(0, min(cursor, len(self.updates)))
        end = len(self.updates)
        ids = dict.fromkeys(self.updates[cursor:end])  # ordre conservé, sans doublons
        return end, [self.summary_row(self.tasks[i - 1]) for i in ids]

    def get_task(self, task_id: int) -> dict | None:
        if 1 <= task_id <= len(self.tasks):
            return self.tasks[task_id - 1]
        return None

    def filtered(self, route_id: str | None = None, status: str | None = None) -> list[dict]:
        return [
            t
            for t in self.tasks
            if (not route_id or route_id == "all" or t["route_id"] == route_id) and status_matches(t, status)
        ]

    def summary(self, force: bool = False) -> dict:
        now = time.monotonic()
        if (
            not force
            and self._summary_cache
            and self._summary_cache[1] == len(self.updates)
            and now - self._summary_cache[0] < 2
        ):
            return self._summary_cache[2]
        per_route = {r.id: _RouteStats(r) for r in self.routes}
        running = 0
        for t in self.tasks:
            if t["state"] == "running":
                running += 1
                continue
            per_route[t["route_id"]].add(t)
        routes = [s.result() for s in per_route.values()]
        completed = sum(r["completed"] for r in routes)
        responses = sum(r["responses"] for r in routes)
        errors = sum(r["errors"] for r in routes)
        cancelled = sum(r["cancelled"] for r in routes)
        true = sum(r["true"] for r in routes)
        false = sum(r["false"] for r in routes)
        end = self.finished_at or time.time()
        duration = (end - self.started_at) if self.started_at else 0.0
        not_started = self.planned - len(self.tasks) if self.state in ("stopped", "stopping", "finished", "failed") else 0
        totals = {
            "planned": self.planned,
            "started": len(self.tasks),
            "running": running,
            "completed": completed,
            "responses": responses,
            "errors": errors,
            "cancelled": cancelled,
            "true": true,
            "false": false,
            "pending": max(0, self.planned - len(self.tasks)) if self.state in ("running", "pending") else 0,
            "not_started": max(0, not_started),
            "duration_s": round(duration, 2),
            "actual_rps": round(completed / duration, 1) if duration > 0 else 0.0,
        }
        result = {"totals": totals, "routes": routes}
        self._summary_cache = (now, len(self.updates), result)
        return result

    def info(self) -> dict:
        return {
            "id": self.id,
            "state": self.state,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "config": self.config.public(),
            "criterion": self.criterion.describe(),
            "routes": [{"id": r.id, "label": r.label} for r in self.routes],
        }


class _RouteStats:
    def __init__(self, route: Route):
        self.route = route
        self.completed = 0
        self.responses = 0
        self.errors = 0
        self.cancelled = 0
        self.status_codes: dict[str, int] = {}
        self.error_types: dict[str, int] = {}
        self.latencies: list[float] = []
        self.final_urls: dict[str, int] = {}
        self.true = 0
        self.false = 0
        self.failed_steps: dict[str, int] = {}

    def add(self, t: dict) -> None:
        if t["state"] == "cancelled":
            self.cancelled += 1
            return
        self.completed += 1
        if t["success"] is True:
            self.true += 1
        elif t["success"] is False:
            self.false += 1
        if t["state"] != "error":
            self.responses += 1
            key = str(t["status_code"])
            self.status_codes[key] = self.status_codes.get(key, 0) + 1
            if t["elapsed_ms"] is not None:
                self.latencies.append(t["elapsed_ms"])
            if t["final_url"]:
                self.final_urls[t["final_url"]] = self.final_urls.get(t["final_url"], 0) + 1
        else:
            self.errors += 1
            key = t["error_type"] or "unknown"
            self.error_types[key] = self.error_types.get(key, 0) + 1
            step = str(t.get("failed_step") or 1)
            self.failed_steps[step] = self.failed_steps.get(step, 0) + 1

    def result(self) -> dict:
        lat = sorted(self.latencies)

        def pct(p: float) -> float | None:
            if not lat:
                return None
            k = max(0, min(len(lat) - 1, math.ceil(p / 100 * len(lat)) - 1))
            return lat[k]

        return {
            "route_id": self.route.id,
            "label": self.route.label,
            "completed": self.completed,
            "responses": self.responses,
            "errors": self.errors,
            "cancelled": self.cancelled,
            "true": self.true,
            "false": self.false,
            "success_rate": round(100 * self.true / self.completed, 1) if self.completed else None,
            "failed_steps": dict(sorted(self.failed_steps.items())),
            "status_codes": dict(sorted(self.status_codes.items())),
            "error_types": {k: {"count": v, "label": ERROR_LABELS.get(k, k)} for k, v in self.error_types.items()},
            "latency_ms": {
                "min": lat[0] if lat else None,
                "avg": round(sum(lat) / len(lat), 1) if lat else None,
                "p50": pct(50),
                "p95": pct(95),
                "max": lat[-1] if lat else None,
            },
            "final_urls": dict(sorted(self.final_urls.items(), key=lambda kv: -kv[1])[:5]),
        }


def redact_task(task: dict) -> dict:
    """Copie d'une tâche, sûre pour l'export (aucun identifiant)."""
    out = dict(task)
    if out.get("error_detail"):
        out["error_detail"] = redact(out["error_detail"])
    return out
