"""API HTTP locale (FastAPI) + interface web statique."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import __version__
from .criteria import CriterionError, SuccessCriterion
from .engine import MAX_CONCURRENCY, MAX_TOTAL_REQUESTS, Route, TestConfig, TestRun
from .exporter import to_csv, to_json
from .proxies import SUPPORTED_SCHEMES, Proxy, ProxyParseError, ProxyStore
from .redact import redact

STATIC_DIR = Path(__file__).parent / "static"
MAX_KEPT_RUNS = 20


class ProxyIn(BaseModel):
    scheme: Literal["http", "https", "socks5", "socks5h"] = "http"
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(ge=1, le=65535)
    username: str | None = None
    password: str | None = None
    label: str | None = Field(default=None, max_length=80)


class ProxyImportIn(BaseModel):
    text: str = Field(max_length=2_000_000)
    default_scheme: Literal["http", "https", "socks5", "socks5h"] = "http"


class TestIn(BaseModel):
    url: str
    url2: str | None = None  # facultative : requête vérifiée, envoyée dans la même session
    success_status: str = Field(default="2xx", max_length=200)
    success_json: str | None = Field(default=None, max_length=100_000)
    method: Literal["GET", "HEAD"] = "GET"
    headers: list[tuple[str, str]] = []
    follow_redirects: bool = True
    max_redirects: int = Field(default=10, ge=0, le=50)
    total_requests: int = Field(default=10, ge=1, le=MAX_TOTAL_REQUESTS)
    concurrency: int = Field(default=10, ge=1, le=MAX_CONCURRENCY)
    rate_limit: float = Field(default=0, ge=0, le=100_000)
    timeout: float = Field(default=10, gt=0, le=600)
    verify_tls: bool = True
    keep_alive: bool = True
    connection: Literal["direct", "proxies"] = "direct"
    proxy_ids: list[str] = []
    proxy_mode: Literal["rotate", "compare"] = "rotate"
    include_direct: bool = False
    body_preview_bytes: int = Field(default=4096, ge=0, le=65536)

    @field_validator("url", "url2")
    @classmethod
    def _check_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        value = value.strip()
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError("L'URL doit commencer par http:// ou https:// et contenir un hôte")
        return value

    @field_validator("headers")
    @classmethod
    def _check_headers(cls, value: list[tuple[str, str]]) -> list[tuple[str, str]]:
        clean = []
        for name, val in value:
            name = name.strip()
            if not name:
                continue
            if any(c in name for c in " :\r\n") or any(c in val for c in "\r\n"):
                raise ValueError(f"En-tête invalide : {name!r}")
            clean.append((name, val.strip()))
        return clean


def create_app(
    store: ProxyStore | None = None,
    example: dict | None = None,
    log_requests: bool = False,
) -> FastAPI:
    app = FastAPI(title="HTTP Request Tester", version=__version__, docs_url="/api/docs", redoc_url=None)
    store = store or ProxyStore()
    runs: dict[str, TestRun] = {}
    app.state.store = store
    app.state.runs = runs

    def get_run(test_id: str) -> TestRun:
        run = runs.get(test_id)
        if not run:
            raise HTTPException(404, "Test introuvable")
        return run

    # ------------------------------------------------------------------ UI
    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/api/info")
    async def info() -> dict:
        return {
            "version": __version__,
            "proxy_schemes": SUPPORTED_SCHEMES,
            "limits": {"total_requests": MAX_TOTAL_REQUESTS, "concurrency": MAX_CONCURRENCY},
            "example": example,
        }

    # -------------------------------------------------------------- proxys
    @app.get("/api/proxies")
    async def list_proxies() -> list[dict]:
        return [p.public() for p in store.list()]

    @app.post("/api/proxies")
    async def add_proxy(body: ProxyIn) -> dict:
        try:
            proxy, _ = store.add(Proxy(**body.model_dump()))
        except ProxyParseError as exc:
            raise HTTPException(400, redact(str(exc))) from None
        return proxy.public()

    @app.post("/api/proxies/import")
    async def import_proxies(body: ProxyImportIn) -> dict:
        return store.import_text(body.text, body.default_scheme)

    @app.delete("/api/proxies/{proxy_id}")
    async def delete_proxy(proxy_id: str) -> dict:
        if not store.remove(proxy_id):
            raise HTTPException(404, "Proxy introuvable")
        return {"ok": True}

    @app.delete("/api/proxies")
    async def clear_proxies() -> dict:
        store.clear()
        return {"ok": True}

    # --------------------------------------------------------------- tests
    @app.post("/api/tests")
    async def create_test(body: TestIn) -> dict:
        if not body.url:
            raise HTTPException(400, "Indiquez l'URL de la première requête")
        try:
            criterion = SuccessCriterion(body.success_status, body.success_json)
        except CriterionError as exc:
            raise HTTPException(400, str(exc)) from None
        if criterion.needs_body and body.method == "HEAD":
            raise HTTPException(400, "Un critère JSON demande un corps de réponse : utilisez GET plutôt que HEAD")
        if body.url2 and any(name.lower() == "cookie" for name, _ in body.headers):
            raise HTTPException(
                400,
                "En mode deux URL, les cookies sont gérés par la session : retirez l'en-tête Cookie personnalisé "
                "(il remplacerait les cookies reçus à l'étape 1).",
            )
        routes: list[Route] = []
        if body.connection == "direct":
            routes.append(Route.direct())
        else:
            if body.include_direct:
                routes.append(Route.direct())
            for pid in dict.fromkeys(body.proxy_ids):
                proxy = store.get(pid)
                if not proxy:
                    raise HTTPException(400, f"Proxy inconnu : {pid}")
                routes.append(Route.from_proxy(proxy))
            if not routes:
                raise HTTPException(400, "Sélectionnez au moins un proxy (ou cochez la connexion directe)")
        mode = body.proxy_mode if len(routes) > 1 else "rotate"
        planned = body.total_requests * (len(routes) if mode == "compare" else 1)
        if planned > MAX_TOTAL_REQUESTS:
            raise HTTPException(400, f"Trop de requêtes au total ({planned} > {MAX_TOTAL_REQUESTS})")
        config = TestConfig(
            url=body.url,
            method=body.method,
            headers=list(body.headers),
            follow_redirects=body.follow_redirects,
            max_redirects=body.max_redirects,
            total_requests=body.total_requests,
            concurrency=body.concurrency,
            rate_limit=body.rate_limit,
            timeout=body.timeout,
            verify_tls=body.verify_tls,
            keep_alive=body.keep_alive,
            proxy_mode=mode,
            include_direct=body.include_direct,
            body_preview_bytes=body.body_preview_bytes,
            url2=body.url2,
            success_status=body.success_status,
            success_json=body.success_json if criterion.needs_body else None,
        )
        run = TestRun(config, routes, log_requests=log_requests)
        runs[run.id] = run
        # On ne garde que les derniers tests terminés en mémoire
        finished = [r for r in runs.values() if r.state in ("finished", "stopped", "failed")]
        for old in sorted(finished, key=lambda r: r.created_at)[: max(0, len(runs) - MAX_KEPT_RUNS)]:
            runs.pop(old.id, None)
        run.start()
        return run.info()

    @app.get("/api/tests")
    async def list_tests() -> list[dict]:
        out = []
        for run in sorted(runs.values(), key=lambda r: r.created_at, reverse=True):
            item = run.info()
            item["totals"] = run.summary()["totals"]
            out.append(item)
        return out

    @app.get("/api/tests/{test_id}")
    async def get_test(test_id: str) -> dict:
        run = get_run(test_id)
        return {**run.info(), "summary": run.summary()}

    @app.get("/api/tests/{test_id}/results")
    async def get_results(test_id: str, cursor: int = Query(0, ge=0)) -> dict:
        run = get_run(test_id)
        new_cursor, tasks = run.changes_since(cursor)
        return {
            "id": run.id,
            "state": run.state,
            "cursor": new_cursor,
            "tasks": tasks,
            "summary": run.summary(),
            "server_time": time.time(),
        }

    @app.get("/api/tests/{test_id}/tasks/{task_id}")
    async def get_task(test_id: str, task_id: int) -> dict:
        task = get_run(test_id).get_task(task_id)
        if not task:
            raise HTTPException(404, "Tâche introuvable")
        return task

    @app.post("/api/tests/{test_id}/stop")
    async def stop_test(test_id: str) -> dict:
        run = get_run(test_id)
        run.stop()
        await asyncio.sleep(0)
        return {"id": run.id, "state": run.state}

    @app.delete("/api/tests/{test_id}")
    async def delete_test(test_id: str) -> dict:
        run = get_run(test_id)
        run.stop()
        runs.pop(test_id, None)
        return {"ok": True}

    @app.get("/api/tests/{test_id}/export")
    async def export_test(
        test_id: str,
        format: Literal["csv", "json"] = "csv",
        route: str | None = None,
        status: str | None = None,
    ) -> Response:
        run = get_run(test_id)
        tasks = run.filtered(route, status)
        filename = f"{run.id}.{format}"
        headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
        if format == "json":
            return Response(to_json(run, tasks), media_type="application/json", headers=headers)
        return Response(to_csv(tasks), media_type="text/csv; charset=utf-8", headers=headers)

    return app
