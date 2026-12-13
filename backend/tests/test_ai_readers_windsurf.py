"""Windsurf readers (readers_windsurf): the session list in a tiny synthetic state.vscdb read through the shared
collector runner (local_usage.sqlite_rows), and a synthetic Cascade hook transcript. No real user's files."""
import json
import os
import sqlite3

os.environ.setdefault("SESSION_SECRET", "test-readers-windsurf")

import pytest  # noqa: E402

from grc.modules.ai_observability import local_usage as LU  # noqa: E402
from grc.modules.ai_observability import readers_windsurf as RW  # noqa: E402

T0 = 1796896800000      # 2026-12-10T10:00:00Z in ms
SID1, SID2 = "11111111-aaaa-4bbb-8ccc-000000000001", "22222222-aaaa-4bbb-8ccc-000000000002"


def _k(recs, rk, **kw):
    return [r for r in recs if r.kind == rk and all(r.data.get(k) == v for k, v in kw.items())]


# ─── sources ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("key,rel", [
    ("windsurf", "AppData/Roaming/Windsurf/User/globalStorage/state.vscdb"),
    ("windsurf", "Library/Application Support/Windsurf - Next/User/globalStorage/state.vscdb"),
    ("windsurf", ".config/Devin/User/globalStorage/state.vscdb"),
    ("windsurf-transcripts", f".windsurf/transcripts/{SID1}.jsonl"),
])
def test_globs_match_each_os(key, rel):
    assert LU.match(rel, LU.all_globs(RW.SOURCES[key]["globs"]))


def test_sources_are_safe_and_registered():
    for key, src in RW.SOURCES.items():
        assert LU.USAGE_SOURCES[key] is src and LU.PARSERS[src["format"]] is RW.PARSERS[src["format"]]
        assert all("**" not in g for g in src["globs"])
        spec = LU._source_spec(key, src)
        assert all(LU.safe_query(q) for q in spec.get("queries", []))
    assert LU._source_spec("windsurf-transcripts", RW.SOURCES["windsurf-transcripts"])["header"] is True


# ─── session list (state.vscdb) ──────────────────────────────────────────────

def _put(path, key, value):
    con = sqlite3.connect(path)
    con.execute("INSERT OR REPLACE INTO ItemTable (key, value) VALUES (?, ?)", (key, json.dumps(value)))
    con.commit()
    con.close()


def _read(path, cursors=None):
    spec = LU._source_spec("windsurf", RW.SOURCES["windsurf"])
    rows, nxt = LU.sqlite_rows(path, spec, cursors or {})
    rows = json.loads(json.dumps([LU.slim(r, spec, LU.STRING_CAP_TEXT) for r in rows]))   # as sent over the wire
    return rows, nxt, RW.parse_windsurf(rows, path)


def test_session_list(tmp_path):
    db = str(tmp_path / "state.vscdb")
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
    con.commit()
    con.close()
    _put(db, "windsurfAuthStatus", {"apiKey": "synthetic-not-a-key"})          # never read
    _put(db, "windsurf.acp.metadataCache", {"sessions": [
        {"sessionId": SID1, "providerId": "cascade", "title": "Fix login", "cwd": "file:///c%3A/work/app",
         "updatedAt": "2026-12-10T10:05:00Z", "_meta": {"cognition.ai/createdAt": "2026-12-10T10:00:00Z"}},
        {"sessionId": SID2, "workspaceDirs": ["file:///home/u/repo"], "updatedAt": T0 + 60_000},
        {"title": "no id"}]})
    _put(db, f"devin.acp.sessioninfo.session.{SID2}", {"providerId": "devin-local",
                                                        "info": {"sessionId": SID2, "updatedAt": T0 + 60_000}})
    rows, nxt, recs = _read(db)
    assert {r["key"] for r in rows} == {"windsurf.acp.metadataCache", f"devin.acp.sessioninfo.session.{SID2}"}
    assert all(r.kind == "session" for r in recs)
    names = [(r.session, r.ts, r.data) for r in recs if "title" in r.data]
    assert names == [(SID1, None, {"title": "Fix login"})]                     # ACP SessionInfo.title
    got = sorted((r.session, r.ts.isoformat(), r.data.get("cwd", "")) for r in recs if "title" not in r.data)
    assert got == [(SID1, "2026-12-10T10:00:00", "C:\\work\\app"), (SID2, "2026-12-10T10:01:00", ""),
                   (SID2, "2026-12-10T10:01:00", "/home/u/repo")]          # both stores name the session
    assert _read(db, nxt)[0] == []                                              # nothing new
    _put(db, "windsurf.acp.metadataCache", {"sessions": []})                    # rewritten: read again
    assert [r["key"] for r in _read(db, nxt)[0]] == ["windsurf.acp.metadataCache"]


