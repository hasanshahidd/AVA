"""IDE assistant readers (readers_ide_assistants): Cody / Tabnine Chat in VS Code globalState, older Trae builds,
TRAE CLI, Tabnine CLI / Agent and Auggie CLI. SQLite sources run through the shared collector runner
(local_usage.sqlite_rows) and the no-text string cap, on tiny synthetic databases; nothing reads a real profile."""
import json
import os
import sqlite3

os.environ.setdefault("SESSION_SECRET", "test-readers-ide")

from grc.modules.ai_observability import local_usage as LU  # noqa: E402
from grc.modules.ai_observability import readers_ide_assistants as RI  # noqa: E402

ITEM_DDL = "CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB);"


def _db(path, items):
    con = sqlite3.connect(path)
    con.executescript(ITEM_DDL)
    for k, v in items:
        con.execute("INSERT INTO ItemTable VALUES (?, ?)", (k, v if isinstance(v, str) else json.dumps(v)))
    con.commit()
    con.close()
    return str(path)


def _put(path, key, value):
    con = sqlite3.connect(path)
    con.execute("INSERT INTO ItemTable VALUES (?, ?)", (key, json.dumps(value)))
    con.commit()
    con.close()


def _read(key, path, cursors=None, cap=LU.STRING_CAP_NO_TEXT):
    spec = LU._source_spec(key, RI.SOURCES[key])
    rows, nxt = LU.sqlite_rows(path, spec, cursors or {})
    rows = json.loads(json.dumps([LU.slim(r, spec, cap) for r in rows]))       # as sent, text capture off
    return rows, nxt, RI.PARSERS[RI.SOURCES[key]["format"]](rows, path)


def _ids(recs):
    return ({(r.session, r.turn) for r in recs if r.kind == "turn"},
            {(r.session, r.data["span_id"]) for r in recs if r.kind == "span" and r.data.get("kind")},
            {(r.session, r.data["line"], r.data["role"]) for r in recs if r.kind == "text"})


def _texts(recs, role):
    return [r.data["text"] for r in recs if r.kind == "text" and r.data["role"] == role]


def _spans(recs, kind):
    return [r.data for r in recs if r.kind == "span" and r.data.get("kind") == kind]


def test_sources_registered_bounded_and_safe():
    for k, v in RI.SOURCES.items():
        assert LU.USAGE_SOURCES[k] is v and LU.PARSERS[v["format"]] is RI.PARSERS[v["format"]]
        for g in LU.all_globs(v["globs"]):
            assert g.startswith("~/") and "**" not in g
        for q in LU._source_spec(k, v).get("queries", []):
            assert LU.safe_query(q)
    assert LU.match("AppData/Roaming/Code/User/globalStorage/state.vscdb",
                    LU.os_globs(RI.SOURCES["vscode-ext-chats"]["globs"], "windows"))
    assert LU.match("Library/Application Support/Trae CN/User/workspaceStorage/ab/state.vscdb",
                    LU.os_globs(RI.SOURCES["trae"]["globs"], "darwin"))


# ─── Cody + Tabnine Chat (one VS Code globalState database) ──────────────────

CHAT_ID = "Fri, 11 Dec 2026 10:00:00 GMT"


def _cody(interactions, chat=CHAT_ID):
    return {"cody-model-preferences": {"x": 1},
            "cody-local-chatHistory-v2": {
                "https://sourcegraph.com/-alice": {"chat": {chat: {
                    "id": chat, "chatTitle": "fix tests", "lastInteractionTimestamp": chat,
                    "interactions": interactions}}},
                "https://sg.example.com/-bob": {"chat": {}}, "broken": "not an object"}}


I1 = {"humanMessage": {"speaker": "human", "text": "why does test_x fail?", "model": "anthropic::claude-x"},
      "assistantMessage": {"speaker": "assistant", "text": "Let me look.", "model": "anthropic::claude-x",
                           "content": [{"type": "text", "text": "Let me look."},
                                       {"type": "tool_call", "tool_call": {"id": "tc1", "name": "read_file",
                                                                          "arguments": "{\"path\": \"a.py\"}"}}]}}
I2 = {"humanMessage": {"speaker": "human", "text": "",
                       "content": [{"type": "tool_result", "tool_result": {"id": "tc1", "content": "def x(): ..."}}]},
      "assistantMessage": {"speaker": "assistant", "text": "x returns None.", "model": "anthropic::claude-x"}}
TABNINE = {"CHAT_CONVERSATIONS": {"conversations": {"conv-1": {"id": "conv-1", "messages": [
    {"text": "explain this", "isBot": False, "timestamp": "1765447200000"},
    {"text": "It sorts a list.", "isBot": True, "timestamp": "1765447203000"}]}}},
           "CHAT_SETTINGS": {}}


