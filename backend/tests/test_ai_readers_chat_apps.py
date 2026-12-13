"""readers_chat_apps: Open Interpreter, Msty, Cherry Studio and Warp. Every fixture is a tiny synthetic file or
database shaped like the app's own format, read through the shared collector code (whole_lines / sqlite_rows + slim)
exactly as the agent and the agentless scan send it. Nothing here reads a real user's files."""
import json
import os
import sqlite3

os.environ.setdefault("SESSION_SECRET", "test-readers-chat-apps")

import pytest  # noqa: E402

from grc.modules.ai_observability import local_usage as LU  # noqa: E402
from grc.modules.ai_observability import readers_chat_apps as RC  # noqa: E402

T0 = 1796896800000      # 2026-12-10T10:00:00Z in ms


def _db(path, ddl, rows=()):
    con = sqlite3.connect(path)
    con.executescript(ddl)
    for sql, args in rows:
        con.execute(sql, args)
    con.commit()
    con.close()
    return str(path)


def _read(key, path, cap=LU.STRING_CAP_TEXT):
    src = RC.SOURCES[key]
    spec = LU._source_spec(key, src)
    rows, nxt = LU.sqlite_rows(path, spec, {})
    rows = json.loads(json.dumps([LU.slim(r, src, cap) for r in rows]))     # as sent over the wire
    return rows, nxt, RC.PARSERS[src["format"]](rows, path)


def _k(recs, rk, **m):
    return [r for r in recs if r.kind == rk and all(r.data.get(a) == b for a, b in m.items())]


def _texts(recs, role):
    return [r.data["text"] for r in recs if r.kind == "text" and r.data["role"] == role]


def _titles(recs):
    """Each session's name as the store would keep it (timeless records; the latest wins)."""
    out = {}
    for r in recs:
        if r.kind == "session" and "title" in r.data:
            assert r.ts is None
            out[r.session] = r.data["title"]
    return out


# ─── registry ────────────────────────────────────────────────────────────────

def test_sources_registered_with_safe_queries_and_no_clash():
    from grc.modules.ai_observability import readers_files, readers_sqlite
    others = set(readers_files.SOURCES) | set(readers_sqlite.SOURCES) | {"claude-code", "codex"}
    assert not set(RC.SOURCES) & others
    for k, v in RC.SOURCES.items():
        assert LU.USAGE_SOURCES[k] is v and LU.PARSERS[v["format"]] is RC.PARSERS[v["format"]]
        assert v["kind"] in ("json", "sqlite") and all("**" not in g for g in v["globs"])
        assert all(LU.safe_query(q) for q in v.get("queries", []))


@pytest.mark.parametrize("key,rel", [
    ("open-interpreter", "AppData/Local/open-interpreter/open-interpreter/conversations/hi__December_10_2026_10-00-00.json"),
    ("open-interpreter", "Library/Application Support/open-interpreter/conversations/a.json"),
    ("open-interpreter", ".config/Open Interpreter/conversations/a.json"),
    ("msty", "AppData/Roaming/Msty/msty.db"),
    ("msty", ".config/MstyStudio/data/workspaces/default/msty.cloud.db"),
    ("msty", "Library/Application Support/MstyStudio/File System/000/t/00/00000000"),
    ("cherry-studio", "AppData/Roaming/CherryStudio/Data/cherrystudio.sqlite"),
    ("cherry-studio", "Library/Application Support/CherryStudio/Data/cherrystudio.sqlite"),
    ("warp", "Library/Group Containers/2BBY89MBSN.dev.warp/Library/Application Support/dev.warp.Warp-Stable/warp.sqlite"),
    ("warp", ".local/state/warp-terminal-preview/warp.sqlite"),
    ("warp", "AppData/Local/warp/Warp/data/tui/warp.sqlite"),
])
def test_globs_match_each_os(key, rel):
    assert LU.match(rel, LU.all_globs(RC.SOURCES[key]["globs"]))


