"""AI usage read off local AI programs' session files (Claude Code, Codex): the server reader (local_usage), the
agentless listing / reading scripts (ai_usage_agentless) and parity with the Go agent's line shaping (ai_usage.go).

All fixtures are small synthetic JSONL lines; nothing here reads a real user's files."""
import base64
import json
import os
import shutil
import subprocess
import sys

os.environ.setdefault("SESSION_SECRET", "test-local-usage")

import pytest

from grc.modules.ai_observability import local_usage as LU
from grc.modules.compliance_plugins.services import ai_usage_agentless as A
from grc.modules.compliance_plugins.runners.ssh_runner import _is_command_safe as ssh_safe
from grc.modules.compliance_plugins.runners.winrm_runner import _is_command_safe as ps_safe

CC = LU.USAGE_SOURCES["claude-code"]
CX = LU.USAGE_SOURCES["codex"]
CAP = LU.STRING_CAP_TEXT


def _spec():
    return {"sources": [LU._source_spec(k, v) for k, v in LU.USAGE_SOURCES.items()],
            "since": "2026-12-09T00:00:00Z", "text": True, "string_cap": CAP}


# ─── synthetic session lines ─────────────────────────────────────────────────

S1 = "11111111-2222-3333-4444-555555555555"


def _cc(**kw):
    base = {"sessionId": S1, "timestamp": "2026-12-10T10:00:00Z", "uuid": "u0"}
    base.update(kw)
    return base


CC_PROMPT = _cc(type="user", uuid="u1", promptId="p1", cwd="/w/proj", version="2.1.0", gitBranch="main", entrypoint="cli",
                message={"role": "user", "content": "please list the files"})
CC_META = _cc(type="user", uuid="u2", promptId="p1", isMeta=True, timestamp="2026-12-10T10:00:01Z",
              message={"role": "user", "content": "meta note"})
CC_REMINDER = _cc(type="user", uuid="u3", promptId="p1", timestamp="2026-12-10T10:00:02Z",
                  message={"role": "user", "content": "<system-reminder>injected</system-reminder>"})
CC_ASSISTANT = _cc(type="assistant", uuid="a1", timestamp="2026-12-10T10:00:05Z", requestId="req_1",
                   message={"id": "msg_1", "model": "claude-test", "role": "assistant", "stop_reason": "tool_use",
                            "content": [{"type": "thinking", "thinking": "hmm", "signature": "SIG"},
                                        {"type": "text", "text": "listing now"},
                                        {"type": "tool_use", "id": "toolu_1", "name": "Bash",
                                         "input": {"command": "ls"}}],
                            "usage": {"input_tokens": 3, "output_tokens": 1, "cache_read_input_tokens": 100,
                                      "cache_creation_input_tokens": 10, "service_tier": "standard",
                                      "iterations": [{"input_tokens": 5, "output_tokens": 7,
                                                      "cache_read_input_tokens": 50,
                                                      "cache_creation_input_tokens": 20,
                                                      "cache_creation": {"ephemeral_5m_input_tokens": 20}},
                                                     {"input_tokens": 4, "output_tokens": 8}]}})
CC_RESULT = _cc(type="user", uuid="u4", promptId="p1", timestamp="2026-12-10T10:00:06Z",
                toolUseResult={"stdout": "a.txt"},
                message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "is_error": True,
                                                      "content": [{"type": "text", "text": "a.txt"},
                                                                  {"type": "image", "source": {"type": "base64",
                                                                                               "data": "QUJD"}}]}]})
CC_SIDE = _cc(type="assistant", uuid="a2", isSidechain=True, timestamp="2026-12-10T10:00:07Z",
              message={"id": "msg_2", "model": "claude-test", "content": [{"type": "text", "text": "sub"}],
                       "usage": {"input_tokens": 2, "output_tokens": 2}})
CC_OTHER = [{"type": "summary", "summary": "x", "leafUuid": "u1"},
            {"type": "file-history-snapshot", "messageId": "m", "snapshot": {}},
            {"type": "system", "subtype": "info", "content": "x", "sessionId": S1}]
CC_LINES = [CC_PROMPT, CC_META, CC_REMINDER, CC_ASSISTANT, CC_RESULT, CC_SIDE] + CC_OTHER

CX_SID = "0199aaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
CX_PATH = f"/home/bob/.codex/sessions/2026/12/10/rollout-2026-12-10T10-00-00-{CX_SID.upper()}.jsonl"


def _cx(typ, ts, **payload):
    return {"timestamp": ts, "type": typ, "payload": payload}


CX_LINES = [
    _cx("session_meta", "2026-12-10T10:00:00Z", id=CX_SID, cwd="/w/cx", cli_version="0.50.0",
        base_instructions={"text": "long"}),
    _cx("turn_context", "2026-12-10T10:00:01Z", turn_id="t1", model="gpt-test", cwd="/w/cx"),
    _cx("event_msg", "2026-12-10T10:00:02Z", type="task_started", turn_id="t1", started_at=1796896802),
    _cx("event_msg", "2026-12-10T10:00:02Z", type="user_message", turn_id="t1", message="fix the build"),
    _cx("response_item", "2026-12-10T10:00:04Z", type="function_call", name="shell", call_id="call_1",
        arguments='{"cmd":"make"}', turn_id="t1"),
    _cx("response_item", "2026-12-10T10:00:05Z", type="function_call_output", call_id="call_1", output="ok",
        turn_id="t1"),
    _cx("event_msg", "2026-12-10T10:00:06Z", type="token_count", turn_id="t1",
        info={"last_token_usage": {"input_tokens": 1000, "cached_input_tokens": 800, "output_tokens": 50}}),
    _cx("response_item", "2026-12-10T10:00:07Z", type="message", role="assistant", id="m1", turn_id="t1",
        content=[{"type": "output_text", "text": "fixed"}], encrypted_content="ENC"),
    _cx("event_msg", "2026-12-10T10:00:08Z", type="task_complete", turn_id="t1", duration_ms=6000,
        time_to_first_token_ms=350, last_agent_message="fixed"),
]


# ─── 1. slim / kept ──────────────────────────────────────────────────────────

def test_kept_keeps_only_listed_line_types():
    assert [LU.kept(o, CC) for o in CC_LINES] == [True] * 6 + [False] * 3
    assert all(LU.kept(o, CX) for o in CX_LINES)
    assert not LU.kept({"type": "compacted"}, CX)
    assert LU.kept({"id": "x", "thread_name": "n"}, CX)          # no type: a session_index.jsonl line (a name)


def test_slim_pick_keeps_listed_fields_and_their_children():
    out = LU.slim(CC_ASSISTANT, CC, CAP)
    assert "requestId" not in out                                # not picked
    assert "stop_reason" not in out["message"]                  # sibling of picked message.* fields
    assert set(out["message"]) == {"id", "model", "role", "content", "usage"}
    assert "service_tier" not in out["message"]["usage"]
    assert out["message"]["usage"]["iterations"][1] == {"input_tokens": 4, "output_tokens": 8}
    assert out["message"]["content"][2]["input"] == {"command": "ls"}   # under a picked path: kept whole
    p = LU.slim(CC_PROMPT, CC, CAP)
    assert "entrypoint" not in p and p["cwd"] == "/w/proj" and p["promptId"] == "p1"


