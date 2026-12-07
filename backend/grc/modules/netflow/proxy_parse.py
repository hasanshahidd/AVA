"""Web-proxy access logs -> cloud AI use (F13 phase 2, plan §8.12).

Only for devices flagged as proxy log sources (netmon setting `proxy_sources`), whose syslog the netmon receiver
hands here. parse_proxy_line reads one access-log line: CEF (Zscaler NSS, Netskope, or any CEF proxy) or the
Squid native access log. A line that is not an access-log line returns None (the receiver treats it as an
ordinary device message); an access-log line for a destination that is not in the AI catalogue is dropped by
the caller and never stored. AI lines are summed in memory per (user, service, day) by ProxyAggregator and
written as aggregates (grc_ai_saas_usage); the URL, path and query of a request are never kept.
"""
from __future__ import annotations

import logging
import re
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from grc.modules.ai_inventory.catalogue import match_domain

logger = logging.getLogger(__name__)

_CEF = re.compile(r"CEF:\d+\|((?:[^|\\]|\\.)*)\|((?:[^|\\]|\\.)*)\|(?:(?:[^|\\]|\\.)*\|){4}(.*)$", re.S)
_CEF_KEY = re.compile(r"(?:^|(?<=\s))([A-Za-z0-9_.\-]+)=")
_SQUID = re.compile(r"^\s*(\d{9,11}(?:\.\d+)?)\s+-?\d+\s+(\S+)\s+[A-Z_]+(?::[A-Z_]+)?/\d{3}\s+(\d+)\s+([A-Z]+)\s+(\S+)\s+(\S+)\s+\S+/\S+")
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}


def _unescape(v: str) -> str:
    return re.sub(r"\\(.)", lambda m: {"n": " ", "r": " "}.get(m.group(1), m.group(1)), v).strip()


def _cef_ext(ext: str) -> Dict[str, str]:
    """CEF extension `k=v k2=v with spaces` -> dict (values end where the next unescaped key= starts)."""
    keys = list(_CEF_KEY.finditer(ext))
    return {m.group(1): _unescape(ext[m.end():keys[i + 1].start()] if i + 1 < len(keys) else ext[m.end():])
            for i, m in enumerate(keys)}


def _host(target: Optional[str]) -> Optional[str]:
    """Host of a URL, host:port or bare host; nothing else of the URL is kept."""
    s = (target or "").strip()
    if not s or s == "-":
        return None
    s = re.sub(r"^[a-z][a-z0-9+.-]*://", "", s, flags=re.I)
    s = re.split(r"[/?#]", s, 1)[0].rsplit("@", 1)[-1]
    if s.startswith("["):
        return None   # an IPv6 literal is not a domain
    h = s.split(":", 1)[0].strip().lower().rstrip(".")
    return h or None


def _int(v: Any) -> Optional[int]:
    try:
        i = int(float(v))
    except (TypeError, ValueError):
        return None
    return i if i >= 0 else None


def _cef_time(v: Optional[str]) -> Optional[datetime]:
    """CEF rt / end: epoch milliseconds, or "MMM dd yyyy HH:mm:ss" (UTC assumed)."""
    if not v:
        return None
    if v.isdigit():
        n = int(v)
        return datetime.fromtimestamp(n / 1000 if n > 10 ** 11 else n, tz=timezone.utc).replace(tzinfo=None)
    m = re.match(r"([A-Za-z]{3}) (\d{1,2}) (\d{4}) (\d{2}):(\d{2}):(\d{2})", v)
    if m and m.group(1).lower() in _MONTHS:
        return datetime(int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2)), *map(int, m.groups()[3:]))
    return None


def _user(v: Optional[str]) -> Optional[str]:
    v = (v or "").strip()
    return None if not v or v in ("-", "unknown", "N/A") else v[:160]


def _vendor(v: str) -> str:
    v = v.lower()
    return "zscaler" if "zscaler" in v else "netskope" if "netskope" in v else "cef"


