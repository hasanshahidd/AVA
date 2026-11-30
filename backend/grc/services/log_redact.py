"""Keep agent tokens out of every log line.

Agent enrollment tokens (``enr_…``) travel in installer URLs, so the access log
printed them (``GET /agents/installer/windows/enr_… 200``); api tokens (``aak_…``)
must never appear either. ``install()`` wraps the log-record factory once, so
EVERY record from any logger (uvicorn.access, app loggers, libraries) is redacted
at creation, before any handler formats it.

The record keeps its shape: string arguments are redacted in place (uvicorn's
access formatter reads ``record.args`` positionally, so flattening them breaks
it), and the message template is redacted too.
"""
from __future__ import annotations

import logging
import re

TOKEN_RE = re.compile(r"\b(enr|aak)_[A-Za-z0-9_\-]{8,}")
_installed = False


def redact(text: str) -> str:
    return TOKEN_RE.sub(lambda m: f"{m.group(1)}_***", text)


def _clean(v):
    return redact(v) if isinstance(v, str) and ("enr_" in v or "aak_" in v) else v


def redact_record(record: logging.LogRecord) -> logging.LogRecord:
    if isinstance(record.msg, str):
        record.msg = _clean(record.msg)
    if isinstance(record.args, tuple):
        record.args = tuple(_clean(a) for a in record.args)
    elif isinstance(record.args, dict):
        record.args = {k: _clean(v) for k, v in record.args.items()}
    try:  # a token inside a non-string argument (an object's repr): flatten as the last resort
        msg = record.getMessage()
    except Exception:  # noqa: BLE001 — a malformed record is the caller's problem, not ours
        return record
    if TOKEN_RE.search(msg) and record.name != "uvicorn.access":
        record.msg, record.args = redact(msg), ()
    return record


def install() -> None:
    global _installed
    if _installed:
        return
    base = logging.getLogRecordFactory()

    def factory(*args, **kwargs):
        return redact_record(base(*args, **kwargs))

    logging.setLogRecordFactory(factory)
    _installed = True
