"""AI website visits from the PCs' browser histories (Shadow AI "Browser website").

No reader of its own: each browser's history database is one more SQLite source of the AI usage reader
(ai_observability/local_usage.py; the agent's ai_usage_db.go and the agentless scan run the same queries on a copy).
The query itself keeps only visits to AI sites of the one list (ai_websites.json), so no other history leaves the PC.
A row is (visit id, host, UTC day), plus the URL only when the tenant switched ai_browser_full_urls on (audited).
The rows land here (sink), never in AI Observability's sessions."""
from __future__ import annotations

import re
from datetime import date, datetime
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from . import websites

FULL_URLS = "ai_browser_full_urls"          # Tenant.settings switch, off by default
MIN_AGENT = "1.5.4"                         # agents that honour "every" (older ones would copy History each minute)
EVERY = 15 * 60                             # an agent reads one browser's history at most this often (seconds)
DAYS_BACK = 90                              # the first read goes back this far
_HOST = re.compile(r"[a-z0-9.-]+")
URLS_KEPT = 50                              # full URLs kept per row when the switch is on
_A, _L, _M = "~/AppData/Local", "~/.config", "~/Library/Application Support"

# key -> name, database kind, file globs (every user's home: Windows, Linux, Mac). Profiles: the "*" folder.
BROWSERS: Dict[str, Tuple[str, str, List[str]]] = {
    "chrome": ("Chrome", "chromium", [f"{_A}/Google/Chrome/User Data/*/History", f"{_L}/google-chrome/*/History",
                                      f"{_M}/Google/Chrome/*/History"]),
    "edge": ("Edge", "chromium", [f"{_A}/Microsoft/Edge/User Data/*/History", f"{_L}/microsoft-edge/*/History",
                                  f"{_M}/Microsoft Edge/*/History"]),
    "brave": ("Brave", "chromium", [f"{_A}/BraveSoftware/Brave-Browser/User Data/*/History",
                                    f"{_L}/BraveSoftware/Brave-Browser/*/History", f"{_M}/BraveSoftware/Brave-Browser/*/History"]),
    "opera": ("Opera", "chromium", ["~/AppData/Roaming/Opera Software/Opera Stable/History",
                                    "~/AppData/Roaming/Opera Software/Opera Stable/Default/History",
                                    f"{_L}/opera/History", f"{_M}/com.operasoftware.Opera/History"]),
    "vivaldi": ("Vivaldi", "chromium", [f"{_A}/Vivaldi/User Data/*/History", f"{_L}/vivaldi/*/History",
                                        f"{_M}/Vivaldi/*/History"]),
    "chromium": ("Chromium", "chromium", [f"{_A}/Chromium/User Data/*/History", f"{_L}/chromium/*/History",
                                          f"{_M}/Chromium/*/History"]),
    "firefox": ("Firefox", "firefox", ["~/AppData/Roaming/Mozilla/Firefox/Profiles/*/places.sqlite",
                                       "~/.mozilla/firefox/*/places.sqlite",
                                       "~/snap/firefox/common/.mozilla/firefox/*/places.sqlite",
                                       f"{_M}/Firefox/Profiles/*/places.sqlite"]),
    "safari": ("Safari", "safari", ["~/Library/Safari/History.db"]),
}

# per kind: the visits joined to their URLs, the visit time as unix seconds, and the 90-day floor in the file's unit
_KINDS = {
    "chromium": ("visits v JOIN urls u ON u.id = v.url", "u.url", "v.visit_time / 1000000 - 11644473600",
                 f"v.visit_time > (CAST(strftime('%s', 'now', '-{DAYS_BACK} days') AS INTEGER) + 11644473600) * 1000000"),
    "firefox": ("moz_historyvisits v JOIN moz_places u ON u.id = v.place_id", "u.url", "v.visit_date / 1000000",
                f"v.visit_date > CAST(strftime('%s', 'now', '-{DAYS_BACK} days') AS INTEGER) * 1000000"),
    "safari": ("history_visits v JOIN history_items u ON u.id = v.history_item", "u.url", "v.visit_time + 978307200",
               f"v.visit_time > CAST(strftime('%s', 'now', '-{DAYS_BACK} days') AS INTEGER) - 978307200"),
}


@lru_cache(maxsize=1)
def ai_domains() -> Tuple[str, ...]:
    """Every AI domain of the one list: the tools' sites and the network-watch services."""
    out = set()
    for s in websites.sites():
        out.update(s.get("domains") or ())
        out.update((s.get("net") or {}).get("domains") or ())
    return tuple(sorted(d.lower() for d in out if re.fullmatch(r"[a-z0-9.-]+", d.lower())))