def test_cody_and_tabnine_turns_tools_and_rereads(tmp_path):
    p = _db(tmp_path / "state.vscdb", [("workbench.x", "{}"), ("other.ext", "not json"),
                                       ("sourcegraph.cody-ai", _cody([I1])), ("TabNine.tabnine-vscode", TABNINE)])
    rows, cur, recs = _read("vscode-ext-chats", p)
    turns = [r for r in recs if r.kind == "turn"]
    assert sorted(t.data["name"] for t in turns) == ["Cody", "Tabnine Chat"]
    cody = next(t for t in turns if t.data["name"] == "Cody")
    assert cody.data["model"] == "anthropic::claude-x" and str(cody.ts) == "2026-12-11 10:00:00"
    assert _texts(recs, "prompt") == ["explain this", "why does test_x fail?"]
    assert sorted(_texts(recs, "reply")) == ["It sorts a list.", "Let me look."]
    tool = _spans(recs, "execute_tool")[0]
    assert tool["tool_name"] == "read_file" and tool["target"] == {"file": "a.py"}
    assert _read("vscode-ext-chats", p, cur)[0] == []                     # nothing new: nothing sent

    # the next interaction carries the tool's result; the row is rewritten (here it is the last row: same rowid)
    _put(p, "sourcegraph.cody-ai", _cody([I1, I2]))
    _, _, recs2 = _read("vscode-ext-chats", p, cur)
    assert _texts(recs2, "reply") == ["Let me look.", "x returns None."]
    assert _texts(recs2, "tool_output") == ["def x(): ..."]
    ended = [r for r in recs2 if r.kind == "span" and r.data["span_id"] == tool["span_id"] and "kind" not in r.data]
    assert ended and ended[0].turn == cody.turn                           # the result closes the call's own turn
    first = _ids([r for r in recs if not r.session.startswith("tabnine")])
    assert first[0] <= _ids(recs2)[0] and first[1] <= _ids(recs2)[1]     # stable ids: a re-send stores nothing twice


def test_cody_chat_id_from_jetbrains_iso_and_unanswered(tmp_path):
    p = _db(tmp_path / "state.vscdb", [("sourcegraph.cody-ai", _cody(
        [{"humanMessage": {"text": "hello"}, "assistantMessage": None}], chat="2026-12-11T09:00:00.000Z"))])
    _, _, recs = _read("vscode-ext-chats", p)
    assert _texts(recs, "prompt") == ["hello"] and _spans(recs, "chat") == []


# ─── Trae, older builds ──────────────────────────────────────────────────────

TRAE = {"list": [
    {"sessionId": "s-1", "modelName": "claude-x", "messages": [
        {"id": "m1", "role": "user", "content": "add a test", "timestamp": 1765447200000},
        {"id": "m2", "role": "assistant", "content": {"text": "Added test_a."}, "timestamp": 1765447205000},
        {"id": "m3", "role": "user", "content": "gone", "timestamp": 1765447300000, "status": "deleted"}]},
    {"messages": [{"role": "user", "content": "no session id", "timestamp": 1765447400000}]},
    "junk"]}


def test_trae_sessions_messages_and_skips(tmp_path):
    p = _db(tmp_path / "state.vscdb", [("memento/icube-ai-agent-storage-123", TRAE),
                                       ("icube-ai-agent-storage-input-history", {"list": [{"messages": [1]}]}),
                                       ("memento/icube-ai-ng-chat-storage-7", "not json")])
    rows, cur, recs = _read("trae", p)
    assert _texts(recs, "prompt") == ["add a test", "no session id"]
    assert _texts(recs, "reply") == ["Added test_a."]
    chat = _spans(recs, "chat")[0]
    assert chat["model"] == "claude-x"
    assert next(r for r in recs if r.kind == "span").turn == next(r for r in recs if r.kind == "turn").turn
    assert len({r.session for r in recs}) == 2
    assert _read("trae", p, cur)[0] == []


# ─── forks reusing another reader: TRAE CLI (Codex rollouts), Tabnine CLI (Gemini CLI) ────────────────────