def test_slim_drop_removes_list_item_fields():
    out = LU.slim(CC_ASSISTANT, CC, CAP)
    assert "signature" not in out["message"]["content"][0]
    assert out["message"]["content"][0]["thinking"] == "hmm"
    assert "cache_creation" not in out["message"]["usage"]["iterations"][0]
    res = LU.slim(CC_RESULT, CC, CAP)
    img = res["message"]["content"][0]["content"][1]
    assert img == {"type": "image", "source": {"type": "base64"}}    # message.content.*.content.*.source.data
    assert res.get("toolUseResult", {}) == {}     # only a started sub-agent's id is kept from it (none here)
    cx = [LU.slim(o, CX, CAP) for o in CX_LINES]
    assert "base_instructions" not in cx[0]["payload"] and "encrypted_content" not in cx[7]["payload"]


def test_slim_per_path_caps_and_star_list_paths():
    big = "x" * 9000
    o = _cc(type="user", message={"content": [{"type": "tool_result", "tool_use_id": "t", "content": big},
                                              {"type": "tool_result", "tool_use_id": "t2",
                                               "content": [{"type": "text", "text": big}]},
                                              {"type": "tool_use", "id": "t3", "input": big}]})
    c = LU.slim(o, CC, CAP)["message"]["content"]
    assert len(c[0]["content"]) == 8192                          # message.content.*.content
    assert len(c[1]["content"][0]["text"]) == 8192              # message.content.*.content.*.text
    assert len(c[2]["input"]) == 8192                            # message.content.*.input
    cx = LU.slim(_cx("event_msg", "t", type="task_complete", last_agent_message=big, output=big), CX, CAP)
    assert len(cx["payload"]["last_agent_message"]) == 512 and len(cx["payload"]["output"]) == 8192


def test_slim_string_cap_applies_everywhere_and_caps_never_exceed_it():
    o = _cc(type="user", message={"role": "user", "content": "y" * 40000,
                                  "content_list": None})
    assert len(LU.slim(o, CC, CAP)["message"]["content"]) == CAP
    assert len(LU.slim(o, CC, 512)["message"]["content"]) == 512
    blk = _cc(type="user", message={"content": [{"type": "tool_result", "content": "z" * 3000}]})
    assert len(LU.slim(blk, CC, 100)["message"]["content"][0]["content"]) == 100   # min(path cap, string cap)
    assert LU.slim({"n": 5, "b": True, "x": None}, {"pick": [], "drop": []}, 1) == {"n": 5, "b": True, "x": None}


def test_tool_input_object_strings_are_capped():
    o = _cc(type="assistant", message={"id": "m", "content": [
        {"type": "tool_use", "id": "t", "name": "Write", "input": {"file_path": "/a", "content": "w" * 9000}}]})
    assert len(LU.slim(o, CC, CAP)["message"]["content"][0]["input"]["content"]) <= 8192


# ─── 2. match / roots ────────────────────────────────────────────────────────

@pytest.mark.parametrize("rel,key", [
    (".claude/projects/C--Users-bob-proj/abc.jsonl", "claude-code"),
    (".claude/projects/-home-bob-proj/abc/subagents/agent-1.jsonl", "claude-code"),
    (".claude\\projects\\p\\abc.jsonl", "claude-code"),
    (".codex/sessions/2026/12/10/rollout-x.jsonl", "codex"),
    (".codex/archived_sessions/rollout-x.jsonl", "codex"),
])
def test_match_positive(rel, key):
    assert LU.match(rel, LU.USAGE_SOURCES[key]["globs"])
    other = "codex" if key == "claude-code" else "claude-code"
    assert not LU.match(rel, LU.USAGE_SOURCES[other]["globs"])


@pytest.mark.parametrize("rel", [
    ".claude/projects/abc.jsonl",                                 # no project folder
    ".claude/projects/p/abc.json",
    ".claude/projects/p/abc/tool-results/x.jsonl",                # not subagents
    ".claude/projects/p/abc/subagents/deep/x.jsonl",
    ".claude/todos/x.jsonl",
    ".codex/sessions/2026/12/x.jsonl",                            # one level short
    ".codex/sessions/2026/12/10/extra/x.jsonl",
    "x/.claude/projects/p/abc.jsonl",
])
def test_match_negative(rel):
    assert not any(LU.match(rel, s["globs"]) for s in LU.USAGE_SOURCES.values())


def test_roots():
    assert LU.roots(CC["globs"]) == [".claude/projects", ".config/claude/projects"]
    assert LU.roots(CX["globs"]) == [".codex"]                    # session_index.jsonl sits in .codex itself
    assert LU.roots(["~/a/b/*.x", "~/a/*.y"]) == ["a"]           # a parent replaces its child
    assert LU.roots(["~/a/*.y", "~/a/b/*.x"]) == ["a"]


# ─── 3. parsers ──────────────────────────────────────────────────────────────

def _kinds(recs, rec_kind, **match):
    return [r for r in recs if r.kind == rec_kind and all(r.data.get(k) == v for k, v in match.items())]


def test_parse_claude_code_records():
    lines = [LU.slim(o, CC, CAP) for o in CC_LINES if LU.kept(o, CC)]
    recs = LU.parse_claude_code(lines, "/home/bob/.claude/projects/p/s.jsonl")
    assert {r.session for r in recs} == {S1}
    sess = [r for r in recs if r.kind == "session"]
    assert sess and {k: sess[0].data[k] for k in ("cwd", "version")} == {"cwd": "/w/proj", "version": "2.1.0"}
    turns = [r for r in recs if r.kind == "turn"]
    assert [(t.turn, t.data["name"]) for t in turns] == [("p1", "Claude Code")]     # meta + reminder: no turn
    prompts = _kinds(recs, "text", role="prompt")
    assert [p.data["text"] for p in prompts] == ["please list the files"]
    chat = _kinds(recs, "span", kind="chat")
    main = [c for c in chat if c.data["span_id"] == "msg_1"][0]
    assert main.data["model"] == "claude-test" and main.data["provider"] == "anthropic"
    assert (main.data["tokens_in"], main.data["tokens_out"], main.data["cache_read"], main.data["cache_write"]) \
        == (9, 15, 100, 20)                                        # max(top level, sum of iterations)
    assert main.data["agent_name"] is None
    tool = _kinds(recs, "span", kind="execute_tool")
    assert len(tool) == 1 and tool[0].data["span_id"] == "toolu_1" and tool[0].data["parent_span_id"] == "msg_1"
    assert tool[0].data["tool_name"] == "Bash"
    tin = _kinds(recs, "text", role="tool_input")
    assert len(tin) == 1 and json.loads(tin[0].data["text"]) == {"command": "ls"} and tin[0].data["span_id"] == "toolu_1"
    tout = _kinds(recs, "text", role="tool_output")
    assert len(tout) == 1 and tout[0].data["text"] == "a.txt\n\n[image]"
    end_span = [r for r in recs if r.kind == "span" and r.data.get("span_id") == "toolu_1" and "kind" not in r.data]
    assert end_span and end_span[0].data["status"] == "error"
    assert [r.data["text"] for r in _kinds(recs, "text", role="reply") if not r.data.get("agent")] == ["listing now"]
    side = [c for c in chat if c.data["span_id"] == "msg_2"][0]
    assert side.data["agent_name"] == "sub-agent"                 # sub-agent: its step, and its text kept apart
    sub = [r for r in recs if r.kind == "text" and r.data.get("text") == "sub"]
    assert len(sub) == 1 and sub[0].data["agent"] and sub[0].turn is None


