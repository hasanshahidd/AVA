"""Shadow AI browser history: the queries the PC runs (only AI sites leave it), the store, and the Shadow AI rows."""
import json
import os
import sqlite3
import time
from datetime import date, datetime, timedelta

from grc.modules.ai_inventory import browser_history as BH
from grc.modules.ai_inventory.approval import set_approval
from grc.modules.ai_inventory.models import AiBrowserVisit
from grc.modules.ai_inventory.shadow import shadow_view
from grc.modules.ai_observability import local_usage as LU
from grc.modules.ai_observability.models import AiObsSource
from tests.ai_inventory_db import host
from tests.test_ai_shadow import NOW, _rows, db  # noqa: F401  (the Shadow AI db fixture)

_TESTDATA = os.path.join(os.path.dirname(__file__), "..", "..", "agent", "testdata", "browser_history_queries.json")


def test_the_agent_runs_the_same_queries_as_the_server():
    """agent/testdata holds the queries the Go test runs; regenerate it when the list or a query changes."""
    want = {k: {"full": BH.query(k, True), "short": BH.query(k, False)} for k in ("chromium", "firefox", "safari")}
    with open(_TESTDATA, encoding="utf-8") as f:
        assert json.load(f) == want


def _chrome_db(path, urls):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT, title TEXT)")
    con.execute("CREATE TABLE visits (id INTEGER PRIMARY KEY, url INTEGER, visit_time INTEGER)")
    t = (int(time.time()) - 3600 + 11644473600) * 1000000
    for i, u in enumerate(urls, 1):
        con.execute("INSERT INTO urls (id, url, title) VALUES (?, ?, 'secret title')", (i, u))
        con.execute("INSERT INTO visits (url, visit_time) VALUES (?, ?)", (i, t))
    con.commit()
    con.close()


def _spec(key, full=False):
    return LU._source_spec(key, LU.USAGE_SOURCES[key], full)


def test_agentless_read_keeps_only_ai_sites_and_no_title(tmp_path):
    p = str(tmp_path / "History")
    _chrome_db(p, ["https://chatgpt.com/c/1", "https://mybank.example/x", "https://claude.ai/chat/2", "https://notchatgpt.com/",
                   "https://evil.example?x=.chatgpt.com", "https://chatgpt.com.evil.example/", "https://me@evil.example#.claude.ai"])
    rows, cur = LU.sqlite_rows(p, _spec("browser-chrome"), {})
    assert [r["host"] for r in rows] == ["chatgpt.com", "claude.ai"]
    assert all(set(r) == {"cur", "host", "day", "_q"} for r in rows)
    assert LU.sqlite_rows(p, _spec("browser-chrome"), cur)[0] == []                 # the cursor moved on
    full, _ = LU.sqlite_rows(p, _spec("browser-chrome", True), {})
    assert [r["url"] for r in full] == ["https://chatgpt.com/c/1", "https://claude.ai/chat/2"]


def test_browser_sources_go_to_new_agents_and_the_agentless_scan_only(db, monkeypatch):
    from grc.modules.ai_observability import keys as K
    monkeypatch.setattr(K, "tenant_row", lambda db: None)
    monkeypatch.setattr(K, "settings_of", lambda t: {"retention_days": 30, "payload_retention_days": 30, "capture_text": False})
    keys = lambda v: {s["key"] for s in LU.agent_spec(db, 1, v)["sources"] if s["key"].startswith("browser-")}
    assert keys("1.5.3") == set() and keys("0") == set()
    assert keys("1.5.4") == keys(None) == {f"browser-{k}" for k in BH.BROWSERS}
    chrome = next(s for s in LU.agent_spec(db, 1, "1.5.4")["sources"] if s["key"] == "browser-chrome")
    assert chrome["every"] == BH.EVERY and "url" not in chrome["queries"][0]["query"].split(" FROM ")[0]
    assert any("chrome" in g for g in chrome["globs"]["windows"]) and chrome["globs"]["darwin"]


def _push(db, pc, lines, path="C:/Users/alice/AppData/Local/Google/Chrome/User Data/Default/History", key="browser-chrome"):
    return LU.store_push(db, 1, pc, {"files": [{"key": key, "user": "alice", "path": path, "lines": lines}]}, "agent")


def test_visits_are_counted_once_and_never_become_observability_sessions(db):
    pc = host(db)
    d = NOW.date().isoformat()
    lines = [{"cur": 1, "host": "chatgpt.com", "day": d}, {"cur": 2, "host": "chatgpt.com", "day": d},
             {"cur": 3, "host": "mybank.example", "day": d}, {"cur": 5, "host": "evil.example?.chatgpt.com", "day": d}, {"cur": 4, "host": "claude.ai", "day": d, "url": "https://claude.ai/x"}]
    _push(db, pc, lines)
    _push(db, pc, lines[:2])                                                      # a resent push counts nothing
    got = {(v.site, v.catalogue_key, v.profile, v.user_name, v.visits, v.urls) for v in db.query(AiBrowserVisit)}
    assert got == {("chatgpt.com", "chatgpt", "Default", "alice", 2, None), ("claude.ai", "claude", "Default", "alice", 1, None)}
    assert db.query(AiObsSource).count() == 0                                     # URL dropped: the switch is off


def test_full_urls_are_kept_only_when_the_switch_is_on(db):
    from grc.models import Tenant
    pc = host(db)
    t = db.get(Tenant, 1)
    t.settings = {BH.FULL_URLS: True}
    db.commit()
    _push(db, pc, [{"cur": 1, "host": "claude.ai", "day": NOW.date().isoformat(), "url": "https://claude.ai/x"}])
    assert db.query(AiBrowserVisit).one().urls == ["https://claude.ai/x"]


def test_history_visits_are_browser_website_rows_judged_by_day(db, monkeypatch):
    pc = host(db)
    yesterday = (NOW - timedelta(days=1)).date().isoformat()
    _push(db, pc, [{"cur": 1, "host": "chat.deepseek.com", "day": yesterday}], path="/home/alice/.mozilla/firefox/ab.default/places.sqlite",
          key="browser-firefox")
    r = _rows(shadow_view(db, 1, 30, now=NOW), key="deepseek", where="browser_site")
    assert len(r) == 1 and r[0]["visits"] == 1 and r[0]["via"] == ["Firefox history"] and r[0]["user"] == "alice"
    assert r[0]["last_seen"].startswith(yesterday) and "day_only" not in r[0]
    assert r[0]["targets"] == ["chat.deepseek.com"]                       # the exact site seen, to block in the browsers
    import grc.modules.ai_inventory.approval as appr

    class _Clock(datetime):
        @classmethod
        def utcnow(cls):
            return NOW
    monkeypatch.setattr(appr, "datetime", _Clock)
    set_approval(db, 1, None, "deepseek", "rejected", "no")                       # rejected today: yesterday's visit is fine
    assert _rows(shadow_view(db, 1, 30, now=NOW), key="deepseek", where="browser_site") == []
