"""SQLite history readers (readers_sqlite): each app's real schema in a tiny synthetic database, read through the
shared collector runner (local_usage.sqlite_rows: SELECT * FROM (<query>) WHERE cursor > ? ORDER BY cursor LIMIT ?),
then parsed. Nothing here opens a real user's database."""
import json
import os
import sqlite3

os.environ.setdefault("SESSION_SECRET", "test-readers-sqlite")

import zstandard  # noqa: E402

from grc.modules.ai_observability import local_usage as LU  # noqa: E402
from grc.modules.ai_observability import readers_sqlite as RS  # noqa: E402


def _db(path, ddl, rows=()):
    con = sqlite3.connect(path)
    con.executescript(ddl)
    for sql, args in rows:
        con.execute(sql, args)
    con.commit()
    con.close()
    return str(path)


def _exec(path, sql, args=()):
    con = sqlite3.connect(path)
    con.execute(sql, args)
    con.commit()
    con.close()


def _read(key, path, cursors=None):
    spec = LU._source_spec(key, RS.SOURCES[key])
    rows, nxt = LU.sqlite_rows(path, spec, cursors or {})
    rows = json.loads(json.dumps([LU.slim(r, spec, LU.STRING_CAP_TEXT) for r in rows]))   # as sent over the wire
    return rows, nxt, RS.PARSERS[RS.SOURCES[key]["format"]](rows, path)


def _ids(recs):
    """Identity of everything a chunk would store: turn keys, step ids, text lines (what makes a re-send a no-op)."""
    return ({(r.session, r.turn) for r in recs if r.kind == "turn"},
            {(r.session, r.data["span_id"]) for r in recs if r.kind == "span" and r.data.get("kind")},
            {(r.session, r.data["line"], r.data["role"]) for r in recs if r.kind == "text"})


def _spans(recs, kind):
    return {r.data["span_id"]: r.data for r in recs if r.kind == "span" and r.data.get("kind") == kind}


def _texts(recs, role):
    return [r.data["text"] for r in recs if r.kind == "text" and r.data["role"] == role]


def test_every_source_is_registered_with_a_parser():
    for k, v in RS.SOURCES.items():
        assert LU.USAGE_SOURCES[k] is v and LU.PARSERS[v["format"]] is RS.PARSERS[v["format"]]
        assert v["kind"] == "sqlite" and v["globs"] and (v.get("query") or v.get("queries"))


# ─── Ollama ──────────────────────────────────────────────────────────────────

OLLAMA_DDL = """
CREATE TABLE chats (id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  browser_state TEXT);
CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT NOT NULL, role TEXT NOT NULL,
  content TEXT NOT NULL DEFAULT '', thinking TEXT NOT NULL DEFAULT '', stream BOOLEAN NOT NULL DEFAULT 0, model_name TEXT,
  model_cloud BOOLEAN, model_ollama_host BOOLEAN, created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, thinking_time_start TIMESTAMP, thinking_time_end TIMESTAMP,
  tool_result TEXT, FOREIGN KEY (chat_id) REFERENCES chats(id) ON DELETE CASCADE);
CREATE INDEX idx_messages_chat_id ON messages(chat_id);
CREATE TABLE tool_calls (id INTEGER PRIMARY KEY AUTOINCREMENT, message_id INTEGER NOT NULL, type TEXT NOT NULL,
  function_name TEXT NOT NULL, function_arguments TEXT NOT NULL, function_result TEXT);
"""
MSG = ("INSERT INTO messages (chat_id, role, content, thinking, model_name, created_at, updated_at, thinking_time_start, "
       "thinking_time_end) VALUES (?,?,?,?,?,?,?,?,?)")


def test_ollama_turn_reply_thinking_time_and_tool(tmp_path):
    p = _db(tmp_path / "db.sqlite", OLLAMA_DDL, [
        ("INSERT INTO chats (id, title, created_at) VALUES (?,?,?)", ("c1", "t", "2026-12-10 15:00:00+05:00")),
        (MSG, ("c1", "user", "what is new", "", "gpt-oss:20b", "2026-12-10 15:00:00.123456789+05:00",
               "2026-12-10 15:00:00.123456789+05:00", None, None)),
        (MSG, ("c1", "assistant", "here", "thinking...", "gpt-oss:20b", "2026-12-10 15:00:01+05:00",
               "2026-12-10 15:00:09+05:00", "2026-12-10 15:00:02+05:00", "2026-12-10 15:00:05+05:00")),
        ("INSERT INTO tool_calls (message_id, type, function_name, function_arguments, function_result) VALUES (?,?,?,?,?)",
         (2, "function", "web_fetch", '{"url": "https://example.com/a"}', '"page text"')),
    ])
    rows, cur, recs = _read("ollama", p)
    assert [r["row"] for r in rows] == ["msg", "msg", "call"]
    turns = [r for r in recs if r.kind == "turn"]
    assert len(turns) == 1 and turns[0].ts.isoformat() == "2026-12-10T10:00:00.123456"
    chat = next(iter(_spans(recs, "chat").values()))
    assert chat["model"] == "gpt-oss:20b" and chat["provider"] == "ollama"
    assert chat["start"].isoformat() == "2026-12-10T10:00:02" and chat["end"].isoformat() == "2026-12-10T10:00:09"
    tool = next(iter(_spans(recs, "execute_tool").values()))
    assert tool["tool_name"] == "web_fetch" and tool["target"] == {"web": "example.com"}
    assert _texts(recs, "prompt") == ["what is new"] and _texts(recs, "reply") == ["here"]
    assert _texts(recs, "thinking") == ["thinking..."]
    assert _texts(recs, "tool_output") == ["page text"]
    # every span joins the prompt's turn
    assert {r.turn for r in recs if r.kind in ("span", "text")} == {turns[0].turn}

    assert _read("ollama", p, cur)[0] == []                   # nothing new
    # Ollama re-saves a chat by deleting and re-inserting its messages: same times, new row ids
    _exec(p, "DELETE FROM messages")
    _exec(p, MSG, ("c1", "user", "what is new", "", "gpt-oss:20b", "2026-12-10 15:00:00.123456789+05:00",
                   "2026-12-10 15:00:00.123456789+05:00", None, None))
    _exec(p, MSG, ("c1", "assistant", "here, longer", "", "gpt-oss:20b", "2026-12-10 15:00:01+05:00",
                   "2026-12-10 15:00:20+05:00", "2026-12-10 15:00:02+05:00", None))
    rows2, _, recs2 = _read("ollama", p, cur)
    assert [r["role"] for r in rows2 if r["row"] == "msg"] == ["assistant"]       # only the updated message
    assert _ids(recs2)[1] <= _ids(recs)[1] and {r.turn for r in recs2 if r.kind != "session"} == {turns[0].turn}


# ─── Cursor ──────────────────────────────────────────────────────────────────

CURSOR_DDL = """
CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB);
CREATE TABLE cursorDiskKV (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB);
"""
KV = "INSERT INTO cursorDiskKV (key, value) VALUES (?, ?)"


def _bubble(cid, bid, **kw):
    return (KV, (f"bubbleId:{cid}:{bid}", json.dumps({"_v": 3, "bubbleId": bid, **kw}).encode()))


