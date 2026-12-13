"""readers_jetbrains: Junie and JetBrains AI Assistant agent chats. All fixtures are small synthetic records shaped like
each program's own format; nothing here reads a real user's files."""
import base64
import json
import os

os.environ.setdefault("SESSION_SECRET", "test-readers-jetbrains")

import pytest  # noqa: E402

from grc.modules.ai_observability import local_usage as LU  # noqa: E402
from grc.modules.ai_observability import readers_jetbrains as RJ  # noqa: E402

CAP = LU.STRING_CAP_TEXT
T0 = 1796896800000      # 2026-12-10T10:00:00Z in ms
MTIME = "2026-12-10T10:05:00.000000Z"


def _k(recs, rk, **m):
    return [r for r in recs if r.kind == rk and all(r.data.get(a) == b for a, b in m.items())]


def _sig(recs):
    return [(r.kind, r.session, r.turn, r.ts, json.dumps(r.data, sort_keys=True, default=str)) for r in recs]


def _head(line=0):
    return {"$file": {"line": line, "mtime": MTIME, "siblings": {}}}


# ─── registry ────────────────────────────────────────────────────────────────

def test_sources_are_registered_with_parsers():
    for key, s in RJ.SOURCES.items():
        assert {"name", "format", "kind", "globs"} <= set(s), key
        assert s["kind"] in ("jsonl", "markdown"), key
        assert LU.PARSERS[s["format"]] is RJ.PARSERS[s["format"]]
        assert LU.USAGE_SOURCES[key] is s
        assert not any(g.startswith("~/**") for g in s["globs"])


@pytest.mark.parametrize("key,rel", [
    ("junie", ".junie/sessions/session-261210-100000-ab12/events.jsonl"),
    ("jetbrains-ai-assistant", "AppData/Roaming/JetBrains/IntelliJIdea2026.2/aia-task-history/c1.events"),
    ("jetbrains-ai-assistant", "Library/Application Support/JetBrains/PyCharm2025.3/aia-task-history/c1.events"),
    ("jetbrains-ai-assistant", ".config/JetBrains/Rider2026.1/aia-task-history/c1.events"),
])
def test_globs_match_each_os(key, rel):
    assert LU.match(rel, LU.all_globs(RJ.SOURCES[key]["globs"]))


def test_globs_do_not_reach_other_folders():
    g = LU.all_globs(RJ.SOURCES["jetbrains-ai-assistant"]["globs"])
    assert not LU.match("AppData/Roaming/JetBrains/IntelliJIdea2026.2/workspace/x.xml", g)
    assert not LU.match(".junie/sessions/s1/state.json", LU.all_globs(RJ.SOURCES["junie"]["globs"]))
    for r in LU.roots(g):
        assert LU.root_depth(g, r) is not None


# ─── Junie ───────────────────────────────────────────────────────────────────

def _ae(kind, ts, **kw):
    return {"kind": "SessionA2uxEvent", "taskId": "task-1", "timestampMs": ts,
            "event": {"state": "IN_PROGRESS", "agentEvent": {"kind": kind, "agent": {"kind": "MainAgent"}, **kw}}}


def _junie_lines():
    return [
        {"kind": "UserPromptEvent", "requestId": "req-1", "prompt": "fix the loop", "presentablePrompt": "fix the loop",
         "timestampMs": T0},
        {"kind": "TaskStartedEvent", "taskId": "task-1", "timestampMs": T0 + 10},
        _ae("CurrentDirectoryUpdatedEvent", T0 + 20, currentDirectory="/w/demo"),
        _ae("ViewFilesBlockUpdatedEvent", T0 + 1000, stepId="st-1", status="COMPLETED",
            files=[{"relativePath": "/w/demo/a.go"}, {"relativePath": "/w/demo/b.go"}]),
        _ae("TerminalBlockUpdatedEvent", T0 + 2000, stepId="st-2", status="IN_PROGRESS", command="go test ./..."),
        _ae("TerminalBlockUpdatedEvent", T0 + 3000, stepId="st-2", status="FAILED", command="go test ./...",
            output="FAIL demo", presentableOutput="FAIL", exitCode=1),
        _ae("LlmResponseMetadataEvent", T0 + 3100, modelUsage=[
            {"model": "claude-sonnet-4-5", "inputTokens": 1200, "outputTokens": 80, "cacheInputTokens": 300,
             "cacheCreateTokens": 0, "cost": 0.0}]),
        _ae("FileChangesBlockUpdatedEvent", T0 + 4000, stepId="st-3", status="COMPLETED", changes=[
            {"beforeContent": {"text": "old secret"}, "afterContent": {"text": "new"},
             "beforeRelativePath": "/w/demo/a.go", "afterRelativePath": "/w/demo/a.go"}]),
        _ae("MarkdownBlockUpdatedEvent", T0 + 5000, stepId="st-4", text="Partial"),
        _ae("MarkdownBlockUpdatedEvent", T0 + 5100, stepId="st-4", text="Partial answer, now whole."),
        _ae("ResultBlockUpdatedEvent", T0 + 6000, stepId="st-5", result="Fixed the bound.", cancelled=False),
        {"kind": "TaskState", "state": "COMPLETED", "timestampMs": T0 + 6100},
    ]


