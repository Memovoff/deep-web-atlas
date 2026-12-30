"""Structured, secret-conscious logging helpers.

Events are emitted as single-line JSON objects with stable diagnostic fields.
Callers must never pass page text, credentials, cookies or raw headers; the
helper additionally redacts keys whose names look secret-like.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from .config import Settings

_SENSITIVE_KEYS = {"token", "secret", "password", "api_key", "apikey", "authorization", "cookie"}


class StructuredFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        structured = getattr(record, "structured", None)
        if isinstance(structured, dict):
            return json.dumps(structured, ensure_ascii=False, default=str)
        return super().format(record)


def configure_logging(settings: Settings | None = None) -> None:
    """Configure readable local logs and structured atlas event records."""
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


def _safe_fields(fields: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in fields.items():
        if value is None:
            continue
        if any(marker in key.lower() for marker in _SENSITIVE_KEYS):
            result[key] = "[redacted]"
        elif key in {"text", "html", "content", "body", "headers"}:
            continue
        else:
            result[key] = value
    return result


def log_event(
    logger: logging.Logger,
    event: str,
    *,
    level: int = logging.INFO,
    service: str = "atlas",
    **fields: Any,
) -> dict[str, Any]:
    record = {
        "timestamp": datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "level": logging.getLevelName(level).lower(),
        "event": event,
        "service": service,
        **_safe_fields(fields),
    }
    logger.log(level, "", extra={"structured": record})
    return record