def query(kind: str, full_urls: bool) -> str:
    """One read-only SELECT: AI-site visits only (cur = visit id, host, UTC day[, url])."""
    frm, url, secs, floor = _KINDS[kind]
    rest = f"substr({url}, instr({url}, '://') + 3)"
    host = f"lower(substr({rest}, 1, instr({rest} || '/', '/') - 1))"
    match = " OR ".join(f"('.' || host) LIKE '%.{d}'" for d in ai_domains())
    return (f"SELECT cur, host, day{', url' if full_urls else ''} FROM ("
            f"SELECT v.id AS cur, {host} AS host, date({secs}, 'unixepoch') AS day, {url} AS url "
            f"FROM {frm} WHERE {floor} AND {url} LIKE 'http%') "
            # a plain host name only (no port, user, query or fragment glued on), then one of the AI domains
            f"WHERE host <> '' AND host NOT GLOB '*[^a-z0-9.-]*' AND ({match})")


def sources() -> Dict[str, Dict[str, Any]]:
    """The browsers as AI usage reader sources (registered in local_usage, served to agents >= MIN_AGENT)."""
    return {f"browser-{k}": {"name": f"{name} history", "format": "browser-history", "kind": "sqlite", "globs": globs,
                             "queries": [{"query": query(kind, False), "cursor": "cur"}],
                             "queries_full": [{"query": query(kind, True), "cursor": "cur"}],
                             "sink": store, "min_agent": MIN_AGENT, "every": EVERY}
            for k, (name, kind, globs) in BROWSERS.items()}


def key_of(host: str) -> Optional[str]:
    from grc.modules.ai_observability.net_usage import service_of
    from .catalogue import match_domain
    return match_domain(host) or websites.key_for_net(service_of(host))


def _profile(path: str, browser: str) -> str:
    parts = [p for p in path.replace("\\", "/").split("/") if p]
    if browser == "safari" or len(parts) < 2:
        return ""
    return parts[-2][:160]           # Chromium "Default" / "Profile 1", Firefox's profile folder


def full_urls_on(db: Session, tenant_id: int) -> bool:
    from grc.models import Tenant
    t = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    return bool(t and (t.settings or {}).get(FULL_URLS) is True)


def store(db: Session, tenant_id: int, host, files: List[Dict[str, Any]], origin: str) -> int:
    """Count one push's visits into AiBrowserVisit. A row the PC should not have sent (not an AI site of the list,
    or a URL while the switch is off) is dropped here too. Returns the visits counted."""
    from .models import AiBrowserVisit as V
    keep_urls = full_urls_on(db, tenant_id)
    now, counted = datetime.utcnow(), 0
    cache: Dict[tuple, Any] = {}
    for f in files:
        browser = f["key"].removeprefix("browser-")
        profile, user = _profile(f["path"], browser), (f.get("user") or "")[:128]
        for ln in f["lines"]:
            site = str(ln.get("host") or "").strip().lower().rstrip(".")[:253]
            key = key_of(site) if _HOST.fullmatch(site) else None
            try:
                day = date.fromisoformat(str(ln.get("day")))
                vid = int(ln.get("cur"))
            except (TypeError, ValueError):
                continue
            if not key:
                continue
            uk = (host.id, browser, profile, user, site, day)
            row = cache.get(uk)
            if row is None:
                row = db.query(V).filter(V.tenant_id == tenant_id, V.host_asset_id == host.id, V.browser == browser,
                                         V.profile == profile, V.user_name == user, V.site == site, V.day == day).first()
                if row is None:
                    row = V(tenant_id=tenant_id, host_asset_id=host.id, browser=browser, profile=profile, user_name=user,
                            site=site, catalogue_key=key, day=day, visits=0, last_visit_id=0, origin=origin,
                            first_seen=now, last_seen=now)
                    db.add(row)
                cache[uk] = row
            if vid <= row.last_visit_id:
                continue                 # sent again (a resent push): counted already
            row.visits, row.last_visit_id, row.last_seen, row.origin = row.visits + 1, vid, now, origin
            url = ln.get("url")
            if keep_urls and isinstance(url, str) and url and url not in (row.urls or []) and len(row.urls or []) < URLS_KEPT:
                row.urls = [*(row.urls or []), url[:2000]]
            counted += 1
    db.flush()
    return counted
