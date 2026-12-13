"""readers_files: the server readers of AI programs that keep history in plain files. All fixtures are small synthetic
records shaped like each program's own format; nothing here reads a real user's files."""
import json
import os

os.environ.setdefault("SESSION_SECRET", "test-readers-files")

import pytest  # noqa: E402

from grc.modules.ai_observability import local_usage as LU  # noqa: E402
from grc.modules.ai_observability import readers_files as RF  # noqa: E402

CAP = LU.STRING_CAP_TEXT


def _k(recs, rk, **m):
    return [r for r in recs if r.kind == rk and all(r.data.get(a) == b for a, b in m.items())]


def _sig(recs):
    return [(r.kind, r.session, r.turn, r.ts, json.dumps(r.data, sort_keys=True, default=str)) for r in recs]


def _slim(key, lines):
    spec = RF.SOURCES[key]
    return [LU.slim(o, spec, CAP) for o in lines if LU.kept(o, spec)]


# ─── registry ────────────────────────────────────────────────────────────────

def test_every_source_is_registered_with_a_parser():
    for key, s in RF.SOURCES.items():
        assert {"name", "format", "kind", "globs"} <= set(s), key
        assert s["kind"] in ("jsonl", "json", "markdown"), key
        assert s["format"] in RF.PARSERS and LU.PARSERS[s["format"]] is RF.PARSERS[s["format"]], key
        assert LU.USAGE_SOURCES[key] is s
    assert not set(RF.SOURCES) & {"claude-code", "codex", "cursor", "kilo-code", "kiro-cli"}


@pytest.mark.parametrize("key,rel", [
    ("vscode-copilot-chat", "AppData/Roaming/Code/User/workspaceStorage/abc/chatSessions/x.jsonl"),
    ("vscode-copilot-chat", "Library/Application Support/Code - Insiders/User/globalStorage/emptyWindowChatSessions/x.json"),
    ("claude-cowork", ".config/Claude/local-agent-mode-sessions/o/a/local_1/.claude/projects/p/s.jsonl"),
    ("copilot-cli", ".copilot/session-state/s1/events.jsonl"),
    ("gemini-cli", ".gemini/tmp/proj/chats/session-2026-01-01T00-00-ab12cd34.jsonl"),
    ("gemini-cli-legacy", ".gemini/tmp/proj/chats/session-2026-01-01T00-00-ab12cd34.json"),
    ("qwen-code", ".qwen/projects/-w-p/chats/s.jsonl"),
    ("jan", "AppData/Roaming/Jan/data/threads/t1/messages.jsonl"),
    ("kiro", ".kiro/sessions/0123456789abcdef/sess_1/messages.jsonl"),
    ("kiro", ".kiro/sessions/cli/abc.jsonl"),
    ("cline", ".config/Code/User/globalStorage/saoudrizwan.claude-dev/tasks/1700000000000/ui_messages.json"),
    ("cline", ".cline/data/sessions/s1/s1.messages.json"),
    ("roo-code", "AppData/Roaming/Cursor/User/globalStorage/rooveterinaryinc.roo-cline/tasks/t/ui_messages.json"),
    ("continue", ".continue/sessions/abc.json"),
    ("lmstudio", ".lmstudio/conversations/folder/1700000000000.conversation.json"),
    ("aider", "src/repo/.aider.chat.history.md"),
    ("cursor-agent", ".cursor/projects/c-w-p/agent-transcripts/a1/a1.jsonl"),
    ("cursor-agent", ".cursor/projects/c-w-p/agent-transcripts/a1/subagents/s1.jsonl"),
])
def test_globs_match_each_os(key, rel):
    assert LU.match(rel, LU.all_globs(RF.SOURCES[key]["globs"]))


# ─── 1. VS Code Copilot Chat ─────────────────────────────────────────────────

T0 = 1796896800000      # 2026-12-10T10:00:00Z in ms


def _vs_request(rid, ts, **kw):
    r = {"requestId": rid, "timestamp": ts, "modelId": "copilot/model-a", "message": {"text": "add a test", "parts": []},
         "agent": {"extensionVersion": "0.40.0", "id": "github.copilot.editsAgent"},
         "variableData": {"variables": [{"kind": "image", "value": {"0": 137, "1": 80}}]},
         "response": [{"value": "done ", "supportThemeIcons": False}, {"kind": "thinking", "value": "hidden"},
                      {"value": "now"}],
         "modelState": {"value": 1, "completedAt": ts + 4000},
         "result": {"timings": {"firstProgress": 900, "totalElapsed": 4000},
                    "metadata": {"toolCallRounds": [{"id": "r1", "timestamp": ts + 1000, "toolCalls": [
                        {"id": "toolu_1__vscode-1", "name": "run_in_terminal", "arguments": '{"command":"git status"}'}]}],
                        "toolCallResults": {"toolu_1__vscode-1": {"content": [{"value": {"node": {}}}]}}}}}
    r.update(kw)
    return r


VS_LEGACY = {"version": 3, "sessionId": "11111111-0000-0000-0000-000000000001", "creationDate": T0,
             "requests": [_vs_request("request_a", T0, promptTokens=1200, completionTokens=80, copilotCredits=1.5)]}


