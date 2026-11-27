"""Environnement de démonstration 100 % local (127.0.0.1 uniquement).

Lance dans un même processus :
  - un serveur cible HTTP      : http://127.0.0.1:8765  (routes /ok, /random, /redirect/3, ...)
  - un proxy HTTP avec auth    : http://demo:demo-pass@127.0.0.1:8766
  - un proxy SOCKS5 avec auth  : socks5://demo:demo-pass@127.0.0.1:8767

Usage : python -m httptester.demo [--target-port 8765] [--http-proxy-port 8766] [--socks-port 8767]
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import ipaddress
import json
import random
import socket
import struct
import sys
from urllib.parse import parse_qs, urlsplit

DEMO_USER = "demo"
DEMO_PASSWORD = "demo-pass"
HOST = "127.0.0.1"

# ---------------------------------------------------------------------------
# Serveur cible minimal (asyncio pur, HTTP/1.1 avec keep-alive)
# ---------------------------------------------------------------------------

INDEX = """<!doctype html><meta charset="utf-8"><title>Serveur de démo</title>
<h1>Serveur cible de démonstration</h1>
<ul>
<li><a href="/ok">/ok</a> — 200 texte</li>
<li><a href="/json">/json</a> — 200 JSON</li>
<li><a href="/random">/random</a> — statut aléatoire (200/201/404/500/503) et latence variable</li>
<li><a href="/slow?ms=1500">/slow?ms=1500</a> — réponse lente</li>
<li><a href="/status/418">/status/418</a> — statut au choix</li>
<li><a href="/redirect/3">/redirect/3</a> — chaîne de 3 redirections puis /ok</li>
<li><a href="/headers">/headers</a> — renvoie les en-têtes reçus</li>
<li><a href="/ip">/ip</a> — adresse vue par le serveur</li>
<li><a href="/large?kb=500">/large?kb=500</a> — gros corps</li>
<li><a href="/drop">/drop</a> — ferme la connexion sans répondre</li>
<li><a href="/cookie/set">/cookie/set</a> — pose le cookie <code>demo_session</code>
  (options : <code>?redirect=/ok</code> pose le cookie sur une redirection 302, <code>&amp;path=/prive</code>,
  <code>&amp;secure=1</code>, <code>&amp;unique=1</code> nom de cookie unique, <code>&amp;name=…</code>)</li>
<li><a href="/cookie/check">/cookie/check</a> — 200 + <code>{"success": true}</code> seulement si le cookie
  <code>demo_session</code> émis par ce serveur est reçu, sinon 200 + <code>{"success": false}</code></li>