def test_cursor_composer_bubbles_tools_and_replaced_rows(tmp_path):
    p = _db(tmp_path / "state.vscdb", CURSOR_DDL, [
        (KV, ("composerData:cmp1", json.dumps({"_v": 13, "composerId": "cmp1", "createdAt": 1796896800000,
                                                "workspaceIdentifier": {"uri": {"fsPath": "C:\\w\\proj"}}}))),
        _bubble("cmp1", "b1", type=1, text="fix the build", createdAt="2026-12-10T10:00:00.000Z"),
        _bubble("cmp1", "b2", type=2, text="running it", createdAt="2026-12-10T10:00:03Z",
                modelInfo={"modelName": "claude-4-sonnet"}, tokenCount={"inputTokens": 120, "outputTokens": 30},
                timingInfo={"clientStartTime": 654927, "clientEndTime": 1796896805000}),
        _bubble("cmp1", "b3", type=2, text="", createdAt="2026-12-10T10:00:04Z", capabilityType=15,
                toolFormerData={"name": "run_terminal_cmd", "toolCallId": "call_1", "status": "error",
                                "rawArgs": json.dumps({"command": "npm run build"}), "result": json.dumps({"output": "boom"})}),
        (KV, ("agentKv:blob:abc", b"\x00\x01")),
        ("INSERT INTO ItemTable (key, value) VALUES (?, ?)", ("workbench.panel.aichat.view.aichat.chatdata", json.dumps(
            {"tabs": [{"tabId": "tab1", "lastSendTime": 1700000000000,
                       "bubbles": [{"type": "user", "id": "u", "text": "old q"},
                                   {"type": "ai", "id": "a", "text": "old a", "modelType": "gpt-4"}]}]}))),
    ])
    rows, cur, recs = _read("cursor", p)
    assert not any(str(r.get("key")).startswith("agentKv") for r in rows)
    assert {r.data.get("cwd") for r in recs if r.kind == "session"} == {"C:\\w\\proj"}
    chat = _spans(recs, "chat")
    assert chat[LU._sid("cmp1:b2")]["model"] == "claude-4-sonnet" and chat[LU._sid("cmp1:b2")]["tokens_in"] == 120
    assert chat[LU._sid("cmp1:b2")]["end"].isoformat() == "2026-12-10T10:00:05"
    assert chat[LU._sid("tab1:a")]["model"] == "gpt-4"
    tool = _spans(recs, "execute_tool")[LU._sid("cmp1:t:call_1")]
    assert tool["status"] == "error" and tool["target"] == {"command": "npm"}
    assert sorted(_texts(recs, "prompt")) == ["fix the build", "old q"] and "running it" in _texts(recs, "reply")
    assert _read("cursor", p, cur)[0] == []
    # a bubble written again (Cursor replaces the row: new rowid) is read again, with the same ids
    _exec(p, *_bubble("cmp1", "b2", type=2, text="running it, done", createdAt="2026-12-10T10:00:03Z",
                      modelInfo={"modelName": "claude-4-sonnet"}, tokenCount={"inputTokens": 150, "outputTokens": 60}))
    rows2, _, recs2 = _read("cursor", p, cur)
    assert [r.get("key") for r in rows2] == ["bubbleId:cmp1:b2"]
    assert _spans(recs2, "chat")[LU._sid("cmp1:b2")]["tokens_out"] == 60


# ─── OpenCode / Kilo Code ────────────────────────────────────────────────────

OC_V1_DDL = """
CREATE TABLE session (id TEXT PRIMARY KEY, project_id TEXT NOT NULL, parent_id TEXT, slug TEXT NOT NULL, directory TEXT NOT NULL,
  title TEXT NOT NULL, version TEXT NOT NULL, time_created INTEGER NOT NULL, time_updated INTEGER NOT NULL);
CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, time_created INTEGER NOT NULL, time_updated INTEGER NOT NULL,
  data TEXT NOT NULL);
CREATE TABLE part (id TEXT PRIMARY KEY, message_id TEXT NOT NULL, session_id TEXT NOT NULL, time_created INTEGER NOT NULL,
  time_updated INTEGER NOT NULL, data TEXT NOT NULL);
"""
OC_V2_DDL = """
CREATE TABLE session_v2 (id TEXT PRIMARY KEY, project_id TEXT NOT NULL, parent_id TEXT, slug TEXT NOT NULL, directory TEXT NOT NULL,
  title TEXT, version TEXT NOT NULL, time_created INTEGER NOT NULL, time_updated INTEGER NOT NULL);
CREATE TABLE session_message (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, type TEXT NOT NULL, seq INTEGER NOT NULL,
  time_created INTEGER NOT NULL, time_updated INTEGER NOT NULL, data TEXT NOT NULL);
CREATE TABLE session_part (message_id TEXT NOT NULL, session_id TEXT NOT NULL, ordinal INTEGER NOT NULL, type TEXT NOT NULL,
  call_id TEXT, time_created INTEGER NOT NULL, time_updated INTEGER NOT NULL, data TEXT NOT NULL,
  CONSTRAINT session_part_pk PRIMARY KEY(message_id, ordinal));
"""
T0 = 1796896800000      # 2026-12-10T10:00:00Z


def _v1_rows():
    asst = {"role": "assistant", "parentID": "msg_u1", "modelID": "claude-sonnet-4", "providerID": "anthropic", "mode": "build",
            "agent": "build", "path": {"cwd": "/w/proj", "root": "/w/proj"}, "cost": 0.01,
            "tokens": {"input": 100, "output": 20, "reasoning": 5, "cache": {"read": 300, "write": 40}},
            "time": {"created": T0 + 1000, "completed": T0 + 9000}}
    return [
        ("INSERT INTO session VALUES (?,?,?,?,?,?,?,?,?)", ("ses_1", "p", None, "s", "/w/proj", "t", "1.19.6", T0, T0)),
        ("INSERT INTO message VALUES (?,?,?,?,?)", ("msg_u1", "ses_1", T0, T0, json.dumps(
            {"role": "user", "time": {"created": T0}, "agent": "build", "model": {"providerID": "anthropic",
                                                                                "modelID": "claude-sonnet-4"}}))),
        ("INSERT INTO message VALUES (?,?,?,?,?)", ("msg_a1", "ses_1", T0 + 1000, T0 + 9000, json.dumps(asst))),
        ("INSERT INTO part VALUES (?,?,?,?,?,?)", ("prt_1", "msg_u1", "ses_1", T0, T0,
                                                    json.dumps({"type": "text", "text": "add a test"}))),
        ("INSERT INTO part VALUES (?,?,?,?,?,?)", ("prt_2", "msg_a1", "ses_1", T0 + 2000, T0 + 2000,
                                                    json.dumps({"type": "text", "text": "done"}))),
        ("INSERT INTO part VALUES (?,?,?,?,?,?)", ("prt_3", "msg_a1", "ses_1", T0 + 3000, T0 + 5000, json.dumps(
            {"type": "tool", "callID": "call_1", "tool": "edit", "state": {
                "status": "completed", "input": {"filePath": "/w/proj/a_test.py"}, "output": "ok", "title": "edit",
                "metadata": {}, "time": {"start": T0 + 3000, "end": T0 + 5000}}}))),
    ]


def _check_v1(recs):
    turn = LU._sid("ses_1:msg_u1")
    chat = _spans(recs, "chat")[LU._sid("ses_1:msg_a1")]
    assert (chat["model"], chat["provider"], chat["tokens_in"], chat["tokens_out"], chat["cache_read"],
            chat["cache_write"]) == ("claude-sonnet-4", "anthropic", 100, 25, 300, 40)
    assert (chat["end"] - chat["start"]).total_seconds() == 8
    tool = _spans(recs, "execute_tool")[LU._sid("ses_1:t:call_1")]
    assert tool["target"] == {"file": "/w/proj/a_test.py"} and tool["parent_span_id"] == LU._sid("ses_1:msg_a1")
    assert _texts(recs, "prompt") == ["add a test"] and _texts(recs, "reply") == ["done"]
    assert {r.turn for r in recs if r.kind in ("turn", "span", "text")} == {turn}
    assert {r.data.get("cwd") for r in recs if r.kind == "session" and "title" not in r.data} == {"/w/proj"}