def test_vscode_legacy_json_fields():
    recs = RF.parse_vscode_chat(_slim("vscode-copilot-chat", [VS_LEGACY]), "/h/ws/abc/chatSessions/x.json")
    assert {r.session for r in recs} == {"11111111-0000-0000-0000-000000000001"}
    t = _k(recs, "turn")[0]
    assert t.turn == "request_a" and t.data == {"name": "GitHub Copilot Chat", "model": "model-a"}
    assert [r.data["text"] for r in _k(recs, "text", role="prompt")] == ["add a test"]
    assert [r.data["text"] for r in _k(recs, "text", role="reply")] == ["done now"]   # thinking left out
    end = _k(recs, "end")[0].data
    assert (end["duration_ms"], end["first_token_ms"], end["aborted"]) == (4000, 900, False)
    chat = _k(recs, "span", kind="chat")[0].data
    assert (chat["tokens_in"], chat["tokens_out"], chat["credits"], chat["model"]) == (1200, 80, 1.5, "model-a")
    assert (chat["end"] - chat["start"]).total_seconds() == 4
    assert recs.index(_k(recs, "end")[0]) < recs.index(_k(recs, "span", kind="chat")[0])   # first progress wins
    tool = _k(recs, "span", kind="execute_tool")[0].data
    assert tool["tool_name"] == "run_in_terminal" and tool["target"] == {"command": "git"}
    assert _k(recs, "text", role="tool_input")[0].data["text"] == '{"command":"git status"}'


def test_vscode_drops_pictures_and_tool_trees():
    out = _slim("vscode-copilot-chat", [VS_LEGACY])[0]["requests"][0]
    assert "variableData" not in out and "toolCallResults" not in out["result"]["metadata"]
    j = _slim("vscode-copilot-chat", [{"kind": 2, "k": ["requests"], "v": [_vs_request("x", T0)]}])[0]
    assert "variableData" not in j["v"][0]


def test_vscode_journal_replay_matches_whole_file_and_is_idempotent():
    base = {**VS_LEGACY, "requests": [_vs_request("request_a", T0, result={})]}
    log = [{"kind": 0, "v": base},
           {"kind": 1, "k": ["requests", 0, "result"], "v": VS_LEGACY["requests"][0]["result"]},
           {"kind": 1, "k": ["requests", 0, "promptTokens"], "v": 1200},
           {"kind": 1, "k": ["requests", 0, "completionTokens"], "v": 80},
           {"kind": 1, "k": ["requests", 0, "copilotCredits"], "v": 1.5},
           {"kind": 2, "k": ["requests"], "v": [_vs_request("request_b", T0 + 60000)]},
           {"kind": 2, "k": ["requests"], "v": [_vs_request("request_c", T0 + 120000)], "i": 1},   # b removed, c in
           {"kind": 3, "k": ["customTitle"]},
           {"kind": 1, "k": ["requests", 9, "result"], "v": {}}]                                    # no such path
    head = {"$file": {"siblings": {"../workspace.json": {"folder": "file:///c%3A/w/proj"}}}}
    recs = RF.parse_vscode_chat([head] + log, "/h/ws/abc/chatSessions/x.jsonl")
    assert [t.turn for t in _k(recs, "turn")] == ["request_a", "request_c"]
    whole = RF.parse_vscode_chat([VS_LEGACY], "/x.json")
    a = [r for r in recs if r.turn == "request_a" and r.kind != "session"]
    assert _sig(a) == _sig([r for r in whole if r.kind != "session"])
    assert _k(recs, "session")[0].data == {"cwd": "C:\\w\\proj", "version": "0.40.0"}
    assert _sig(RF.parse_vscode_chat([head] + log, "/h/ws/abc/chatSessions/x.jsonl")) == _sig(recs)
    assert log[0]["v"]["requests"][0]["result"] == {}                  # the input lines are never changed


def test_vscode_new_lines_only_chunk_keeps_whole_new_requests():
    recs = RF.parse_vscode_chat([{"kind": 1, "k": ["requests", 0, "result"], "v": {}},
                                 {"kind": 2, "k": ["requests"], "v": [_vs_request("request_n", T0)]}],
                                "/h/ws/abc/chatSessions/22222222-0000-0000-0000-000000000002.jsonl")
    assert [t.turn for t in _k(recs, "turn")] == ["request_n"]
    assert recs[0].session == "22222222-0000-0000-0000-000000000002"


def test_vscode_tools_from_response_when_no_rounds():
    r = _vs_request("request_t", T0, isCanceled=True, result={"metadata": {"promptTokens": 50, "outputTokens": 7},
                                                               "errorDetails": {"message": "x"}})
    r["response"] = [{"kind": "toolInvocationSerialized", "toolCallId": "tc-1", "toolId": "run_in_terminal",
                      "toolSpecificData": {"kind": "terminal", "commandLine": {"original": "npm test"},
                                           "terminalCommandState": {"timestamp": T0 + 500, "duration": 1500, "exitCode": 1},
                                           "terminalCommandOutput": {"text": "1 failed"}}}]
    recs = RF.parse_vscode_chat([{"sessionId": "s", "requests": [r]}], "/x.json")
    chat = _k(recs, "span", kind="chat")[0].data
    assert (chat["tokens_in"], chat["tokens_out"], chat["status"]) == (50, 7, "error")
    assert _k(recs, "end")[0].data["aborted"] is True
    tool = _k(recs, "span", kind="execute_tool")[0].data
    assert tool["target"] == {"command": "npm"} and (tool["end"] - tool["start"]).total_seconds() == 1.5
    assert [x.data["status"] for x in recs if x.kind == "span" and "kind" not in x.data] == ["error"]
    assert _k(recs, "text", role="tool_output")[0].data["text"] == "1 failed"


# ─── 2. Claude Cowork ────────────────────────────────────────────────────────