def _junie(lines, path="/home/u/.junie/sessions/session-1/events.jsonl", line=0):
    spec = RJ.SOURCES["junie"]
    return RJ.parse_junie([_head(line)] + [LU.slim(o, spec, CAP) for o in lines], path)


def test_junie_session():
    recs = _junie(_junie_lines())
    assert {r.session for r in recs} == {"session-1"}
    (turn,) = _k(recs, "turn")
    assert turn.turn == "req-1" and turn.data["name"] == "Junie"
    assert [r.data["text"] for r in _k(recs, "text", role="prompt")] == ["fix the loop"]
    assert _k(recs, "session")[0].data == {"cwd": "/w/demo"}
    reads = _k(recs, "span", tool_name="read")
    assert [r.data["target"]["file"] for r in reads] == ["/w/demo/a.go", "/w/demo/b.go"]
    term = _k(recs, "span", tool_name="terminal")
    assert len(term) == 2 and {r.data["span_id"] for r in term} == {"st-2"}
    assert term[0].data["target"] == {"command": "go"} and term[1].data["status"] == "error"
    assert [r.data["text"] for r in _k(recs, "text", role="tool_output")] == ["FAIL demo"]
    (chat,) = _k(recs, "span", kind="chat")
    assert (chat.data["model"], chat.data["provider"], chat.data["tokens_in"], chat.data["tokens_out"],
            chat.data["cache_read"]) == ("claude-sonnet-4-5", "anthropic", 1200, 80, 300)
    assert "cache_write" not in chat.data
    (edit,) = _k(recs, "span", tool_name="edit")
    assert edit.data["target"] == {"file": "/w/demo/a.go"}
    assert sorted(r.data["text"] for r in _k(recs, "text", role="reply")) == ["Fixed the bound.", "Partial answer, now whole."]
    assert all(r.turn == "req-1" for r in recs if r.kind in ("span", "text"))
    assert not _k(recs, "end")


def test_junie_drops_file_contents_and_is_stable():
    spec = RJ.SOURCES["junie"]
    slim = [LU.slim(o, spec, CAP) for o in _junie_lines()]
    assert "old secret" not in json.dumps(slim) and "presentableOutput" not in json.dumps(slim)
    assert _sig(_junie(_junie_lines())) == _sig(_junie(_junie_lines()))


def test_junie_later_chunk_joins_by_time_and_headless_opens_a_turn():
    later = _junie(_junie_lines()[4:], line=4)
    assert not _k(later, "turn") and all(r.turn is None for r in later if r.kind in ("span", "text"))
    headless = _junie([{"kind": "TaskStartedEvent", "taskId": "task-9", "timestampMs": T0},
                       _ae("ResultBlockUpdatedEvent", T0 + 50, result="done", cancelled=True)])
    assert [r.turn for r in _k(headless, "turn")] == ["task-9"]
    assert _k(headless, "end")[0].data == {"aborted": True}


def test_junie_old_lines_without_time_use_the_file_time():
    recs = _junie([{"kind": "UserPromptEvent", "requestId": "r", "prompt": "hi"}])
    assert recs and all(r.ts == LU._ts("2026-12-10T10:05:00Z") for r in recs)


# ─── AI Assistant agent chats ────────────────────────────────────────────────

AGENT = {"id": "acp.registry.example-agent"}