def test_parse_claude_code_skips_lines_without_session_or_time():
    assert LU.parse_claude_code([{"type": "user", "message": {"content": "x"}}], "p") == []
    assert LU.parse_claude_code([_cc(type="user", timestamp="bad", message={"content": "x"})], "p") == []


def test_parse_codex_records():
    lines = [LU.slim(o, CX, CAP) for o in CX_LINES if LU.kept(o, CX)]
    recs = LU.parse_codex(lines, CX_PATH)
    assert {r.session for r in recs} == {CX_SID}                   # from the file name, lower-cased
    assert any(r.kind == "session" and r.data.get("cwd") == "/w/cx" and r.data.get("version") == "0.50.0" for r in recs)
    turns = [r for r in recs if r.kind == "turn"]
    assert turns[0].data == {"name": "Codex", "model": "gpt-test"} and {t.turn for t in turns} == {"t1"}
    assert [r.data["text"] for r in _kinds(recs, "text", role="prompt")] == ["fix the build"]
    tool = _kinds(recs, "span", kind="execute_tool")
    assert len(tool) == 1 and tool[0].data["span_id"] == "call_1" and tool[0].data["tool_name"] == "shell"
    assert _kinds(recs, "text", role="tool_input")[0].data["text"] == '{"cmd":"make"}'
    assert _kinds(recs, "text", role="tool_output")[0].data["text"] == "ok"
    chat = _kinds(recs, "span", kind="chat")
    assert len(chat) == 1
    assert (chat[0].data["tokens_in"], chat[0].data["cache_read"], chat[0].data["tokens_out"]) == (200, 800, 50)
    assert chat[0].data["provider"] == "openai"
    assert [r.data["text"] for r in _kinds(recs, "text", role="reply")] == ["fixed"]
    end = [r for r in recs if r.kind == "end"]
    assert len(end) == 1 and end[0].turn == "t1"
    assert end[0].data == {"duration_ms": 6000, "first_token_ms": 350, "aborted": False}


def test_parse_codex_session_from_meta_when_name_has_no_uuid():
    lines = [_cx("session_meta", "2026-12-10T10:00:00Z", id="sess-x"),
             _cx("event_msg", "2026-12-10T10:00:01Z", type="turn_aborted", turn_id="t9")]
    recs = LU.parse_codex(lines, "/home/b/.codex/archived_sessions/plain.jsonl")
    assert {r.session for r in recs} == {"sess-x"}
    assert [r.data["aborted"] for r in recs if r.kind == "end"] == [True]


# ─── 4. agentless pure functions ─────────────────────────────────────────────

def test_parse_listing_windows():
    text = "\r\n".join([
        "120\t1796896800\t\\\\?\\C:\\Users\\bob\\.claude\\projects\\p\\s.jsonl",
        "50\t1796896900\t\\\\?\\C:\\Users\\bob\\.claude\\projects\\p\\s\\subagents\\agent-1.jsonl",
        "70\t1796896850\t\\\\?\\C:\\Users\\amy lee\\.codex\\sessions\\2026\\12\\10\\r.jsonl",
        "9\t1796896999\t\\\\?\\C:\\Users\\bob\\.claude\\projects\\s.jsonl",          # wrong depth
        "9\t1796896999\t\\\\?\\C:\\Users\\bob\\.claude\\todos\\x.jsonl",             # not a source
        "garbage line", "", "x\t1\tC:\\Users\\bob\\.claude\\projects\\p\\s.jsonl",
    ])
    out = A.parse_listing(text, _spec(), windows=True)
    assert [(f["key"], f["user"], f["size"]) for f in out] == [
        ("claude-code", "bob", 50), ("codex", "amy lee", 70), ("claude-code", "bob", 120)]
    assert out[2]["path"] == "C:\\Users\\bob\\.claude\\projects\\p\\s.jsonl"     # \\?\ prefix removed
    assert out[0]["mtime"] == 1796896900.0


def test_parse_listing_linux():
    text = "\n".join([
        "10\t1796896800.5\t/home/bob/.claude/projects/-home-bob-x/s.jsonl",
        "20\t1796896900.25\t/root/.codex/sessions/2026/12/10/r.jsonl",
        "30\t1796896850\t/home/bob/.codex/archived_sessions/a.jsonl",
        "40\t1796896999\t/tmp/.claude/projects/p/s.jsonl",
        "40\t1796896999\t/home/bob/notes.jsonl",
        "40\t1796896999\t/home/s.jsonl",
    ])
    out = A.parse_listing(text, _spec(), windows=False)
    assert [(f["key"], f["user"], f["size"], f["mtime"]) for f in out] == [
        ("codex", "root", 20, 1796896900.25), ("codex", "bob", 30, 1796896850.0),
        ("claude-code", "bob", 10, 1796896800.5)]


def test_parse_listing_macos_stat_lines():
    text = "\n".join([
        "10 1796896800 /Users/bob/.claude/projects/-Users-bob-my proj/s 1.jsonl",     # spaces in the path
        "20 1796896900 /var/root/.codex/sessions/2026/12/10/r.jsonl",
        "30 1796896850 /Users/amy/.codex/archived_sessions/a.jsonl",
        "40 1796896999 /Users/amy/Library/x.jsonl",
        "40 1796896999 /private/tmp/.claude/projects/p/s.jsonl",
    ])
    out = A.parse_listing(text, _spec(), windows=False)
    assert [(f["key"], f["user"], f["size"], f["path"]) for f in out] == [
        ("codex", "root", 20, "/var/root/.codex/sessions/2026/12/10/r.jsonl"),
        ("codex", "amy", 30, "/Users/amy/.codex/archived_sessions/a.jsonl"),
        ("claude-code", "bob", 10, "/Users/bob/.claude/projects/-Users-bob-my proj/s 1.jsonl")]


def test_complete_lines():
    assert A.complete_lines(b'{"a":1}\n{"b":2}\n{"c"') == ([b'{"a":1}', b'{"b":2}'], 16)
    assert A.complete_lines(b'{"partial"') == ([], 0)
    assert A.complete_lines(b"x\r\ny\r\n") == ([b"x", b"y"], 6)
    assert A.complete_lines(b"") == ([], 0)


def test_parse_reads():
    a, b = base64.b64encode(b"abc\n").decode(), base64.b64encode(bytes(range(256))).decode()
    assert A.parse_reads(f"@@{a}\n@@\n@@{b}") == [b"abc\n", b"", bytes(range(256))]
    assert A.parse_reads("@@\r\n@@" + a + "\r\n") == [b"", b"abc\n"]
    assert A.parse_reads("") == []
    assert A.parse_reads("noise before\n@@" + a) == [b"abc\n"]


