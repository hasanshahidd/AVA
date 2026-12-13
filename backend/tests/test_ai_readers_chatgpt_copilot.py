"""readers_chatgpt_copilot: the ChatGPT desktop app's conversation catalog. The database is built here with the app's
table layout and synthetic rows; nothing here reads a real user's files."""
import json
import os
import sqlite3
from datetime import datetime

os.environ.setdefault("SESSION_SECRET", "test-readers-chatgpt-copilot")

import pytest  # noqa: E402

from grc.modules.ai_observability import local_usage as LU  # noqa: E402
from grc.modules.ai_observability import readers_chatgpt_copilot as RC  # noqa: E402

KEY = "chatgpt-desktop"
C1, C2 = "11111111-2222-4333-8444-555555555555", "66666666-7777-4888-9999-aaaaaaaaaaaa"
T0 = 1_790_000_000.25                                  # epoch seconds, as the app stores them

_TABLE = """CREATE TABLE local_thread_catalog (
  host_id TEXT NOT NULL, thread_id TEXT NOT NULL, display_title TEXT NOT NULL, source_created_at REAL NOT NULL,
  source_updated_at REAL NOT NULL, cwd TEXT, source_kind TEXT NOT NULL, source_detail TEXT, model_provider TEXT,
  git_branch TEXT, observation_sequence INTEGER NOT NULL, missing_candidate INTEGER NOT NULL DEFAULT 0,
  thread_source TEXT, source_recency_at REAL NOT NULL DEFAULT 0, pending_observed_title INTEGER NOT NULL DEFAULT 0,
  {extra} PRIMARY KEY (host_id, thread_id))"""


def _db(path, project_col=True):
    con = sqlite3.connect(path)
    con.execute(_TABLE.format(extra="project_id TEXT, conversation_origin TEXT," if project_col else ""))
    return con


def _put(con, tid, created, updated, kind="chatgpt", cwd=None, project=None, project_col=True):
    cols = "host_id, thread_id, display_title, source_created_at, source_updated_at, cwd, source_kind, observation_sequence"
    vals = ["chatgpt:acct:user", tid, "synthetic title", created, updated, cwd, kind, 1]
    if project_col:
        cols, vals = cols + ", project_id", vals + [project]
    con.execute(f"INSERT OR REPLACE INTO local_thread_catalog ({cols}) VALUES ({', '.join('?' * len(vals))})", vals)
    con.commit()


def _spec():
    return LU._source_spec(KEY, RC.SOURCES[KEY])


def _read(path, cursors):
    rows, cur = LU.sqlite_rows(str(path), _spec(), cursors)
    return json.loads(json.dumps(rows)), cur           # what the collector sends: JSON


def _sig(recs):
    return [(r.kind, r.session, r.turn, r.ts, json.dumps(r.data, sort_keys=True, default=str)) for r in recs]


def test_registered_and_queries_are_safe():
    s = RC.SOURCES[KEY]
    assert LU.USAGE_SOURCES[KEY] is s and LU.PARSERS[s["format"]] is RC.parse_chatgpt_desktop
    assert not set(RC.SOURCES) & {"codex", "claude-code"}
    spec = _spec()
    assert spec["kind"] == "sqlite" and all(LU.safe_query(q) for q in spec["queries"])
    for o in LU.OS_NAMES:
        assert spec["roots"][o] == [".codex/sqlite"] and spec["depths"][o] == {".codex/sqlite": 1}


@pytest.mark.parametrize("rel", [".codex/sqlite/codex.db", ".codex/sqlite/codex-dev.db"])
def test_globs_match(rel):
    assert LU.match(rel, LU.all_globs(RC.SOURCES[KEY]["globs"]))
    assert not LU.match(".codex/sqlite/other.db", LU.all_globs(RC.SOURCES[KEY]["globs"]))


