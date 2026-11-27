"""Tests de bout en bout sur l'environnement de démo local (aucun accès Internet requis)."""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from httptester.engine import Route, TestConfig, TestRun  # noqa: E402
from httptester.proxies import Proxy, ProxyStore, parse_proxy  # noqa: E402
from httptester.redact import RedactingFilter, redact  # noqa: E402
from httptester.server import create_app  # noqa: E402

T, HP, SP = 18765, 18766, 18767
TARGET = f"http://127.0.0.1:{T}"
SECRET = "S3cret-Pa55"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session", autouse=True)
def demo():
    proc = subprocess.Popen(
        [sys.executable, "-m", "httptester.demo", "--target-port", str(T),
         "--http-proxy-port", str(HP), "--socks-port", str(SP)],
        cwd=ROOT,
    )
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            socket.create_connection(("127.0.0.1", SP), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    yield
    proc.terminate()
    proc.wait(5)


def good_http():
    return Proxy("http", "127.0.0.1", HP, "demo", "demo-pass")


def good_socks():
    return Proxy("socks5", "127.0.0.1", SP, "demo", "demo-pass")


def run_test(url, routes=None, **kw) -> TestRun:
    cfg = TestConfig(url=url, **kw)
    run = TestRun(cfg, routes or [Route.direct()])
    asyncio.run(run.run())
    return run


# --------------------------------------------------------------- masquage
def test_redact_url_and_registered_secret():
    p = parse_proxy(f"socks5://alice:{SECRET}@10.0.0.1:1080")
    assert SECRET not in p.masked() and SECRET not in json.dumps(p.public())
    assert SECRET not in redact(f"erreur via {p.url()}")
    assert SECRET not in redact(f"le mot de passe {SECRET} a fuité")


def test_logging_filter_masks_passwords():
    parse_proxy(f"http://bob:{SECRET}@proxy.local:3128")
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "proxy=%s", (f"http://bob:{SECRET}@proxy.local:3128",), None)
    RedactingFilter().filter(record)
    assert SECRET not in record.getMessage()


def test_parse_proxy_formats():
    assert parse_proxy("1.2.3.4:8080").url() == "http://1.2.3.4:8080"
    p = parse_proxy("1.2.3.4:1080:user:pw", default_scheme="socks5")
    assert (p.scheme, p.username, p.password, p.port) == ("socks5", "user", "pw", 1080)
    p = parse_proxy("socks5h://u%40x:p%3Aw@host:9050")
    assert (p.username, p.password) == ("u@x", "p:w")


# --------------------------------------------------------------- moteur
def test_get_ok_and_body():
    run = run_test(f"{TARGET}/json", total_requests=3, concurrency=3)
    for t in run.tasks:
        assert t["status_code"] == 200 and t["state"] == "done"
        assert '"bonjour"' in t["body_preview"]
        assert t["final_url"] == f"{TARGET}/json"


def test_head_has_no_body():
    run = run_test(f"{TARGET}/ok", method="HEAD", total_requests=1)
    assert run.tasks[0]["status_code"] == 200 and run.tasks[0]["body_bytes"] == 0


def test_redirect_chain_followed():
    t = run_test(f"{TARGET}/redirect/3").tasks[0]
    assert t["status_code"] == 200 and t["redirect_count"] == 3
    assert t["final_url"] == f"{TARGET}/ok"
    assert [h["status_code"] for h in t["redirects"]] == [302, 302, 302]


def test_redirect_not_followed():
    t = run_test(f"{TARGET}/redirect/2", follow_redirects=False).tasks[0]
    assert t["status_code"] == 302 and t["redirect_count"] == 0
    assert t["redirects"][0]["location"] == "/redirect/1" and not t["redirects"][0]["followed"]


def test_connection_refused():
    t = run_test(f"http://127.0.0.1:{_free_port()}/").tasks[0]
    assert t["state"] == "error" and t["error_type"] == "connection_refused"


def test_dns_error():
    t = run_test("http://nom-qui-n-existe-pas.invalid/", timeout=5).tasks[0]
    assert t["state"] == "error" and t["error_type"] == "dns"


def test_timeout():
    t = run_test(f"{TARGET}/slow?ms=3000", timeout=0.5).tasks[0]
    assert t["state"] == "error" and t["error_type"] in ("read_timeout", "total_timeout")


def test_tls_failure():
    # La cible parle HTTP en clair : la négociation TLS échoue
    t = run_test(f"https://127.0.0.1:{T}/", timeout=3).tasks[0]
    assert t["state"] == "error" and t["error_type"] == "tls"


def test_server_closes_without_response():
    t = run_test(f"{TARGET}/drop").tasks[0]
    assert t["state"] == "error" and t["error_type"] == "protocol"