def test_win_groups_keep_each_command_under_budget():
    reqs = [(f"C:\\Users\\bob o'neil\\.claude\\projects\\C--Users-bob-o-neil-Desktop-proj-{i:03d}\\"
             f"{'0123abcd' * 4}-{i:04d}-aaaa-bbbb-cccccccccccc.jsonl", 123456789 * i, 8 << 20) for i in range(60)]
    groups = A._win_groups(reqs)
    assert [r for g in groups for r in g] == reqs                   # nothing lost, order kept
    assert len(groups) > 1
    for g in groups:
        assert len(A.win_read_script(g)) <= A._WIN_CMD_BUDGET
    assert A._win_groups([]) == []


PATHS_LINUX = ["/home/bob/.claude/projects/-home-bob-my proj/s.jsonl",
               "/home/o'neil/.claude/projects/p/it's here.jsonl",
               "/root/.codex/sessions/2026/12/10/rollout-x.jsonl"]
PATHS_WIN = ["C:\\Users\\bob\\.claude\\projects\\C--Users-bob-my-proj\\s.jsonl",
             "C:\\Users\\o'neil\\.claude\\projects\\p q\\it's here.jsonl",
             "C:\\Users\\amy lee\\.codex\\sessions\\2026\\12\\10\\rollout-x.jsonl"]


def test_windows_scripts_pass_the_winrm_filter():
    assert ps_safe(A.win_list_script(_spec())) == (True, "")
    assert ps_safe(A.win_read_script([(p, 0, 1 << 20) for p in PATHS_WIN])) == (True, "")
    for g in A._win_groups([(p, 1024, 8 << 20) for p in PATHS_WIN * 20]):
        assert ps_safe(A.win_read_script(g)) == (True, "")


def test_linux_read_script_passes_the_ssh_filter():
    assert ssh_safe(A.linux_read_script([(p, 0, 1 << 20) for p in PATHS_LINUX])) == (True, "")


def test_linux_list_script_passes_the_ssh_filter():
    assert ssh_safe(A.linux_list_script(_spec())) == (True, "")


def test_windows_read_script_with_new_folder_project_passes_the_filter():
    p = "C:\\Users\\bob\\.claude\\projects\\C--Users-bob-Desktop-New-folder\\s.jsonl"
    assert ps_safe(A.win_read_script([(p, 0, 1 << 20)]))[0]


def test_linux_read_script_with_filter_word_in_path_passes_the_filter():
    assert ssh_safe(A.linux_read_script([("/home/bob/.claude/projects/-home-bob-dd/s.jsonl", 0, 1 << 20)]))[0]


@pytest.mark.skipif(sys.platform != "win32" or not shutil.which("powershell.exe"), reason="needs Windows PowerShell")
def test_win_read_script_round_trip(tmp_path):
    d = tmp_path / "o'neil dir"
    d.mkdir()
    f = d / "it's a session.jsonl"
    data = b'{"type":"user","n":1}\n' * 500 + b'{"partial"'
    f.write_bytes(data)
    script = A.win_read_script([(str(f), 0, 4096), (str(f), 4096, 1 << 20), (str(d / "missing.jsonl"), 0, 10)])
    enc = base64.b64encode(script.encode("utf-16-le")).decode()
    out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
                         capture_output=True, text=True, timeout=60).stdout
    got = A.parse_reads(out)
    assert got == [data[:4096], data[4096:], b""]


@pytest.mark.skipif(not shutil.which("bash") or not shutil.which("base64"), reason="needs bash + coreutils")
def test_linux_read_script_round_trip(tmp_path):
    d = tmp_path / "o'neil dir"
    d.mkdir()
    f = d / "it's a session.jsonl"
    data = b'{"type":"user","n":1}\n' * 300
    f.write_bytes(data)
    posix = str(f).replace("\\", "/")
    script = A.linux_read_script([(posix, 0, 1000), (posix, 1000, 1 << 20)])
    out = subprocess.run(["bash", "-c", script], capture_output=True, timeout=60).stdout.decode()
    assert A.parse_reads(out) == [data[:1000], data[1000:]]


# ─── 5. parity with the Go agent (agent/ai_usage.go usageKept / usageSlim / usagePicked / usageCut) ─────────

def _go_cut(s: str, n: int) -> str:
    """usageCut: at most n UTF-8 bytes, never splitting a character."""
    b = s.encode("utf-8", "surrogatepass")
    while 0 < n < len(b) and (b[n] & 0xC0) == 0x80:
        n -= 1
    return b[:n].decode("utf-8", "surrogatepass")


def _go_picked(p, pick):
    return not pick or any(p == a or a.startswith(p + ".") or p.startswith(a + ".") for a in pick)


def _go_slim(v, s, cap, p=""):
    """Line-for-line port of usageSlim (Go measures string length in bytes)."""
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            q = f"{p}.{k}" if p else k
            if q in set(s["drop"]) or not _go_picked(q, s["pick"]):
                continue
            out[k] = _go_slim(x, s, cap, q)
        return out
    if isinstance(v, list):
        return [_go_slim(x, s, cap, p + ".*") for x in v]
    if isinstance(v, str):
        c = cap
        if p in s["caps"] and s["caps"][p] < c:
            c = s["caps"][p]
        return _go_cut(v, c) if len(v.encode("utf-8", "surrogatepass")) > c else v
    return v


def _go_kept(line, s):
    return all(isinstance(line.get(k), str) and line[k] in vals for k, vals in s["keep"].items())


def _wire(lines):
    return [json.dumps(x, sort_keys=True) for x in lines]


def test_parity_python_slim_equals_go_agent_on_ascii_session():
    raw = [json.loads(json.dumps(o)) for o in CC_LINES + [_cc(type="user", message={"content": [
        {"type": "tool_result", "tool_use_id": "t", "content": "r" * 3000}]})]]
    py = [LU.slim(o, CC, CAP) for o in raw if LU.kept(o, CC)]
    go = [_go_slim(o, CC, CAP) for o in raw if _go_kept(o, CC)]
    assert _wire(py) == _wire(go)
    py512 = [LU.slim(o, CX, 512) for o in CX_LINES if LU.kept(o, CX)]
    go512 = [_go_slim(o, CX, 512) for o in CX_LINES if _go_kept(o, CX)]
    assert _wire(py512) == _wire(go512)


def test_parity_non_ascii_text_is_cut_the_same():
    o = _cc(type="user", message={"content": [{"type": "tool_result", "tool_use_id": "t", "content": "é" * 3000}]})
    assert _wire([LU.slim(o, CC, CAP)]) == _wire([_go_slim(o, CC, CAP)])


# ─── formats beyond JSON lines (per-OS folders, whole files, databases, Markdown) ───

def test_os_globs_expand_app_data_folders_per_os():
    g = ["{appdata}/Code/User/workspaceStorage/*/chatSessions/*.json"]
    assert LU.os_globs(g, "windows") == ["~/AppData/Roaming/Code/User/workspaceStorage/*/chatSessions/*.json"]
    assert LU.os_globs(g, "darwin") == ["~/Library/Application Support/Code/User/workspaceStorage/*/chatSessions/*.json"]
    assert LU.os_globs(g, "linux") == ["~/.config/Code/User/workspaceStorage/*/chatSessions/*.json"]
    assert LU.roots(LU.os_globs(g, "linux")) == [".config/Code/User/workspaceStorage"]