def test_reads_chatgpt_rows_only_and_is_idempotent(tmp_path):
    f = tmp_path / "codex.db"
    con = _db(f)
    _put(con, C1, T0, T0 + 90, project="g-p-synthetic")                       # one sitting
    _put(con, C2, T0 + 10, T0 + 3 * 86400, cwd="C:\\work\\demo")                # resumed days later
    _put(con, "local-codex-thread", T0, T0 + 5, kind="vscode")                 # the codex reader's
    con.close()
    rows, cur = _read(f, {})
    assert {r["thread_id"] for r in rows} == {C1, C2} and "display_title" not in rows[0]
    recs = RC.parse_chatgpt_desktop(rows, str(f))
    start = datetime(2026, 9, 21, 14, 13, 20, 250000)
    assert [(r.turn, r.ts) for r in recs if r.kind == "turn" and r.session == C1] == [(C1, start)]
    end = [r for r in recs if r.kind == "end"]
    assert [(e.session, e.data["duration_ms"]) for e in end] == [(C1, 90_000)]
    c2 = [r for r in recs if r.kind == "turn" and r.session == C2]
    assert len(c2) == 2 and c2[1].ts > c2[0].ts and c2[1].turn != C2 and len(c2[1].turn) <= 32
    meta = {r.session: r.data for r in recs if r.kind == "session" and "cwd" in r.data}
    assert meta == {C1: {"cwd": "g-p-synthetic"}, C2: {"cwd": "C:\\work\\demo"}}
    names = [(r.session, r.ts, r.data) for r in recs if r.kind == "session" and "title" in r.data]
    assert names == [(C1, None, {"title": "synthetic title"}), (C2, None, {"title": "synthetic title"})]
    assert _sig(RC.parse_chatgpt_desktop(rows, str(f))) == _sig(recs)     # same rows -> same records
    assert _read(f, cur)[0] == []                                          # nothing new past the cursor


def test_an_updated_conversation_is_sent_again_with_stable_keys(tmp_path):
    f = tmp_path / "codex.db"
    con = _db(f)
    _put(con, C1, T0, T0 + 60)
    rows, cur = _read(f, {})
    first = RC.parse_chatgpt_desktop(rows, str(f))
    _put(con, C1, T0, T0 + 2 * 86400)                                          # used again two days later
    con.close()
    rows2, _ = _read(f, cur)
    assert [r["thread_id"] for r in rows2] == [C1]
    again = RC.parse_chatgpt_desktop(rows2, str(f))
    assert [r.turn for r in again if r.kind == "turn"][0] == [r.turn for r in first if r.kind == "turn"][0]
    assert len([r for r in again if r.kind == "turn"]) == 2


def test_older_schema_without_project_column(tmp_path):
    f = tmp_path / "codex-dev.db"
    con = _db(f, project_col=False)
    _put(con, C1, T0, T0, project_col=False)
    con.close()
    rows, _ = _read(f, {})
    assert [(r["thread_id"], r["project_id"], r["_q"]) for r in rows] == [(C1, None, 1)]
    recs = RC.parse_chatgpt_desktop(rows, str(f))
    assert [r.kind for r in recs] == ["turn", "session"]


def test_the_conversation_name_is_its_title_unless_unnamed(tmp_path):
    f = tmp_path / "codex.db"
    con = _db(f)
    _put(con, C1, T0, T0)
    _put(con, C2, T0, T0)
    con.execute("UPDATE local_thread_catalog SET display_title = ? WHERE thread_id = ?", ("  Trip plan  ", C1))
    con.execute("UPDATE local_thread_catalog SET display_title = 'New chat' WHERE thread_id = ?", (C2,))
    con.commit()
    con.close()
    recs = RC.parse_chatgpt_desktop(_read(f, {})[0], str(f))
    assert [(r.session, r.ts, r.data) for r in recs if r.kind == "session"] == [(C1, None, {"title": "Trip plan"})]


def test_bad_rows_are_skipped():
    assert RC.parse_chatgpt_desktop([{"thread_id": "", "created_at": T0}, {"thread_id": C1, "created_at": None},
                                     {"thread_id": C1, "created_at": "x"}, {"thread_id": C1, "created_at": True}], "p") == []
    recs = RC.parse_chatgpt_desktop([{"thread_id": C1, "created_at": T0 * 1000, "updated_at": T0 * 1000 - 5}], "p")
    assert [r.kind for r in recs] == ["turn"] and recs[0].ts.year == 2026        # ms accepted; updated < created ignored