# ─── Open Interpreter ────────────────────────────────────────────────────────

OI = [{"role": "user", "type": "message", "content": "list files"},
      {"role": "assistant", "type": "message", "content": "Sure."},
      {"role": "assistant", "type": "code", "format": "shell", "content": "git status"},
      {"role": "computer", "type": "console", "format": "active_line", "content": "1"},
      {"role": "computer", "type": "console", "format": "output", "content": "clean"},
      {"role": "user", "type": "message", "content": "thanks"}]


def test_open_interpreter_whole_file():
    src = RC.SOURCES["open-interpreter"]
    lines = LU.whole_lines(json.dumps(OI).encode(), src, LU.STRING_CAP_TEXT)
    head = LU.header_line(0, T0 / 1000, {})
    path = "/h/.config/open-interpreter/conversations/list_files__December_10_2026_10-00-00.json"
    recs = RC.parse_open_interpreter([head] + lines, path)
    assert {r.session for r in recs} == {"list_files__December_10_2026_10-00-00"}
    assert [r.turn for r in _k(recs, "turn")] == ["m0", "m5"]
    assert _texts(recs, "prompt") == ["list files", "thanks"] and _texts(recs, "reply") == ["Sure."]
    tool = _k(recs, "span", kind="execute_tool")[0]
    assert tool.turn == "m0" and tool.data["target"] == {"command": "git"} and "end" not in tool.data
    assert _texts(recs, "tool_output") == ["clean"]                    # active_line markers left out
    assert all(r.ts == LU._ts("2026-12-10T10:00:00Z") for r in recs)


def test_open_interpreter_legacy_messages_and_no_time():
    old = [{"role": "user", "message": "plot it"},
           {"role": "assistant", "message": "ok", "language": "python", "code": "print(1)", "output": "1"}]
    recs = RC.parse_open_interpreter([LU.header_line(0, T0 / 1000, {})] + old, "/h/c/conversations/x.json")
    assert _texts(recs, "reply") == ["ok"] and _texts(recs, "tool_output") == ["1"]
    assert _k(recs, "span", kind="execute_tool")[0].data["name"] == "run python"
    assert RC.parse_open_interpreter(old, "/h/c/conversations/x.json") == []      # no mtime: nothing guessed


# ─── Msty ────────────────────────────────────────────────────────────────────

MSTY_V1 = """
CREATE TABLE chat_sessions (id text PRIMARY KEY, title text NOT NULL, created_at text DEFAULT CURRENT_TIMESTAMP NOT NULL);
CREATE TABLE chats (id text PRIMARY KEY, title text NOT NULL, model_vendor text NOT NULL, model_name text NOT NULL,
  config text, created_at text DEFAULT CURRENT_TIMESTAMP NOT NULL, chat_session_id text NOT NULL);
CREATE TABLE chat_messages (id text PRIMARY KEY, chat_id text NOT NULL, text text, role text NOT NULL, parent_id text,
  model_name text, created_at text DEFAULT CURRENT_TIMESTAMP NOT NULL, prompt_response_metrics text);
INSERT INTO chat_sessions VALUES ('s1', 'demo', '2026-12-10 10:00:00');
INSERT INTO chats VALUES ('c1', 'demo', 'openai', 'KEY01::gpt-x', NULL, '2026-12-10 10:00:00', 's1');
"""
MSG1 = "INSERT INTO chat_messages (id, chat_id, text, role, model_name, created_at, prompt_response_metrics) VALUES (?,?,?,?,?,?,?)"