<li><a href="/cookie/count">/cookie/count</a> — <code>{"success": true}</code> si exactement un cookie
  <code>demo_session*</code> est reçu (vérifie l'isolement des sessions)</li>
</ul>
<script>document.body.append("Ce script n'est jamais exécuté par le testeur.")</script>
"""

REASONS = {
    200: "OK", 201: "Created", 204: "No Content", 301: "Moved Permanently", 302: "Found",
    304: "Not Modified", 307: "Temporary Redirect", 400: "Bad Request", 401: "Unauthorized",
    403: "Forbidden", 404: "Not Found", 418: "I'm a teapot", 429: "Too Many Requests",
    500: "Internal Server Error", 502: "Bad Gateway", 503: "Service Unavailable",
}


async def _read_head(reader: asyncio.StreamReader) -> bytes | None:
    try:
        return await reader.readuntil(b"\r\n\r\n")
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
        return None


def _parse_head(head: bytes) -> tuple[str, str, str, list[tuple[str, str]]]:
    lines = head.decode("latin-1").split("\r\n")
    method, target, version = (lines[0].split(" ", 2) + ["", ""])[:3]
    headers = []
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers.append((k.strip(), v.strip()))
    return method, target, version, headers


ISSUED_COOKIES: dict[str, str] = {}  # valeur -> nom (bornée)


def _request_cookies(headers) -> dict[str, str]:
    jar: dict[str, str] = {}
    for k, v in headers:
        if k.lower() == "cookie":
            for part in v.split(";"):
                name, _, value = part.strip().partition("=")
                if name:
                    jar[name] = value
    return jar


def _json(code: int, body: dict, extra: dict | None = None) -> tuple[int, dict, bytes]:
    return code, {"Content-Type": "application/json", **(extra or {})}, json.dumps(body).encode()


async def _route(method: str, target: str, headers, peer) -> tuple[int, dict, bytes] | None:
    parts = urlsplit(target)
    path = parts.path
    q = {k: v[-1] for k, v in parse_qs(parts.query).items()}
    if path == "/":
        return 200, {"Content-Type": "text/html; charset=utf-8"}, INDEX.encode()
    if path == "/ok":
        return 200, {"Content-Type": "text/plain; charset=utf-8"}, "Tout va bien ✔\n".encode()
    if path == "/json":
        body = {"message": "bonjour", "items": [1, 2, 3], "serveur": "demo"}
        return 200, {"Content-Type": "application/json"}, json.dumps(body, ensure_ascii=False).encode()
    if path == "/random":
        await asyncio.sleep(random.uniform(0.005, 0.25))
        code = random.choice([200, 200, 200, 200, 201, 404, 500, 503])
        return code, {"Content-Type": "text/plain"}, f"statut {code}\n".encode()
    if path == "/slow":
        await asyncio.sleep(min(float(q.get("ms", 1000)), 60_000) / 1000)
        return 200, {"Content-Type": "text/plain"}, b"lent mais arrive\n"
    if path.startswith("/status/"):
        try:
            code = int(path.rsplit("/", 1)[1])
        except ValueError:
            code = 400
        return code, {"Content-Type": "text/plain"}, f"statut {code}\n".encode()
    if path.startswith("/redirect/"):
        try:
            n = int(path.rsplit("/", 1)[1])
        except ValueError:
            n = 1
        loc = f"/redirect/{n - 1}" if n > 1 else "/ok"
        return 302, {"Location": loc, "Content-Type": "text/plain"}, f"redirection vers {loc}\n".encode()
    if path == "/headers":
        body = {"method": method, "path": target, "headers": dict(headers)}
        return 200, {"Content-Type": "application/json"}, json.dumps(body, indent=2).encode()
    if path == "/ip":
        return 200, {"Content-Type": "application/json"}, json.dumps({"client": f"{peer[0]}:{peer[1]}"}).encode()
    if path == "/large":
        kb = max(1, min(int(q.get("kb", 100)), 50_000))
        return 200, {"Content-Type": "text/plain"}, (b"0123456789abcdef" * 64) * kb
    if path == "/drop":
        return None
    if path == "/cookie/set":
        name = q.get("name", "demo_session")
        if q.get("unique") == "1":
            name = f"{name}_{random.getrandbits(48):012x}"
        value = q.get("value") or f"{random.getrandbits(128):032x}"
        if len(ISSUED_COOKIES) > 200_000:
            ISSUED_COOKIES.clear()
        ISSUED_COOKIES[value] = name
        cookie = f"{name}={value}; Path={q.get('path', '/')}; HttpOnly; SameSite=Lax"
        if q.get("secure") == "1":
            cookie += "; Secure"
        if q.get("redirect"):
            return 302, {"Set-Cookie": cookie, "Location": q["redirect"], "Content-Type": "text/plain"}, b"cookie pose\n"
        return _json(200, {"cookie_set": name}, {"Set-Cookie": cookie})
    if path == "/cookie/check":
        name = q.get("name", "demo_session")
        received = _request_cookies(headers)
        value = received.get(name)
        ok = value is not None and ISSUED_COOKIES.get(value) == name
        return _json(200, {"success": ok, "received": sorted(received)})
    if path == "/cookie/count":
        prefix = q.get("prefix", "demo_session")
        names = [n for n in _request_cookies(headers) if n.startswith(prefix)]
        return _json(200, {"success": len(names) == 1, "count": len(names)})
    return 404, {"Content-Type": "text/plain"}, b"introuvable\n"


async def handle_target(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    peer = writer.get_extra_info("peername") or ("?", 0)
    try:
        while True:
            head = await _read_head(reader)
            if not head:
                break
            method, target, version, headers = _parse_head(head)
            hmap = {k.lower(): v for k, v in headers}
            length = int(hmap.get("content-length", "0") or 0)
            if length:
                await reader.readexactly(length)
            routed = await _route(method, target, headers, peer)
            if routed is None:  # /drop
                break
            code, extra, body = routed
            close = hmap.get("connection", "").lower() == "close" or version == "HTTP/1.0"
            resp_headers = {
                "Server": "httptester-demo",
                "Content-Length": str(len(body)),
                "Connection": "close" if close else "keep-alive",
                **extra,
            }
            out = f"HTTP/1.1 {code} {REASONS.get(code, 'Status')}\r\n"
            out += "".join(f"{k}: {v}\r\n" for k, v in resp_headers.items()) + "\r\n"
            writer.write(out.encode("latin-1") + (b"" if method == "HEAD" else body))
            await writer.drain()
            if close:
                break
    except (ConnectionError, asyncio.IncompleteReadError):
        pass
    finally:
        writer.close()


# ---------------------------------------------------------------------------
# Outils de relais
# ---------------------------------------------------------------------------


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


async def _relay(r1, w1, r2, w2) -> None:
    await asyncio.gather(_pipe(r1, w2), _pipe(r2, w1))


def _check_basic(value: str | None) -> bool:
    if not value or not value.lower().startswith("basic "):
        return False
    try:
        user, _, pwd = base64.b64decode(value[6:].strip()).decode().partition(":")
    except Exception:
        return False
    return user == DEMO_USER and pwd == DEMO_PASSWORD


# ---------------------------------------------------------------------------
# Proxy HTTP (requêtes absolues + CONNECT), authentification Basic
# ---------------------------------------------------------------------------


async def handle_http_proxy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        head = await _read_head(reader)
        if not head:
            writer.close()
            return
        method, target, version, headers = _parse_head(head)
        hmap = {k.lower(): v for k, v in headers}
        if not _check_basic(hmap.get("proxy-authorization")):
            writer.write(
                b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                b'Proxy-Authenticate: Basic realm="demo"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n'
            )
            await writer.drain()
            writer.close()
            return
        if method == "CONNECT":
            host, _, port = target.rpartition(":")
            try:
                ur, uw = await asyncio.open_connection(host.strip("[]"), int(port))
            except OSError:
                writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                await writer.drain()
                writer.close()
                return
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            await _relay(reader, writer, ur, uw)
            return
        parts = urlsplit(target)
        if parts.scheme != "http" or not parts.hostname:
            writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
            writer.close()
            return
        try:
            ur, uw = await asyncio.open_connection(parts.hostname, parts.port or 80)
        except OSError:
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
            writer.close()
            return
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        kept = [
            (k, v)
            for k, v in headers
            if k.lower() not in ("proxy-authorization", "proxy-connection", "connection", "keep-alive")
        ]
        kept += [("Via", "1.1 httptester-demo-http-proxy"), ("Connection", "close")]
        out = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in kept) + "\r\n"
        uw.write(out.encode("latin-1"))
        await uw.drain()
        # Corps éventuel puis relais de la réponse (connexion fermée après la réponse)
        await _relay(reader, writer, ur, uw)
    except (ConnectionError, asyncio.IncompleteReadError):
        writer.close()


# ---------------------------------------------------------------------------
# Proxy SOCKS5 (RFC 1928) avec authentification utilisateur/mot de passe (RFC 1929)
# ---------------------------------------------------------------------------


async def handle_socks(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    def reply(code: int) -> bytes:
        return struct.pack("!BBBB4sH", 5, code, 0, 1, b"\x00" * 4, 0)

    try:
        ver, nmethods = await reader.readexactly(2)
        methods = await reader.readexactly(nmethods)
        if ver != 5 or 2 not in methods:
            writer.write(b"\x05\xff")
            await writer.drain()
            return writer.close()
        writer.write(b"\x05\x02")
        await writer.drain()
        _, ulen = await reader.readexactly(2)
        user = (await reader.readexactly(ulen)).decode()
        (plen,) = await reader.readexactly(1)
        pwd = (await reader.readexactly(plen)).decode()
        if user != DEMO_USER or pwd != DEMO_PASSWORD:
            writer.write(b"\x01\x01")
            await writer.drain()
            return writer.close()
        writer.write(b"\x01\x00")
        await writer.drain()
        _, cmd, _, atyp = await reader.readexactly(4)
        if atyp == 1:
            host = str(ipaddress.IPv4Address(await reader.readexactly(4)))
        elif atyp == 3:
            (n,) = await reader.readexactly(1)
            host = (await reader.readexactly(n)).decode()
        elif atyp == 4:
            host = str(ipaddress.IPv6Address(await reader.readexactly(16)))
        else:
            writer.write(reply(8))
            await writer.drain()
            return writer.close()
        (port,) = struct.unpack("!H", await reader.readexactly(2))
        if cmd != 1:
            writer.write(reply(7))
            await writer.drain()
            return writer.close()
        try:
            ur, uw = await asyncio.open_connection(host, port)
        except socket.gaierror:
            writer.write(reply(4))  # host unreachable
            await writer.drain()
            return writer.close()
        except ConnectionRefusedError:
            writer.write(reply(5))
            await writer.drain()
            return writer.close()
        except OSError:
            writer.write(reply(1))
            await writer.drain()
            return writer.close()
        writer.write(reply(0))
        await writer.drain()
        await _relay(reader, writer, ur, uw)
    except (ConnectionError, asyncio.IncompleteReadError):
        writer.close()


# ---------------------------------------------------------------------------


async def serve(target_port: int, http_proxy_port: int, socks_port: int) -> None:
    servers = [
        await asyncio.start_server(handle_target, HOST, target_port, backlog=4096),
        await asyncio.start_server(handle_http_proxy, HOST, http_proxy_port, backlog=4096),
        await asyncio.start_server(handle_socks, HOST, socks_port, backlog=4096),
    ]
    print(
        f"[démo] cible      : http://{HOST}:{target_port}\n"
        f"[démo] proxy HTTP : http://{DEMO_USER}:****@{HOST}:{http_proxy_port}\n"
        f"[démo] proxy SOCKS: socks5://{DEMO_USER}:****@{HOST}:{socks_port}",
        flush=True,
    )
    await asyncio.gather(*(s.serve_forever() for s in servers))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Serveur cible + proxys de démonstration (local)")
    parser.add_argument("--target-port", type=int, default=8765)
    parser.add_argument("--http-proxy-port", type=int, default=8766)
    parser.add_argument("--socks-port", type=int, default=8767)
    args = parser.parse_args(argv)
    try:
        asyncio.run(serve(args.target_port, args.http_proxy_port, args.socks_port))
    except KeyboardInterrupt:
        pass
    except OSError as exc:
        print(f"[démo] impossible de démarrer : {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
