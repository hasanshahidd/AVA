"""Flow collector: a small separate process (one per CAIVA install), next to the trap / syslog receiver.

    python -m grc.modules.netflow.receiver

Listens on UDP NETFLOW_PORT (default 2055: NetFlow v5 / v9 and IPFIX) and SFLOW_PORT (default 6343: sFlow v5).
The exporter is matched by its sender IP to an inventory device with the same directory as the trap receiver
(grc.modules.netmon.receiver); packets from unknown exporters are dropped (counted). v9 / IPFIX templates are
cached per exporter + source id. Flows are summed in memory per 5-minute bucket and written once the bucket
has closed (top N conversations per exporter, see store.py).

ponytail: the bucket being filled is lost if the process stops; one worker thread decodes and writes.
"""
from __future__ import annotations

import asyncio
import logging
import os
import queue
import threading
import time
from datetime import datetime, timedelta
from typing import Dict, List, Tuple

from grc.modules.netmon.receiver import REFRESH_SECONDS, Target, build_directory, route

from . import store
from .decode import Templates, decode

logger = logging.getLogger("grc.netflow.receiver")

MAX_PER_SOURCE_PER_SEC = 2000     # export packets (each carries up to ~30 flows)
GRACE = timedelta(seconds=30)     # late packets for a bucket that just closed still count


class FlowReceiver:
    def __init__(self):
        from grc.db import open_tenant_session
        self.open_session = open_tenant_session
        self.pinned = os.environ.get("NETFLOW_TENANT_SLUG") or os.environ.get("NETMON_TENANT_SLUG") or None
        self.directory: Dict[str, List[Target]] = {}
        self.refreshed = 0.0
        self.templates: Templates = {}
        self.q: "queue.Queue[Tuple[bytes, str, datetime]]" = queue.Queue(maxsize=50000)
        self.acc: Dict[Tuple[str, int, datetime], dict] = {}
        self.buckets: Dict[str, List[float]] = {}
        self.stats = {"received": 0, "unknown_exporter": 0, "bad": 0, "rate_limited": 0, "no_template": 0, "flows": 0, "rows": 0}

    def slugs(self) -> List[str]:
        from grc.db import MasterSession
        from grc.models import Tenant as MasterTenant
        if self.pinned:
            return [self.pinned]
        m = MasterSession()
        try:
            return [s for (s,) in m.query(MasterTenant.slug).filter(MasterTenant.is_active.is_(True)).all()]
        finally:
            m.close()

    def refresh(self) -> None:
        self.directory, _ = build_directory(self.slugs(), self.open_session)
        self.refreshed = time.time()
        logger.info("netflow receiver: %d exporter addresses known", len(self.directory))

    def offer(self, data: bytes, ip: str) -> None:
        self.stats["received"] += 1
        now = time.time()
        b = [x for x in self.buckets.get(ip, []) if x > now - 1]
        if len(b) >= MAX_PER_SOURCE_PER_SEC:
            self.stats["rate_limited"] += 1
            self.buckets[ip] = b
            return
        b.append(now)
        self.buckets[ip] = b
        try:
            self.q.put_nowait((data, ip, datetime.utcnow()))
        except queue.Full:
            self.stats["rate_limited"] += 1

    def handle(self, data: bytes, ip: str, at: datetime) -> None:
        t = route(self.directory, ip, self.pinned)
        if t is None:
            self.stats["unknown_exporter"] += 1
            return
        try:
            _fmt, flows, skipped = decode(data, ip, self.templates)
        except ValueError:
            self.stats["bad"] += 1
            return
        self.stats["no_template"] += skipped
        acc = self.acc.setdefault((t.slug, t.tenant_id, store.bucket_start(at)), {})
        for f in flows:
            store.add(acc, f, t.asset_id, ip)
        self.stats["flows"] += len(flows)

    def flush(self, now: datetime, force: bool = False) -> None:
        for key in [k for k in self.acc if force or k[2] + store.BUCKET + GRACE <= now]:
            slug, tid, ts = key
            rows = store.top_rows(self.acc.pop(key))
            db = self.open_session(slug)
            try:
                self.stats["rows"] += store.write(db, tid, ts, rows)
                db.commit()
            except Exception:  # noqa: BLE001
                db.rollback()
                logger.exception("netflow receiver: could not store bucket %s for %s", ts, slug)
            finally:
                db.close()

    def work(self) -> None:
        while True:
            try:
                data, ip, at = self.q.get(timeout=5)
                if time.time() - self.refreshed > REFRESH_SECONDS:
                    self.refresh()
                self.handle(data, ip, at)
            except queue.Empty:
                pass
            except Exception:  # noqa: BLE001
                logger.exception("netflow receiver: failed to process a packet")
            self.flush(datetime.utcnow())


class _Proto(asyncio.DatagramProtocol):
    def __init__(self, rx: FlowReceiver):
        self.rx = rx

    def datagram_received(self, data: bytes, addr) -> None:
        self.rx.offer(data, addr[0])


async def _serve(rx: FlowReceiver) -> None:
    loop = asyncio.get_running_loop()
    bind = os.environ.get("NETFLOW_BIND", "0.0.0.0")
    for name, port in (("NetFlow / IPFIX", int(os.environ.get("NETFLOW_PORT", "2055"))),
                       ("sFlow", int(os.environ.get("SFLOW_PORT", "6343")))):
        await loop.create_datagram_endpoint(lambda: _Proto(rx), local_addr=(bind, port))
        logger.info("netflow receiver: listening for %s on udp %s:%d", name, bind, port)
    while True:
        await asyncio.sleep(60)
        logger.info("netflow receiver stats: %s", rx.stats)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    rx = FlowReceiver()
    rx.refresh()
    threading.Thread(target=rx.work, name="netflow-writer", daemon=True).start()
    asyncio.run(_serve(rx))


if __name__ == "__main__":
    main()
