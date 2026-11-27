"""Classification des échecs de requête (aucune réponse HTTP reçue)."""

from __future__ import annotations

import asyncio
import errno
import socket
import ssl

import httpx

from .redact import redact

# code -> libellé lisible
ERROR_LABELS = {
    "dns": "Erreur DNS (nom d'hôte introuvable)",
    "connection_refused": "Connexion refusée",
    "connection_reset": "Connexion réinitialisée par le pair",
    "network_unreachable": "Réseau ou hôte injoignable",
    "tls_certificate": "Échec TLS : certificat invalide",
    "tls": "Échec TLS (négociation)",
    "connect_timeout": "Délai de connexion dépassé",
    "read_timeout": "Délai de lecture dépassé",
    "write_timeout": "Délai d'écriture dépassé",
    "pool_timeout": "Délai d'attente d'une connexion libre dépassé",
    "total_timeout": "Délai total dépassé",
    "proxy_auth": "Authentification proxy refusée",
    "proxy": "Erreur du proxy",
    "protocol": "Erreur de protocole HTTP (réponse invalide ou connexion fermée)",
    "too_many_redirects": "Trop de redirections",
    "invalid_url": "URL invalide ou protocole non supporté",
    "network": "Erreur réseau pendant l'échange",
    "cancelled": "Annulée (test arrêté)",
    "unknown": "Erreur inconnue",
}

_DNS_HINTS = (
    "name or service not known",
    "nodename nor servname",
    "temporary failure in name resolution",
    "no address associated",
    "getaddrinfo failed",
    "name resolution",
    "host unreachable: domain",  # message SOCKS
)


def _chain(exc: BaseException) -> list[BaseException]:
    seen, out, todo = set(), [], [exc]
    while todo:
        cur = todo.pop(0)
        if cur is None or id(cur) in seen:
            continue
        seen.add(id(cur))
        out.append(cur)
        todo.extend([cur.__cause__, cur.__context__])
    return out


def classify(exc: BaseException) -> tuple[str, str, str]:
    """Retourne (code, libellé, détail technique masqué)."""
    detail = redact(_describe(exc))
    code = _classify_code(exc, detail.lower())
    return code, ERROR_LABELS[code], detail


def _describe(exc: BaseException) -> str:
    parts = []
    for item in _chain(exc):
        text = str(item).strip()
        name = type(item).__name__
        entry = f"{name}: {text}" if text else name
        if entry not in parts:
            parts.append(entry)
    return " ← ".join(parts)[:1000]


def _classify_code(exc: BaseException, message: str) -> str:
    if isinstance(exc, asyncio.CancelledError):
        return "cancelled"
    chain = _chain(exc)
    # 1) causes système précises
    for item in chain:
        if isinstance(item, socket.gaierror):
            return "dns"
        if isinstance(item, ssl.SSLCertVerificationError):
            return "tls_certificate"
        if isinstance(item, ssl.SSLError):
            return "tls"
        if isinstance(item, ConnectionRefusedError):
            return "connection_refused"
        if isinstance(item, ConnectionResetError):
            return "connection_reset"
        if isinstance(item, OSError) and item.errno in (
            errno.ENETUNREACH,
            errno.EHOSTUNREACH,
        ):
            return "network_unreachable"
    # 2) exceptions httpx
    if isinstance(exc, httpx.ConnectTimeout):
        return "connect_timeout"
    if isinstance(exc, httpx.ReadTimeout):
        return "read_timeout"
    if isinstance(exc, httpx.WriteTimeout):
        return "write_timeout"
    if isinstance(exc, httpx.PoolTimeout):
        return "pool_timeout"
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "total_timeout"
    if isinstance(exc, httpx.TooManyRedirects):
        return "too_many_redirects"
    if isinstance(exc, (httpx.UnsupportedProtocol, httpx.InvalidURL)):
        return "invalid_url"
    if isinstance(exc, httpx.ProxyError):
        if any(h in message for h in ("407", "auth", "password", "credentials")):
            return "proxy_auth"
        return _from_message(message) or "proxy"
    if isinstance(exc, httpx.RemoteProtocolError):
        return "protocol"
    if isinstance(exc, httpx.ConnectError):
        return _from_message(message) or "network"
    if isinstance(exc, (httpx.ReadError, httpx.WriteError, httpx.NetworkError)):
        return _from_message(message) or "network"
    return _from_message(message) or "unknown"


def _from_message(message: str) -> str | None:
    if any(h in message for h in _DNS_HINTS):
        return "dns"
    if "certificate" in message or "cert_verify" in message:
        return "tls_certificate"
    if "ssl" in message or "tls" in message:
        return "tls"
    if "refused" in message:
        return "connection_refused"
    if "reset" in message:
        return "connection_reset"
    if "unreachable" in message:
        return "network_unreachable"
    return None
