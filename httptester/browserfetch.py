"""Transport « navigateur » : exécute les requêtes dans un vrai Chrome via CDP.

Pourquoi : certains sites (WAF type Akamai) refusent les clients HTTP non
navigateur — signature TLS, ordre des en-têtes, absence de JavaScript. Un
``httpx`` reçoit alors ``403 {"response":"dynamic_block"}`` alors que le même
proxy, utilisé depuis Chrome, répond ``200``.

Principe :

- un relais local (:mod:`httptester.relay`) porte l'authentification du proxy ;
- Chrome démarre avec ``--proxy-server=127.0.0.1:<port du relais>`` et un profil
  dédié (aucun cache, aucun historique) ;
- les requêtes sont exécutées par ``fetch()`` **dans la page** du site cible
  (même origine, cookies du navigateur), puis le statut et le corps sont
  remontés par le protocole CDP.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

import websockets

from .relay import AuthRelay, Upstream

log = logging.getLogger("httptester.browser")

CHROME_PATHS = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
)

DEFAULT_FLAGS: tuple[str, ...] = (
    "--disable-gpu",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-session-crashed-bubble",
    "--disable-extensions",
    "--disable-background-networking",
    "--disable-application-cache",
    "--disk-cache-size=1",
    "--media-cache-size=1",
    "--renderer-process-limit=2",
    "--lang=fr-FR",
    "--accept-lang=fr-FR,fr;q=0.9",
    "--disable-blink-features=AutomationControlled",
)


def find_chrome() -> str:
    override = os.environ.get("CHROME_PATH")
    if override and Path(override).is_file():
        return override
    for path in CHROME_PATHS:
        if Path(path).is_file():
            return path
    raise FileNotFoundError("Chrome introuvable (définir CHROME_PATH)")


@dataclass
class FetchResult:
    url: str
    status: int | None = None
    body: str = ""
    error: str = ""
    elapsed: float = 0.0
    browser: str = ""

    @property
    def verdict(self) -> bool | None:
        """``True``/``False`` quand le corps est un booléen littéral, sinon ``None``."""
        value = self.body.strip().lower()
        if value == "true":
            return True
        if value == "false":
            return False
        return None


class ChromeBrowser:
    """Un Chrome isolé, son profil, son relais et son port CDP."""

    def __init__(
        self,
        name: str,
        upstream: Upstream,
        *,
        profile_dir: Path,
        start_url: str,
        cdp_port: int,
        relay_port: int = 0,
        headless: bool = False,
        chrome_path: str | None = None,
    ):
        self.name = name
        self.profile_dir = Path(profile_dir)
        self.start_url = start_url
        self.cdp_port = cdp_port
        self.relay = AuthRelay(upstream, listen_port=relay_port)
        self.headless = headless
        self.chrome_path = chrome_path or find_chrome()
        self._proc: asyncio.subprocess.Process | None = None
        self._ws_url: str | None = None

    # -- cycle de vie ---------------------------------------------------
    async def start(self) -> None:
        shutil.rmtree(self.profile_dir, ignore_errors=True)
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        await self.relay.start()

        flags = list(DEFAULT_FLAGS)
        if self.headless:
            flags.append("--headless=new")
        flags += [
            f"--user-data-dir={self.profile_dir}",
            f"--proxy-server=127.0.0.1:{self.relay.listen_port}",
            f"--remote-debugging-port={self.cdp_port}",
            "--window-size=1280,900",
            self.start_url,
        ]
        self._proc = await asyncio.create_subprocess_exec(
            self.chrome_path, *flags,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await self._wait_cdp()
        # profil « humain » : fuseau et langue du pays cible
        try:
            await self._call("Emulation.setTimezoneOverride", {"timezoneId": "Europe/Paris"})
            await self._call("Emulation.setLocaleOverride", {"locale": "fr-FR"})
        except Exception:
            log.debug("overrides emulation indisponibles", exc_info=True)
        await self.wait_loaded()

    async def _wait_cdp(self, timeout: float = 30.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.cdp_port}/json/list", timeout=3) as resp:
                    pages = json.load(resp)
                for page in pages:
                    if page.get("type") == "page" and page.get("webSocketDebuggerUrl"):
                        self._ws_url = page["webSocketDebuggerUrl"]
                        if "ticketmaster" in (page.get("url") or "") or "http" in (page.get("url") or ""):
                            return
            except Exception:
                pass
            await asyncio.sleep(0.5)
        raise TimeoutError(f"CDP indisponible sur le port {self.cdp_port}")

    async def stop(self) -> None:
        await self.relay.close()
        if self._proc and self._proc.returncode is None:
            self._proc.terminate()
            try:
                await asyncio.wait_for(self._proc.wait(), timeout=10)
            except asyncio.TimeoutError:
                self._proc.kill()

    async def rotate_session(self, upstream: Upstream) -> None:
        """Change l'IP de sortie sans toucher au navigateur."""
        await self.relay.set_upstream(upstream)

    async def wait_loaded(self, timeout: float = 30.0) -> bool:
        """Attend que la page courante ait un titre (document servi)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if await self.title():
                    return True
            except Exception:
                pass
            await asyncio.sleep(1.0)
        return False

    async def reload_home(self, timeout: float = 30.0) -> bool:
        """Re-navigue vers start_url apres un changement d'IP."""
        try:
            await self._call("Page.navigate", {"url": self.start_url})
        except Exception:
            return False
        await asyncio.sleep(1.0)
        return await self.wait_loaded(timeout)

    async def title(self) -> str:
        result = await self._call("Runtime.evaluate", {"expression": "document.title", "returnByValue": True})
        return str(result.get("result", {}).get("value") or "")

    async def is_ready(self) -> bool:
        try:
            return bool(await self.title())
        except Exception:
            return False

    # -- CDP ------------------------------------------------------------
    async def _call(self, method: str, params: dict, timeout: float = 25.0) -> dict:
        if not self._ws_url:
            raise RuntimeError("CDP non initialisé")
        async with websockets.connect(self._ws_url, open_timeout=8, max_size=8_000_000) as ws:
            await ws.send(json.dumps({"id": 1, "method": method, "params": params}))
            while True:
                message = json.loads(await asyncio.wait_for(ws.recv(), timeout=timeout))
                if message.get("id") == 1:
                    return message.get("result", {})

    async def visit(self, url: str, timeout: float = 25.0) -> FetchResult:
        """Ouvre l'URL comme un lien collé (navigation document) et lit le texte affiché.

        C'est ce que fait un visiteur humain ; certains WAF refusent les requêtes
        ``fetch()`` (en-têtes XHR) tout en servant normalement le document.
        """
        started = time.monotonic()
        try:
            await self._call("Page.navigate", {"url": url})
        except Exception as exc:
            return FetchResult(url=url, error=str(exc), browser=self.name)
        for _ in range(int(timeout)):
            await asyncio.sleep(1.0)
            result = await self._call(
                "Runtime.evaluate",
                {"expression": "document.readyState + '|' + (document.body ? document.body.innerText.slice(0,400) : '')",
                 "returnByValue": True},
            )
            raw = str(result.get("result", {}).get("value") or "")
            if raw.startswith("complete|"):
                body = raw.split("|", 1)[1]
                if body:
                    return FetchResult(url=url, body=body, elapsed=time.monotonic() - started, browser=self.name)
        return FetchResult(url=url, error="page vide", elapsed=time.monotonic() - started, browser=self.name)

    async def fetch(self, url: str, timeout: float = 20.0) -> FetchResult:
        """Exécute ``fetch(url)`` dans la page courante et renvoie statut + corps."""
        script = """(async () => {
          const started = performance.now();
          try {
            const r = await fetch(%s, {headers: {'Accept': 'application/json'}, credentials: 'include'});
            const text = await r.text();
            return JSON.stringify({status: r.status, body: text.slice(0, 2000), ms: performance.now() - started});
          } catch (e) {
            return JSON.stringify({error: String(e), ms: performance.now() - started});
          }
        })()""" % json.dumps(url)

        result = await self._call(
            "Runtime.evaluate",
            {"expression": script, "awaitPromise": True, "returnByValue": True},
            timeout=timeout,
        )
        raw = result.get("result", {}).get("value")
        if not raw:
            return FetchResult(url=url, error="réponse CDP vide", browser=self.name)
        data = json.loads(raw)
        return FetchResult(
            url=url,
            status=data.get("status"),
            body=data.get("body", ""),
            error=data.get("error", ""),
            elapsed=float(data.get("ms", 0)) / 1000.0,
            browser=self.name,
        )
