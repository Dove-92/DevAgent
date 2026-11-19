"""Stdlib logging wrapper adapted from EduAgent/backend/core/logger.py."""

import logging
import re
import sys
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from threading import RLock
from typing import Any, TextIO

from pydantic import BaseModel, SecretStr

from backend.config import Settings, get_settings

REDACTED = "[REDACTED]"
_request_id: ContextVar[str] = ContextVar("devagent_request_id", default="-")
_known_secrets: set[str] = set()
_secret_lock = RLock()
_sensitive_keys = {
    "authorization", "proxyauthorization", "cookie", "setcookie", "xapikey",
    "password", "passwd", "secret", "token", "apikey", "body", "requestbody",
    "payload", "prompt", "messages", "sourcecode", "rawresponse",
}
_headers = re.compile(
    r'''(?im)(\b(?:authorization|proxy-authorization|cookie|set-cookie|x-api-key)\b["']?\s*[:=]\s*)(?:\[REDACTED\]|"[^"\r\n]*"|'[^'\r\n]*'|[^\r\n]+)'''
)
_fields = re.compile(
    r'''(?ix)(\b(?:[a-z_\-]*(?:api[_\-]?key|password|passwd|secret(?:[_\-]?key)?|token))\b["']?\s*[:=]\s*)(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s,;}&]+)'''
)
_bearer = re.compile(r"(?i)\b(?:Bearer|Basic)\s+[a-z0-9+/_=.!~%\-]+")
_url_credentials = re.compile(r"(?i)([a-z][a-z0-9+.\-]*://)[^/\s?#]*@")
_api_key = re.compile(r"\bsk-[a-zA-Z0-9_\-]{8,}\b")


def register_secrets(settings: Settings) -> None:
    with _secret_lock:
        for value in settings.model_dump().values():
            if isinstance(value, SecretStr) and value.get_secret_value():
                _known_secrets.add(value.get_secret_value())


def _sensitive(name: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", name.lower())
    return normalized in _sensitive_keys or normalized.endswith(("password", "apikey", "secret", "secretkey", "token"))


def _redact_text(value: str) -> str:
    with _secret_lock:
        secrets = tuple(_known_secrets)
    for secret in sorted(secrets, key=len, reverse=True):
        value = value.replace(secret, REDACTED)
    value = _url_credentials.sub(r"\1" + REDACTED + "@", value)
    value = _headers.sub(lambda m: m.group(1) + REDACTED, value)
    value = _fields.sub(lambda m: m.group(1) + REDACTED, value)
    value = _bearer.sub(REDACTED, value)
    return _api_key.sub(REDACTED, value)


def redact(value: Any) -> Any:
    """Redact structured fields and common free-text credential forms."""
    if isinstance(value, SecretStr):
        return REDACTED
    if isinstance(value, BaseModel):
        return redact(value.model_dump())
    if isinstance(value, Mapping):
        return {str(k): REDACTED if _sensitive(str(k)) else redact(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if isinstance(value, (str, Exception)):
        return _redact_text(str(value))
    return value


@contextmanager
def request_id_context(request_id: str):
    token = _request_id.set(request_id)
    try:
        yield
    finally:
        _request_id.reset(token)


class SensitiveFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        record.request_id = _request_id.get()
        # Apply to the final text too: third-party messages and traceback tails.
        return _redact_text(super().format(record))


class _Logger:
    def __init__(self, name: str):
        self._log = logging.getLogger(name)

    def _fmt(self, event: str, **kw) -> str:
        safe = redact(kw)
        return _redact_text(event + (" | " + " ".join(f"{k}={v!r}" for k, v in safe.items()) if safe else ""))

    def _emit(self, level: int, event: str, args: tuple, kw: dict) -> None:
        exc_info = kw.pop("exc_info", False)
        if args:
            event = event % args
        self._log.log(level, self._fmt(event, **kw), exc_info=exc_info)

    def debug(self, event: str, *args, **kw):
        self._emit(logging.DEBUG, event, args, kw)

    def info(self, event: str, *args, **kw):
        self._emit(logging.INFO, event, args, kw)

    def warning(self, event: str, *args, **kw):
        self._emit(logging.WARNING, event, args, kw)

    def error(self, event: str, *args, **kw):
        self._emit(logging.ERROR, event, args, kw)

    def critical(self, event: str, *args, **kw):
        self._emit(logging.CRITICAL, event, args, kw)


def configure_logging(settings: Settings | None = None, *, stream: TextIO | None = None) -> None:
    settings = settings or get_settings()
    register_secrets(settings)
    handler = logging.StreamHandler(stream if stream is not None else sys.stdout)
    handler.setFormatter(SensitiveFormatter(
        "%(asctime)s [%(levelname)s] %(name)s request_id=%(request_id)s: %(message)s"
    ))
    logging.basicConfig(level=settings.log_level, handlers=[handler], force=True)
    for name in ("sqlalchemy.engine", "sqlalchemy.pool", "httpx", "httpcore", "openai"):
        logging.getLogger(name).setLevel(logging.WARNING)
    # Uvicorn installs private handlers before lifespan; route them through redaction too.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        server_logger = logging.getLogger(name)
        server_logger.handlers.clear()
        server_logger.propagate = True
        server_logger.setLevel(settings.log_level)


def get_logger(name: str) -> _Logger:
    return _Logger(name)
