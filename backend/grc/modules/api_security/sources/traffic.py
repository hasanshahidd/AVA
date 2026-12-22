"""Traffic files: a HAR exported from a browser, or web-server / load-balancer / WAF access logs, turned into
API endpoints with call counts, methods, status codes and first/last seen.

Formats: HAR (JSON), nginx/Apache combined and common (optionally with a leading vhost), IIS W3C extended
(#Fields header), HAProxy HTTP log, F5 request logs written in Apache style, and CSV with method + path (+ host,
status, time) columns as the fallback. Only method, host, templated path, query parameter NAMES, status and
time are kept: query values, cookies, headers (Authorization), bodies and client addresses are dropped
before anything is stored."""
from __future__ import annotations

import csv
import hashlib
import io
import itertools
import json
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

from .extract import ignored_host, looks_like_api, query_names, template_path

MAX_TRAFFIC_BYTES = 100 * 1024 * 1024
MAX_LINES = 2_000_000
_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE", "CONNECT"}
_API_MIME = ("json", "xml", "graphql", "grpc", "protobuf", "x-www-form-urlencoded")
_STATIC = re.compile(r"\.(?:css|js|mjs|map|png|jpe?g|gif|svg|ico|woff2?|ttf|eot|webp|mp4|html?|txt)$", re.I)

# [vhost[:port] ]client - user [10/Oct/2026:13:55:36 +0500] "GET /path?x HTTP/1.1" 200 2326 ["ref" "ua"]
_COMBINED = re.compile(r'^(?:(?P<vhost>[\w.\-]+(?::\d+)?)\s+)?\S+\s+\S+\s+\S+\s+\[(?P<time>[^\]]+)\]\s+'
                       r'"(?P<method>[A-Z]+)\s+(?P<target>\S+)(?:\s+HTTP/[\d.]+)?"\s+(?P<status>\d{3})\b')
# haproxy[123]: 10.0.0.1:5000 [10/Oct/2026:13:55:36.123] fe be/srv 0/0/0/1/1 200 512 - - ---- 1/1/0/0/0 0/0 {host|} "GET /x HTTP/1.1"
_HAPROXY = re.compile(r'\[(?P<time>\d{2}/\w{3}/\d{4}:\d{2}:\d{2}:\d{2})(?:\.\d+)?\]\s+\S+\s+\S+\s+[\d/+\-]+\s+'
                      r'(?P<status>\d{3})\s.*?(?:\{(?P<hdrs>[^}]*)\}\s+)?"(?P<method>[A-Z]+)\s+(?P<target>\S+)(?:\s+HTTP/[\d.]+)?"')


class TrafficError(ValueError):
    """The file is refused; the message is shown to the user as-is."""


def _utc(d: datetime) -> str:
    """UTC, no zone, seconds: a time with an offset is converted; one without is taken as UTC."""
    return (d.astimezone(timezone.utc) if d.tzinfo else d).replace(tzinfo=None, microsecond=0).isoformat()


def _clf_time(s: str) -> str | None:
    for fmt in ("%d/%b/%Y:%H:%M:%S %z", "%d/%b/%Y:%H:%M:%S"):
        try:
            return _utc(datetime.strptime(s.strip(), fmt))
        except ValueError:
            continue
    return None


def _iso(s) -> str | None:
    try:
        return _utc(datetime.fromisoformat(str(s).replace("Z", "+00:00")))
    except (TypeError, ValueError):
        return None


class _Acc:
    """{origin: {path: {methods, calls, statuses, first_seen, last_seen, query_params}}}"""

    def __init__(self, default_origin: str | None) -> None:
        self.default = default_origin
        self.apis: dict = {}
        self.lines = self.used = 0

    def add(self, method: str, target: str, status=None, when: str | None = None, host: str | None = None,
            scheme: str | None = None, n: int = 1) -> None:
        method = (method or "").upper()
        if method not in _METHODS or not target:
            return
        if target.startswith(("http://", "https://")):
            sp = urlsplit(target)
            o = f"{sp.scheme}://{(sp.netloc or '').lower()}"
            path, qn, h = sp.path or "/", query_names(target), sp.hostname
        else:
            path, qn, h = target.split("?", 1)[0] or "/", query_names("http://x" + target), None
            if host:
                h = host.split(":")[0].lower()
                o = f"{scheme or (self.default or 'https://').split('://')[0]}://{host.lower()}"
            else:
                o = self.default
        if not o or (h and ignored_host(h)) or _STATIC.search(path):
            return
        r = self.apis.setdefault(o, {}).setdefault(template_path(path), {
            "methods": set(), "calls": 0, "statuses": {}, "first_seen": None, "last_seen": None, "query_params": set()})
        r["methods"].add(method)
        r["calls"] += n
        if status:
            r["statuses"][str(status)] = r["statuses"].get(str(status), 0) + n
        if when:
            r["first_seen"] = min(filter(None, (r["first_seen"], when)))
            r["last_seen"] = max(filter(None, (r["last_seen"], when)))
        r["query_params"].update(qn)
        self.used += n

    def routes(self) -> dict:
        out = {}
        for o, table in self.apis.items():
            out[o] = [{"path": p, "methods": sorted(r["methods"]), "auth_type": "unknown", "calls": r["calls"],
                       "statuses": r["statuses"], "first_seen": r["first_seen"], "last_seen": r["last_seen"],
                       **({"query_params": sorted(r["query_params"])} if r["query_params"] else {})}
                      for p, r in sorted(table.items())]
        return out


