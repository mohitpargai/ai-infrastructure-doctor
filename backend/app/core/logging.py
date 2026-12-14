from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone

from app.core.context import org_id_var, request_id_var, user_id_var


class JsonFormatter(logging.Formatter):
    """Minimal structured formatter. Never log secrets, cookies or bodies."""

    _EXTRA_KEYS = ("method", "path", "status_code", "duration_ms", "event", "worker")

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": request_id_var.get(),
        }
        for key in self._EXTRA_KEYS:
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        user_id = user_id_var.get()
        org_id = org_id_var.get()
        if user_id != "-":
            payload["user_id"] = user_id
        if org_id != "-":
            payload["org_id"] = org_id
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())

    # Quiet noisy libraries; uvicorn access logs are replaced by our middleware.
    for name in ("uvicorn.access", "httpx", "httpcore", "asyncio"):
        logging.getLogger(name).setLevel(logging.WARNING)
