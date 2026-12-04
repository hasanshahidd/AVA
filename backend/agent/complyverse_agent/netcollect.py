"""Branch network collector: receive SNMP traps, syslog and flow exports at a remote site and forward them.

    python -m complyverse_agent netcollect

Devices at the branch point their traps / syslog / NetFlow / IPFIX / sFlow at this machine instead of the central
CAIVA server. Every datagram is kept as-is (sender IP + raw bytes) and sent in batches every FLUSH_SECONDS to
POST {backend}/grc/netsvc/collector/ingest with this agent's api_token. The server decodes them with the same
code as its own receivers and accepts only devices of the site this agent collects for (CAIVA: Network map ->
Sites). Stdlib only, like the rest of the agent.

Ports (env): NETCOLLECT_TRAP_PORT 162, NETCOLLECT_SYSLOG_PORT 514, NETCOLLECT_NETFLOW_PORT 2055,
NETCOLLECT_SFLOW_PORT 6343 (ports below 1024 need root / CAP_NET_BIND_SERVICE; 0 turns a listener off).

SNMP polling: every POLL_SECONDS the agent asks GET {backend}/grc/netsvc/collector/devices for its site's SNMP
devices (login + the OIDs to read), reads them read-only with the bundled client (snmp.py, v2c / v3) and adds the raw
answers to the same batches ("polls": [{"connection_id", "ts", "get", "walk", "raw", "topology"}] or
{"connection_id", "ts", "error"}); the server replays its own poller on them. Logins stay in memory only and are
never logged. When the server is unreachable the last device list is reused and polls wait in the buffer.
ponytail: devices are polled one after another; a site with hundreds of devices needs a small thread pool.
ponytail: raw datagrams travel to the server undecoded (simplest, one decoder); decode + aggregate here if the
branch uplink is too small for the flow volume.
"""
from __future__ import annotations

import base64
import collections
import logging
import os
import socket
import threading
import time

from . import snmp, vault
from .config import RESULT_PUSH_TIMEOUT_SEC, load_config
from .transport import TransportError, get, post

logger = logging.getLogger(__name__)

FLUSH_SECONDS = 30
MAX_BUFFER = 20000         # datagrams held while the server is unreachable; the oldest are dropped beyond this
BATCH = 4000               # the server takes at most 5000 per request
POLL_SECONDS = 300
MAX_POLLS = 2000           # polls held while the server is unreachable (1-2 h for a branch); the oldest drop first
POLL_BATCH = 400           # the server takes at most 500 per request
SYS_OID = "1.3.6.1.2.1.1.2.0"
PORTS = {"trap": ("NETCOLLECT_TRAP_PORT", 162), "syslog": ("NETCOLLECT_SYSLOG_PORT", 514),
         "flow": ("NETCOLLECT_NETFLOW_PORT", 2055), "sflow": ("NETCOLLECT_SFLOW_PORT", 6343)}