def test_msty_v1_turn_reply_tokens(tmp_path):
    metrics = {"current": {"model": "KEY01::gpt-x", "prompt_eval_count": 40, "eval_count": 7, "time_to_first_token": 300,
                           "created_at": "2026-12-10T10:00:04Z"}}
    p = _db(tmp_path / "msty.db", MSTY_V1, [
        (MSG1, ("u1", "c1", "hello", "user", "KEY01::gpt-x", "2026-12-10 10:00:01", None)),
        (MSG1, ("a1", "c1", "hi there", "ai", "KEY01::gpt-x", "2026-12-10 10:00:02", json.dumps(metrics))),
        (MSG1, ("u2", "c1", "again", "user", "KEY01::gpt-x", "2026-12-10 10:01:00", None))])
    rows, nxt, recs = _read("msty", p)
    assert len(rows) == 4 and nxt == {"0": 3, "5": 3}           # Studio / old-schema queries skipped on this schema
    assert _titles(recs) == {"s1": "demo"}                      # chat_sessions.title, with the newest message
    assert {r.session for r in recs} == {"s1"} and len(_k(recs, "turn")) == 2
    chat = _k(recs, "span", kind="chat")[0]
    assert chat.turn == _k(recs, "turn")[0].turn
    assert (chat.data["model"], chat.data["provider"], chat.data["tokens_in"], chat.data["tokens_out"]) == ("gpt-x", "openai", 40, 7)
    assert (chat.data["end"] - chat.data["start"]).total_seconds() == 2
    assert _k(recs, "end")[0].data["first_token_ms"] == 300 and _texts(recs, "reply") == ["hi there"]


def test_msty_v1_without_metrics_column(tmp_path):
    p = _db(tmp_path / "msty.db", MSTY_V1.replace(", prompt_response_metrics text", ""), [
        ("INSERT INTO chat_messages (id, chat_id, text, role, created_at) VALUES (?,?,?,?,?)",
         ("u1", "c1", "hello", "user", "2026-12-10 10:00:01")),
        ("INSERT INTO chat_messages (id, chat_id, text, role, created_at) VALUES (?,?,?,?,?)",
         ("a1", "c1", "hi", "ai", "2026-12-10 10:00:02"))])
    rows, nxt, recs = _read("msty", p)
    assert list(nxt) == ["1", "5"] and _texts(recs, "prompt") == ["hello"] and _texts(recs, "reply") == ["hi"]


MSTY_STUDIO = """
CREATE TABLE conversationTexts (id text PRIMARY KEY, title text NOT NULL, projectId text NOT NULL, createdAt text);
CREATE TABLE conversationTextChatSplits (id text PRIMARY KEY, conversationId text NOT NULL, modelInfo text, createdAt text);
CREATE TABLE conversationTextMessages (id text PRIMARY KEY, content text, role text NOT NULL, chatSplitId text NOT NULL,
  modelInfo text, completionTokensUsage text, createdAt text NOT NULL, updatedAt TEXT);
CREATE TABLE insightsLanguageModelUsage (id text PRIMARY KEY, providerId text NOT NULL, providerType text NOT NULL,
  modelId text NOT NULL, promptTokens integer NOT NULL, completionTokens integer NOT NULL, totalTokens integer NOT NULL,
  timeToFirstResponseInSec real NOT NULL, totalTimeInSec real NOT NULL, chatSplitId text, conversationId text,
  createdAt text NOT NULL);
INSERT INTO conversationTexts VALUES ('conv1', 't', 'p', '2026-12-10 10:00:00');
INSERT INTO conversationTextChatSplits VALUES ('sp1', 'conv1', '{"modelId": "llama-x"}', '2026-12-10 10:00:00');
INSERT INTO conversationTextMessages VALUES ('m1', 'question', 'user', 'sp1', NULL, NULL, '2026-12-10 10:00:01', NULL);
INSERT INTO conversationTextMessages VALUES ('m2', 'answer', 'assistant', 'sp1', NULL, NULL, '2026-12-10 10:00:03',
  '2026-12-10 10:00:05');
INSERT INTO insightsLanguageModelUsage VALUES ('i1', 'prov1', 'ollama', 'llama-x', 50, 9, 59, 0.4, 2.0, 'sp1', 'conv1',
  '2026-12-10 10:00:05');
"""


