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
    return MASK if name.lower() in SENSITIVE_REQUEST_HEADERS else value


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
    return True


class TestRun:
    __test__ = False  # pas une classe de test pytest

    def __init__(self, config: TestConfig, routes: list[Route], log_requests: bool = False):
        if not routes:
            raise ValueError("Aucune route (direct ou proxy) sélectionnée")
        self.id = "t_" + time.strftime("%Y%m%d-%H%M%S") + "_" + secrets.token_hex(2)
        self.config = config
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
        limiter = RateLimiter(self.config.rate_limit)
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

    async def _execute(self, route: Route, client: httpx.AsyncClient) -> None:
        cfg = self.config
        task: dict[str, Any] = {
            "id": len(self.tasks) + 1,
            "route_id": route.id,
            "proxy": route.label,
            "state": "running",
            "method": cfg.method,
            "url": cfg.url,
            "started_at": time.time(),
            "status_code": None,
            "reason": None,
            "http_version": None,
            "elapsed_ms": None,
            "ttfb_ms": None,
            "final_url": None,
            "redirect_count": 0,
            "redirects": [],
            "request_headers": [],
            "response_headers": [],
            "body_preview": None,
            "body_bytes": None,
            "body_truncated": False,
            "body_binary": False,
            "content_type": None,
            "error_type": None,
            "error_label": None,
            "error_detail": None,
            "note": None,
        }
        self.tasks.append(task)
        self._touch(task)
        t0 = time.perf_counter()
        request = None
        try:
            request = client.build_request(cfg.method, cfg.url, headers=cfg.headers)
            task["request_headers"] = _headers_list(request.headers)
            # httpx applique `timeout` à chaque phase ; ce plafond borne la durée totale.
            await asyncio.wait_for(self._send(client, request, task, t0), timeout=cfg.timeout + 0.25)
            task["state"] = "done"
            if route.proxy and task["status_code"] == 407:
                task["note"] = "Le proxy a refusé l'authentification (407 Proxy Authentication Required)"
        except asyncio.CancelledError:
            task["state"] = "cancelled"
            task["error_type"] = "cancelled"
            task["error_label"] = ERROR_LABELS["cancelled"]
            raise
        except Exception as exc:  # noqa: BLE001 - on veut tout classer
            if task["status_code"] is not None:
                # Réponse reçue, mais le corps n'a pas pu être lu entièrement
                task["state"] = "done"
                code, label, detail = classify(exc)
                task["error_type"], task["error_label"] = code, f"Corps incomplet : {label}"
                task["error_detail"] = detail
            else:
                code, label, detail = classify(exc)
                if route.proxy and code in ("connection_refused", "connect_timeout", "dns") and not task["redirects"]:
                    label = f"{label} (proxy ou cible)"
                task.update(state="error", error_type=code, error_label=label, error_detail=detail)
        finally:
            task["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            self._touch(task)
            if self.log_requests:
                log.info(
                    "[%s #%d] %s %s -> %s (%.0f ms)",
                    self.id,
                    task["id"],
                    route.label,
                    cfg.url,
                    task["status_code"] or task["error_type"],
                    task["elapsed_ms"],
                )

    async def _send(self, client: httpx.AsyncClient, request: httpx.Request, task: dict, t0: float) -> None:
        cfg = self.config
        response = await client.send(request, stream=True, follow_redirects=cfg.follow_redirects)
        try:
            task["ttfb_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            task["status_code"] = response.status_code
            task["reason"] = response.reason_phrase
            task["http_version"] = response.http_version
            task["final_url"] = str(response.url)
            task["response_headers"] = _headers_list(response.headers)
            task["content_type"] = response.headers.get("content-type")
            chain = []
            for hop in response.history:
                chain.append(
                    {
                        "status_code": hop.status_code,
                        "url": str(hop.url),
                        "location": hop.headers.get("location"),
                        "followed": True,
                    }
                )
            if 300 <= response.status_code < 400 and response.headers.get("location"):
                chain.append(
                    {
                        "status_code": response.status_code,
                        "url": str(response.url),
                        "location": response.headers.get("location"),
                        "followed": False,
                    }
                )
            task["redirects"] = chain
            task["redirect_count"] = len(response.history)
            if response.history:
                task["request_headers"] = _headers_list(response.history[0].request.headers)
                task["final_request_headers"] = _headers_list(response.request.headers)
            self._touch(task)  # en-têtes visibles avant la fin du corps

            if cfg.method == "HEAD":
                task["body_bytes"] = 0
                return
            preview = bytearray()
            total = 0
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if len(preview) < cfg.body_preview_bytes:
                    preview.extend(chunk[: cfg.body_preview_bytes - len(preview)])
                if total >= cfg.max_body_bytes:
                    task["body_truncated"] = True
                    break
            task["body_bytes"] = total
            if total > len(preview):
                task["body_truncated"] = True
            task["body_binary"] = b"\x00" in preview
            encoding = response.encoding or "utf-8"
            try:
                task["body_preview"] = preview.decode(encoding, errors="replace")
            except LookupError:
                task["body_preview"] = preview.decode("utf-8", errors="replace")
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

    def add(self, t: dict) -> None:
        if t["state"] == "cancelled":
            self.cancelled += 1
            return
        self.completed += 1
        if t["status_code"] is not None:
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

    def result(self) -> dict:
        lat = sorted(self.latencies)

        def pct(p: float) -> float | None:
            if not lat:
                return None
            k = max(0, min(len(lat) - 1, math.ceil(p / 100 * len(lat)) - 1))
            return lat[k]

        ok = sum(v for k, v in self.status_codes.items() if k.startswith(("2", "3")))
        return {
            "route_id": self.route.id,
            "label": self.route.label,
            "completed": self.completed,
            "responses": self.responses,
            "errors": self.errors,
            "cancelled": self.cancelled,
            "success_rate": round(100 * ok / self.completed, 1) if self.completed else None,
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