def test_opencode_v1_and_kilo(tmp_path):
    for key in ("opencode", "kilo-code"):
        p = _db(tmp_path / f"{key}.db", OC_V1_DDL, _v1_rows())
        rows, cur, recs = _read(key, p)
        assert len(rows) == 5
        _check_v1(recs)
        assert _read(key, p, cur)[0] == []
        _exec(p, "UPDATE message SET time_updated = ?, data = json_set(data, '$.tokens.output', 50) WHERE id = 'msg_a1'",
              (T0 + 20000,))
        rows2, _, recs2 = _read(key, p, cur)
        assert [r["id"] for r in rows2] == ["msg_a1"]
        assert _spans(recs2, "chat")[LU._sid("ses_1:msg_a1")]["tokens_out"] == 55


def test_opencode_v2_reads_v2_only_when_both_layouts_exist(tmp_path):
    asst = {"agent": "build", "model": {"id": "gpt-5", "providerID": "openai"}, "content": [],
            "tokens": {"input": 10, "output": 4, "reasoning": 0, "cache": {"read": 2, "write": 0}},
            "time": {"created": T0 + 1000, "completed": T0 + 4000}}
    p = _db(tmp_path / "opencode.db", OC_V1_DDL + OC_V2_DDL, _v1_rows() + [
        ("INSERT INTO session_v2 VALUES (?,?,?,?,?,?,?,?,?)", ("ses_1", "p", None, "s", "C:/w/proj", None, "2.5.1", T0, T0)),
        ("INSERT INTO session_message VALUES (?,?,?,?,?,?,?)", ("msg_u1", "ses_1", "user", 1, T0, T0,
                                                                json.dumps({"text": "add a test", "time": {"created": T0}}))),
        ("INSERT INTO session_message VALUES (?,?,?,?,?,?,?)", ("msg_a1", "ses_1", "assistant", 2, T0 + 1000, T0 + 4000,
                                                                json.dumps(asst))),
        ("INSERT INTO session_part VALUES (?,?,?,?,?,?,?,?)", ("msg_a1", "ses_1", 0, "text", None, T0 + 2000, T0 + 2000,
                                                               json.dumps({"type": "text", "text": "done"}))),
        ("INSERT INTO session_part VALUES (?,?,?,?,?,?,?,?)", ("msg_a1", "ses_1", 1, "tool", "call_9", T0 + 3000, T0 + 3500,
                                                               json.dumps({"type": "tool", "id": "call_9", "name": "bash",
                                                                           "state": {"status": "error", "input": {"command": "pytest -q"},
                                                                                     "error": "exit 1"},
                                                                           "time": {"created": T0 + 3000, "completed": T0 + 3500}}))),
    ])
    rows, _, recs = _read("opencode", p)
    assert {r["row"] for r in rows} == {"m2", "p2"}            # the v1 copy of the same session is not read again
    chat = _spans(recs, "chat")[LU._sid("ses_1:msg_a1")]
    assert (chat["model"], chat["provider"], chat["tokens_in"], chat["cache_read"]) == ("gpt-5", "openai", 10, 2)
    tool = _spans(recs, "execute_tool")[LU._sid("ses_1:t:call_9")]
    assert tool["status"] == "error" and tool["target"] == {"command": "pytest"}
    assert _texts(recs, "prompt") == ["add a test"] and _texts(recs, "reply") == ["done"]
    assert _texts(recs, "tool_output") == ["exit 1"]


# ─── Goose ───────────────────────────────────────────────────────────────────

GOOSE_DDL = """
CREATE TABLE sessions (id TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '',
  working_dir TEXT NOT NULL, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  provider_name TEXT, model_config_json TEXT);
CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, message_id TEXT, session_id TEXT NOT NULL REFERENCES sessions(id),
  role TEXT NOT NULL, content_json TEXT NOT NULL, created_timestamp INTEGER NOT NULL, timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  tokens INTEGER, metadata_json TEXT);
"""
GOOSE_OLD_DDL = """
CREATE TABLE sessions (id TEXT PRIMARY KEY, description TEXT NOT NULL DEFAULT '', working_dir TEXT NOT NULL,
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL REFERENCES sessions(id),
  role TEXT NOT NULL, content_json TEXT NOT NULL, created_timestamp INTEGER NOT NULL, timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  tokens INTEGER);
"""
S0 = 1796896800


def _goose_msgs(with_ids):
    req = [{"type": "text", "text": "checking"},
           {"type": "toolRequest", "id": "tr1",
            "toolCall": {"status": "success", "value": {"name": "developer__shell", "arguments": {"command": "git status"}}}}]
    resp = [{"type": "toolResponse", "id": "tr1",
             "toolResult": {"status": "success", "value": {"content": [{"type": "text", "text": "clean"}], "isError": False}}}]
    meta = {"userVisible": True, "agentVisible": True, "inference": {"provider": "anthropic", "resolvedModel": "claude-sonnet-4-5"},
            "usage": {"inputTokens": 900, "outputTokens": 40, "cacheReadTokens": 500, "elapsedMs": 3000}}
    msgs = [("msg_1", "user", [{"type": "text", "text": "is the repo clean?"}], S0, {"userVisible": True}),
            ("msg_2", "assistant", req, S0 + 4, meta), ("msg_3", "user", resp, S0 + 5, {"userVisible": False})]
    if with_ids:
        return [("INSERT INTO messages (message_id, session_id, role, content_json, created_timestamp, metadata_json) "
                 "VALUES (?,?,?,?,?,?)", (i, "20261210_1", role, json.dumps(c), ts, json.dumps(m))) for i, role, c, ts, m in msgs]
    return [("INSERT INTO messages (session_id, role, content_json, created_timestamp) VALUES (?,?,?,?)",
             ("20261210_1", role, json.dumps(c), ts)) for _, role, c, ts, _ in msgs]


def test_goose_current_and_first_schema(tmp_path):
    p = _db(tmp_path / "sessions.db", GOOSE_DDL, [
        ("INSERT INTO sessions (id, working_dir, provider_name, model_config_json) VALUES (?,?,?,?)",
         ("20261210_1", "/w/proj", "anthropic", json.dumps({"model_name": "claude-sonnet-4-5", "toolshim": False})))]
        + _goose_msgs(True))
    rows, cur, recs = _read("goose", p)
    assert len(rows) == 4 and {r["_q"] for r in rows} == {0}          # one row per content block
    chat = _spans(recs, "chat")[LU._sid("20261210_1:msg_2")]
    assert (chat["model"], chat["provider"], chat["tokens_in"], chat["tokens_out"], chat["cache_read"]) == \
        ("claude-sonnet-4-5", "anthropic", 900, 40, 500)
    assert (chat["end"] - chat["start"]).total_seconds() == 3
    tool = _spans(recs, "execute_tool")[LU._sid("20261210_1:t:tr1")]
    assert tool["tool_name"] == "developer__shell" and tool["target"] == {"command": "git"}
    assert _texts(recs, "prompt") == ["is the repo clean?"] and _texts(recs, "tool_output") == ["clean"]
    assert len([r for r in recs if r.kind == "turn"]) == 1
    assert _read("goose", p, cur)[0] == []
    # Goose rewrites a conversation with new row ids but the same message ids: same records
    _exec(p, "DELETE FROM messages")
    for sql, args in _goose_msgs(True):
        _exec(p, sql, args)
    assert _ids(_read("goose", p, cur)[2]) == _ids(recs)

    old = _db(tmp_path / "old.db", GOOSE_OLD_DDL, [
        ("INSERT INTO sessions (id, working_dir) VALUES (?,?)", ("20261210_1", "/w/proj"))] + _goose_msgs(False))
    rows, _, recs = _read("goose", old)
    assert len(rows) == 4 and {r["_q"] for r in rows} == {1}
    assert len(_spans(recs, "chat")) == 1 and _texts(recs, "prompt") == ["is the repo clean?"]