def test_msty_studio_messages_and_usage(tmp_path):
    p = _db(tmp_path / "msty.cloud.db", MSTY_STUDIO)
    rows, nxt, recs = _read("msty", p)
    assert sorted(nxt) == ["2", "4", "6"] and _titles(recs) == {"conv1": "t"}
    turn = _k(recs, "turn")[0]
    assert turn.session == "conv1" and turn.data["model"] == "llama-x" and _texts(recs, "prompt") == ["question"]
    reply = [r for r in recs if r.kind == "text" and r.data["role"] == "reply"][0]
    assert reply.turn == turn.turn and reply.data["text"] == "answer"
    chat = _k(recs, "span", kind="chat")[0]
    assert chat.turn is None and (chat.data["provider"], chat.data["tokens_in"], chat.data["tokens_out"]) == ("ollama", 50, 9)
    assert (chat.data["end"] - chat.data["start"]).total_seconds() == 2


# ─── Cherry Studio ───────────────────────────────────────────────────────────

CHERRY = """
CREATE TABLE message (id text PRIMARY KEY, parent_id text, topic_id text NOT NULL, role text NOT NULL, data text NOT NULL,
  searchable_text text NOT NULL DEFAULT '', status text NOT NULL, siblings_group_id integer NOT NULL DEFAULT 0, model_id text,
  message_snapshot text, stats text, compaction_summary text, fts_rowid integer, created_at integer NOT NULL,
  updated_at integer NOT NULL, deleted_at integer);
"""
CS_MSG = ("INSERT INTO message (id, parent_id, topic_id, role, data, status, model_id, stats, fts_rowid, created_at, "
          "updated_at, deleted_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)")


def test_cherry_studio_topic_messages_tools_and_tokens(tmp_path):
    user = {"parts": [{"type": "text", "text": "fetch the page"}]}
    asst = {"parts": [{"type": "reasoning", "text": "hidden"}, {"type": "text", "text": "Here it is."},
                      {"type": "tool-web_fetch", "toolCallId": "call1", "state": "output-available",
                       "input": {"url": "https://example.org/x"}, "output": {"status": 200}},
                      {"type": "dynamic-tool", "toolName": "mcp__fs__read", "toolCallId": "call2", "state": "output-error",
                       "input": {"path": "/etc/hosts"}, "errorText": "denied"}]}
    stats = {"inputTokens": 120, "outputTokens": 30, "inputTokenDetails": {"cacheReadTokens": 100},
             "timeFirstTokenMs": 250, "runtimeTiming": {"startedAt": T0 + 1000, "completedAt": T0 + 4000, "spans": []}}
    p = _db(tmp_path / "cherrystudio.sqlite", CHERRY, [
        (CS_MSG, ("root", None, "top1", "root", "{}", "success", None, None, 1, T0, T0, None)),
        (CS_MSG, ("u1", "root", "top1", "user", json.dumps(user), "success", None, None, 2, T0, T0, None)),
        (CS_MSG, ("a1", "u1", "top1", "assistant", json.dumps(asst), "success", "openai::gpt-x", json.dumps(stats), 3,
                  T0 + 1000, T0 + 4000, None)),
        (CS_MSG, ("u9", "root", "top1", "user", json.dumps(user), "success", None, None, 4, T0, T0, T0 + 9000))])
    rows, nxt, recs = _read("cherry-studio", p)
    assert sorted(nxt) == ["0", "1"]                             # agent_session_message absent: those queries skipped
    assert [r.turn for r in _k(recs, "turn")] == [RC._k("m", "u1")]          # root and the deleted message left out
    assert _texts(recs, "prompt") == ["fetch the page"] and _texts(recs, "reply") == ["Here it is."]
    assert _texts(recs, "thinking") == ["hidden"]                    # the reasoning part, shown apart
    chat = _k(recs, "span", kind="chat")[0]
    assert chat.turn == RC._k("m", "u1")
    assert (chat.data["model"], chat.data["provider"], chat.data["tokens_in"], chat.data["cache_read"],
            chat.data["tokens_out"]) == ("gpt-x", "openai", 20, 100, 30)
    assert (chat.data["end"] - chat.data["start"]).total_seconds() == 3 and _k(recs, "end")[0].data["first_token_ms"] == 250
    tools = {r.data["name"]: r.data for r in _k(recs, "span", kind="execute_tool")}
    assert tools["web_fetch"]["target"] == {"web": "example.org"} and tools["web_fetch"]["parent_span_id"] == chat.data["span_id"]
    assert tools["mcp__fs__read"]["target"] == {"mcp": "fs", "file": "/etc/hosts"}
    assert [r.data["status"] for r in recs if r.kind == "span" and "kind" not in r.data] == [None, "error"]
    assert _texts(recs, "tool_output") == ['{\n "status": 200\n}', "denied"]


