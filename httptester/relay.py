"""Relais proxy local authentifié.

Chrome refuse des identifiants dans ``--proxy-server``. Ce relais écoute en
local (sans authentification), ajoute l'en-tête ``Proxy-Authorization`` et
transmet au proxy amont. Il expose aussi ``set_upstream()`` pour changer de
session (donc d'IP de sortie) sans redémarrer le navigateur.
"""

from __future__ import annotations

import asyncio
import base64
import logging
from dataclasses import dataclass

log = logging.getLogger("httptester.relay")

BUFFER = 65536


@dataclass
class Upstream:
    host: str
    port: int
    username: str
    password: str

    @classmethod
    def from_line(cls, line: str) -> "Upstream":
        """Analyse ``hôte:port:utilisateur:mot_de_passe``."""
        parts = line.strip().split(":")
        if len(parts) != 4:
            raise ValueError("format attendu hôte:port:utilisateur:mot_de_passe")
        host, port, user, pwd = parts
        return cls(host, int(port), user, pwd)

    @property
    def header(self) -> bytes:
        token = base64.b64encode(f"{self.username}:{self.password}".encode()).decode()
        return f"Proxy-Authorization: Basic {token}".encode()


class AuthRelay:
    """Proxy HTTP local qui transmet tout au proxy amont avec authentification."""

    def __init__(self, upstream: Upstream, listen_port: int = 0, listen_host: str = "127.0.0.1"):
        self.upstream = upstream
        self.listen_host = listen_host
        self.listen_port = listen_port
        self._server: asyncio.AbstractServer | None = None
        self._lock = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()
        self._tunnels: set[asyncio.StreamWriter] = set()

    async def set_upstream(self, upstream: Upstream) -> None:
        async with self._lock:
            self.upstream = upstream
        log.info("relais %s:%s -> nouvelle session %s", self.listen_host, self.listen_port, upstream.username)

    def _spawn(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Callback synchrone : asyncio exige une fonction non-coroutine ici."""
        task = asyncio.create_task(self._handle(reader, writer))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def start(self) -> int:
        last = None
        for _ in range(6):
            try:
                self._server = await asyncio.start_server(self._spawn, self.listen_host, self.listen_port)
                break
            except OSError as exc:  # port ephemere deja pris (beaucoup de relais en parallele)
                last = exc
                self.listen_port = 0
                await asyncio.sleep(0.3)
        if self._server is None:
            raise last or OSError("impossible de demarrer le relais")
        self.listen_port = self._server.sockets[0].getsockname()[1]
        return self.listen_port

    async def serve_forever(self) -> None:
        if self._server is None:
            await self.start()
        assert self._server is not None
        async with self._server:
            await self._server.serve_forever()

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._tasks.clear()

    async def _pipe(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                data = await reader.read(BUFFER)
                if not data:
                    break
                writer.write(data)
                await writer.drain()
        except Exception:  # connexion coupée : rien à signaler
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except Exception:
            writer.close()
            return

        lines = head.split(b"\r\n")
        try:
            method, target, _version = lines[0].decode("latin-1").split(" ")
        except ValueError:
            writer.write(b"HTTP/1.1 400 Bad Request\r\n\r\n")
            writer.close()
            return

        headers = [h for h in lines[1:] if h and not h.lower().startswith(b"proxy-")]
        upstream = self.upstream
        try:
            up_reader, up_writer = await asyncio.open_connection(upstream.host, upstream.port)
        except Exception as exc:
            log.warning("proxy amont injoignable: %s", exc)
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            writer.close()
            return

        if method.upper() == "CONNECT":
            req = (
                f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n".encode()
                + upstream.header
                + b"\r\n\r\n"
            )
            up_writer.write(req)
            await up_writer.drain()
            try:
                resp = await up_reader.readuntil(b"\r\n\r\n")
            except Exception:
                writer.close()
                up_writer.close()
                return
            writer.write(resp)
            await writer.drain()
            if b" 200" not in resp.split(b"\r\n")[0]:
                writer.close()
                up_writer.close()
                return
        else:
            out = [f"{method} {target} HTTP/1.1".encode(), upstream.header]
            out += headers
            up_writer.write(b"\r\n".join(out) + b"\r\n\r\n")
            await up_writer.drain()

        self._tunnels.add(writer)
        try:
            await asyncio.gather(
                self._pipe(up_reader, writer),
                self._pipe(reader, up_writer),
            )
        finally:
            self._tunnels.discard(writer)