def test_cowork_reads_claude_code_lines():
    lines = [{"type": "user", "sessionId": "cli-1", "uuid": "u1", "promptId": "p1", "timestamp": "2026-12-10T10:00:00Z",
              "cwd": "/sessions/x", "message": {"role": "user", "content": "summarise the folder"}},
             {"type": "assistant", "sessionId": "cli-1", "uuid": "a1", "timestamp": "2026-12-10T10:00:03Z",
              "message": {"id": "msg_1", "model": "claude-test", "content": [{"type": "text", "text": "ok"}],
                          "usage": {"input_tokens": 5, "output_tokens": 2}}}]
    recs = RF.parse_cowork(_slim("claude-cowork", lines), "/h/Claude/local-agent-mode-sessions/o/a/local_1/.claude/projects/p/cli-1.jsonl")
    assert _k(recs, "turn")[0].data["name"] == "Claude Cowork"
    assert _k(recs, "span", kind="chat")[0].data["tokens_in"] == 5


# ─── 3. Copilot CLI ──────────────────────────────────────────────────────────

def _cp(typ, ts, i, **data):
    return {"type": typ, "id": f"e{i}", "parentId": None, "timestamp": f"2026-12-10T10:00:{ts:02d}Z", "data": data}


CP = [_cp("session.start", 0, 0, sessionId="s1", copilotVersion="1.0.5", selectedModel="model-c",
          context={"cwd": "/w/p", "branch": "main"}),
      _cp("user.message", 1, 1, content="list files", interactionId="i1", source="user"),
      _cp("assistant.message", 3, 2, messageId="m1", content="looking", outputTokens=40, interactionId="i1",
          toolRequests=[{"toolCallId": "c1", "name": "bash", "arguments": {"command": "ls -la"}}]),
      {**_cp("assistant.usage", 3, 3, inputTokens=999), "ephemeral": True},
      _cp("tool.execution_start", 4, 4, toolCallId="c1", toolName="bash", arguments={"command": "ls -la"}),
      _cp("tool.execution_complete", 5, 5, toolCallId="c1", success=False, result={"content": "denied"}),
      _cp("session.model_change", 6, 6, newModel="model-d"),
      _cp("abort", 7, 7, reason="user"),
      _cp("session.shutdown", 8, 8, modelMetrics={"model-c": {"usage": {"inputTokens": 1000, "outputTokens": 40,
                                                                         "cacheReadTokens": 800, "cacheWriteTokens": 5}}})]


def test_copilot_cli_events():
    recs = RF.parse_copilot_cli(_slim("copilot-cli", CP), "/h/.copilot/session-state/s1/events.jsonl")
    assert {r.session for r in recs} == {"s1"}
    assert _k(recs, "session")[0].data == {"cwd": "/w/p", "branch": "main", "version": "1.0.5"}
    assert _k(recs, "turn")[0].turn == "i1" and _k(recs, "turn")[0].data["model"] == "model-c"
    chat = _k(recs, "span", kind="chat", name="model call")[0].data
    assert (chat["tokens_out"], chat["model"]) == (40, "model-c") and "tokens_in" not in chat
    usage = _k(recs, "span", name="session usage")[0].data
    assert (usage["tokens_in"], usage["cache_read"], usage["cache_write"]) == (1000, 800, 5) and "tokens_out" not in usage
    tools = _k(recs, "span", kind="execute_tool")
    assert {t.data["span_id"] for t in tools} == {"c1"} and tools[0].data["target"] == {"command": "ls"}
    assert [r.data["status"] for r in recs if r.kind == "span" and "kind" not in r.data] == ["error"]
    assert _k(recs, "end")[0].data == {"aborted": True}
    assert not [r for r in recs if r.data.get("tokens_in") == 999]          # ephemeral line skipped


# ─── 4. Gemini CLI ───────────────────────────────────────────────────────────

GM_META = {"sessionId": "g-1", "projectHash": "ab", "startTime": "2026-12-10T10:00:00Z", "lastUpdated": "x", "kind": "main"}
GM_USER = {"id": "u1", "timestamp": "2026-12-10T10:00:01Z", "type": "user", "content": [{"text": "explain"}]}
GM_REPLY = {"id": "g1", "timestamp": "2026-12-10T10:00:04Z", "type": "gemini", "content": "partial", "model": "gemini-x"}
GM_REPLY2 = {**GM_REPLY, "content": "full answer", "thoughts": [{"subject": "s", "description": "d"}],
             "tokens": {"input": 100, "output": 20, "cached": 30, "thoughts": 5, "tool": 2, "total": 157},
             "toolCalls": [{"id": "tc1", "name": "read_file", "args": {"path": "a.py"}, "status": "error",
                            "timestamp": "2026-12-10T10:00:03Z", "resultDisplay": "not found"}]}
GM_PATH = "/h/.gemini/tmp/proj/chats/session-2026-12-10T10-00-g1234567.jsonl"


def test_gemini_jsonl_last_line_per_id_wins():
    lines = [GM_META, GM_USER, GM_REPLY, {"$set": {"lastUpdated": "y"}}, GM_REPLY2, {"$rewindTo": "zz"},
             {"$patch": {"id": "g1", "content": "x"}}]
    recs = RF.parse_gemini(_slim("gemini-cli", lines), GM_PATH)
    assert {r.session for r in recs} == {"session-2026-12-10T10-00-g1234567"}
    assert _k(recs, "session")[0].data == {"cwd": "proj"}
    chat = _k(recs, "span", kind="chat")
    assert len(chat) == 1 and chat[0].turn == "u1"
    assert (chat[0].data["tokens_in"], chat[0].data["cache_read"], chat[0].data["tokens_out"]) == (72, 30, 25)
    assert [r.data["text"] for r in _k(recs, "text", role="reply")] == ["full answer"]
    assert _k(recs, "span", kind="execute_tool")[0].data["target"] == {"file": "a.py"}
    assert _k(recs, "text", role="tool_output")[0].data["text"] == "not found"