def test_cherry_studio_agent_session_messages(tmp_path):
    ddl = CHERRY.replace("TABLE message", "TABLE agent_session_message").replace("topic_id", "session_id") \
        .replace(", deleted_at integer", "")
    p = _db(tmp_path / "cherrystudio.sqlite", ddl, [
        ("INSERT INTO agent_session_message (id, parent_id, session_id, role, data, status, created_at, updated_at) "
         "VALUES (?,?,?,?,?,?,?,?)", ("u1", "root", "as1", "user", json.dumps({"parts": [{"type": "text", "text": "go"}]}),
                                      "success", T0, T0))])
    rows, nxt, recs = _read("cherry-studio", p)
    assert {r.session for r in recs} == {"as1"} and _texts(recs, "prompt") == ["go"]


# ─── Warp ────────────────────────────────────────────────────────────────────

def _vi(n):
    out = b""
    while True:
        b, n = n & 0x7F, n >> 7
        out += bytes([b | (0x80 if n else 0)])
        if not n:
            return out


def _f(no, v):
    if isinstance(v, int):
        return _vi(no << 3) + _vi(v)
    v = v.encode() if isinstance(v, str) else v
    return _vi(no << 3 | 2) + _vi(len(v)) + v


def _ts(sec):
    return _f(1, sec)


def _msg(mid, rid, sec, kind, payload):
    return _f(1, mid) + _f(13, rid) + _f(14, _ts(sec)) + _f(kind, payload)


S0 = T0 // 1000


def _warp_task(output="clean"):
    usage = _f(1, _f(1, 1200) + _f(2, 80) + _f(3, 900))                     # InferenceUsage.token_count
    charged = _f(1, _f(1, "claude-x") + _f(2, usage))                       # direct_api map entry
    charges = _f(1, _f(1, "primary_agent") + _f(2, charged))                # usage_by_category map entry
    timing = _f(1, _f(1, _ts(S0 + 1)) + _f(2, _ts(S0 + 6)))
    msgs = [_msg("q1", "r1", S0, 2, _f(1, "list files")),                  # user query: the turn is ai_queries'
            _msg("mu", "r1", S0 + 1, 25, _f(1, "claude-x") + _f(2, "Claude X")),
            _msg("o1", "r1", S0 + 2, 3, _f(1, "Running it.")),
            _msg("t1", "r1", S0 + 3, 4, _f(1, "call1") + _f(2, _f(1, "git status"))),
            _msg("t2", "r1", S0 + 5, 5, _f(1, "call1") + _f(2, _f(3, "git status") + _f(5, _f(1, output) + _f(2, 1)))),
            _msg("t3", "r1", S0 + 5, 4, _f(1, "call2") + _f(12, _f(1, "search") + _f(3, "docs"))),
            _msg("md", "r1", S0 + 6, 30, _f(1, timing) + _f(2, charges) + _f(4, 1))]
    return _f(1, "task1") + b"".join(_f(5, m) for m in msgs)