def test_double_star_matches_any_number_of_folders():
    g = ["~/.kiro/sessions/**/messages.jsonl"]
    assert LU.match(".kiro/sessions/messages.jsonl", g)
    assert LU.match(".kiro/sessions/a/b/messages.jsonl", g)
    assert not LU.match(".kiro/sessions/a/other.jsonl", g)
    assert LU.roots(g) == [".kiro/sessions"]


def _db(path, rows):
    import sqlite3
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE IF NOT EXISTS m (id INTEGER PRIMARY KEY, body TEXT, at DATETIME, pic BLOB)")
    con.executemany("INSERT INTO m (body, at, pic) VALUES (?, ?, ?)", rows)
    con.commit()
    con.close()


SQL_SRC = {"key": "x", "kind": "sqlite", "max_rows": 2,
           "queries": [{"query": "SELECT id, body, CAST(at AS TEXT) AS at, pic FROM m", "cursor": "id"},
                       {"query": "SELECT * FROM no_such_table", "cursor": "id"}]}


def test_sqlite_rows_follow_the_cursor_and_skip_a_missing_table(tmp_path):
    f = str(tmp_path / "app.db")
    _db(f, [("a", "2026-12-12 10:00:00", b"\x00\xff"), ("b", "2026-12-12 10:01:00", None), ("c", "2026-12-12 10:02:00", None)])
    rows, cur = LU.sqlite_rows(f, SQL_SRC, {})
    assert [r["body"] for r in rows] == ["a", "b"] and cur == {"0": 2}
    assert rows[0]["pic"] == "base64:AP8=" and rows[0]["at"] == "2026-12-12 10:00:00" and rows[0]["_q"] == 0
    rows, cur = LU.sqlite_rows(f, SQL_SRC, cur)
    assert [r["body"] for r in rows] == ["c"] and cur == {"0": 3}
    rows, cur = LU.sqlite_rows(f, SQL_SRC, cur)
    assert rows == [] and cur == {"0": 3}


def test_agentless_database_copy_reads_the_wal_too(tmp_path):
    import sqlite3
    f = str(tmp_path / "live.db")
    con = sqlite3.connect(f)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute("CREATE TABLE m (id INTEGER PRIMARY KEY, body TEXT, at DATETIME, pic BLOB)")
    con.execute("INSERT INTO m (body) VALUES ('only in the wal')")
    con.commit()
    data, wal = open(f, "rb").read(), open(f + "-wal", "rb").read()
    con.close()
    assert wal, "the row must still be in the -wal file"
    rows, cur = A._db_rows(data, wal, SQL_SRC, {}, "/x/live.db")
    assert [r["body"] for r in rows] == ["only in the wal"] and cur == {"0": 1}


def test_marker_and_position_keys_belong_to_their_file():
    assert A._file_of("m|/a/b.db") == "/a/b.db"
    assert A._file_of("c|/a/b.db|0") == "/a/b.db"
    assert A._file_of("C:\\x\\y.json") == "C:\\x\\y.json"


def test_active_time_leaves_out_idle_gaps():
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace as N
    from grc.modules.ai_observability import ingest
    t0 = datetime(2026, 12, 12, 10, 0, 0)
    rows = [N(kind="invoke_agent", started_at=t0, duration_ms=44 * 3600 * 1000),      # wrapper: whole wall time
            N(kind="chat", started_at=t0, duration_ms=60_000),
            N(kind="execute_tool", started_at=t0 + timedelta(seconds=70), duration_ms=10_000),   # 10 s wait counts
            N(kind="chat", started_at=t0 + timedelta(hours=43), duration_ms=30_000)]           # resumed 43 h later
    assert ingest.active_ms(rows) == 60_000 + 10_000 + 10_000 + 30_000
    assert ingest.active_ms([rows[0]]) == 44 * 3600 * 1000                              # alone it is the turn


def test_rule_hits_are_grouped_per_rule_with_their_prompts():
    from types import SimpleNamespace as N
    from datetime import datetime
    from grc.modules.ai_observability import stats
    at = datetime(2026, 12, 12)
    hits = [N(rule="data_leak", severity="high", turn_id=t, vuln_id=v, created_at=at, detail="d")
            for t, v in [(5, "V1"), (5, "V1"), (9, "V1")]] + \
           [N(rule="model_allowlist", severity="medium", turn_id=2, vuln_id=None, created_at=at, detail="m")]
    g = stats.hit_groups(hits, {5: 14, 9: 22, 2: 3})
    assert [(x["rule"], x["count"], x["turns"], x["findings"]) for x in g] == [
        ("data_leak", 3, [14, 22], ["V1"]), ("model_allowlist", 1, [3], [])]


# ─── collectors: pattern-guided listing, header line, side files, whole-file lines ───

PLAIN = {"keep": {}, "pick": [], "drop": [], "caps": {}}


def test_whole_lines_reads_documents_arrays_and_change_logs():
    assert LU.whole_lines(b'{"a": 1}', PLAIN, 50) == [{"a": 1}]
    assert LU.whole_lines(b'[{"a": 1}, 2, {"b": 2}]', PLAIN, 50) == [{"a": 1}, {"b": 2}]
    assert LU.whole_lines(b'{"a": 1}\n{"b": 2}\n{"c":', PLAIN, 50) == [{"a": 1}, {"b": 2}]
    assert LU.whole_lines(b'{"a":', PLAIN, 50) is None                     # half written: read it next time


def test_side_file_paths_and_header_line():
    assert LU.sibling_path("C:\\u\\ws\\x\\chatSessions\\s.json", "../workspace.json") == "C:\\u\\ws\\x\\workspace.json"
    assert LU.sibling_path("/h/.kiro/sessions/cli/abc.jsonl", "{stem}.json") == "/h/.kiro/sessions/cli/abc.json"
    assert all(LU.SIBLING_NAME.match(n) for v in LU.USAGE_SOURCES.values() for n in v.get("siblings", []))
    assert not any(LU.SIBLING_NAME.match(n) for n in ("../../x.json", "/etc/x.json", "a/b.json", "x.txt"))
    h = LU.header_line(7, 1796896800.5, {"thread.json": {"model": "m"}})
    assert h == {"$file": {"line": 7, "mtime": "2026-12-10T10:00:00.500000Z", "siblings": {"thread.json": {"model": "m"}}}}


def test_home_level_globs_get_a_bounded_walk():
    assert LU.roots(["~/*/.aider.chat.history.md"]) == [""]
    assert LU.root_depth(["~/*/.aider.chat.history.md", "~/*/*/.aider.chat.history.md"], "") == 3
    assert LU.root_depth(["~/.lmstudio/conversations/**/*.conversation.json"], ".lmstudio/conversations") is None
    spec = LU._source_spec("aider", LU.USAGE_SOURCES["aider"])
    assert spec["header"] is True and spec["roots"]["linux"] == [""]
    assert not any("**" in g and g.startswith("~/**") for v in LU.USAGE_SOURCES.values() for g in v["globs"])