# ─── Zed ─────────────────────────────────────────────────────────────────────

ZED_DDL = """
CREATE TABLE threads (id TEXT PRIMARY KEY, summary TEXT NOT NULL, updated_at TEXT NOT NULL, data_type TEXT NOT NULL,
  data BLOB NOT NULL, parent_id TEXT, folder_paths TEXT, folder_paths_order TEXT, created_at TEXT);
"""
ZED_OLD_DDL = """
CREATE TABLE threads (id TEXT PRIMARY KEY, summary TEXT NOT NULL, updated_at TEXT NOT NULL, data_type TEXT NOT NULL,
  data BLOB NOT NULL);
"""
ZED_V3 = {
    "version": "0.3.0", "title": "t", "updated_at": "2026-12-10T10:05:00Z",
    "model": {"provider": "anthropic", "model": "claude-sonnet-4"},
    "initial_project_snapshot": {"worktree_snapshots": [{"worktree_path": "/w/proj",
                                                         "git_state": {"current_branch": "main"}}]},
    "request_token_usage": {"u-1": {"input_tokens": 70, "output_tokens": 9, "cache_read_input_tokens": 400}},
    "messages": [
        {"User": {"id": "u-1", "content": [{"Text": "read main.rs"},
                                           {"Mention": {"uri": {"File": {"abs_path": "/w/proj/x"}}, "content": "file body"}}]}},
        {"Agent": {"content": [{"Text": "reading"},
                               {"ToolUse": {"id": "tu-1", "name": "read_file", "raw_input": "{}",
                                            "input": {"type": "json", "value": {"path": "src/main.rs"}},
                                            "is_input_complete": True}}],
                   "tool_results": {"tu-1": {"tool_use_id": "tu-1", "tool_name": "read_file", "is_error": False,
                                             "content": [{"Text": "fn main() {}"}], "output": None}}}},
        "Resume",
    ],
}
ZED_V2 = {
    "version": "0.2.0", "summary": "old", "updated_at": "2026-12-01T09:00:00Z", "model": {"provider": "openai", "model": "gpt-4.1"},
    "request_token_usage": [{}, {"input_tokens": 11, "output_tokens": 3}],
    "messages": [{"id": 0, "role": "user", "segments": [{"type": "text", "text": "hi"}], "tool_uses": [], "tool_results": []},
                 {"id": 1, "role": "assistant", "segments": [{"type": "text", "text": "hello"}],
                  "tool_uses": [{"id": "t1", "name": "terminal", "input": {"command": "ls -la"}}],
                  "tool_results": [{"tool_use_id": "t1", "is_error": True, "content": "denied"}]}],
}


def test_zed_zstd_thread_and_legacy_json_thread(tmp_path):
    blob = zstandard.ZstdCompressor(level=3).compress(json.dumps(ZED_V3).encode())
    p = _db(tmp_path / "threads.db", ZED_DDL, [
        ("INSERT INTO threads (id, summary, updated_at, data_type, data, created_at) VALUES (?,?,?,?,?,?)",
         ("th-1", "t", "2026-12-10T10:05:00.123456789+00:00", "zstd", blob, "2026-12-10T10:00:00+00:00"))])
    rows, cur, recs = _read("zed", p)
    assert rows[0]["data"].startswith("base64:")
    turn = LU._sid("th-1:u-1")
    assert [r.ts.isoformat() for r in recs if r.kind == "turn"] == ["2026-12-10T10:00:00"]
    chat = _spans(recs, "chat")[LU._sid(f"{turn}:llm")]
    assert (chat["model"], chat["provider"], chat["tokens_in"], chat["tokens_out"], chat["cache_read"]) == \
        ("claude-sonnet-4", "anthropic", 70, 9, 400)
    tool = _spans(recs, "execute_tool")[LU._sid("th-1:t:tu-1")]
    assert tool["target"] == {"file": "src/main.rs"}
    assert _texts(recs, "prompt") == ["read main.rs"] and _texts(recs, "tool_output") == ["fn main() {}"]
    assert {(r.data.get("cwd"), r.data.get("branch")) for r in recs if r.kind == "session" and "title" not in r.data} \
        == {("/w/proj", "main")}
    assert _read("zed", p, cur)[0] == []
    _exec(p, "UPDATE threads SET updated_at = ? WHERE id = 'th-1'", ("2026-12-10T10:09:00+00:00",))
    assert _ids(_read("zed", p, cur)[2]) == _ids(recs)          # the same thread again: nothing new

    old = _db(tmp_path / "old.db", ZED_OLD_DDL, [
        ("INSERT INTO threads VALUES (?,?,?,?,?)", ("th-2", "old", "2026-12-01T09:00:00+00:00", "json",
                                                    json.dumps(ZED_V2).encode()))])
    rows, _, recs = _read("zed", old)
    assert {r["_q"] for r in rows} == {1}
    chat = next(iter(_spans(recs, "chat").values()))
    assert (chat["model"], chat["tokens_in"], chat["tokens_out"]) == ("gpt-4.1", 11, 3)
    tool = next(iter(_spans(recs, "execute_tool").values()))
    assert tool["status"] == "error" and tool["target"] == {"command": "ls"}
    assert any(r.data.get("status") == "error" for r in recs if r.kind == "span" and not r.data.get("kind"))


# ─── Open WebUI ──────────────────────────────────────────────────────────────

OWUI_DDL = """
CREATE TABLE chat (id VARCHAR NOT NULL PRIMARY KEY, user_id VARCHAR, title TEXT, chat JSON, created_at BIGINT, updated_at BIGINT,
  share_id TEXT, archived BOOLEAN, pinned BOOLEAN, meta JSON, folder_id TEXT);
CREATE INDEX ix_chat_updated_at ON chat (updated_at);
CREATE TABLE chat_message (id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, user_id TEXT, role TEXT NOT NULL, parent_id TEXT,
  content JSON, output JSON, model_id TEXT, files JSON, sources JSON, embeds JSON, done BOOLEAN, status_history JSON, error JSON,
  usage JSON, created_at BIGINT, updated_at BIGINT);
"""
OWUI_U = {"id": "m1", "parentId": None, "childrenIds": ["m2"], "role": "user", "content": "weather?", "timestamp": S0,
          "models": ["llama3.1:8b"]}
OWUI_A = {"id": "m2", "parentId": "m1", "childrenIds": [], "role": "assistant", "model": "llama3.1:8b", "timestamp": S0 + 2,
          "content": 'sunny<details type="tool_calls" done="true" id="call_w" name="get_weather" '
                     'arguments="{&quot;city&quot;: &quot;Lahore&quot;}" result="&quot;31C&quot;">x</details>',
          "usage": {"prompt_eval_count": 50, "eval_count": 12}, "done": True}