WARP_DDL = """
CREATE TABLE ai_queries (id INTEGER PRIMARY KEY NOT NULL, exchange_id TEXT NOT NULL, conversation_id TEXT NOT NULL,
  start_ts DATETIME NOT NULL, input TEXT NOT NULL, working_directory TEXT, output_status TEXT NOT NULL,
  model_id TEXT NOT NULL DEFAULT '', planning_model_id TEXT NOT NULL DEFAULT '', coding_model_id TEXT NOT NULL DEFAULT '');
CREATE TABLE agent_conversations (id INTEGER PRIMARY KEY NOT NULL, conversation_id TEXT NOT NULL,
  conversation_data TEXT NOT NULL, last_modified_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, summary TEXT);
CREATE TABLE agent_tasks (id INTEGER PRIMARY KEY NOT NULL, conversation_id TEXT NOT NULL, task_id TEXT NOT NULL,
  task BLOB NOT NULL, last_modified_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP);
"""


def _warp_db(path, task):
    q = [{"Query": {"text": "list files", "context": [{"Directory": {"pwd": "/w/p"}}], "referenced_attachments": {}}}]
    return _db(path, WARP_DDL, [
        ("INSERT INTO ai_queries (exchange_id, conversation_id, start_ts, input, working_directory, output_status, model_id) "
         "VALUES (?,?,?,?,?,?,?)", ("ex1", "conv1", "2026-12-10 10:00:00.250", json.dumps(q), "/w/p", '"Completed"', "auto")),
        ("INSERT INTO agent_tasks (conversation_id, task_id, task, last_modified_at) VALUES (?,?,?,?)",
         ("conv1", "task1", task, "2026-12-10 10:00:07"))])


def test_warp_prompts_replies_tools_and_charges(tmp_path):
    rows, nxt, recs = _read("warp", _warp_db(tmp_path / "warp.sqlite", _warp_task()))
    assert sorted(nxt) == ["0", "1"]
    turn = _k(recs, "turn")[0]
    assert (turn.session, turn.turn, turn.data["model"]) == ("conv1", RC._k("conv1", "ex1"), "auto")
    assert abs((turn.ts - LU._ts("2026-12-10T10:00:00.250Z")).total_seconds()) < 0.002   # julianday ms rounding
    assert _texts(recs, "prompt") == ["list files"]
    assert _k(recs, "session")[0].data == {"cwd": "/w/p"}
    chat = _k(recs, "span", kind="chat")[0].data
    assert (chat["model"], chat["tokens_in"], chat["tokens_out"], chat["cache_read"]) == ("claude-x", 1200, 80, 900)
    assert (chat["end"] - chat["start"]).total_seconds() == 5 and chat["status"] is None
    assert _texts(recs, "reply") == ["Running it."]
    tools = {r.data["name"]: r.data for r in _k(recs, "span", kind="execute_tool")}
    assert tools["run_shell_command"]["target"] == {"command": "git"} and tools["mcp__docs__search"]["target"] == {"mcp": "docs"}
    assert _texts(recs, "tool_output") == ["clean"]
    assert [r.data["status"] for r in recs if r.kind == "span" and "kind" not in r.data] == ["error"]    # exit code 1
    assert all(r.turn is None for r in recs if r.kind == "span")          # joined to the prompt's turn by time


def test_warp_large_task_read_in_slices_and_cut_without_text(tmp_path):
    big = "x" * 70000
    p = _warp_db(tmp_path / "warp.sqlite", _warp_task(big))
    rows, _, recs = _read("warp", p)
    assert len([r for r in rows if "chunk" in r]) == 3                     # 3 slices of 24,000 bytes
    assert _texts(recs, "tool_output") == [big] and _k(recs, "span", kind="chat")
    rows, _, recs = _read("warp", p, cap=LU.STRING_CAP_NO_TEXT)            # slices cut: prompts and model only
    assert _k(recs, "turn") and not _k(recs, "span", kind="chat") and not _texts(recs, "reply")


