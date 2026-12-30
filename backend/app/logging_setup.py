"""Structured, secret-conscious logging helpers.

All log records (structured atlas events, ordinary Python logging messages,
third-party library warnings and tracebacks) pass through a central sanitizer
installed as the logging LogRecordFactory. Structured atlas events are emitted
as single-line JSON objects with stable diagnostic fields.

Callers should still avoid passing page text, credentials, cookies or raw
headers; the sanitizer is defense in depth, not a license to log secrets.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import traceback
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote, urlsplit

from .config import Settings

_SENSITIVE_KEYS = {
    "token",
    "secret",
    "password",
    "passwd",
    "pwd",
    "api_key",
    "apikey",
    "authorization",
    "proxy-authorization",
    "cookie",
    "set-cookie",
    "x-api-key",
    "x-auth-token",
    "csrf",
    "csrf_token",
    "credential",
    "credentials",
    "private_key",
    "access_token",
    "refresh_token",
    "session",
    "sessionid",
    "dsn",
    "database_url",
    "redis_url",
}
_DROP_KEYS = {
    "text",
    "html",
    "content",
    "body",
    "headers",
    "raw_html",
    "raw_body",
    "page_text",
    "response_body",
    "request_body",
}
_KEY_SENSITIVE_RE = re.compile(
    r"(token|secret|password|passwd|pwd|api[_-]?key|apikey|authorization|cookie|csrf|"
    r"credential|private[_-]?key|(?:^|[_-])auth(?:$|[_-])|session[_-]?id|dsn)",
    re.IGNORECASE,
)
_URL_CREDENTIALS_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.\-]*://)([^\s/@?#]+)@")
_QUERY_PARAM_RE = re.compile(r"([?&])([^=&\s'\"]+)=([^&#\s'\"<>]+)")
_AUTH_HEADER_RE = re.compile(
    r"(?im)\b(authorization|proxy-authorization|cookie|set-cookie|x-api-key|x-auth-token)\b"
    r"(\s*:\s*)[^\r\n]+"
)
_AUTH_SCHEME_RE = re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=\-]{4,}", re.IGNORECASE)
_QUOTED_ASSIGN_RE = re.compile(
    r"(?i)([\"']?)(api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|token|secret|"
    r"password|passwd|pwd|authorization|cookie|secret[_-]?key)\1(\s*[:=]\s*)([\"'])(.*?)\4"
)
_PLAIN_ASSIGN_RE = re.compile(
    r"(?i)\b(api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|token|secret|"
    r"password|passwd|pwd|authorization|cookie|secret[_-]?key)\b(\s*[:=]\s*)"
    r"([^\s,;'\"<>]+)"
)
_SENSITIVE_PARAM_NAMES = {
    "token",
    "access_token",
    "refresh_token",
    "id_token",
    "api_key",
    "apikey",
    "key",
    "secret",
    "password",
    "passwd",
    "pwd",
    "auth",
    "authorization",
    "signature",
    "sig",
    "session",
    "sessionid",
    "code",
}
_ENV_SECRET_RE = re.compile(
    r"(TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|APIKEY|PRIVATE_KEY|CREDENTIAL)", re.IGNORECASE
)

_registered_secrets: set[str] = set()


def register_secret(value: str | None, *, min_length: int = 6) -> None:
    """Register an exact secret value for literal redaction in all log output."""
    if value is None:
        return
    candidate = str(value).strip()
    if len(candidate) >= min_length:
        _registered_secrets.add(candidate)


def clear_registered_secrets() -> None:
    _registered_secrets.clear()


def _secret_from_url(url: str) -> tuple[str | None, str | None]:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None, None
    password = parts.password
    if password is not None:
        return unquote(password), url
    return None, url


def register_secrets_from_settings(settings: Settings | None) -> None:
    """Register configured credentials and sensitive environment values."""
    secrets_to_register: list[tuple[str | None, int]] = []
    if settings is not None:
        for url in (settings.redis_url, settings.database_url):
            if not url:
                continue
            password, full = _secret_from_url(url)
            secrets_to_register.append((password, 8))
            secrets_to_register.append((full, 12))
        secrets_to_register.append((settings.ai_api_key, 6))
        secrets_to_register.append((settings.search_api_key, 6))
    for name, value in os.environ.items():
        upper = name.upper()
        if upper.endswith("_ENV") or not _ENV_SECRET_RE.search(name):
            continue
        secrets_to_register.append((value, 8))
    for value, min_length in secrets_to_register:
        register_secret(value, min_length=min_length)


def _is_sensitive_key(key: str) -> bool:
    lowered = key.strip().lower()
    return lowered in _SENSITIVE_KEYS or bool(_KEY_SENSITIVE_RE.search(lowered))


def redact_text(value: Any) -> str:
    """Redact credentials, tokens and sensitive query parameters from text."""
    text = value if isinstance(value, str) else str(value)
    if not text:
        return text
    for secret in sorted(_registered_secrets, key=len, reverse=True):
        if secret and secret in text:
            text = text.replace(secret, "[redacted]")
    text = _URL_CREDENTIALS_RE.sub(r"\1[redacted]@", text)
    text = _AUTH_HEADER_RE.sub(r"\1\2[redacted]", text)
    text = _AUTH_SCHEME_RE.sub(lambda match: f"{match.group(1)} [redacted]", text)

    def _redact_query(match: re.Match[str]) -> str:
        name = match.group(2)
        if name.strip().lower() in _SENSITIVE_PARAM_NAMES or _is_sensitive_key(name):
            return f"{match.group(1)}{name}=[redacted]"
        return match.group(0)

    text = _QUERY_PARAM_RE.sub(_redact_query, text)
    text = _QUOTED_ASSIGN_RE.sub(r"\1\2\1\3\4[redacted]\4", text)
    text = _PLAIN_ASSIGN_RE.sub(r"\1\2[redacted]", text)
    return text


def sanitize_structure(value: Any, *, _depth: int = 0) -> Any:
    """Recursively sanitize dict/list payloads for structured logging."""
    if _depth > 8:
        return "[truncated]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for raw_key, raw_value in value.items():
            key = str(raw_key)
            lowered = key.strip().lower()
            if lowered in _DROP_KEYS:
                continue
            if _is_sensitive_key(key):
                result[key] = "[redacted]"
            else:
                result[key] = sanitize_structure(raw_value, _depth=_depth + 1)
        return result
    if isinstance(value, (list, tuple, set, frozenset)):
        return [sanitize_structure(item, _depth=_depth + 1) for item in value]
    try:
        return redact_text(str(value))
    except Exception:
        return "[unserializable]"


def _safe_fields(fields: dict[str, Any]) -> dict[str, Any]:
    sanitized = sanitize_structure(fields)
    return sanitized if isinstance(sanitized, dict) else {}


class StructuredFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        structured = getattr(record, "structured", None)
        if isinstance(structured, dict):
            return json.dumps(sanitize_structure(structured), ensure_ascii=False, default=str)
        return super().format(record)


_ORIGINAL_RECORD_FACTORY = logging.getLogRecordFactory()


def _sanitizing_record_factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
    record = _ORIGINAL_RECORD_FACTORY(*args, **kwargs)
    try:
        message = record.getMessage()
    except Exception:
        message = f"{record.msg!r} {record.args!r}"
    record.msg = redact_text(message)
    record.args = ()
    if record.exc_info:
        try:
            record.exc_text = redact_text("".join(traceback.format_exception(*record.exc_info)))
        except Exception:
            record.exc_text = "[exception details unavailable]"
    if record.stack_info:
        record.stack_info = redact_text(str(record.stack_info))
    structured = getattr(record, "structured", None)
    if isinstance(structured, dict):
        record.structured = sanitize_structure(structured)  # type: ignore[attr-defined]
    return record


def install_log_sanitizer() -> None:
    if logging.getLogRecordFactory() is not _sanitizing_record_factory:
        logging.setLogRecordFactory(_sanitizing_record_factory)


# Install at import time so every app module and third-party logger is covered,
# including code paths that log before configure_logging() runs.
install_log_sanitizer()


def configure_logging(settings: Settings | None = None) -> None:
    """Configure readable local logs and structured atlas event records."""
    install_log_sanitizer()
    register_secrets_from_settings(settings)
    level_name = (settings.log_level if settings else "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    root = logging.getLogger()
    handler = next(
        (item for item in root.handlers if getattr(item, "_atlas_structured", False)),
        None,
    )
    if handler is None:
        handler = logging.StreamHandler(sys.stderr)
        handler._atlas_structured = True  # type: ignore[attr-defined]
        handler.setFormatter(StructuredFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root.addHandler(handler)
    root.setLevel(level)
    logging.getLogger("atlas").setLevel(level)


def log_event(
    logger: logging.Logger,
    event: str,
    *,
    level: int = logging.INFO,
    service: str = "atlas",
    **fields: Any,
) -> dict[str, Any]:
    record = sanitize_structure(
        {
            "timestamp": datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "level": logging.getLevelName(level).lower(),
            "event": event,
            "service": service,
            **fields,
        }
    )
    if not isinstance(record, dict):  # pragma: no cover - defensive
        record = {"event": redact_text(event), "service": service}
    logger.log(level, "", extra={"structured": record})
    return record