def test_gemini_legacy_json_same_records():
    legacy = {**GM_META, "messages": [GM_USER, GM_REPLY2]}
    a = RF.parse_gemini(_slim("gemini-cli-legacy", [legacy]), GM_PATH.replace(".jsonl", ".json"))
    b = RF.parse_gemini(_slim("gemini-cli", [GM_META, GM_USER, GM_REPLY2]), GM_PATH)
    assert _sig(a) == _sig(b)
    assert RF._gm_project("/h/.gemini/tmp/" + "a" * 64 + "/chats/x.json") is None


# ─── 5. Qwen Code ────────────────────────────────────────────────────────────

def _qw(**kw):
    base = {"sessionId": "q1", "cwd": "/w/q", "version": "0.29.0", "gitBranch": "dev"}
    base.update(kw)
    return base


QW = [_qw(uuid="a", parentUuid=None, timestamp="2026-12-10T10:00:00Z", type="user", provenance="real_user",
          message={"role": "user", "parts": [{"text": "hi"}]}),
      _qw(uuid="s", timestamp="2026-12-10T10:00:00Z", type="system", subtype="ui_telemetry", systemPayload={}),
      _qw(uuid="b", parentUuid="a", timestamp="2026-12-10T10:00:02Z", type="assistant", model="qwen-x",
          message={"role": "model", "parts": [{"text": "think", "thought": True}, {"text": "ok"},
                                              {"functionCall": {"id": "c1", "name": "run_shell_command",
                                                                "args": {"command": "pytest -q"}}}]},
          usageMetadata={"promptTokenCount": 100, "candidatesTokenCount": 20, "cachedContentTokenCount": 40,
                         "thoughtsTokenCount": 5}),
      _qw(uuid="c", parentUuid="b", timestamp="2026-12-10T10:00:03Z", type="tool_result",
          message={"role": "user", "parts": [{"functionResponse": {"id": "c1", "name": "run_shell_command",
                                                                   "response": {"output": "2 passed"}}}]},
          toolCallResult={"callId": "c1", "status": "success", "resultDisplay": "2 passed"})]


def test_qwen_records():
    recs = RF.parse_qwen(_slim("qwen-code", QW), "/h/.qwen/projects/-w-q/chats/q1.jsonl")
    assert _k(recs, "session")[0].data == {"cwd": "/w/q", "version": "0.29.0", "branch": "dev"}
    assert [t.turn for t in _k(recs, "turn")] == ["a"]
    chat = _k(recs, "span", kind="chat")[0]
    assert chat.turn == "a" and (chat.data["tokens_in"], chat.data["cache_read"], chat.data["tokens_out"]) == (60, 40, 25)
    assert [r.data["text"] for r in _k(recs, "text", role="reply")] == ["ok"]
    assert _k(recs, "span", kind="execute_tool")[0].data["target"] == {"command": "pytest"}
    assert _k(recs, "text", role="tool_output")[0].data["text"] == "2 passed"


# ─── 6. Jan ──────────────────────────────────────────────────────────────────

def test_jan_messages_with_thread_model():
    head = {"$file": {"siblings": {"thread.json": {"id": "t1", "assistants": [{"model": {"id": "llama-x", "engine": "llamacpp"}}]}}}}
    lines = [{"id": "m1", "thread_id": "t1", "role": "user", "created_at": T0, "completed_at": T0,
              "content": [{"type": "text", "text": {"value": "hello", "annotations": []}}]},
             {"id": "m2", "thread_id": "t1", "role": "assistant", "created_at": 1796896801, "completed_at": 1796896803,
              "status": "ready", "content": [{"type": "text", "text": {"value": "hi there", "annotations": []}},
                                             {"type": "tool_call", "tool_call_id": "tc", "tool_name": "fetch",
                                              "input": {"url": "https://example.org/a"}, "output": "ok"}],
              "metadata": {"usage": {"inputTokens": 12, "outputTokens": 3}}}]
    recs = RF.parse_jan([head] + _slim("jan", lines), "/h/AppData/Roaming/Jan/data/threads/t1/messages.jsonl")
    assert {r.session for r in recs} == {"t1"}
    chat = _k(recs, "span", kind="chat")[0].data
    assert (chat["model"], chat["provider"], chat["tokens_in"], chat["tokens_out"]) == ("llama-x", "llamacpp", 12, 3)
    assert (chat["end"] - chat["start"]).total_seconds() == 2                   # seconds and ms both read
    assert _k(recs, "span", kind="execute_tool")[0].data["target"] == {"web": "example.org"}


# ─── 7. Kiro ─────────────────────────────────────────────────────────────────

def _kv(i, ts, **payload):
    return {"id": i, "timestamp": f"2026-12-10T10:00:{ts:02d}Z", "payload": payload}