def _b64(o):
    return base64.b64encode(json.dumps(o).encode()).decode()


def _block(i, kind, **ev):
    return {"type": "com.intellij.ml.llm.chat.shared.ChatSessionMessageBlockEvent", "id": {"id": i}, "agentId": AGENT,
            "event": {"kind": f"com.intellij.ml.llm.aui.events.api.{kind}", **ev}}


def _events(agent=AGENT):
    recs = [
        {"type": "com.intellij.ml.llm.chat.shared.ChatSessionUserPromptEvent", "id": {"id": 1}, "prompt": "why flaky",
         "attachments": [{"name": "main.go", "url": "file:///w/main.go"}], "agentId": agent},
        _block(2, "ToolBlockUpdatedEvent", stepId="tos", text="Terms", status="COMPLETED", toolType="TermsOfService"),
        _block(3, "MarkdownBlockUpdatedEvent", stepId="s1", textChunk="Running the test "),
        _block(4, "MarkdownBlockUpdatedEvent", stepId="s1", textChunk="a few times."),
        _block(5, "TerminalBlockUpdatedEvent", stepId="call_a", status="FAILED", command="go test ./notes",
               output="FAIL TestList", commandLanguage="shell"),
        _block(6, "ViewFilesBlockUpdatedEvent", stepId="call_b", status="COMPLETED", files=[{"path": "notes/list.go"}]),
        _block(7, "ToolBlockUpdatedEvent", stepId="call_c", text="Search for List", status="COMPLETED", toolType="Search"),
        _block(8, "FileChangesBlockUpdatedEvent", stepId="call_d", status="COMPLETED", changes=[
            {"beforeContent": {"text": "a"}, "afterContent": {"text": "b"}, "beforePath": "notes/list.go",
             "afterPath": "notes/list.go"}]),
        _block(9, "ResultBlockUpdatedEvent", result="Sorted by id now.", changes=[]),
    ]
    return ["AUI_EVENTS_V1"] + [_b64(r) for r in recs]


def _aia(texts, cap=CAP, path="/home/u/.config/JetBrains/IntelliJIdea2026.2/aia-task-history/chat-1.events", line=0):
    return RJ.parse_ai_assistant([_head(line)] + [{"text": LU.cut_utf8(t, cap)} for t in texts], path)


def test_ai_assistant_chat():
    recs = _aia(_events())
    assert {r.session for r in recs} == {"chat-1"}
    assert _k(recs, "session")[0].data == {"version": "IntelliJIdea2026.2"}
    (turn,) = _k(recs, "turn")
    assert turn.turn == "p1" and turn.data["name"] == "AI Assistant (example-agent)"
    assert [r.data["text"] for r in _k(recs, "text", role="prompt")] == ["why flaky"]
    assert sorted(r.data["text"] for r in _k(recs, "text", role="reply")) == ["Running the test a few times.",
                                                                              "Sorted by id now."]
    tools = {r.data["tool_name"]: r.data for r in _k(recs, "span", kind="execute_tool")}
    assert set(tools) == {"terminal", "read", "Search", "edit"}           # the terms-of-service block is UI
    assert tools["terminal"]["status"] == "error" and tools["terminal"]["target"] == {"command": "go"}
    assert tools["terminal"]["agent_name"] == "example-agent"
    assert tools["read"]["target"] == {"file": "notes/list.go"} and tools["edit"]["target"] == {"file": "notes/list.go"}
    assert all(r.turn == "p1" and r.ts == LU._ts("2026-12-10T10:05:00Z") for r in recs if r.kind != "session")
    assert _sig(recs) == _sig(_aia(_events()))


def test_ai_assistant_needs_the_file_time():
    path = "/u/.config/JetBrains/GoLand2026.1/aia-task-history/c.events"
    assert RJ.parse_ai_assistant([{"text": t} for t in _events()], path) == []


@pytest.mark.parametrize("agent", [{"id": "acp.registry.codex-acp"}, {"id": "acp.registry.junie"},
                                   "acp.registry.github-copilot", {"id": "acp.registry.claude-acp"}])
def test_ai_assistant_leaves_agents_with_their_own_store(agent):
    texts = _events(agent)
    texts = texts[:2] + [_b64({**json.loads(base64.b64decode(t)), "agentId": agent}) for t in texts[2:]]
    assert _aia(texts) == []