class Collector:
    def __init__(self):
        self.buf: "collections.deque[dict]" = collections.deque(maxlen=MAX_BUFFER)
        self.lock = threading.Lock()
        self.polls: "collections.deque[dict]" = collections.deque(maxlen=MAX_POLLS)
        self.devices: list = []      # last device list from the server (credentials in memory only)
        self.stats = {"received": 0, "sent": 0, "errors": 0, "polled": 0, "poll_errors": 0}

    def listen(self, kind: str, port: int, stop: threading.Event) -> None:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind((os.environ.get("NETCOLLECT_BIND", "0.0.0.0"), port))
        s.settimeout(1.0)
        logger.info("netcollect: listening for %s on udp %d", kind, port)
        while not stop.is_set():
            try:
                data, addr = s.recvfrom(65535)
            except socket.timeout:
                continue
            with self.lock:
                self.buf.append({"kind": "flow" if kind == "sflow" else kind, "ip": addr[0], "data": base64.b64encode(data).decode()})
            self.stats["received"] += 1
        s.close()

    def flush(self) -> None:
        cfg, token = load_config(), vault.get_api_token()
        while True:
            with self.lock:
                batch = [self.buf.popleft() for _ in range(min(BATCH, len(self.buf)))]
                polls = [self.polls.popleft() for _ in range(min(POLL_BATCH, len(self.polls)))]
            if not batch and not polls:
                return
            body = {"datagrams": batch, "polls": polls} if polls else {"datagrams": batch}
            try:
                post(f"{cfg['backend_url']}/grc/netsvc/collector/ingest", body=body, token=token,
                     timeout=RESULT_PUSH_TIMEOUT_SEC)
                self.stats["sent"] += len(batch)
            except TransportError as e:
                self.stats["errors"] += 1
                logger.warning("netcollect: forwarding failed (HTTP %s %s); keeping %d messages and %d polls for the next try",
                               e.status, e.message, len(batch), len(polls))
                with self.lock:
                    self.buf.extendleft(reversed(batch))
                    self.polls.extendleft(reversed(polls))
                return

    def fetch_devices(self) -> list:
        """The site's SNMP devices from the server; on failure keep using the last list."""
        cfg, token = load_config(), vault.get_api_token()
        try:
            self.devices = list(get(f"{cfg['backend_url']}/grc/netsvc/collector/devices", token=token,
                                    timeout=RESULT_PUSH_TIMEOUT_SEC).get("devices") or [])
        except TransportError as e:
            logger.warning("netcollect: could not fetch the device list (HTTP %s); reusing %d known devices",
                           e.status, len(self.devices))
        return self.devices

    def poll_all(self, client_factory=None) -> None:
        for d in self.fetch_devices():
            p = poll_device(d, client_factory or snmp.Client)
            self.stats["poll_errors" if "error" in p else "polled"] += 1
            with self.lock:
                self.polls.append(p)


def poll_device(dev: dict, client_factory=None) -> dict:
    """Read one device as the server's plan says. Never raises: a failure becomes the poll's error."""
    plan = dev.get("plan") or {}
    out = {"connection_id": dev.get("connection_id"), "ts": time.time()}
    try:
        c = (client_factory or snmp.Client)(dev["host"], dev.get("snmp") or {}, dev.get("port") or 161, dev.get("timeout") or 2.0)
        got = {oid: c.get(oid) for oid in plan.get("get") or []}
        if got and all(v is None for v in got.values()):
            raise RuntimeError("SNMP: no response (device off, filtered, or wrong community / v3 user)")
        oid = str(got.get(SYS_OID) or "")
        ent = oid[len("1.3.6.1.4.1."):].split(".")[0] if oid.startswith("1.3.6.1.4.1.") else None
        cols = list(dict.fromkeys([*(plan.get("walk") or []), *((plan.get("by_enterprise") or {}).get(ent) or [])]))
        out.update(get=got, walk={b: c.walk(b) for b in cols}, topology=bool(plan.get("topology")),
                   raw={b: {k: base64.b64encode(v).decode() for k, v in c.walk_raw(b).items()} for b in plan.get("raw") or []})
    except Exception as e:  # noqa: BLE001 - unreachable / auth / timeout: the server raises the alarm
        out["error"] = str(e)[:300] or type(e).__name__
    return out


def run(stop: threading.Event | None = None) -> None:
    if not vault.get_api_token():
        raise RuntimeError("agent not enrolled: run `complyverse_agent enroll ...` first")
    stop = stop or threading.Event()
    c = Collector()
    for kind, (env, default) in PORTS.items():
        port = int(os.environ.get(env, default))
        if port:
            threading.Thread(target=c.listen, args=(kind, port, stop), name=f"netcollect-{kind}", daemon=True).start()
    def poll_loop() -> None:
        while True:
            try:
                c.poll_all()
            except Exception:  # noqa: BLE001 - keep polling; the next round retries
                logger.exception("netcollect: SNMP poll round failed")
            if stop.wait(POLL_SECONDS):
                return
    threading.Thread(target=poll_loop, name="netcollect-snmp", daemon=True).start()
    while not stop.wait(FLUSH_SECONDS):
        c.flush()
        logger.info("netcollect: %s", c.stats)
    c.flush()