def test_kiro_v3_session_credits_not_tokens():
    head = {"$file": {"siblings": {"session.json": {"id": "sess_1", "modelId": "claude-k", "workspacePaths": ["/w/k"]}}}}
    lines = [_kv("u1", 0, type="user", content="fix it"),
             _kv("e1-turn-start", 1, type="turn_start", executionId="e1"),
             _kv("a1", 2, type="assistant", content="done", operationType="Say", executionId="e1"),
             _kv("t1-call", 2, type="tool_call", toolCallId="t1", toolName="execute_bash", args={"command": "make"},
                 executionId="e1"),
             _kv("t1-result", 3, type="tool_result", toolCallId="t1", content="ok", success=False, executionId="e1"),
             _kv("e1-usage", 4, type="usage_summary", executionId="e1", elapsedTime=3668, status="success",
                 promptTurnSummaries=[{"unit": "credit", "unitPlural": "credits", "usage": 0.0123}, {"unit": "credit", "usage": None}])]
    recs = RF.parse_kiro([head] + _slim("kiro", lines), "/h/.kiro/sessions/0123456789abcdef/sess_1/messages.jsonl")
    assert {r.session for r in recs} == {"sess_1"} and _k(recs, "session")[0].data == {"cwd": "/w/k"}
    chat = _k(recs, "span", kind="chat")[0].data
    assert chat["credits"] == 0.0123 and chat["model"] == "claude-k" and "tokens_in" not in chat
    assert _k(recs, "end")[0].data == {"duration_ms": 3668}
    assert _k(recs, "span", kind="execute_tool")[0].data["target"] == {"command": "make"}
    assert [r.data["text"] for r in _k(recs, "text", role="reply")] == ["done"]


def test_kiro_cli_v2_with_companion():
    head = {"$file": {"siblings": {"{stem}.json": {"session_id": "c1", "cwd": "/w/c", "created_at": "2026-12-10T10:00:00Z",
            "session_state": {"conversation_metadata": {"user_turn_metadatas": [
                {"message_ids": ["p1", "a1"], "end_timestamp": "2026-12-10T10:00:09Z", "model": "claude-k",
                 "metering_usage": [{"value": 0.03, "unit": "credit"}], "input_token_count": 0, "output_token_count": 0}]}}}}}}
    lines = [{"version": "v1", "kind": "Prompt", "data": {"message_id": "p1", "content": [{"kind": "text", "data": "hi"}],
                                                          "meta": {"timestamp": 1796896801.5}}},
             {"version": "v1", "kind": "AssistantMessage", "data": {"message_id": "a1", "content": [
                 {"kind": "text", "data": "reading"},
                 {"kind": "toolUse", "data": {"toolUseId": "tu1", "name": "fs_read", "input": {"path": "x.md"}}}]}},
             {"version": "v1", "kind": "ToolResults", "data": {"message_id": "r1", "content": [
                 {"kind": "toolResult", "data": {"toolUseId": "tu1", "content": [{"kind": "text", "data": "body"}],
                                                 "status": "success"}}]}}]
    recs = RF.parse_kiro([head] + _slim("kiro", lines), "/h/.kiro/sessions/cli/c1.jsonl")
    assert _k(recs, "turn")[0].turn == "p1" and _k(recs, "session")[0].data == {"cwd": "/w/c"}
    chat = _k(recs, "span", kind="chat")[0]
    assert chat.turn == "p1" and chat.data["credits"] == 0.03 and "tokens_in" not in chat.data
    assert _k(recs, "span", kind="execute_tool")[0].data["target"] == {"file": "x.md"}
    assert _k(recs, "text", role="tool_output")[0].data["text"] == "body"


# ─── 8. Cline / Roo / Kilo ───────────────────────────────────────────────────

def _ui(ts, typ, sub, text=None, **kw):
    return {"ts": T0 + ts, "type": typ, typ: sub, "text": text, **kw}


CLINE = [_ui(0, "say", "task", "build it"),
         _ui(100, "say", "api_req_started", json.dumps({"request": "r", "tokensIn": 10, "tokensOut": 5, "cacheReads": 7,
                                                         "cacheWrites": 3, "cost": 0.0123}),
             modelInfo={"modelId": "anthropic/model-z", "providerId": "openrouter", "mode": "act"}),
         _ui(900, "say", "text", "I will read it", partial=True),
         _ui(1000, "say", "text", "I will read it"),
         _ui(1100, "ask", "tool", json.dumps({"tool": "readFile", "path": "src/a.ts"})),
         _ui(1200, "ask", "command", "npm run build"),
         _ui(1500, "say", "command_output", "built"),
         _ui(2000, "say", "api_req_started", json.dumps({"apiProtocol": "anthropic", "cancelReason": "user_cancelled"})),
         _ui(2500, "say", "user_feedback", "also lint"),
         _ui(3000, "say", "completion_result", "all done")]


def test_cline_ui_messages():
    head = {"$file": {"siblings": {"task_metadata.json": {"model_usage": [{"ts": 1, "model_id": "m-old", "model_provider_id": "p"}]}}}}
    recs = RF.PARSERS["cline"]([head] + _slim("cline", CLINE), "/h/gs/saoudrizwan.claude-dev/tasks/1700/ui_messages.json")
    assert {r.session for r in recs} == {"1700"}
    assert [t.turn for t in _k(recs, "turn")] == [f"t{T0}", f"t{T0 + 2500}"]
    c1, c2 = _k(recs, "span", kind="chat")
    assert (c1.data["tokens_in"], c1.data["tokens_out"], c1.data["cache_read"], c1.data["cache_write"]) == (10, 5, 7, 3)
    assert (c1.data["model"], c1.data["provider"], c1.data["cost_usd"]) == ("anthropic/model-z", "openrouter", 0.0123)
    assert (c1.data["end"] - c1.data["start"]).total_seconds() == 0.8                # until the next message
    assert c2.data["status"] == "error" and c2.data["model"] == "m-old"
    tools = _k(recs, "span", kind="execute_tool")
    assert [t.data["target"] for t in tools] == [{"file": "src/a.ts"}, {"command": "npm"}]
    assert _k(recs, "text", role="tool_output")[0].data["text"] == "built"
    assert [r.data["text"] for r in _k(recs, "text", role="reply")] == ["I will read it", "all done"]
    assert _sig(RF.PARSERS["cline"]([head] + CLINE, "/h/gs/x/tasks/1700/ui_messages.json")) == _sig(recs)