def test_protobuf_reader_stops_at_a_cut():
    whole = _f(1, "a") + _f(5, _f(1, "m1")) + _f(5, _f(1, "m2"))
    assert len(RC._pb(whole)[5]) == 2
    assert len(RC._pb(whole[:-2])[5]) == 1 and RC._pb(b"\xff\xff") == {}


# ─── chat names (titles) ─────────────────────────────────────────────────────

def test_msty_title_sent_again_with_the_next_message(tmp_path):
    p = _db(tmp_path / "msty.db", MSTY_V1, [(MSG1, ("u1", "c1", "hello", "user", "m", "2026-12-10 10:00:01", None))])
    spec = LU._source_spec("msty", RC.SOURCES["msty"])
    rows, nxt = LU.sqlite_rows(p, spec, {})
    assert _titles(RC.parse_msty(rows, p)) == {"s1": "demo"}
    con = sqlite3.connect(p)
    con.execute("UPDATE chat_sessions SET title = 'Greeting'")       # a rename alone sends nothing new...
    con.commit()
    con.close()
    assert [r for r in LU.sqlite_rows(p, spec, nxt)[0] if r.get("src") == "title"] == []
    _db(p, "", [(MSG1, ("a1", "c1", "hi", "ai", "m", "2026-12-10 10:00:02", None))])   # ...the next message does
    assert _titles(RC.parse_msty(LU.sqlite_rows(p, spec, nxt)[0], p)) == {"s1": "Greeting"}


CHERRY_NAMES = """
CREATE TABLE topic (id text PRIMARY KEY, name text NOT NULL DEFAULT '', is_name_manually_edited integer DEFAULT 0);
CREATE TABLE agent_session (id text PRIMARY KEY, name text NOT NULL, description text);
CREATE TABLE agent_session_message (id text PRIMARY KEY, parent_id text, session_id text NOT NULL, role text NOT NULL,
  data text NOT NULL, status text NOT NULL DEFAULT 'success', model_id text, message_snapshot text, stats text,
  fts_rowid integer, created_at integer NOT NULL, updated_at integer NOT NULL);
INSERT INTO topic VALUES ('top1', 'Fetch a page', 1);
INSERT INTO topic VALUES ('top2', '', 0);
INSERT INTO agent_session VALUES ('as1', 'Refactor task', NULL);
"""


def test_cherry_studio_topic_and_agent_session_names(tmp_path):
    msg = {"parts": [{"type": "text", "text": "go"}]}
    p = _db(tmp_path / "cherrystudio.sqlite", CHERRY + CHERRY_NAMES, [
        (CS_MSG, ("u1", None, "top1", "user", json.dumps(msg), "success", None, None, 1, T0, T0, None)),
        (CS_MSG, ("u2", None, "top2", "user", json.dumps(msg), "success", None, None, 2, T0, T0, None)),
        ("INSERT INTO agent_session_message (id, session_id, role, data, created_at, updated_at) VALUES (?,?,?,?,?,?)",
         ("u3", "as1", "user", json.dumps(msg), T0, T0))])
    assert _titles(_read("cherry-studio", p)[2]) == {"top1": "Fetch a page", "as1": "Refactor task"}


def test_warp_root_task_description_names_the_conversation(tmp_path):
    named = _f(1, "task1") + _f(2, "List the repo files") + _warp_task()[len(_f(1, "task1")):]
    assert _titles(_read("warp", _warp_db(tmp_path / "a.sqlite", named))[2]) == {"conv1": "List the repo files"}
    child = _f(1, "task2") + _f(2, "sub-task") + _f(3, _f(1, "task1"))     # a sub-agent's task: not the chat's name
    assert _titles(_read("warp", _warp_db(tmp_path / "b.sqlite", child))[2]) == {}


# ─── whole chat: attachments, sub-agents, tool outputs ───────────────────────