# ─── Cascade hook transcript ─────────────────────────────────────────────────

TR_PATH = f"/home/u/.windsurf/transcripts/{SID1}.jsonl"
TR = [
    {"status": "done", "type": "user_input",
     "user_input": {"rules_applied": {"always_on": ["r.md"]}, "user_response": "create a hello world file"}},
    {"planner_response": {"response": "I'll create it."}, "status": "done", "type": "planner_response"},
    {"code_action": {"new_content": "print('hello')\n" * 800, "path": "/w/hello.py"}, "status": "done",
     "type": "code_action"},
    {"run_command": {"command": "python hello.py"}, "status": "error", "type": "run_command"},
    {"checkpoint": {"note": "x"}, "status": "done", "type": "checkpoint"},
    {"planner_response": {"response": "Done."}, "status": "done", "type": "planner_response"},
]


def test_transcript():
    spec = LU._source_spec("windsurf-transcripts", RW.SOURCES["windsurf-transcripts"])
    lines = [LU.slim(o, spec, LU.STRING_CAP_TEXT) for o in TR]
    assert len(lines[2]["code_action"]["new_content"]) == 8192          # tool text: the store's tool cap
    head = {"$file": {"line": 3, "mtime": "2026-12-10T10:00:00Z"}}
    recs = RW.parse_windsurf_transcript([head] + lines, TR_PATH)
    assert {r.session for r in recs} == {SID1}
    turns = _k(recs, "turn")
    assert len(turns) == 1 and turns[0].data["name"] == "Windsurf Cascade"
    tk = turns[0].turn
    assert [t.data["text"] for t in _k(recs, "text", role="prompt")] == ["create a hello world file"]
    assert [t.data["text"] for t in _k(recs, "text", role="reply")] == ["I'll create it.", "Done."]
    assert len(_k(recs, "span", kind="chat")) == 2
    tools = [r for r in _k(recs, "span", kind="execute_tool")]
    assert [(t.data["name"], t.data["target"], t.data["status"]) for t in tools] == [
        ("code_action", {"file": "/w/hello.py"}, None), ("run_command", {"command": "python"}, "error")]
    assert all(r.turn == tk for r in recs if r.kind != "session")
    again = RW.parse_windsurf_transcript([head] + lines, TR_PATH)                # same ids when sent twice
    assert [(r.kind, r.turn, r.data.get("span_id")) for r in again] == [(r.kind, r.turn, r.data.get("span_id"))
                                                                      for r in recs]


def test_transcript_needs_file_time_and_continues_turn():
    assert RW.parse_windsurf_transcript(TR, TR_PATH) == []                       # no file time: nothing invented
    later = RW.parse_windsurf_transcript([{"$file": {"line": 9, "mtime": T0 / 1000}}] + TR[1:2], TR_PATH)
    assert [r.turn for r in later] == [None, None]                               # joins the session's latest turn


def test_long_session_list_is_read_whole(tmp_path):
    db = str(tmp_path / "state.vscdb")
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
    con.commit()
    con.close()
    sessions = [{"sessionId": f"s-{i:04d}", "title": f"Chat {i} " + "t" * 400, "updatedAt": T0 + i} for i in range(200)]
    _put(db, "windsurf.acp.metadataCache", {"sessions": sessions})
    assert len(json.dumps({"sessions": sessions})) > LU.STRING_CAP_TEXT
    rows, _, recs = _read(db)
    assert len(rows) == 200 and len({r.session for r in recs if "title" in r.data}) == 200


def test_transcript_notes_are_events_and_step_output_is_the_tool_output():
    head = {"$file": {"line": 0, "mtime": "2026-12-10T10:00:00Z"}}
    lines = [TR[0], {"type": "run_command", "status": "done", "run_command": {"command_line": "ls", "output": "a.txt"}},
             {"type": "error_message", "status": "done", "error_message": {"message": "model overloaded"}}]
    recs = RW.parse_windsurf_transcript([head] + lines, TR_PATH)
    assert [t.data["text"] for t in _k(recs, "text", role="tool_output")] == ["a.txt"]
    assert "a.txt" not in _k(recs, "text", role="tool_input")[0].data["text"]
    assert [t.data["text"] for t in _k(recs, "text", role="event")] == ["model overloaded"]
    assert [t.data["text"] for t in _k(recs, "text", role="prompt")] == ["create a hello world file"]