def test_open_webui_chat_blob_and_chat_message_rows_are_the_same_records(tmp_path):
    blob = {"id": "c1", "title": "t", "models": ["llama3.1:8b"], "history": {"messages": {"m1": OWUI_U, "m2": OWUI_A},
                                                                             "currentId": "m2"}}
    msg = ("INSERT INTO chat_message (id, chat_id, role, parent_id, content, output, model_id, usage, created_at, updated_at) "
           "VALUES (?,?,?,?,?,?,?,?,?,?)")
    p = _db(tmp_path / "webui.db", OWUI_DDL, [
        ("INSERT INTO chat (id, user_id, title, chat, created_at, updated_at) VALUES (?,?,?,?,?,?)",
         ("c1", "u", "t", json.dumps(blob), S0, S0 + 2)),
        (msg, ("c1-m1", "c1", "user", None, json.dumps("weather?"), None, None, None, S0, S0)),
        (msg, ("c1-m2", "c1", "assistant", "m1", json.dumps(OWUI_A["content"]), None, "llama3.1:8b",
               json.dumps({"input_tokens": 50, "output_tokens": 12}), S0 + 2, S0 + 2)),
    ])
    rows, cur, recs = _read("open-webui", p)
    # queries 0 (chat JSON) and 1 (chat_message rows); 2 and 3 are their tool items
    by_q = {q: RS.parse_open_webui([r for r in rows if r["_q"] == q], p) for q in (0, 1)}
    assert _ids(by_q[0]) == _ids(by_q[1])                         # one chat, read once whichever form holds it
    chat = _spans(recs, "chat")[LU._sid("m2")]
    assert (chat["model"], chat["tokens_in"], chat["tokens_out"]) == ("llama3.1:8b", 50, 12)
    assert _spans(recs, "execute_tool")[LU._sid("t:call_w")]["tool_name"] == "get_weather"
    assert set(_texts(recs, "reply")) == {"sunny"} and set(_texts(recs, "tool_output")) == {"31C"}
    assert _read("open-webui", p, cur)[0] == []
    # 0.13.5+: the history lives only in chat_message, tool calls in "output"
    _exec(p, "UPDATE chat_message SET output = ?, updated_at = ? WHERE id = 'c1-m2'", (json.dumps([
        {"type": "function_call", "id": "f1", "call_id": "f1", "name": "web_search", "arguments": '{"url": "https://w.example/q"}',
         "status": "completed"},
        {"type": "function_call_output", "id": "o1", "call_id": "f1", "output": [{"type": "input_text", "text": "r"}],
         "status": "completed"}]), S0 + 60))
    rows2, _, recs2 = _read("open-webui", p, cur)
    assert {r["id"] for r in rows2} == {"c1-m2"} and {r["row"] for r in rows2} == {"msg", "out"}
    assert _spans(recs2, "execute_tool")[LU._sid("t:f1")]["target"] == {"web": "w.example"}


# ─── AnythingLLM ─────────────────────────────────────────────────────────────

ALLM_DDL = """
CREATE TABLE workspaces (id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, slug TEXT NOT NULL,
  chatProvider TEXT, chatModel TEXT);
CREATE TABLE workspace_chats (id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT, workspaceId INTEGER NOT NULL, prompt TEXT NOT NULL,
  response TEXT NOT NULL, include BOOLEAN NOT NULL DEFAULT true, user_id INTEGER, thread_id INTEGER, api_session_id TEXT,
  createdAt DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, lastUpdatedAt DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  feedbackScore BOOLEAN);
"""


def test_anythingllm_chats_with_ms_and_text_dates(tmp_path):
    chat = ("INSERT INTO workspace_chats (workspaceId, prompt, response, thread_id, createdAt, lastUpdatedAt) "
            "VALUES (?,?,?,?,?,?)")
    p = _db(tmp_path / "anythingllm.db", ALLM_DDL, [
        ("INSERT INTO workspaces (name, slug, chatProvider, chatModel) VALUES (?,?,?,?)", ("Docs", "docs", "ollama", "qwen3:8b")),
        (chat, (1, "summarise", json.dumps({"text": "a summary", "sources": [], "type": "chat",
                                            "metrics": {"prompt_tokens": 800, "completion_tokens": 90, "duration": 4.5,
                                                        "model": "qwen3:14b"}}), 7, T0, T0 + 5000)),
        (chat, (1, "old one", json.dumps({"text": "old reply", "sources": [], "type": "chat"}), None,
                "2025-01-02 03:04:05", "2025-01-02 03:04:09")),
    ])
    rows, cur, recs = _read("anythingllm", p)
    assert len(rows) == 2 and {r["_q"] for r in rows} == {0}
    spans = _spans(recs, "chat")
    new = spans[LU._sid("chat:1")]
    assert (new["model"], new["provider"], new["tokens_in"], new["tokens_out"]) == ("qwen3:14b", "ollama", 800, 90)
    assert (new["end"] - new["start"]).total_seconds() == 4.5
    assert spans[LU._sid("chat:2")]["model"] == "qwen3:8b"           # no metrics: the workspace's model
    assert {r.session for r in recs if r.kind == "turn"} == {"1:7", "1:default"}
    assert sorted(_texts(recs, "prompt")) == ["old one", "summarise"]
    assert _read("anythingllm", p, cur)[0] == []


# ─── Amazon Q Developer CLI / Kiro CLI ───────────────────────────────────────

AQ_DDL = """
CREATE TABLE conversations (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE conversations_v2 (key TEXT NOT NULL, conversation_id TEXT NOT NULL, value TEXT NOT NULL, created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL, PRIMARY KEY (key, conversation_id));
"""


def _aq_state(cid, n):
    hist = [{"user": {"additional_context": "", "env_context": {}, "content": {"Prompt": {"prompt": "list files"}},
                      "timestamp": "2026-12-10T15:00:00.5+05:00", "images": None},
             "assistant": {"ToolUse": {"message_id": "am1", "content": "listing",
                                       "tool_uses": [{"id": "tu1", "name": "execute_bash", "orig_name": "execute_bash",
                                                      "args": {"command": "ls -la"}, "orig_args": {}}]}},
             "request_metadata": {"message_id": "am1", "request_start_timestamp_ms": T0 + 500,
                                  "stream_end_timestamp_ms": T0 + 3500, "model_id": "claude-sonnet-4"}},
            {"user": {"additional_context": "", "env_context": {}, "images": None, "timestamp": "2026-12-10T10:00:05Z",
                      "content": {"ToolUseResults": {"tool_use_results": [
                          {"tool_use_id": "tu1", "content": [{"Text": "a.txt"}], "status": "Success"}]}}},
             "assistant": {"Response": {"message_id": "am2", "content": "one file"}},
             "request_metadata": {"message_id": "am2", "request_start_timestamp_ms": T0 + 5000,
                                  "stream_end_timestamp_ms": T0 + 6000}}]
    return json.dumps({"conversation_id": cid, "next_message": None, "history": hist[:n], "valid_history_range": [0, n],
                       "transcript": [], "tools": {}, "model_info": {"model_id": "claude-sonnet-4", "context_window_tokens": 200000}})


def test_amazon_q_conversations_and_kiro_v2(tmp_path):
    p = _db(tmp_path / "data.sqlite3", AQ_DDL, [
        ("INSERT OR REPLACE INTO conversations VALUES (?, ?)", ("/w/proj", _aq_state("conv-1", 1)))])
    rows, cur, recs = _read("amazon-q", p)
    assert [r["row"] for r in rows] == ["entry", "use"]
    turns = [r for r in recs if r.kind == "turn"]
    assert len(turns) == 1 and turns[0].ts.isoformat() == "2026-12-10T10:00:00.500000"
    chat = _spans(recs, "chat")[LU._sid("conv-1:am1")]
    assert chat["model"] == "claude-sonnet-4" and (chat["end"] - chat["start"]).total_seconds() == 3
    assert _spans(recs, "execute_tool")[LU._sid("conv-1:t:tu1")]["target"] == {"command": "ls"}
    assert {r.data.get("cwd") for r in recs if r.kind == "session"} == {"/w/proj"}
    assert _read("amazon-q", p, cur)[0] == []
    # the conversation saved again (INSERT OR REPLACE: new rowid) with one more exchange
    _exec(p, "INSERT OR REPLACE INTO conversations VALUES (?, ?)", ("/w/proj", _aq_state("conv-1", 2)))
    rows2, _, recs2 = _read("amazon-q", p, cur)
    assert [r["row"] for r in rows2] == ["entry", "entry", "use", "result"]
    assert _ids(recs)[0] <= _ids(recs2)[0] and _ids(recs)[1] < _ids(recs2)[1]
    assert _texts(recs2, "tool_output") == ["a.txt"]

    k = _db(tmp_path / "kiro.sqlite3", AQ_DDL, [
        ("INSERT INTO conversations_v2 VALUES (?,?,?,?,?)", ("/w/k", "conv-2", _aq_state("conv-2", 2), T0, T0 + 6000))])
    rows, _, recs = _read("kiro-cli", k)
    assert {r["_q"] for r in rows} == {1, 3, 5} and len(_spans(recs, "chat")) == 2       # the v2 table's queries