def test_open_interpreter_files_and_images_sent_with_a_prompt():
    msgs = [{"role": "user", "type": "message", "content": "read this"},
            {"role": "user", "type": "file", "content": "/w/notes.txt"},
            {"role": "user", "type": "image", "format": "base64.png", "content": "iVBORw0KGgo="},
            {"role": "user", "type": "image", "format": "path", "content": "/w/shot.png"}]
    recs = RC.parse_open_interpreter([LU.header_line(0, T0 / 1000, {})] + msgs, "/h/c/conversations/x.json")
    assert [r.turn for r in _k(recs, "turn")] == ["m0"]
    assert _texts(recs, "prompt") == ["read this", "[file] /w/notes.txt", "[image]", "[image] /w/shot.png"]
    assert all(r.turn == "m0" for r in recs if r.kind == "text")


def _warp_sub_tasks():
    root = [_msg("o1", "r1", S0 + 1, 3, _f(1, "Delegating.")),
            _msg("t1", "r1", S0 + 2, 4, _f(1, "callS") + _f(19, _f(1, "task2") + _f(2, "find the TODOs"))),
            _msg("t2", "r1", S0 + 9, 5, _f(1, "callS") + _f(23, _f(1, "3 TODOs found"))),
            _msg("t3", "r1", S0 + 10, 4, _f(1, "callG") + _f(9, _f(1, "TODO") + _f(2, "/w"))),
            _msg("t4", "r1", S0 + 11, 5, _f(1, "callG") + _f(9, _f(1, _f(1, _f(1, "/w/a.py")) + _f(1, _f(1, "/w/b.py"))))),
            _msg("t5", "r1", S0 + 12, 4, _f(1, "callR") + _f(5, _f(1, _f(1, "/w/gone.py")))),
            _msg("t6", "r1", S0 + 13, 5, _f(1, "callR") + _f(5, _f(2, _f(1, "file not found"))))]
    sub = [_msg("s1", "r2", S0 + 3, 2, _f(1, "find the TODOs")),
           _msg("s2", "r2", S0 + 8, 3, _f(1, "3 TODOs found"))]
    return (_f(1, "task1") + b"".join(_f(5, m) for m in root),
            _f(1, "task2") + _f(3, _f(1, "task1")) + b"".join(_f(5, m) for m in sub))


def test_warp_sub_agent_lines_nest_under_the_step_that_started_it(tmp_path):
    root, sub = _warp_sub_tasks()
    p = _warp_db(tmp_path / "warp.sqlite", root)
    _db(p, "", [("INSERT INTO agent_tasks (conversation_id, task_id, task, last_modified_at) VALUES (?,?,?,?)",
                 ("conv1", "task2", sub, "2026-12-10 10:00:08"))])
    recs = _read("warp", p)[2]
    texts = {(r.data["role"], r.data["text"]): r.data for r in recs if r.kind == "text"}
    call = texts[("tool_input", json.dumps({"task_id": "task2", "prompt": "find the TODOs"}, indent=1))]
    assert texts[("tool_output", "3 TODOs found")]["agent"] == "@task2"          # the parent's step that started it
    assert texts[("tool_output", "3 TODOs found")]["span_id"] == call["span_id"]
    assert texts[("prompt", "find the TODOs")]["agent"] == "task2"               # the sub-agent's task, not a person's
    assert texts[("reply", "3 TODOs found")]["agent"] == "task2"
    assert texts[("prompt", "list files")].get("agent") is None and texts[("reply", "Delegating.")].get("agent") is None
    assert texts[("tool_output", "/w/a.py\n/w/b.py")]["span_id"] == RC._k("conv1", "t", "callG")
    assert texts[("tool_output", "file not found")]["span_id"] == RC._k("conv1", "t", "callR")
    ends = {r.data["span_id"]: r.data["status"] for r in recs if r.kind == "span" and "kind" not in r.data}
    assert ends[RC._k("conv1", "t", "callR")] == "error" and ends[RC._k("conv1", "t", "callG")] is None
    assert [r.ts for r in recs if r.ts] == sorted(r.ts for r in recs if r.ts)    # one timeline, in time order
