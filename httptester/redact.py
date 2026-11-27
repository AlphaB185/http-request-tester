"""Masquage des secrets (mots de passe de proxy) dans les textes et les journaux."""

from __future__ import annotations

import base64
import logging
import re
import threading

MASK = "••••"

# scheme://user:password@host  ->  scheme://user:••••@host
_URL_CREDENTIALS = re.compile(
    r"(?P<prefix>[a-zA-Z][a-zA-Z0-9+.\-]*://[^:@/\s]*):(?P<pw>[^@/\s]+)@"
)
# En-têtes d'authentification qui pourraient apparaître dans un message
_AUTH_HEADER = re.compile(
    r"(?P<name>(?:proxy-)?authorization)(?P<sep>['\"]?\s*[:=,]\s*['\"]?)(?P<value>[^'\"\r\n,}]+)",
    re.IGNORECASE,
)

_lock = threading.Lock()
_secrets: set[str] = set()


def register_secret(value: str | None, username: str | None = None) -> None:
    """Enregistre un secret pour qu'il soit remplacé partout où il apparaît."""
    if not value or len(value) < 3:
        return
    with _lock:
        _secrets.add(value)
        if username is not None:
            raw = f"{username}:{value}".encode()
            _secrets.add(base64.b64encode(raw).decode())


def redact(text: str) -> str:
    """Retourne `text` sans mot de passe lisible."""
    if not text:
        return text
    text = _URL_CREDENTIALS.sub(lambda m: f"{m['prefix']}:{MASK}@", text)
    text = _AUTH_HEADER.sub(lambda m: f"{m['name']}{m['sep']}{MASK}", text)
    with _lock:
        secrets = sorted(_secrets, key=len, reverse=True)
    for secret in secrets:
        if secret in text:
            text = text.replace(secret, MASK)
    return text


class RedactingFilter(logging.Filter):
    """Filtre de journalisation qui masque les identifiants avant écriture."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - message mal formé
            return True
        cleaned = redact(message)
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        record.msg = cleaned
        record.args = None
        return True