def test_tuple_history_of_old_amazon_q_versions(tmp_path):
    state = json.loads(_aq_state("conv-3", 2))
    state["history"] = [[e["user"], e["assistant"]] for e in state["history"]]
    p = _db(tmp_path / "data.sqlite3", AQ_DDL, [("INSERT INTO conversations VALUES (?, ?)", ("/w", json.dumps(state)))])
    recs = _read("amazon-q", p)[2]
    assert _texts(recs, "prompt") == ["list files"] and len(_spans(recs, "execute_tool")) == 1
    assert _texts(recs, "tool_output") == ["a.txt"] and _texts(recs, "reply") == ["listing", "one file"]


# ─── chat names (titles) ─────────────────────────────────────────────────────

def _titles(recs):
    """Each session's name as the store would keep it (timeless records; the latest wins)."""
    out = {}
    for r in recs:
        if r.kind == "session" and "title" in r.data:
            assert r.ts is None
            out[r.session] = r.data["title"]
    return out


def test_ollama_chat_title_and_unnamed_chat(tmp_path):
    p = _db(tmp_path / "db.sqlite", OLLAMA_DDL, [
        ("INSERT INTO chats (id, title) VALUES (?,?)", ("c1", "Trip plan")),
        ("INSERT INTO chats (id, title) VALUES (?,?)", ("c2", "")),
        (MSG, ("c1", "user", "q", "", "m", "2026-12-10 10:00:00", "2026-12-10 10:00:00", None, None)),
        (MSG, ("c2", "user", "q", "", "m", "2026-12-10 10:00:01", "2026-12-10 10:00:01", None, None))])
    assert _titles(_read("ollama", p)[2]) == {"c1": "Trip plan"}


def test_cursor_composer_name_and_old_chat_tab_title(tmp_path):
    big = {"composerId": "cmp1", "name": "Fix build", "createdAt": 1796896800000, "pad": "x" * 60000}
    p = _db(tmp_path / "state.vscdb", CURSOR_DDL, [
        (KV, ("composerData:cmp1", json.dumps(big))),
        (KV, ("composerData:cmp2", json.dumps({"composerId": "cmp2", "createdAt": 1796896800000}))),
        ("INSERT INTO ItemTable (key, value) VALUES (?, ?)", ("workbench.panel.aichat.view.aichat.chatdata", json.dumps(
            {"tabs": [{"tabId": "tab1", "chatTitle": "Old chat", "bubbles": []}]})))])
    rows, _, recs = _read("cursor", p)
    # a composer far past the string cap: its name and time still arrive, each in its own column
    assert _titles(recs) == {"cmp1": "Fix build", "tab1": "Old chat"}


def test_opencode_title_but_not_the_untitled_placeholder(tmp_path):
    rows = _v1_rows()
    rows[0] = ("INSERT INTO session VALUES (?,?,?,?,?,?,?,?,?)",
               ("ses_1", "p", None, "s", "/w/proj", "Add tests", "1.19.6", T0, T0))
    p = _db(tmp_path / "opencode.db", OC_V1_DDL, rows)
    assert _titles(_read("opencode", p)[2]) == {"ses_1": "Add tests"}
    _exec(p, "UPDATE session SET title = 'New session - 2026-12-10T10:00:00.000Z'")
    _exec(p, "UPDATE message SET time_updated = time_updated + 99999")
    assert _titles(_read("opencode", p)[2]) == {}
    v2 = _db(tmp_path / "v2.db", OC_V2_DDL, [
        ("INSERT INTO session_v2 VALUES (?,?,?,?,?,?,?,?,?)", ("ses_2", "p", None, "s", "/w", "Refactor", "2.5.1", T0, T0)),
        ("INSERT INTO session_message VALUES (?,?,?,?,?,?,?)", ("m1", "ses_2", "user", 1, T0, T0, json.dumps({"text": "go"})))])
    assert _titles(_read("opencode", v2)[2]) == {"ses_2": "Refactor"}


def test_goose_name_over_description_and_placeholders(tmp_path):
    p = _db(tmp_path / "sessions.db", GOOSE_DDL, [
        ("INSERT INTO sessions (id, name, description, working_dir) VALUES (?,?,?,?)", ("20261210_1", "Repo check", "old", "/w")),
        ("INSERT INTO sessions (id, name, description, working_dir) VALUES (?,?,?,?)", ("20261210_2", "", "Described", "/w")),
        ("INSERT INTO sessions (id, name, description, working_dir) VALUES (?,?,?,?)", ("20261210_3", "CLI Session", "", "/w"))]
        + _goose_msgs(True) + [(sql, (f"x{i}", sid) + args[2:]) for i, (sql, args) in enumerate(_goose_msgs(True)[:1])
                               for sid in ("20261210_2", "20261210_3")])
    assert _titles(_read("goose", p)[2]) == {"20261210_1": "Repo check", "20261210_2": "Described"}
    old = _db(tmp_path / "old.db", GOOSE_OLD_DDL, [
        ("INSERT INTO sessions (id, description, working_dir) VALUES (?,?,?)", ("20261210_1", "First schema", "/w"))]
        + _goose_msgs(False))
    assert _titles(_read("goose", old)[2]) == {"20261210_1": "First schema"}


def test_zed_thread_summary_is_its_name(tmp_path):
    p = _db(tmp_path / "threads.db", ZED_OLD_DDL, [
        ("INSERT INTO threads VALUES (?,?,?,?,?)", ("th-1", "Read main", "2026-12-01T09:00:00+00:00", "json",
                                                    json.dumps(ZED_V2).encode())),
        ("INSERT INTO threads VALUES (?,?,?,?,?)", ("th-2", "New Thread", "2026-12-01T09:00:01+00:00", "json",
                                                    json.dumps(dict(ZED_V2, summary="")).encode()))])
    assert _titles(_read("zed", p)[2]) == {"th-1": "Read main"}


def test_open_webui_chat_title(tmp_path):
    blob = {"id": "c1", "history": {"messages": {"m1": OWUI_U}}}
    p = _db(tmp_path / "webui.db", OWUI_DDL, [
        ("INSERT INTO chat (id, user_id, title, chat, created_at, updated_at) VALUES (?,?,?,?,?,?)",
         ("c1", "u", "Weather in Lahore", json.dumps(blob), S0, S0 + 2)),
        ("INSERT INTO chat (id, user_id, title, chat, created_at, updated_at) VALUES (?,?,?,?,?,?)",
         ("c2", "u", "New Chat", json.dumps({"id": "c2"}), S0, S0 + 3))])
    assert _titles(_read("open-webui", p)[2]) == {"c1": "Weather in Lahore"}


