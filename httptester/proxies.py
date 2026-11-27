"""Modèle de proxy, analyse des formats courants et stockage en mémoire.

Les mots de passe restent côté serveur : l'interface ne reçoit que des
représentations masquées (`Proxy.public()`).
"""

from __future__ import annotations

import secrets
import threading
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from .redact import MASK, redact, register_secret

SUPPORTED_SCHEMES = ("http", "https", "socks5", "socks5h")
DEFAULT_PORTS = {"http": 8080, "https": 443, "socks5": 1080, "socks5h": 1080}


class ProxyParseError(ValueError):
    pass


@dataclass
class Proxy:
    scheme: str
    host: str
    port: int
    username: str | None = None
    password: str | None = field(default=None, repr=False)
    label: str | None = None
    id: str = field(default_factory=lambda: "px_" + secrets.token_hex(4))

    def __post_init__(self) -> None:
        self.scheme = self.scheme.lower()
        if self.scheme not in SUPPORTED_SCHEMES:
            raise ProxyParseError(
                f"Type de proxy non supporté : {self.scheme!r} "
                f"(attendu : {', '.join(SUPPORTED_SCHEMES)})"
            )
        if not self.host:
            raise ProxyParseError("Hôte du proxy manquant")
        if not (0 < int(self.port) < 65536):
            raise ProxyParseError(f"Port invalide : {self.port}")
        self.port = int(self.port)
        self.username = self.username or None
        self.password = self.password or None
        register_secret(self.password, self.username or "")

    @property
    def _host_for_url(self) -> str:
        return f"[{self.host}]" if ":" in self.host else self.host

    def url(self) -> str:
        """URL complète avec identifiants (usage interne uniquement)."""
        auth = ""
        if self.username or self.password:
            auth = quote(self.username or "", safe="")
            if self.password:
                auth += ":" + quote(self.password, safe="")
            auth += "@"
        return f"{self.scheme}://{auth}{self._host_for_url}:{self.port}"

    def masked(self) -> str:
        """Représentation affichable : le mot de passe est remplacé par ••••."""
        auth = ""
        if self.username or self.password:
            auth = self.username or ""
            if self.password:
                auth += ":" + MASK
            auth += "@"
        return f"{self.scheme}://{auth}{self._host_for_url}:{self.port}"

    def display(self) -> str:
        return f"{self.label} ({self.masked()})" if self.label else self.masked()

    def key(self) -> tuple:
        return (self.scheme, self.host.lower(), self.port, self.username, self.password)

    def public(self) -> dict:
        return {
            "id": self.id,
            "scheme": self.scheme,
            "host": self.host,
            "port": self.port,
            "username": self.username,
            "has_password": bool(self.password),
            "label": self.label,
            "display": self.display(),
        }


def parse_proxy(line: str, default_scheme: str = "http", label: str | None = None) -> Proxy:
    """Analyse une ligne de proxy.

    Formats acceptés :
      - scheme://user:pass@host:port   (scheme = http, https, socks5, socks5h)
      - user:pass@host:port
      - host:port
      - host:port:user:pass
    """
    raw = line.strip()
    if not raw:
        raise ProxyParseError("Ligne vide")
    if "://" not in raw:
        parts = raw.split(":")
        if "@" not in raw and len(parts) == 4:  # host:port:user:pass
            host, port, user, pwd = parts
            raw = f"{host}:{port}"
            return Proxy(default_scheme, host, _port(port, default_scheme), user, pwd, label)
        raw = f"{default_scheme}://{raw}"
    try:
        parts = urlsplit(raw)
        host = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise ProxyParseError(f"Proxy invalide : {redact(line.strip())} ({exc})") from None
    if not host:
        raise ProxyParseError(f"Hôte manquant : {redact(line.strip())}")
    scheme = (parts.scheme or default_scheme).lower()
    return Proxy(
        scheme=scheme,
        host=host,
        port=port or DEFAULT_PORTS.get(scheme, 8080),
        username=unquote(parts.username) if parts.username else None,
        password=unquote(parts.password) if parts.password else None,
        label=label,
    )


def _port(value: str, scheme: str) -> int:
    try:
        return int(value)
    except ValueError:
        raise ProxyParseError(f"Port invalide : {value!r}") from None


class ProxyStore:
    """Liste des proxys enregistrés (en mémoire, thread-safe)."""

    def __init__(self) -> None:
        self._items: dict[str, Proxy] = {}
        self._lock = threading.Lock()

    def add(self, proxy: Proxy) -> tuple[Proxy, bool]:
        """Ajoute un proxy. Retourne (proxy, ajouté) ; un doublon exact n'est pas recréé."""
        with self._lock:
            for existing in self._items.values():
                if existing.key() == proxy.key():
                    if proxy.label:
                        existing.label = proxy.label
                    return existing, False
            self._items[proxy.id] = proxy
            return proxy, True

    def import_text(self, text: str, default_scheme: str = "http") -> dict:
        added, updated, errors = [], [], []
        for number, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            label = None
            if " " in stripped:  # "proxy  libellé optionnel"
                stripped, label = stripped.split(None, 1)
            try:
                proxy, is_new = self.add(parse_proxy(stripped, default_scheme, label))
                (added if is_new else updated).append(proxy.public())
            except ProxyParseError as exc:
                errors.append({"line": number, "error": redact(str(exc))})
        return {"added": added, "updated": updated, "errors": errors}

    def load_file(self, path: str | Path, default_scheme: str = "http") -> dict:
        return self.import_text(Path(path).read_text(encoding="utf-8"), default_scheme)

    def get(self, proxy_id: str) -> Proxy | None:
        with self._lock:
            return self._items.get(proxy_id)

    def remove(self, proxy_id: str) -> bool:
        with self._lock:
            return self._items.pop(proxy_id, None) is not None

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def list(self) -> list[Proxy]:
        with self._lock:
            return list(self._items.values())