def test_trae_cli_codex_rollout_named_trae_cli():
    path = "/h/.trae/cli/sessions/2026/12/11/rollout-2026-12-11T10-00-00-0199aaaa-bbbb-7ccc-8ddd-eeeeeeeeeeee.jsonl"
    lines = [{"timestamp": "2026-12-11T10:00:00Z", "type": "session_meta",
              "payload": {"id": "0199aaaa-bbbb-7ccc-8ddd-eeeeeeeeeeee", "cwd": "/w/t", "originator": "codex-tui"}},
             {"timestamp": "2026-12-11T10:00:01Z", "type": "turn_context", "payload": {"turn_id": "t1", "model": "doubao-x"}},
             {"timestamp": "2026-12-11T10:00:05Z", "type": "event_msg",
              "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 10, "output_tokens": 2}}}}]
    lines = [LU.slim(x, RI.SOURCES["trae-cli"], 512) for x in lines if LU.kept(x, RI.SOURCES["trae-cli"])]
    recs = RI.PARSERS["trae-cli"](lines, path)
    turn = next(r for r in recs if r.kind == "turn")
    assert turn.data == {"name": "TRAE CLI", "model": "doubao-x"}
    chat = _spans(recs, "chat")[0]
    assert chat["tokens_in"] == 10 and "provider" not in chat


def test_tabnine_cli_gemini_session_named_tabnine_cli():
    path = "/h/.tabnine/agent/tmp/" + "a" * 64 + "/chats/session-2026-12-11T10-00-t1.jsonl"
    lines = [{"sessionId": "t1", "projectHash": "a" * 64, "startTime": "2026-12-11T10:00:00Z"},
             {"id": "u1", "type": "user", "timestamp": "2026-12-11T10:00:00Z", "content": [{"text": "hi"}]},
             {"id": "g1", "type": "gemini", "timestamp": "2026-12-11T10:00:02Z", "content": "hello",
              "model": "tabnine-x", "tokens": {"input": 9, "output": 3}}]
    recs = RI.PARSERS["tabnine-cli"](lines, path)
    assert next(r for r in recs if r.kind == "turn").data["name"] == "Tabnine CLI"
    chat = _spans(recs, "chat")[0]
    assert chat["model"] == "tabnine-x" and chat["tokens_out"] == 3 and "provider" not in chat
    assert _texts(recs, "reply") == ["hello"]


# ─── Auggie CLI (pi session format) ──────────────────────────────────────────

AUG_PATH = "/h/.augment/sessions-v2/--w-demo--/a1b2c3.jsonl"
AUG = [{"type": "session", "version": 3, "id": "a1b2c3", "timestamp": "2026-12-11T10:00:00.000Z", "cwd": "/w/demo"},
       {"type": "custom_message", "id": "c0", "timestamp": "2026-12-11T10:00:00.100Z", "customType": "hook", "content": "x"},
       {"type": "message", "id": "e1", "parentId": None, "timestamp": "2026-12-11T10:00:01.000Z",
        "message": {"role": "user", "content": [{"type": "text", "text": "run the tests"}], "timestamp": 1765447201000}},
       {"type": "message", "id": "e2", "parentId": "e1", "timestamp": "2026-12-11T10:00:03.000Z",
        "message": {"role": "assistant", "model": "claude-x", "provider": "anthropic", "stopReason": "toolUse",
                    "usage": {"input": 100, "output": 20, "cacheRead": 50, "cacheWrite": 5},
                    "content": [{"type": "thinking", "thinking": "plan"}, {"type": "text", "text": "Running."},
                                {"type": "toolCall", "id": "call_1", "name": "launch-process",
                                 "arguments": {"command": "pytest -q"}}]}},
       {"type": "message", "id": "e3", "parentId": "e2", "timestamp": "2026-12-11T10:00:09.000Z",
        "message": {"role": "toolResult", "toolCallId": "call_1", "toolName": "launch-process", "isError": True,
                    "content": [{"type": "text", "text": "1 failed"}]}},
       {"type": "message", "id": "e4", "parentId": "e3", "timestamp": "2026-12-11T10:00:10.000Z",
        "message": {"role": "bashExecution", "command": "git status", "output": "clean", "exitCode": 0}}]


def test_auggie_cli_turn_tokens_tools_and_shell():
    spec = RI.SOURCES["auggie-cli"]
    lines = [LU.slim(x, spec, 512) for x in AUG if LU.kept(x, spec)]
    recs = RI.parse_auggie(lines, AUG_PATH)
    assert {r.session for r in recs} == {"a1b2c3"}
    assert next(r for r in recs if r.kind == "session").data == {"cwd": "/w/demo"}
    assert _texts(recs, "prompt") == ["run the tests"] and _texts(recs, "reply") == ["Running."]
    assert _texts(recs, "thinking") == ["plan"]                      # sent now (its signatures still are not)
    chat = _spans(recs, "chat")[0]
    assert (chat["model"], chat["tokens_in"], chat["tokens_out"], chat["cache_read"], chat["cache_write"]) == \
        ("claude-x", 100, 20, 50, 5)
    tools = {d["tool_name"]: d for d in _spans(recs, "execute_tool")}
    assert tools["launch-process"]["target"]["command"].startswith("pytest")
    assert tools["bash"]["target"]["command"] == "git"
    errs = [r.data for r in recs if r.kind == "span" and "kind" not in r.data and r.data.get("status") == "error"]
    assert len(errs) == 1
    assert {r.turn for r in recs if r.kind != "session" and r.data.get("role") != "event"} == {"e1"}
    split = [_ids(RI.parse_auggie(part, AUG_PATH)) for part in (lines[:2], lines[2:])]   # read in two chunks
    assert _ids(recs) == tuple(a | b for a, b in zip(*split))


# ─── chat names (titles) ─────────────────────────────────────────────────────

def _titles(recs):
    """Each session's name as the store would keep it (timeless records; the latest wins)."""
    out = {}
    for r in recs:
        if r.kind == "session" and "title" in r.data:
            assert r.ts is None
            out[r.session] = r.data["title"]
    return out


def test_cody_chat_title_tabnine_has_none(tmp_path):
    p = _db(tmp_path / "state.vscdb", [("sourcegraph.cody-ai", _cody([I1])), ("TabNine.tabnine-vscode", TABNINE)])
    recs = _read("vscode-ext-chats", p)[2]
    assert _titles(recs) == {RI._k("cody", "https://sourcegraph.com/-alice", CHAT_ID): "fix tests"}


def test_trae_session_title(tmp_path):
    named = {"list": [{**TRAE["list"][0], "title": "Add a test"}]}
    assert _titles(_read("trae", _db(tmp_path / "state.vscdb", [("memento/icube-ai-agent-storage-1", named)]))[2]) \
        == {"s-1": "Add a test"}


def test_trae_cli_thread_names_from_its_session_index():
    assert LU.match(".trae/cli/session_index.jsonl", LU.all_globs(RI.SOURCES["trae-cli"]["globs"]))
    lines = [{"id": "0199AAAA-bbbb-7ccc-8ddd-eeeeeeeeeeee", "thread_name": "Port the API", "updated_at": "2026-12-11T10:00:00Z"}]
    lines = [LU.slim(x, RI.SOURCES["trae-cli"], 512) for x in lines if LU.kept(x, RI.SOURCES["trae-cli"])]
    assert _titles(RI.PARSERS["trae-cli"](lines, "/h/.trae/cli/session_index.jsonl")) == \
        {"0199aaaa-bbbb-7ccc-8ddd-eeeeeeeeeeee": "Port the API"}


def test_auggie_session_name_latest_wins():
    spec = RI.SOURCES["auggie-cli"]
    named = AUG + [{"type": "session_info", "id": "n1", "timestamp": "2026-12-11T10:00:11.000Z", "name": "Tests"},
                   {"type": "session_info", "id": "n2", "timestamp": "2026-12-11T10:00:12.000Z", "name": "Fix tests"}]
    lines = [LU.slim(x, spec, 512) for x in named if LU.kept(x, spec)]
    assert _titles(RI.parse_auggie(lines, AUG_PATH)) == {"a1b2c3": "Fix tests"}


# ─── whole chat: non-person notes, failed answers, tool text caps ────────────

def test_auggie_hook_note_is_an_event_in_time_order_and_tool_text_keeps_8k():
    spec = RI.SOURCES["auggie-cli"]
    assert spec["caps"] == {"message.content.*.arguments": 8192, "message.output": 8192}
    big = {"type": "message", "id": "e5", "timestamp": "2026-12-11T10:00:11.000Z",
           "message": {"role": "bashExecution", "command": "cat log", "output": "z" * 9000, "exitCode": 0}}
    note = {"type": "custom_message", "id": "c1", "timestamp": "2026-12-11T10:00:02.000Z", "customType": "hook",
            "content": [{"type": "text", "text": "lint passed"}], "display": False, "details": {"raw": "x" * 100}}
    lines = [LU.slim(x, spec, LU.STRING_CAP_TEXT) for x in AUG + [note, big] if LU.kept(x, spec)]
    assert "details" not in lines[-2]
    recs = RI.parse_auggie(lines, AUG_PATH)
    ev = [r for r in recs if r.kind == "text" and r.data["role"] == "event"]
    assert [r.data["text"] for r in ev] == ["x", "lint passed"] and ev[1].turn == "e1"   # x: before the first prompt
    assert ev[1].ts == LU._ts("2026-12-11T10:00:02Z") and _texts(recs, "prompt") == ["run the tests"]
    assert len(_texts(recs, "tool_output")[-1]) == 8192


def test_cody_failed_answer_shows_its_error(tmp_path):
    p = _db(tmp_path / "state.vscdb", [("sourcegraph.cody-ai", _cody([{
        "humanMessage": {"text": "hi"}, "assistantMessage": {"text": "", "error": {"message": "rate limited"}}}]))])
    _, _, recs = _read("vscode-ext-chats", p, cap=LU.STRING_CAP_TEXT)
    assert _texts(recs, "reply") == ["rate limited"] and _spans(recs, "chat")[0]["status"] == "error"