@pytest.mark.skipif(os.name == "nt" or not shutil.which("sh"), reason="needs a Unix sh and find (Windows has its own find.exe)")
def test_linux_listing_follows_each_glob_only(tmp_path):
    home = tmp_path / "u1"
    want = [".claude/projects/p/s 1.jsonl", ".claude/projects/p/sess/subagents/a.jsonl",
            ".lmstudio/conversations/a/b/z.conversation.json", ".local/share/opencode/opencode.db",
            ".local/share/opencode/opencode.db-wal", "proj/.aider.chat.history.md"]
    for rel in want + [".claude/projects/p/other.txt", "notes.jsonl"]:
        f = home / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("{}\n")
    spec = _spec()
    script = A.linux_list_script(spec).replace("for h in /root /home/* /Users/* /var/root;",
                                              f"for h in {tmp_path.as_posix()}/*;")
    out = subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=60).stdout
    got = sorted(line.split("\t")[2].split("/u1/", 1)[1] for line in out.splitlines() if "\t" in line)
    assert got == sorted(want)


def test_claude_code_titles_name_the_session():
    lines = [{"type": "ai-title", "aiTitle": "Fix login bug", "sessionId": "s1"},
             {"type": "custom-title", "customTitle": "Login fix (renamed)", "sessionId": "s1"}]
    recs = LU.parse_claude_code(lines, "/h/.claude/projects/p/s1.jsonl")
    assert [(r.kind, r.session, r.ts, r.data) for r in recs] == [
        ("session", "s1", None, {"title": "Fix login bug"}), ("session", "s1", None, {"title": "Login fix (renamed)"})]
    spec = LU._source_spec("claude-code", LU.USAGE_SOURCES["claude-code"])
    assert {"custom-title", "ai-title"} <= set(spec["keep"]["type"]) and {"customTitle", "aiTitle"} <= set(spec["pick"])


def test_codex_thread_names_from_session_index():
    assert LU.match(".codex/session_index.jsonl", CX["globs"])
    lines = [{"id": CX_SID.upper(), "thread_name": "Fix the build", "updated_at": "2026-12-10T10:00:00Z"},
             {"id": "other", "thread_name": "  ", "updated_at": "2026-12-10T10:01:00Z"},
             {"id": CX_SID, "thread_name": "Build fix (renamed)", "updated_at": "2026-12-10T10:02:00Z"}]
    sent = [LU.slim(o, CX, CAP) for o in lines if LU.kept(o, CX)]
    recs = LU.parse_codex(sent, "C:\\Users\\bob\\.codex\\session_index.jsonl")
    assert [(r.kind, r.session, r.ts, r.data) for r in recs] == [
        ("session", CX_SID, None, {"title": "Fix the build"}), ("session", CX_SID, None, {"title": "Build fix (renamed)"})]
    assert not [r for r in LU.parse_codex([LU.slim(o, CX, CAP) for o in CX_LINES if LU.kept(o, CX)], CX_PATH)
                if "title" in r.data]                                      # rollouts carry no name


def test_claude_code_reported_totals_and_pull_requests():
    lines = [{"type": "cost-state", "sessionId": "s1", "totalCostUSD": 1.25, "totalLinesAdded": 40, "totalLinesRemoved": 3,
              "totalAPIDuration": 90000, "modelUsage": {"x": 1}},
             {"type": "pr-link", "sessionId": "s1", "prUrl": "https://github.com/o/r/pull/7", "prNumber": 7}]
    recs = LU.parse_claude_code(lines, "/h/.claude/projects/p/s1.jsonl")
    assert [r.data for r in recs] == [{"reported": {"cost_usd": 1.25, "lines_added": 40, "lines_removed": 3, "api_ms": 90000}},
                                      {"pr": "https://github.com/o/r/pull/7"}]


def test_claude_code_prompt_drops_the_apps_own_notes():
    base = {"type": "user", "sessionId": "s1", "timestamp": "2026-12-12T10:00:00Z", "uuid": "u1", "promptId": "p1"}
    note = {**base, "message": {"role": "user", "content": [
        {"type": "image", "source": {}}, {"type": "text", "text": "<system-reminder>Linked sessions now</system-reminder>\nfix the logo"}]}}
    only = {**base, "uuid": "u2", "promptId": "p2", "message": {"role": "user", "content": [
        {"type": "image", "source": {}}, {"type": "text", "text": "<system-reminder>status only</system-reminder>"}]}}
    texts = [r.data["text"] for r in LU.parse_claude_code([note, only], "/h/.claude/projects/p/s1.jsonl") if r.kind == "text"]
    assert len(texts) == 1 and "system-reminder" not in texts[0] and texts[0].endswith("fix the logo")


def test_an_ai_item_key_stands_for_all_its_usage_sources():
    assert LU.usage_keys("claude") == {"claude-desktop-mcp", "claude-cowork"}
    assert {"vscode-copilot-chat", "copilot-cli"} <= LU.usage_keys("github-copilot")
    assert LU.usage_keys("codex") == {"codex"} and LU.usage_keys(None) == set() and LU.usage_keys("gpu") == set()


