"""One shared, size-limited set of workers per kind of agentless job (whole PCs, AI chats, AI network, AI keys).

No limit on how many PCs are queued; only on how many are read at the same moment, so a large estate never uses up
the database connections the screens need. A job already queued or running for the same PC is not queued twice.
Sizes can be raised per server with AGENTLESS_<KIND>_WORKERS (e.g. AGENTLESS_HOST_WORKERS=16).
Workers are daemon threads, like the single threads they replace: a server restart never waits for the queue (each
job's next scan or tick reads again)."""
from __future__ import annotations

import logging
import os
import queue
import threading
from datetime import datetime
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger(__name__)

# The network and key jobs give their database connection back while they wait on the PC, so more can run at once.
DEFAULT_WORKERS = {"host": 8, "ai_usage": 4, "ai_net": 8, "ai_keys": 8, "enforce": 2}   # enforce: software_enforce/agentless.py

_lock = threading.Lock()
_queues: Dict[str, "queue.Queue[Callable[[], None]]"] = {}
_queued: Dict[tuple, datetime] = {}


def workers(kind: str) -> int:
    try:
        return max(1, int(os.getenv(f"AGENTLESS_{kind.upper()}_WORKERS", "")))
    except ValueError:
        return DEFAULT_WORKERS.get(kind, 4)


def _work(q: "queue.Queue[Callable[[], None]]") -> None:
    while True:
        q.get()()


def _queue_for(kind: str) -> "queue.Queue[Callable[[], None]]":
    q = _queues.get(kind)                     # caller holds _lock
    if q is None:
        q = _queues[kind] = queue.Queue()
        for i in range(workers(kind)):
            threading.Thread(target=_work, args=(q,), daemon=True, name=f"agentless-{kind}-{i}").start()
    return q


def submit(kind: str, key: Any, fn: Callable[..., Any], *args: Any) -> bool:
    """Queue fn(*args). False when the same (kind, key) is already queued or running."""
    def _run() -> None:
        try:
            fn(*args)
        except Exception:  # noqa: BLE001 - one PC's failure never stops the queue
            logger.warning("agentless %s job failed for %s", kind, key, exc_info=True)
        finally:
            with _lock:
                _queued.pop((kind, key), None)

    with _lock:
        if (kind, key) in _queued:
            return False
        _queued[(kind, key)] = datetime.utcnow()
        _queue_for(kind).put(_run)
    return True


def busy(kind: str, key: Any) -> Optional[datetime]:
    """When the job was queued, if it is still queued or running in this process."""
    with _lock:
        return _queued.get((kind, key))