def test_roo_first_text_is_the_task():
    lines = [_ui(0, "say", "text", "make tests"), _ui(10, "say", "text", "on it")]
    recs = RF.PARSERS["roo-code"](lines, "/h/gs/rooveterinaryinc.roo-cline/tasks/t9/ui_messages.json")
    assert _k(recs, "turn")[0].data["name"] == "Roo Code"
    assert [r.data["text"] for r in _k(recs, "text", role="prompt")] == ["make tests"]


def test_cline_sdk_messages_json():
    doc = {"version": 1, "sessionId": "s9", "messages": [
        {"id": "m1", "role": "user", "ts": T0, "content": [{"type": "text", "text": "go"}]},
        {"id": "m2", "role": "assistant", "ts": T0 + 2000, "content": [{"type": "text", "text": "ok"},
                                                                        {"type": "tool_use", "id": "tu", "name": "read_file",
                                                                         "input": {"path": "b.py"}}],
         "modelInfo": {"id": "model-s", "provider": "anthropic"},
         "metrics": {"inputTokens": 9, "outputTokens": 4, "cacheReadTokens": 2, "cacheWriteTokens": 1, "cost": 0.01}},
        {"id": "m3", "role": "user", "ts": T0 + 3000, "content": [{"type": "tool_result", "tool_use_id": "tu", "content": "x"}]}]}
    recs = RF.PARSERS["cline"]([doc], "/h/.cline/data/sessions/s9/s9.messages.json")
    chat = _k(recs, "span", kind="chat")[0].data
    assert (chat["model"], chat["tokens_in"], chat["tokens_out"], chat["cache_read"], chat["cache_write"]) == ("model-s", 9, 4, 2, 1)
    assert [t.turn for t in _k(recs, "turn")] == ["m1"]                             # a tool result is no prompt
    assert _k(recs, "text", role="tool_output")[0].data["span_id"] == "tu"


# ─── 9. Continue ─────────────────────────────────────────────────────────────

CONT = {"sessionId": "cs1", "title": "t", "workspaceDirectory": "file:///home/u/w", "chatModelTitle": "Model T",
        "history": [{"message": {"role": "user", "content": "hi"}, "contextItems": [{"content": "big"}]},
                    {"message": {"role": "assistant", "content": "yo", "usage": {"promptTokens": 30, "completionTokens": 4,
                                                                                "promptTokensDetails": {"cachedTokens": 10}}},
                     "contextItems": [], "promptLogs": [{"modelTitle": "Model T", "modelProvider": "openai", "prompt": "p",
                                                         "completion": "yo"}],
                     "toolCallStates": [{"toolCallId": "tc", "status": "errored",
                                         "toolCall": {"id": "tc", "type": "function",
                                                      "function": {"name": "read_file", "arguments": '{"filepath":"r.md"}'}},
                                         "output": [{"content": "denied"}]}]}]}


def test_continue_session():
    head = {"$file": {"mtime": "2026-12-10T10:00:00Z"}}
    recs = RF.parse_continue([head] + _slim("continue", [CONT]), "/h/.continue/sessions/cs1.json")
    assert _k(recs, "session")[0].data == {"cwd": "/home/u/w"}
    chat = _k(recs, "span", kind="chat")[0].data
    assert (chat["model"], chat["provider"], chat["tokens_in"], chat["cache_read"], chat["tokens_out"]) == ("Model T", "openai", 20, 10, 4)
    assert [r.data["status"] for r in recs if r.kind == "span" and "kind" not in r.data] == ["error"]
    assert RF.parse_continue([[{"sessionId": "x"}][0]], "/h/.continue/sessions/sessions.json") == []
    assert RF.parse_continue([CONT], "/x.json") == []                                  # no time: nothing invented


def test_continue_cli_session_total():
    s = {**CONT, "history": [CONT["history"][0]], "usage": {"promptTokens": 50, "completionTokens": 5, "totalCost": 0.1}}
    recs = RF.parse_continue([{"$file": {"mtime": T0}}, s], "/x.json")
    assert _k(recs, "span", name="session usage")[0].data["tokens_in"] == 50


# ─── 10. LM Studio ───────────────────────────────────────────────────────────

LMS = {"name": "chat", "createdAt": T0, "lastUsedModel": {"identifier": "qwen-lm"}, "systemPrompt": "s",
       "messages": [
           {"versions": [{"type": "singleStep", "role": "user", "content": [{"type": "text", "text": "q1"}]}], "currentlySelected": 0},
           {"versions": [{"type": "multiStep", "role": "assistant", "steps": [
               {"type": "contentBlock", "stepIdentifier": f"{T0 + 1000}-0.1", "style": {"type": "thinking"},
                "content": [{"type": "text", "text": "hmm"}],
                "genInfo": {"identifier": "qwen-lm", "loadModelConfig": {"fields": []},
                            "stats": {"promptTokensCount": 100, "predictedTokensCount": 30, "timeToFirstTokenSec": 0.25,
                                      "totalTimeSec": 2.0}}},
               {"type": "contentBlock", "stepIdentifier": f"{T0 + 3000}-0.2",
                "content": [{"type": "toolCallRequest", "callId": 42, "name": "fetch", "parameters": {"url": "https://a.test/x"}}]},
               {"type": "toolStatus", "callId": 42, "statusState": {"status": {"type": "toolCallFailed"}}},
               {"type": "contentBlock", "stepIdentifier": f"{T0 + 4000}-0.3", "content": [{"type": "text", "text": "answer"}]}]}],
            "currentlySelected": 0}]}