def _har(doc: dict, acc: _Acc) -> None:
    for e in (doc.get("log") or {}).get("entries") or []:
        if not isinstance(e, dict):
            continue
        req, resp = e.get("request") or {}, e.get("response") or {}
        acc.lines += 1
        # read: method, URL, status, time, resource type and response MIME type. Headers, cookies, postData
        # and response bodies are never touched.
        mime = str((resp.get("content") or {}).get("mimeType") or "").lower()
        api_like = (e.get("_resourceType") in ("xhr", "fetch") or any(t in mime for t in _API_MIME)
                    or looks_like_api(str(req.get("url") or "")))
        if not api_like:
            continue
        acc.add(req.get("method"), str(req.get("url") or ""), resp.get("status") or None, _iso(e.get("startedDateTime")))


def _w3c(lines, acc: _Acc) -> None:
    fields: list = []
    for line in lines:
        acc.lines += 1
        if line.startswith("#Fields:"):
            fields = line[8:].split()
            continue
        if line.startswith("#") or not fields:
            continue
        v = dict(zip(fields, line.split()))
        when = _iso(f"{v.get('date', '')}T{v.get('time', '')}") if v.get("date") else None
        host = v.get("cs-host") if v.get("cs-host") not in (None, "-") else None
        port = v.get("s-port")
        acc.add(v.get("cs-method"), v.get("cs-uri-stem") or "", v.get("sc-status"), when, host,
                "https" if port == "443" else ("http" if port == "80" else None))


def _csv(text: str, acc: _Acc) -> None:
    rd = csv.DictReader(io.StringIO(text))
    cols = {c.lower().strip(): c for c in rd.fieldnames or []}
    pick = lambda row, *names: next((row.get(cols[n]) for n in names if n in cols and row.get(cols[n])), None)  # noqa: E731
    for row in rd:
        acc.lines += 1
        target = pick(row, "url", "uri", "path", "request_uri", "cs-uri-stem", "endpoint") or ""
        when = pick(row, "time", "timestamp", "datetime", "date")
        n = str(pick(row, "count", "calls", "hits") or "1").strip()
        acc.add(pick(row, "method", "http_method", "verb", "cs-method") or "", target,
                pick(row, "status", "status_code", "sc-status"), _iso(when) if when else None,
                pick(row, "host", "hostname", "domain", "server", "cs-host"), n=int(n) if n.isdigit() else 1)


def _lines(text: str, acc: _Acc) -> None:
    for line in io.StringIO(text):          # lazily: a 100 MB log is not copied into a list of lines
        acc.lines += 1
        if acc.lines > MAX_LINES:
            break
        m = _HAPROXY.search(line) if "haproxy" in line[:200] or " be/" in line or "/<NOSRV>" in line else None
        if m:
            host = (m.group("hdrs") or "").split("|")[0] or None
            acc.add(m.group("method"), m.group("target"), m.group("status"), _clf_time(m.group("time")), host)
            continue
        m = _COMBINED.match(line)
        if m:
            acc.add(m.group("method"), m.group("target"), m.group("status"), _clf_time(m.group("time")), m.group("vhost"))


def detect(text: str) -> str:
    head = text.lstrip()[:4000]
    if head.startswith("{"):
        return "har"
    if "#Fields:" in head or head.startswith("#Software: Microsoft"):
        return "w3c"
    first = head.splitlines()[0].lower() if head else ""
    if "," in first and "method" in first:
        return "csv"
    return "lines"


def parse(raw: bytes, base_url: str | None = None) -> dict:
    """{format, routes: {origin: [route]}, lines, used, file_sha256}. base_url: the host for log lines that
    carry no host (most access logs)."""
    if len(raw) > MAX_TRAFFIC_BYTES:
        raise TrafficError("The traffic file is larger than 100 MB.")
    text = raw.decode("utf-8", "replace")
    fmt = detect(text)
    default = None
    if base_url:
        sp = urlsplit(base_url.strip())
        if sp.scheme not in ("http", "https") or not sp.hostname:
            raise TrafficError("The host for the log lines must be a URL like https://api.bank.example")
        default = f"{sp.scheme}://{sp.netloc.lower()}"
    acc = _Acc(default)
    if fmt == "har":
        try:
            doc = json.loads(text)
        except ValueError:
            raise TrafficError("The file starts like a HAR (JSON) but is not valid JSON.") from None
        if not isinstance(doc, dict) or not isinstance(doc.get("log"), dict):
            raise TrafficError("Not a HAR file (no log.entries).")
        _har(doc, acc)
    elif fmt == "w3c":
        _w3c(itertools.islice(io.StringIO(text), MAX_LINES), acc)
    elif fmt == "csv":
        _csv(text, acc)
    else:
        _lines(text, acc)
    if acc.used == 0:
        hint = "" if default or fmt == "har" else " Access logs usually carry no host name: give the API's host."
        raise TrafficError(f"No API calls were read from the file ({fmt}, {acc.lines} lines).{hint}")
    return {"format": fmt, "routes": acc.routes(), "lines": acc.lines, "used": acc.used,
            "file_sha256": hashlib.sha256(raw).hexdigest()}