def test_agentless_reads_the_last_day_first_then_older_days_only_when_asked(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    day0 = datetime(2026, 12, 1)
    lines = [json.dumps({"type": "user", "timestamp": (day0 + timedelta(minutes=i * 14.4)).isoformat() + "Z",
                         "sessionId": "s", "message": {"role": "user", "content": f"n{i} " + "x" * 300}})
             for i in range(10 * 100)]                          # 10 days, 100 lines a day
    data = ("\n".join(lines) + "\n").encode()
    path = "/home/u/.claude/projects/p/s.jsonl"
    cutoff = day0 + timedelta(days=9)
    spec = {"sources": [LU._source_spec("claude-code", CC)], "string_cap": CAP, "recent": cutoff.isoformat() + "Z",
            "since": "2026-11-01T00:00:00Z"}
    store, pushed = {"claude-code": {}}, []

    class Remote:
        windows = False

        def __init__(self, *_a):
            pass

        def run(self, *_a, **_k):
            return ""

        def read(self, reqs):
            return [data[o:o + n] for _p, o, n in reqs]

    monkeypatch.setattr(A, "_Remote", Remote)
    monkeypatch.setattr(A, "parse_listing", lambda *_a: [{"key": "claude-code", "user": "u", "path": path,
                                                         "size": len(data), "mtime": (day0 + timedelta(days=10)).replace(tzinfo=timezone.utc).timestamp(), "wal": False,
                                                         "wal_size": 0, "wal_mtime": 0.0}])
    monkeypatch.setattr(A, "_positions", lambda *_a: json.loads(json.dumps(store)))
    monkeypatch.setattr(A, "_save_positions", lambda _db, _t, _h, pos: store.update(json.loads(json.dumps(pos))))
    monkeypatch.setattr(A, "RECENT_MIN", 1 << 10)
    monkeypatch.setattr(A, "GAP_CHUNK", 60 << 10)
    monkeypatch.setattr(LU, "agent_spec", lambda *_a: spec)
    wish = {"at": None}
    monkeypatch.setattr(LU, "wanted_since", lambda *_a: wish["at"])
    monkeypatch.setattr(LU, "store_push", lambda _db, _t, _h, body, origin: pushed.append(
        [ln["timestamp"] for f in body["files"] for ln in f["lines"] if "timestamp" in ln]))
    db, host = SimpleNamespace(commit=lambda: None), SimpleNamespace(id=1, tenant_id=1)

    A.collect_usage(db, host, {}, "linux")
    got = [t for batch in pushed for t in batch]
    recent = [json.loads(ln)["timestamp"] for ln in lines[900:]]
    assert got[:100] == recent                                  # the last day first, whole and in order
    gap = store["claude-code"]["g|" + path]
    A.collect_usage(db, host, {}, "linux")
    assert store["claude-code"]["g|" + path] == gap and len([t for b in pushed for t in b]) == 100  # nobody asked: no older days
    wish["at"] = "2026-11-30T00:00:00Z"                       # a user picks a range back past the first line
    for _ in range(40):
        if not store["claude-code"].get("g|" + path):
            break
        A.collect_usage(db, host, {}, "linux")
    got = [t for batch in pushed for t in batch]
    every = [json.loads(ln)["timestamp"] for ln in lines]
    assert sorted(got) == every                                 # every line once, none twice
    older = got[100:]
    assert older[0] > older[-1]                                 # filled back in time: newest older days first
    prog = A._progress(A.parse_listing(), store, A._when(wish["at"]))["claude-code"]
    assert prog["done"] == len(data) and (prog["range"], prog["range_left"]) == (len(data), 0)


def test_progress_keeps_the_unread_last_day_apart_from_older_history():
    from datetime import datetime
    from grc.modules.ai_observability import local_usage as LU
    from grc.modules.ai_observability.models import AiObsSource
    new, old = AiObsSource(), AiObsSource()
    LU._progress({"claude-code": new, "codex": old},
                 {"progress": {"claude-code": {"total": 100, "done": 10, "files": 3, "ahead": 0},
                               "codex": {"total": 50, "done": 5, "files": 1}}}, "agent", datetime(2026, 12, 13))
    assert (new.sync_done, new.sync_total, new.sync_ahead) == (10, 100, 0)   # last day read, 90 bytes of older history left
    assert old.sync_ahead is None                                              # an agent before 1.4.4 does not say


def test_a_background_task_notice_is_an_event_not_a_prompt_the_person_typed():
    typed = _cc(type="user", uuid="h1", promptId="ph", origin={"kind": "human"}, message={"content": "fix the bar"})
    notice = _cc(type="user", uuid="n1", promptId="pn", origin={"kind": "task-notification"}, timestamp="2026-12-10T10:05:00Z",
                 message={"content": "<task-notification>\n<summary>Agent finished</summary>\n</task-notification>"})
    old = _cc(type="user", uuid="c1", promptId="pc", timestamp="2026-12-10T10:06:00Z",         # no "origin" (older app)
              message={"content": "<cross-session-message from=\"x\">hi</cross-session-message>"})
    roles = {r.turn: r.data["role"] for r in LU.parse_claude_code([typed, notice, old], "p") if r.kind == "text"}
    assert roles == {"ph": "prompt", "pn": "event", "pc": "event"}
    turns = [r.turn for r in LU.parse_claude_code([typed, notice, old], "p") if r.kind == "turn"]
    assert turns == ["ph", "pn", "pc"]                       # each still groups the AI's answer to it


def test_messages_that_arrive_while_the_ai_works_are_kept_in_order_and_labelled():
    lines = [
        _cc(type="user", uuid="u1", promptId="p1", origin={"kind": "human"}, message={"role": "user", "content": "fix it"}),
        _cc(type="attachment", uuid="a1", timestamp="2026-12-10T10:00:05Z",
            attachment={"type": "queued_command", "prompt": "also check the width", "origin": {"kind": "human"}}),
        _cc(type="attachment", uuid="a2", timestamp="2026-12-10T10:00:06Z",
            attachment={"type": "queued_command", "prompt": "<task-notification><summary>build done</summary></task-notification>",
                        "commandMode": "task-notification", "origin": {"kind": "task-notification"}}),
        _cc(type="attachment", uuid="a3", attachment={"type": "hook_success"}),
        _cc(type="user", uuid="u2", promptId="p2", isMeta=True, timestamp="2026-12-10T10:01:00Z",
            origin={"kind": "peer", "name": "GRC UI"},
            message={"role": "user", "content": 'Another Claude session sent a message: <cross-session-message from-name="GRC UI">hi</cross-session-message>'}),
        _cc(type="user", uuid="u3", promptId="p3", timestamp="2026-12-10T10:02:00Z",
            message={"role": "user", "content": "Below is a conversation log from a Claude Code coding session.\nSummarise."}),
    ]
    recs = LU.parse_claude_code(lines, "/x/s.jsonl")
    texts = [(r.data["role"], r.data["text"][:20], r.turn, r.data.get("queued", False)) for r in recs if r.kind == "text"]
    assert texts == [("prompt", "fix it", "p1", False),
                     ("prompt", "also check the width", None, True),        # the person, mid-turn: filed by time
                     ("event", "<task-notification><", None, True),
                     ("event", "Another Claude sessi", "p2", False),       # another session's message begins a turn
                     ("event", "Below is a conversat", "p3", False)]       # the Claude app's own summary job
    assert all(r.data.get("at") is not None for r in recs if r.kind == "text")


def test_a_tool_result_names_the_sub_agent_it_started_and_the_sub_agent_lines_carry_its_id():
    parent = [
        _cc(type="assistant", uuid="m1", message={"id": "msg_1", "content": [
            {"type": "tool_use", "id": "toolu_A", "name": "Agent", "input": {"description": "review", "prompt": "look"}}]}),
        _cc(type="user", uuid="r1", promptId="p9", toolUseResult={"agentId": "a123456789"},
            message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_A",
                                                  "content": [{"type": "text", "text": "Async agent launched"}]}]}),
    ]
    recs = LU.parse_claude_code(parent, "/x/s.jsonl")
    out = [r for r in recs if r.kind == "text" and r.data["role"] == "tool_output"][0]
    assert out.data["agent"] == "@a123456789" and out.data["result"] is True and out.turn is None
    sub = [_cc(type="user", uuid="s1", isSidechain=True, agentId="a123456789", promptId="p9",
               message={"role": "user", "content": "look"}),
           _cc(type="assistant", uuid="s2", isSidechain=True, agentId="a123456789",
               message={"id": "msg_s", "content": [{"type": "text", "text": "found 2 bugs"}]})]
    srecs = LU.parse_claude_code(sub, "/x/s/subagents/agent-a123456789.jsonl")
    assert not [r for r in srecs if r.kind == "turn"]                       # a sub-agent never begins a turn
    got = [(r.data["role"], r.data["text"], r.data["agent"]) for r in srecs if r.kind == "text"]
    assert got == [("prompt", "look", "a123456789"), ("reply", "found 2 bugs", "a123456789")]


def test_old_lines_slim_keeps_only_what_the_reader_uses_of_attachments_and_origin():
    o = _cc(type="attachment", attachment={"type": "queued_command", "prompt": "p", "source_uuid": "x", "delivery_id": "y",
                                           "origin": {"kind": "peer", "name": "N", "body": "long copy", "hopChain": ["h"]}})
    out = LU.slim(o, CC, CAP)
    assert out["attachment"] == {"type": "queued_command", "prompt": "p", "origin": {"kind": "peer", "name": "N"}}
    assert LU.kept(o, CC) and not LU.kept(_cc(type="queue-operation"), CC)