def parse_proxy_line(line: Any) -> Optional[Dict[str, Any]]:
    """One proxy access-log line -> {vendor, host, user, src, bytes, ts} (ts naive UTC or None), or None when the
    line is not an access-log line. The URL is reduced to its host here."""
    text = line.decode("utf-8", "replace") if isinstance(line, (bytes, bytearray)) else str(line or "")
    i = text.find("CEF:")
    if i >= 0:
        m = _CEF.match(text[i:].strip())
        if m:
            x = _cef_ext(m.group(3))
            host = _host(x.get("dhost")) or _host(x.get("request")) or _host(x.get("requestHost"))
            if host:
                b = [_int(x.get(k)) for k in ("in", "out")]
                return {"vendor": _vendor(f"{m.group(1)} {m.group(2)}"), "host": host,
                        "user": _user(x.get("suser") or x.get("duser")), "src": x.get("src") or None,
                        "bytes": sum(v for v in b if v is not None) if any(v is not None for v in b) else None,
                        "ts": _cef_time(x.get("rt") or x.get("end"))}
        return None
    m = _SQUID.match(text)
    if m:
        host = _host(m.group(5))
        if host:
            return {"vendor": "squid", "host": host, "user": _user(m.group(6)), "src": m.group(2),
                    "bytes": int(m.group(3)), "ts": datetime.fromtimestamp(float(m.group(1)), tz=timezone.utc).replace(tzinfo=None)}
    return None


def ai_hit(line: Any) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """(parsed access-log record or None, catalogue key or None). key None on a record = not AI: drop it."""
    rec = parse_proxy_line(line)
    return rec, (match_domain(rec["host"]) if rec else None)


class ProxyAggregator:
    """In-memory sums per (db slug, tenant, source, user, key, day) until the next flush. Thread-safe: the receiver
    adds from its worker thread and flushes from the same loop."""

    def __init__(self):
        self._acc: Dict[tuple, Dict[str, Any]] = {}
        self._lock = threading.Lock()

    def add(self, slug: str, tenant_id: int, rec: Dict[str, Any], key: str, asset_id: Optional[int],
            now: Optional[datetime] = None) -> None:
        now = now or datetime.utcnow()
        ts = rec.get("ts")
        if ts is None or not (now - timedelta(days=30) <= ts <= now + timedelta(days=1)):
            ts = now          # a missing or implausible device clock: count it today
        user = rec.get("user") or (f"ip:{rec['src']}" if rec.get("src") else None)
        k = (slug, tenant_id, f"proxy:{rec['vendor']}", user, key, ts.date())
        with self._lock:
            cur = self._acc.setdefault(k, {"bytes": None, "hits": 0, "assets": set()})
            if rec.get("bytes") is not None:
                cur["bytes"] = (cur["bytes"] or 0) + rec["bytes"]
            cur["hits"] += 1
            if asset_id:
                cur["assets"].add(asset_id)

    def drain(self) -> Dict[Tuple[str, int], List[Dict[str, Any]]]:
        """Take everything summed so far: (slug, tenant) -> record_usage rows."""
        with self._lock:
            acc, self._acc = self._acc, {}
        out: Dict[Tuple[str, int], List[Dict[str, Any]]] = {}
        for (slug, tid, source, user, key, day), v in acc.items():
            out.setdefault((slug, tid), []).append({"key": key, "source": source, "user": user, "day": day,
                                                    "bytes": v["bytes"], "hits": v["hits"], "assets": sorted(v["assets"])})
        return out


def flush(agg: ProxyAggregator, open_session) -> int:
    """Write the aggregates (pseudonymised by record_usage), one tenant database at a time. A tenant that switched
    AI discovery off gets nothing written. A tenant whose write fails loses that minute (logged); the others
    are still written. Returns rows written."""
    from grc.modules.ai_inventory.saas_usage import record_usage
    from grc.modules.ai_inventory.service import ai_discovery_enabled
    written = 0
    for (slug, tid), rows in agg.drain().items():
        db = open_session(slug)
        try:
            if ai_discovery_enabled(db, tid):
                written += record_usage(db, tid, rows)
                db.commit()
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("proxy AI usage: %d aggregate(s) for tenant %s:%s not written", len(rows), slug, tid)
        finally:
            db.close()
    return written