def test_anythingllm_thread_name(tmp_path):
    ddl = ALLM_DDL + """
CREATE TABLE workspace_threads (id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, slug TEXT NOT NULL,
  workspace_id INTEGER NOT NULL, user_id INTEGER, createdAt DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  lastUpdatedAt DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP);
"""
    th = "INSERT INTO workspace_threads (name, slug, workspace_id, createdAt, lastUpdatedAt) VALUES (?,?,?,?,?)"
    p = _db(tmp_path / "anythingllm.db", ddl, [(th, ("Quarterly numbers", "a", 1, T0, T0)), (th, ("Thread", "b", 1, T0, T0 + 1))])
    rows, cur, recs = _read("anythingllm", p)
    assert _titles(recs) == {"1:1": "Quarterly numbers"} and {r["_q"] for r in rows} == {2}
    assert _read("anythingllm", p, cur)[0] == []


# ─── whole chats: nothing dropped, tool calls paired, sub-agents linked ──────

BIG = "y" * 40000                      # past the collectors' string cap (32 KB)


def _cut(text):
    return len(text.encode()) <= RS.TOOL_CAP


def _agents(recs, role):
    return [(r.data["text"][:20], r.data.get("agent")) for r in recs if r.kind == "text" and r.data["role"] == role]


def test_ollama_tool_result_messages_answer_their_calls_in_order(tmp_path):
    call = "INSERT INTO tool_calls (message_id, type, function_name, function_arguments) VALUES (?,?,?,?)"
    p = _db(tmp_path / "db.sqlite", OLLAMA_DDL, [
        ("INSERT INTO chats (id, title) VALUES (?,?)", ("c1", "")),
        (MSG, ("c1", "user", "search twice", "", "m", "2026-12-10 10:00:00", "2026-12-10 10:00:00", None, None)),
        (MSG, ("c1", "assistant", "", "", "m", "2026-12-10 10:00:01", "2026-12-10 10:00:01", None, None)),
        (call, (2, "function", "web_search", json.dumps({"query": "a"}))),
        (call, (2, "function", "web_fetch", json.dumps({"url": "https://example.com/" + BIG}))),
        (MSG, ("c1", "tool", "result a", "", "m", "2026-12-10 10:00:02", "2026-12-10 10:00:02", None, None)),
        (MSG, ("c1", "tool", BIG, "", "m", "2026-12-10 10:00:03", "2026-12-10 10:00:03", None, None)),
        (MSG, ("c1", "assistant", "both done", "", "m", "2026-12-10 10:00:04", "2026-12-10 10:00:04", None, None)),
        (MSG, ("c1", "system", "context was trimmed", "", "m", "2026-12-10 10:00:05", "2026-12-10 10:00:05", None, None)),
    ])
    recs = _read("ollama", p)[2]
    tools = _spans(recs, "execute_tool")
    mid = RS._k("c1", "a", "2026-12-10 10:00:01")
    assert [tools[RS._k(mid, "t", i)]["tool_name"] for i in (0, 1)] == ["web_search", "web_fetch"]
    outs = {r.data["span_id"]: r.data["text"] for r in recs if r.kind == "text" and r.data["role"] == "tool_output"}
    assert outs[RS._k(mid, "t", 0)] == "result a" and outs[RS._k(mid, "t", 1)].startswith("yyy")
    assert all(_cut(r.data["text"]) for r in recs if r.kind == "text" and r.data["role"] == "tool_input")
    assert _texts(recs, "reply") == ["both done"] and _texts(recs, "event") == ["context was trimmed"]
    assert _texts(recs, "prompt") == ["search twice"]


def test_cursor_bubble_far_past_the_string_cap_keeps_its_text_and_tool(tmp_path):
    p = _db(tmp_path / "state.vscdb", CURSOR_DDL, [
        _bubble("cmp1", "b1", type=1, text="read the log", createdAt="2026-12-10T10:00:00Z",
                context={"fileSelections": [{"text": BIG}]}),
        _bubble("cmp1", "b2", type=2, text="", createdAt="2026-12-10T10:00:02Z",
                toolFormerData={"name": "read_file", "toolCallId": "c9", "status": "completed",
                                "rawArgs": json.dumps({"target_file": "/w/app.log"}), "result": json.dumps({"contents": BIG})}),
        (KV, ("composerData:cmp2", json.dumps({"composerId": "cmp2", "createdAt": 1796896800000, "pad": BIG, "conversation": [
            {"bubbleId": "i1", "type": 1, "text": "inline question"},
            {"bubbleId": "i2", "type": 2, "text": "inline answer", "codeBlocks": [{"content": BIG}]}]}))),
    ])
    recs = _read("cursor", p)[2]
    assert sorted(_texts(recs, "prompt")) == ["inline question", "read the log"] and _texts(recs, "reply") == ["inline answer"]
    assert _spans(recs, "execute_tool")[RS._k("cmp1", "t", "c9")]["tool_name"] == "read_file"
    assert "/w/app.log" in _texts(recs, "tool_input")[0]
    out = _texts(recs, "tool_output")
    assert len(out) == 1 and "yyy" in out[0] and _cut(out[0])


def _child_rows():
    """ses_1 runs the task tool; it starts ses_c (a sub-agent), which reads a file."""
    task = {"type": "tool", "callID": "call_t", "tool": "task", "state": {
        "status": "completed", "input": {"description": "find tests", "prompt": "list the tests"}, "output": "3 tests",
        "metadata": {"sessionId": "ses_c"}, "time": {"start": T0 + 3000, "end": T0 + 8000}}}
    read = {"type": "tool", "callID": "call_r", "tool": "read", "state": {
        "status": "completed", "input": {"filePath": "/w/proj/t.py"}, "output": BIG, "time": {"start": T0 + 4500, "end": T0 + 5000}}}
    msg = "INSERT INTO message VALUES (?,?,?,?,?)"
    part = "INSERT INTO part VALUES (?,?,?,?,?,?)"
    return [
        ("INSERT INTO session VALUES (?,?,?,?,?,?,?,?,?)", ("ses_c", "p", "ses_1", "c", "/w/proj", "Find tests", "1.19.6", T0, T0)),
        (msg, ("msg_cu", "ses_c", T0 + 4000, T0 + 4000, json.dumps({"role": "user", "time": {"created": T0 + 4000}}))),
        (msg, ("msg_ca", "ses_c", T0 + 4100, T0 + 6000, json.dumps(
            {"role": "assistant", "parentID": "msg_cu", "modelID": "m", "providerID": "x", "time": {"created": T0 + 4100}}))),
        (part, ("prt_cu", "msg_cu", "ses_c", T0 + 4000, T0 + 4000, json.dumps({"type": "text", "text": "list the tests"}))),
        (part, ("prt_cr", "msg_ca", "ses_c", T0 + 4500, T0 + 5000, json.dumps(read))),
        (part, ("prt_ca", "msg_ca", "ses_c", T0 + 5500, T0 + 5500, json.dumps({"type": "text", "text": "found 3"}))),
        (part, ("prt_t", "msg_a1", "ses_1", T0 + 3000, T0 + 8000, json.dumps(task))),
        (part, ("prt_s", "msg_u1", "ses_1", T0, T0, json.dumps(
            {"type": "text", "text": "Called the Read tool", "synthetic": True}))),
    ]


def test_opencode_sub_agent_session_is_shown_in_the_session_that_started_it(tmp_path):
    p = _db(tmp_path / "opencode.db", OC_V1_DDL, _v1_rows() + _child_rows())
    recs = _read("opencode", p)[2]
    assert {r.session for r in recs} == {"ses_1"}                     # the child's lines are filed in its parent
    assert {r.turn for r in recs if r.kind == "turn"} == {LU._sid("ses_1:msg_u1")}   # no turn of its own
    assert _titles(recs) == {"ses_1": "t"}                             # nor renames it
    assert ("list the tests", "ses_c") in _agents(recs, "prompt")     # the task it was given, as the sub-agent's
    assert ("found 3", "ses_c") in _agents(recs, "reply") and ("done", None) in _agents(recs, "reply")
    outs = {r.data["span_id"]: r.data for r in recs if r.kind == "text" and r.data["role"] == "tool_output"}
    assert outs[LU._sid("ses_1:t:call_t")]["agent"] == "@ses_c"       # the call that started it points at it
    read = outs[LU._sid("ses_c:t:call_r")]
    assert read["agent"] == "ses_c" and _cut(read["text"]) and read["text"].startswith("yyy")
    assert _texts(recs, "event") == ["Called the Read tool"]           # text OpenCode added: not the person's
    assert {r.turn for r in recs if r.kind == "text" and r.data.get("agent") == "ses_c"} == {None}