def test_ai_assistant_cut_lines_keep_steps_without_text():
    recs = _aia(_events(), cap=LU.STRING_CAP_NO_TEXT)
    assert [r.turn for r in _k(recs, "turn")] == ["p1"]
    long = _block(10, "TerminalBlockUpdatedEvent", stepId="call_z", status="COMPLETED", command="make all",
                  output="x" * 4000)
    cut = _aia([_b64(long)], cap=LU.STRING_CAP_NO_TEXT, line=10)
    (span,) = _k(cut, "span", tool_name="terminal")
    assert span.data["span_id"] == "call_z" and span.data["target"] == {"command": "make"}
    assert span.data["agent_name"] == "example-agent"
    assert not _k(cut, "text", role="tool_output")
    prompt = {"type": "com.intellij.ml.llm.chat.shared.ChatSessionUserPromptEvent", "id": {"id": 11}, "prompt": "p" * 2000,
              "attachments": [], "agentId": AGENT}
    cut = _aia([_b64(prompt)], cap=LU.STRING_CAP_NO_TEXT, line=11)
    assert [r.turn for r in _k(cut, "turn")] == ["p11"] and not _k(cut, "text")


def test_ai_assistant_ignores_junk_lines():
    assert _aia(["AUI_EVENTS_V1", "", "not base64 !!", _b64(["a list"])]) == _k(_aia(["AUI_EVENTS_V1"]), "session")


# ─── Junie session names (~/.junie/sessions/index.jsonl) ─────────────────────

def test_junie_index_gives_session_names():
    assert LU.match(".junie/sessions/index.jsonl", LU.all_globs(RJ.SOURCES["junie"]["globs"]))
    lines = [{"sessionId": "session-1", "createdAt": T0, "updatedAt": T0, "projectDir": "/w/demo", "taskName": "Fix loop"},
             {"sessionId": "session-2", "createdAt": T0, "updatedAt": T0, "projectDir": "/w/demo", "taskName": ""},
             {"sessionId": "session-1", "createdAt": T0, "updatedAt": T0 + 5, "projectDir": "/w/demo",
              "taskName": "Fix the loop bound"}]
    recs = _junie(lines, path="/home/u/.junie/sessions/index.jsonl")
    assert all(r.kind == "session" and r.ts is None for r in recs)
    assert {r.session: r.data["title"] for r in recs} == {"session-1": "Fix the loop bound"}
    assert not [r for r in _junie(_junie_lines()) if "title" in r.data]          # events carry no name


def test_junie_tool_output_kept_to_the_tool_cap_and_sub_agent_steps_marked():
    sub = {"kind": "SubAgent", "id": "sub-7"}
    lines = _junie_lines()[:2] + [
        _ae("TerminalBlockUpdatedEvent", T0 + 2000, stepId="st-9", status="COMPLETED", command="make", output="o" * 20000),
        dict(_ae("ToolBlockUpdatedEvent", T0 + 2500, stepId="st-10", status="COMPLETED", toolType="Search", text="find x",
                 details="in src/", output="2 hits"), event={"agentEvent": {
                     "kind": "ToolBlockUpdatedEvent", "agent": sub, "stepId": "st-10", "status": "COMPLETED",
                     "toolType": "Search", "text": "find x", "details": "in src/", "output": "2 hits"}}),
        dict(_ae("MarkdownBlockUpdatedEvent", T0 + 2600), event={"agentEvent": {
            "kind": "MarkdownBlockUpdatedEvent", "agent": sub, "stepId": "st-11", "text": "searched"}}),
    ]
    recs = _junie(lines)
    outs = {r.data["span_id"]: r.data for r in _k(recs, "text", role="tool_output")}
    assert len(outs["st-9"]["text"]) == LU.TOOL_TEXT_CAP and "agent" not in outs["st-9"]
    assert outs["st-10"]["agent"] == "sub-7" and json.loads(_k(recs, "text", role="tool_input")[-1].data["text"]) == \
        {"title": "find x", "details": "in src/"}
    assert [(r.data["text"], r.data.get("agent")) for r in _k(recs, "text", role="reply")] == [("searched", "sub-7")]
    assert all(r.turn == "req-1" for r in recs if r.kind in ("span", "text"))