def test_lmstudio_conversation():
    recs = RF.parse_lmstudio(_slim("lmstudio", [LMS]), f"/h/.lmstudio/conversations/{T0}.conversation.json")
    t = _k(recs, "turn")[0]
    assert t.turn == "m0" and (t.ts - RF._at(T0)).total_seconds() == 1            # timed by the reply's first step
    chat = _k(recs, "span", kind="chat")[0].data
    assert (chat["tokens_in"], chat["tokens_out"], (chat["end"] - chat["start"]).total_seconds()) == (100, 30, 2.0)
    assert _k(recs, "end")[0].data["first_token_ms"] == 250
    assert [r.data["text"] for r in _k(recs, "text", role="reply")] == ["answer"]  # thinking left out
    assert _k(recs, "span", kind="execute_tool")[0].data["target"] == {"web": "a.test"}
    assert [r.data["status"] for r in recs if r.kind == "span" and "kind" not in r.data] == ["error"]


# ─── 11. Aider ───────────────────────────────────────────────────────────────

AIDER = """
# aider chat started at 2026-12-10 10:00:00

> Aider v0.86.1
> Main model: anthropic/claude-x with diff edit format, prompt cache
> Weak model: anthropic/haiku-x

#### add a docstring
#### to main.py

Sure, here is the change.

main.py
> Tokens: 12k sent, 3.4k cache write, 8.9k cache hit, 512 received.
Cost: $0.0034 message, $0.12 session.
> Applied edit to main.py
> Commit abc1234 docs: add docstring

#### /run pytest
> Running pytest
> Tokens: 2,345 sent, 1,100 received. Cost: $0.01 message, $0.05 session.
""".split("\n")


def test_aider_markdown():
    lines = [{"text": x} for x in AIDER]
    recs = RF.parse_aider([{"$file": {"line": 0}}] + lines, "/h/src/repo/.aider.chat.history.md")
    turns = _k(recs, "turn")
    assert len(turns) == 2 and turns[0].data["model"] == "anthropic/claude-x"
    assert [r.data["text"] for r in _k(recs, "text", role="prompt")] == ["add a docstring\nto main.py", "/run pytest"]
    assert [r.data["text"] for r in _k(recs, "text", role="reply")] == ["Sure, here is the change.\n\nmain.py"]
    a, b = _k(recs, "span", kind="chat")
    assert (a.data["tokens_in"], a.data["cache_write"], a.data["cache_read"], a.data["tokens_out"], a.data["cost_usd"]) \
        == (8600, 3400, 8900, 512, 0.0034)
    assert (b.data["tokens_in"], b.data["tokens_out"], b.data["cost_usd"]) == (2345, 1100, 0.01)
    assert [t.data["target"] for t in _k(recs, "span", kind="execute_tool")] == [{"file": "main.py"}, {"command": "git"},
                                                                                {"command": "pytest"}]
    # a later chunk (lines numbered from the header) never reuses the earlier chunk's ids
    later = RF.parse_aider([{"$file": {"line": 100, "mtime": "2026-12-10T11:00:00Z"}}] + lines[17:], "/h/src/repo/.aider.chat.history.md")
    assert not {r.data.get("span_id") for r in later if r.kind == "span"} & {r.data.get("span_id") for r in recs if r.kind == "span"}


# ─── 12. Cursor agent transcripts ────────────────────────────────────────────

CUR = [{"role": "user", "message": {"content": [{"type": "text", "text": "<user_query>fix</user_query>"}]}},
       {"role": "assistant", "message": {"content": [{"type": "text", "text": "reading"},
                                                     {"type": "tool_use", "name": "Read", "input": {"path": "C:/w/a.py"}},
                                                     {"type": "tool_use", "name": "Shell", "input": {"command": "git diff"}}]}},
       {"type": "turn_ended", "status": "error", "error": "x"}]
CUR_PATH = "/h/.cursor/projects/c-w-proj/agent-transcripts/aaaa1111-0000/aaaa1111-0000.jsonl"


def test_cursor_agent_transcript():
    head = {"$file": {"line": 5, "mtime": "2026-12-10T10:00:00Z"}}
    recs = RF.parse_cursor_agent([head] + _slim("cursor-agent", CUR), CUR_PATH)
    assert {r.session for r in recs} == {"aaaa1111-0000"} and _k(recs, "session")[0].data == {"cwd": "c-w-proj"}
    assert [t.turn for t in _k(recs, "turn")] == ["aaaa1111:5"]
    assert [t.data["target"] for t in _k(recs, "span", kind="execute_tool")] == [{"file": "C:/w/a.py"}, {"command": "git"}]
    assert _k(recs, "end")[0].data == {"aborted": True}
    assert RF.parse_cursor_agent(CUR, CUR_PATH) == []                     # no file time: nothing invented
    sub = RF.parse_cursor_agent([head] + CUR, CUR_PATH.replace("aaaa1111-0000.jsonl", "subagents/bbbb.jsonl"))
    assert {r.session for r in sub} == {"aaaa1111-0000"} and not _k(sub, "turn") and not _k(sub, "text", role="reply")
    assert all(r.data.get("agent_name") == "sub-agent" for r in _k(sub, "span", kind="execute_tool"))