def test_http_and_socks_proxies_and_compare_mode():
    routes = [Route.direct(), Route.from_proxy(good_http()), Route.from_proxy(good_socks())]
    run = run_test(f"{TARGET}/headers", routes=routes, total_requests=5, concurrency=10, proxy_mode="compare")
    assert len(run.tasks) == 15
    summary = {r["route_id"]: r for r in run.summary(force=True)["routes"]}
    assert all(r["status_codes"] == {"200": 5} for r in summary.values())
    via_http = [t for t in run.tasks if t["route_id"] == routes[1].id]
    assert "httptester-demo-http-proxy" in via_http[0]["body_preview"]


def test_proxy_auth_failures():
    bad_socks = Proxy("socks5", "127.0.0.1", SP, "demo", "faux")
    bad_http = Proxy("http", "127.0.0.1", HP, "demo", "faux")
    run = run_test(f"{TARGET}/ok", routes=[Route.from_proxy(bad_socks), Route.from_proxy(bad_http)],
                   total_requests=1, proxy_mode="compare")
    by_route = {t["route_id"]: t for t in run.tasks}
    assert by_route[bad_socks.id]["error_type"] == "proxy_auth"
    assert by_route[bad_http.id]["status_code"] == 407 and by_route[bad_http.id]["note"]


def test_rotate_mode_distributes():
    routes = [Route.from_proxy(good_http()), Route.from_proxy(good_socks())]
    run = run_test(f"{TARGET}/ok", routes=routes, total_requests=10, concurrency=4)
    assert len(run.tasks) == 10
    assert {r["route_id"]: r["completed"] for r in run.summary(force=True)["routes"]} == {routes[0].id: 5, routes[1].id: 5}


def test_rate_limit():
    start = time.perf_counter()
    run_test(f"{TARGET}/ok", total_requests=11, concurrency=50, rate_limit=20)
    assert time.perf_counter() - start >= 0.45  # 10 intervalles de 50 ms


def test_concurrency_limit():
    start = time.perf_counter()
    run_test(f"{TARGET}/slow?ms=200", total_requests=20, concurrency=5)
    assert time.perf_counter() - start >= 0.75  # 4 vagues de 200 ms


def test_hundreds_of_concurrent_tasks():
    run = run_test(f"{TARGET}/slow?ms=300", total_requests=500, concurrency=500, timeout=20)
    s = run.summary(force=True)["totals"]
    assert s["responses"] == 500
    assert s["duration_s"] < 5  # en séquentiel il faudrait 150 s


def test_stop_running_test():
    async def scenario():
        run = TestRun(TestConfig(url=f"{TARGET}/slow?ms=500", total_requests=1000, concurrency=20), [Route.direct()])
        task = run.start()
        await asyncio.sleep(0.8)
        run.stop()
        await asyncio.wait_for(task, 5)
        return run

    run = asyncio.run(scenario())
    s = run.summary(force=True)["totals"]
    assert run.state == "stopped" and s["not_started"] > 900
    assert any(t["state"] == "cancelled" for t in run.tasks)


# ------------------------------------------------------------------- API
def test_api_end_to_end_and_exports_without_password():
    store = ProxyStore()
    app = create_app(store)
    with TestClient(app) as client:
        p = client.post("/api/proxies", json={"scheme": "socks5", "host": "127.0.0.1", "port": SP,
                                               "username": "demo", "password": "demo-pass"}).json()
        assert "password" not in p and "demo-pass" not in json.dumps(p)
        imported = client.post("/api/proxies/import", json={"text": f"http://demo:demo-pass@127.0.0.1:{HP} Démo"}).json()
        assert len(imported["added"]) == 1
        ids = [p["id"], imported["added"][0]["id"]]
        assert "demo-pass" not in client.get("/api/proxies").text

        run = client.post("/api/tests", json={
            "url": f"{TARGET}/random", "total_requests": 20, "concurrency": 10,
            "connection": "proxies", "proxy_ids": ids, "proxy_mode": "compare", "include_direct": True,
        }).json()
        for _ in range(100):
            res = client.get(f"/api/tests/{run['id']}/results", params={"cursor": 0}).json()
            if res["state"] == "finished":
                break
            time.sleep(0.1)
        assert res["state"] == "finished" and res["summary"]["totals"]["completed"] == 60
        detail = client.get(f"/api/tests/{run['id']}/tasks/1").json()
        assert "response_headers" in detail and "redirects" in detail

        csv_text = client.get(f"/api/tests/{run['id']}/export", params={"format": "csv"}).text
        json_text = client.get(f"/api/tests/{run['id']}/export", params={"format": "json", "route": ids[0]}).text
        assert "demo-pass" not in csv_text and "demo-pass" not in json_text
        assert len(csv_text.strip().splitlines()) == 61
        assert all(r["route_id"] == ids[0] for r in json.loads(json_text)["results"])
        only_5xx = client.get(f"/api/tests/{run['id']}/export", params={"format": "json", "status": "5xx"}).json()
        assert all(500 <= r["status_code"] < 600 for r in only_5xx["results"])
