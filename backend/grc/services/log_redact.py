"""Keep agent tokens out of every log line.

Agent enrollment tokens (``enr_…``) travel in installer URLs, so the access log
printed them (``GET /agents/installer/windows/enr_… 200``); api tokens (``aak_…``)
must never appear either. ``install()`` wraps the log-record factory once, so
EVERY record from any logger (uvicorn.access, app loggers, libraries) is redacted
at creation, before any handler formats it.
"""
from __future__ import annotations

import logging
import re

TOKEN_RE = re.compile(r"\b(enr|aak)_[A-Za-z0-9_\-]{8,}")
_installed = False


def redact(text: str) -> str:
    return TOKEN_RE.sub(lambda m: f"{m.group(1)}_***", text)


def install() -> None:
    global _installed
    if _installed:
        return
    base = logging.getLogRecordFactory()

    def factory(*args, **kwargs):
        record = base(*args, **kwargs)
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001 — a malformed record is the caller's problem, not ours
            return record
        if "enr_" in msg or "aak_" in msg:
            clean = redact(msg)
            if clean != msg:
                record.msg, record.args = clean, ()
        return record

    logging.setLogRecordFactory(factory)
    _installed = True