def test_opencode_schema_without_parent_id_still_reads(tmp_path):
    ddl = OC_V1_DDL.replace("parent_id TEXT, ", "")
    rows = _v1_rows()
    rows[0] = ("INSERT INTO session VALUES (?,?,?,?,?,?,?,?)", ("ses_1", "p", "s", "/w/proj", "t", "1.19.6", T0, T0))
    rows, _, recs = _read("opencode", _db(tmp_path / "opencode.db", ddl, rows))
    assert {r["_q"] for r in rows} == {5, 6}
    _check_v1(recs)


def test_opencode_v2_inline_content_past_the_string_cap(tmp_path):
    asst = {"model": {"id": "gpt-5", "providerID": "openai"}, "time": {"created": T0 + 1000, "completed": T0 + 4000},
            "content": [{"type": "text", "text": "looking"},
                        {"type": "tool", "id": "call_b", "name": "bash", "state": {
                            "status": "completed", "input": {"command": "cat big.log"}, "content": BIG}}]}
    p = _db(tmp_path / "opencode.db", OC_V2_DDL, [
        ("INSERT INTO session_v2 VALUES (?,?,?,?,?,?,?,?,?)", ("ses_2", "p", None, "s", "/w", None, "2.5.1", T0, T0)),
        ("INSERT INTO session_message VALUES (?,?,?,?,?,?,?)", ("m1", "ses_2", "user", 1, T0, T0, json.dumps({"text": "go"}))),
        ("INSERT INTO session_message VALUES (?,?,?,?,?,?,?)", ("m2", "ses_2", "assistant", 2, T0 + 1000, T0 + 4000,
                                                                json.dumps(asst)))])
    recs = _read("opencode", p)[2]
    assert _texts(recs, "prompt") == ["go"] and _texts(recs, "reply") == ["looking"]
    assert _spans(recs, "execute_tool")[LU._sid("ses_2:t:call_b")]["target"] == {"command": "cat"}
    assert _cut(_texts(recs, "tool_output")[0])


def test_goose_long_tool_output_and_messages_goose_wrote_for_the_user(tmp_path):
    msgs = _goose_msgs(True)
    resp = [{"type": "toolResponse", "id": "tr1", "toolResult": {"status": "success", "value": {
        "content": [{"type": "text", "text": BIG}], "isError": False}}}]
    msgs[2] = (msgs[2][0], ("msg_3", "20261210_1", "user", json.dumps(resp), S0 + 5, json.dumps({"userVisible": False})))
    msgs.append((msgs[0][0], ("msg_4", "20261210_1", "user", json.dumps([{"type": "text", "text": "summary so far"}]),
                              S0 + 6, json.dumps({"userVisible": False, "agentVisible": True}))))
    p = _db(tmp_path / "sessions.db", GOOSE_DDL, [
        ("INSERT INTO sessions (id, working_dir) VALUES (?,?)", ("20261210_1", "/w"))] + msgs)
    recs = _read("goose", p)[2]
    out = _texts(recs, "tool_output")
    assert len(out) == 1 and out[0].startswith("yyy") and _cut(out[0])
    assert _texts(recs, "prompt") == ["is the repo clean?"] and _texts(recs, "event") == ["summary so far"]
    assert _texts(recs, "reply") == ["checking"] and len([r for r in recs if r.kind == "turn"]) == 1


def test_open_webui_chat_far_past_the_string_cap_is_read_whole(tmp_path):
    msgs = {"m1": OWUI_U}
    for i in range(2, 8):                                            # six long replies, each its own row
        msgs[f"m{i}"] = dict(OWUI_A, id=f"m{i}", content=f"reply {i} " + "z" * 9000, timestamp=S0 + i)
    msgs["m8"] = dict(OWUI_A, id="m8", content="tools", timestamp=S0 + 9, output=[
        {"type": "function_call", "call_id": "f2", "name": "web_search", "arguments": json.dumps({"q": "x"})},
        {"type": "function_call_output", "call_id": "f2", "output": [{"type": "input_text", "text": BIG}]}])
    p = _db(tmp_path / "webui.db", OWUI_DDL, [
        ("INSERT INTO chat (id, user_id, title, chat, created_at, updated_at) VALUES (?,?,?,?,?,?)",
         ("c1", "u", "t", json.dumps({"history": {"messages": msgs}}), S0, S0 + 9))])
    rows, cur, recs = _read("open-webui", p)
    assert len(json.dumps({"history": {"messages": msgs}})) > LU.STRING_CAP_TEXT
    assert sorted(t.split(" ")[1] for t in _texts(recs, "reply") if t.startswith("reply")) == [str(i) for i in range(2, 8)]
    assert _spans(recs, "execute_tool")[LU._sid("t:f2")]["tool_name"] == "web_search"
    assert _cut(_texts(recs, "tool_output")[0])
    assert _read("open-webui", p, cur)[0] == []


def test_anythingllm_reply_with_long_sources_is_kept(tmp_path):
    chat = "INSERT INTO workspace_chats (workspaceId, prompt, response, createdAt, lastUpdatedAt) VALUES (?,?,?,?,?)"
    p = _db(tmp_path / "anythingllm.db", ALLM_DDL, [
        (chat, (1, "what does the doc say", json.dumps({"text": "it says x", "sources": [{"text": BIG}], "type": "chat",
                                                        "metrics": {"completion_tokens": 9}}), T0, T0 + 1000))])
    recs = _read("anythingllm", p)[2]
    assert _texts(recs, "reply") == ["it says x"] and _spans(recs, "chat")[LU._sid("chat:1")]["tokens_out"] == 9


def test_amazon_q_conversation_far_past_the_string_cap_is_read_whole(tmp_path):
    state = json.loads(_aq_state("conv-9", 2))
    first, second = state["history"]
    state["history"] = []
    for i in range(30):                                              # thirty exchanges with long tool results
        u = json.loads(json.dumps(first))
        u["user"]["timestamp"] = f"2026-12-10T10:{i:02d}:00Z"
        u["request_metadata"]["message_id"] = f"am{i}"
        u["assistant"]["ToolUse"]["tool_uses"][0]["id"] = f"tu{i}"
        res = json.loads(json.dumps(second))
        res["user"]["timestamp"] = f"2026-12-10T10:{i:02d}:30Z"
        res["user"]["content"]["ToolUseResults"]["tool_use_results"][0].update(tool_use_id=f"tu{i}", content=[{"Text": "r" * 3000}])
        res["request_metadata"]["message_id"] = f"ar{i}"
        state["history"] += [u, res]
    p = _db(tmp_path / "data.sqlite3", AQ_DDL, [("INSERT INTO conversations VALUES (?, ?)", ("/w", json.dumps(state)))])
    recs = _read("amazon-q", p)[2]
    assert len(json.dumps(state)) > LU.STRING_CAP_TEXT
    assert len(_texts(recs, "prompt")) == 30 and len(_spans(recs, "execute_tool")) == 30
    assert len(_texts(recs, "tool_output")) == 30 and len(_texts(recs, "reply")) == 60