def test_store_push_overlapping_resend_is_stored_again(monkeypatch):
    """A push that loses a unique-key race to an overlapping resend is rolled back and stored once more."""
    from sqlalchemy.exc import IntegrityError
    from grc.modules.ai_observability import local_usage as LU

    calls = []

    def once(db, tid, host, payload, origin):
        calls.append(origin)
        if len(calls) == 1:
            raise IntegrityError("INSERT", {}, Exception("uq_ai_obs_span"))
        return {"stored": 1}

    class _Db:
        rolled = 0

        def rollback(self):
            self.rolled += 1

    db = _Db()
    monkeypatch.setattr(LU, "_store_push_once", once)
    assert LU.store_push(db, 1, None, {"files": []}, "agent") == {"stored": 1}
    assert calls == ["agent", "agent"] and db.rolled == 1


def test_chat_shows_a_line_stored_twice_once():
    """An answer kept before the line keys changed (no time) and again on the re-read (with its time) shows once."""
    from datetime import datetime
    from types import SimpleNamespace as N
    from grc.modules.ai_observability.router import in_order

    at = datetime(2026, 12, 12, 17, 21)
    old = N(id=1, turn_id=54, role="reply", text="Theek hai", at=None)
    new = N(id=2, turn_id=54, role="reply", text="Theek hai", at=at)
    other = N(id=3, turn_id=54, role="tool_output", text="(no output)", at=None)
    assert [p.id for p in in_order([old, new, other])] == [2, 3]
    # two identical untimed lines with no timed copy are both real and both stay
    assert [p.id for p in in_order([old, N(id=4, turn_id=54, role="reply", text="Theek hai", at=None)])] == [1, 4]


def test_older_days_with_no_files_count_as_read_once_the_pc_has_the_request():
    """An app with nothing in the asked-for days sends no size: after the PC got the request, that means 0 left."""
    from datetime import datetime
    from types import SimpleNamespace as N
    from grc.modules.ai_observability.local_usage import _progress

    now = datetime(2026, 12, 13, 20, 0)
    src = N(want_since=datetime(2026, 12, 6), want_sent_at=None, sync_range=None, sync_range_left=None,
            sync_total=0, sync_done=0, sync_files=0, sync_ahead=None, synced_at=None, sync_origin=None)
    push = {"progress": {"ollama": {"total": 10, "done": 10, "files": 1, "ahead": 0}}}
    _progress({"ollama": src}, push, "agent", now)
    assert src.sync_range is None                      # this push delivers the request: not measured yet
    src.want_sent_at = now
    _progress({"ollama": src}, push, "agent", now)
    assert (src.sync_range, src.sync_range_left) == (0, 0)


def test_stop_older_days_clears_the_request():
    from datetime import datetime
    from types import SimpleNamespace as N
    from grc.modules.ai_observability import local_usage as LU

    s = N(want_since=datetime(2026, 12, 6), want_at=datetime(2026, 12, 13), want_by="x", want_sent_at=None,
          want_error="no saved scan login", sync_range=5, sync_range_left=5)

    class Q:
        def filter(self, *a):
            return self

        def all(self):
            return [s]

    assert LU.cancel_range(N(query=lambda *_: Q()), 1, host_id=7) == 1
    assert (s.want_since, s.want_error, s.sync_range, s.sync_range_left) == (None, None, None, None)


def test_claude_code_thinking_is_kept_in_order_and_a_signature_only_block_is_skipped():
    lines = [LU.slim(o, CC, CAP) for o in CC_LINES if LU.kept(o, CC)]
    recs = LU.parse_claude_code(lines, "/home/bob/.claude/projects/p/s.jsonl")
    said = [(r.data["role"], r.data["text"]) for r in recs if r.kind == "text" and r.data.get("span_id") == "msg_1"]
    assert said == [("thinking", "hmm"), ("reply", "listing now")]           # as written, before the answer
    th = _kinds(recs, "text", role="thinking")[0]
    assert th.data["at"] == th.ts and th.data["agent"] is None
    empty = _cc(type="assistant", uuid="a9", message={"id": "msg_9", "content": [
        {"type": "thinking", "thinking": "", "signature": "SIG"}, {"type": "text", "text": "ok"}]})
    side = _cc(type="assistant", uuid="a8", isSidechain=True, agentId="a123456789", message={"id": "msg_8", "content": [
        {"type": "thinking", "thinking": "sub plan"}]})
    got = [(r.data["role"], r.data["text"], r.data["agent"]) for r in LU.parse_claude_code([empty, side], "p")
           if r.kind == "text"]
    assert got == [("reply", "ok", None), ("thinking", "sub plan", "a123456789")]


def test_codex_reasoning_summary_is_thinking():
    lines = CX_LINES + [_cx("response_item", "2026-12-10T10:00:03Z", type="reasoning", id="rs_1", turn_id="t1",
                            summary=[{"type": "summary_text", "text": "**Planning** the fix"}], encrypted_content="ENC"),
                        _cx("response_item", "2026-12-10T10:00:03Z", type="reasoning", id="rs_2", summary=[])]
    recs = LU.parse_codex([LU.slim(o, CX, CAP) for o in lines if LU.kept(o, CX)], CX_PATH)
    assert [(r.data["text"], r.turn) for r in _kinds(recs, "text", role="thinking")] == [("**Planning** the fix", "t1")]


def test_task_notice_fields():
    n = LU.task_notice("<task-notification>\n<task-id>b1</task-id>\n<tool-use-id>toolu_B</tool-use-id>\n"
                       "<status>completed</status>\n<summary>tests passed</summary>\n</task-notification>")
    assert n == {"task-id": "b1", "tool-use-id": "toolu_B", "status": "completed", "summary": "tests passed"}
    assert LU.task_notice("please fix") is None


def test_thinking_reread_asks_each_pc_once_for_its_history_again():
    from types import SimpleNamespace as N
    assert LU.READ_REV == 4 and {"claude-code", "codex"} <= set(LU.REREAD_KEYS)
    srcs = {k: N(read_rev=2) for k in LU.REREAD_KEYS}
    fps = {__import__("hashlib").sha256(f"local|7|{k}".encode()).hexdigest(): s for k, s in srcs.items()}
    asked = []

    class Q:
        def __init__(self):
            self.fp = None

        def filter(self, *conds):
            for c in conds:                       # AiObsSource.fingerprint == fp
                v = getattr(getattr(c, "right", None), "value", None)
                if isinstance(v, str) and len(v) == 64:
                    self.fp = v
            return self

        def first(self):
            return fps.get(self.fp)

    db = N(query=lambda *_: Q(), commit=lambda: asked.append(1))
    assert sorted(LU.reread_keys(db, 1, 7)) == sorted(LU.REREAD_KEYS) and asked
    assert LU.reread_keys(db, 1, 7) == []                                    # once only
    assert all(s.read_rev == LU.READ_REV for s in srcs.values())