# ─── chat names (titles) ─────────────────────────────────────────────────────

def _titles(recs):
    """Each session's name as the store would keep it (timeless records; the latest wins)."""
    out = {}
    for r in recs:
        if r.kind == "session" and "title" in r.data:
            assert r.ts is None
            out[r.session] = r.data["title"]
    return out


def test_vscode_custom_title_from_whole_file_and_journal():
    sid = VS_LEGACY["sessionId"]
    assert _titles(RF.parse_vscode_chat(_slim("vscode-copilot-chat", [{**VS_LEGACY, "customTitle": "Fix tests"}]), "/x.json")) \
        == {sid: "Fix tests"}
    log = [{"kind": 0, "v": {**VS_LEGACY, "customTitle": "Draft"}}, {"kind": 1, "k": ["customTitle"], "v": "Renamed"}]
    assert _titles(RF.parse_vscode_chat(_slim("vscode-copilot-chat", log), "/h/ws/a/chatSessions/x.jsonl")) == {sid: "Renamed"}
    assert _titles(RF.parse_vscode_chat([VS_LEGACY], "/x.json")) == {}                  # unnamed: the prompt is used


def test_gemini_summary_from_set_metadata_and_legacy():
    sk = "session-2026-12-10T10-00-g1234567"
    lines = [{**GM_META, "summary": "First"}, GM_USER, {"$set": {"summary": "Explain the parser"}}]
    assert _titles(RF.parse_gemini(_slim("gemini-cli", lines), GM_PATH)) == {sk: "Explain the parser"}
    legacy = {**GM_META, "summary": "Old name", "messages": [GM_USER]}
    assert _titles(RF.parse_gemini(_slim("gemini-cli-legacy", [legacy]), GM_PATH.replace(".jsonl", ".json"))) == {sk: "Old name"}
    assert _titles(RF.parse_gemini(_slim("gemini-cli", [GM_META, GM_USER]), GM_PATH)) == {}


def test_qwen_custom_title_line_is_sent_without_the_rest_of_its_payload():
    named = [_qw(uuid="t1", timestamp="2026-12-10T10:00:05Z", type="system", subtype="custom_title",
                 systemPayload={"customTitle": "Auto name", "titleSource": "auto", "other": "x" * 50}),
             _qw(uuid="t2", timestamp="2026-12-10T10:00:06Z", type="system", subtype="custom_title",
                 systemPayload={"customTitle": "Renamed"})]
    sent = _slim("qwen-code", QW + named)
    assert sent[-2]["systemPayload"] == {"customTitle": "Auto name"}          # pick: nothing else of the payload
    recs = RF.parse_qwen(sent, "/h/.qwen/projects/-w-q/chats/q1.jsonl")
    assert _titles(recs) == {"q1": "Renamed"}
    assert _sig([r for r in recs if "title" not in r.data]) == _sig(RF.parse_qwen(_slim("qwen-code", QW), "/q1.jsonl"))


def test_jan_thread_title_but_not_the_new_thread_placeholder():
    msg = {"id": "m1", "role": "user", "created_at": T0, "content": [{"type": "text", "text": {"value": "hello"}}]}
    path = "/h/AppData/Roaming/Jan/data/threads/t1/messages.jsonl"
    for title, want in (("Greeting", {"t1": "Greeting"}), ("New Thread", {}), (None, {})):
        head = {"$file": {"siblings": {"thread.json": {"id": "t1", "title": title}}}}
        assert _titles(RF.parse_jan([head, msg], path)) == want


def test_kiro_session_and_cli_titles():
    head = {"$file": {"siblings": {"session.json": {"sessionId": "sess_1", "title": "Fix login"}}}}
    line = _kv("u1", 0, type="user", content="fix it")
    assert _titles(RF.parse_kiro([head, line], "/h/.kiro/sessions/0123/sess_1/messages.jsonl")) == {"sess_1": "Fix login"}
    assert _titles(RF.parse_kiro([head, line], "/h/.kiro/sessions/0123/sess_1/sub-executions/x.jsonl")) == {}
    cli = {"$file": {"siblings": {"{stem}.json": {"session_id": "c1", "title": "Read docs", "created_at": "2026-12-10T10:00:00Z"}}}}
    assert _titles(RF.parse_kiro([cli], "/h/.kiro/sessions/cli/c1.jsonl")) == {"c1": "Read docs"}


def test_continue_title_but_not_new_session():
    head = {"$file": {"mtime": "2026-12-10T10:00:00Z"}}
    assert _titles(RF.parse_continue([head, {**CONT, "title": "Greeting"}], "/x/cs1.json")) == {"cs1": "Greeting"}
    assert _titles(RF.parse_continue([head, {**CONT, "title": "New Session"}], "/x/cs1.json")) == {}


def test_lmstudio_conversation_name():
    path = f"/h/.lmstudio/conversations/{T0}.conversation.json"
    assert _titles(RF.parse_lmstudio(_slim("lmstudio", [{**LMS, "name": "Weather"}]), path)) == {str(T0): "Weather"}
    assert _titles(RF.parse_lmstudio(_slim("lmstudio", [{**LMS, "name": "New Chat"}]), path)) == {}

