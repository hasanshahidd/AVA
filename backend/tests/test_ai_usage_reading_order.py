"""The agent and the agentless scan read the same session files in a different order (the agent the newest file
first, in 2 MB pieces; the agentless scan 1 MB of each file in turn) and must store the same result.

All lines are small made-up samples in each program's real format; nothing here reads a real user's files."""
import json
from types import SimpleNamespace

from grc.modules.ai_observability import local_usage as LU
from grc.modules.ai_observability.models import AiObsPayload, AiObsSession, AiObsSource, AiObsSpan, AiObsTurn
from grc.modules.compliance_plugins.services import ai_usage_agentless as A
from tests.test_ai_observability import env, settings  # noqa: F401 (env: the tenant database fixture)

SK = "11111111-2222-3333-4444-555555555555"


def _host(n):
    return SimpleNamespace(id=n, host_name=f"pc{n}", name=f"pc{n}", ip_address=f"10.0.0.{n}", tenant_id=1)


def _push(env, host, *files):
    db = env["dbs"]["acme"]()
    try:
        for f in files:
            LU.store_push(db, 1, host, json.loads(json.dumps({"files": [f]})), "agent")
    finally:
        db.close()


def _stored(env, host):
    """Per turn (by its key): its steps and texts; plus the session's totals."""
    db = env["dbs"]["acme"]()
    try:
        out = {}
        src = [s.id for s in db.query(AiObsSource).filter(AiObsSource.host_asset_id == host.id)]
        for t in db.query(AiObsTurn).filter(AiObsTurn.source_id.in_(src)):
            steps = sorted(s.span_id for s in db.query(AiObsSpan).filter(AiObsSpan.turn_id == t.id, AiObsSpan.kind != "invoke_agent"))
            texts = sorted((p.role, p.span_id) for p in db.query(AiObsPayload).filter(AiObsPayload.turn_id == t.id))
            out[t.trace_id] = (steps, texts, t.duration_ms)
        s = db.query(AiObsSession).filter(AiObsSession.source_id.in_(src), AiObsSession.merged_into.is_(None)).one()
        return out, (s.turns, s.duration_ms, s.started_at, s.last_at, s.project, s.app_version)
    finally:
        db.close()


def _cc(**kw):
    return {"sessionId": SK, **kw}


MAIN = [_cc(type="user", uuid="u1", promptId="p1", timestamp="2026-12-10T10:00:00Z", cwd="/w", version="2.0.1",
           message={"role": "user", "content": "first"}),
        _cc(type="assistant", uuid="m1", timestamp="2026-12-10T10:00:02Z", message={"id": "msg_1", "model": "claude-x", "content": [
            {"type": "tool_use", "id": "toolu_A", "name": "Agent", "input": {"prompt": "look"}}]}),
        _cc(type="user", uuid="r1", promptId="p1", timestamp="2026-12-10T10:00:09Z", toolUseResult={"agentId": "a1"},
            message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_A", "content": "done"}]}),
        _cc(type="assistant", uuid="m1b", timestamp="2026-12-10T10:00:11Z",
            message={"id": "msg_1b", "model": "claude-x", "content": [{"type": "text", "text": "reviewed"}]}),
        _cc(type="user", uuid="u2", promptId="p2", timestamp="2026-12-10T10:10:00Z", cwd="/w/sub", version="2.0.2",
            message={"role": "user", "content": "second"}),
        _cc(type="assistant", uuid="m2", timestamp="2026-12-10T10:10:05Z",
            message={"id": "msg_2", "model": "claude-x", "content": [{"type": "text", "text": "ok"}]})]
# the sub-agent ran on into the second prompt's time
SUB = [_cc(type="user", uuid="s1", isSidechain=True, agentId="a1", timestamp="2026-12-10T10:00:03Z",
           message={"role": "user", "content": "look"}),
       _cc(type="assistant", uuid="s2", isSidechain=True, agentId="a1", timestamp="2026-12-10T10:00:08Z",
           message={"id": "msg_s1", "model": "claude-x", "content": [{"type": "tool_use", "id": "toolu_S1", "name": "Read",
                                                                     "input": {"file_path": "/w/a.py"}}]}),
       _cc(type="assistant", uuid="s3", isSidechain=True, agentId="a1", timestamp="2026-12-10T10:10:09Z",
           message={"id": "msg_s2", "model": "claude-x", "content": [{"type": "tool_use", "id": "toolu_S2", "name": "Read",
                                                                     "input": {"file_path": "/w/b.py"}}]})]
P_MAIN = "C:/Users/u/.claude/projects/p/" + SK + ".jsonl"
P_SUB = "C:/Users/u/.claude/projects/p/" + SK + "/subagents/agent-a1.jsonl"
P_COPY = "C:/Users/u/.claude/projects/p/22222222-2222-3333-4444-555555555555/subagents/agent-a1.jsonl"   # a resumed copy


def test_claude_code_sub_agent_file_read_before_its_parent_ends_up_where_reading_in_order_puts_it(env):
    settings(env, capture_text=True)
    a, b = _host(77), _host(78)
    _push(env, a, {"key": "claude-code", "user": "u", "path": P_MAIN, "lines": MAIN},
          {"key": "claude-code", "user": "u", "path": P_SUB, "lines": SUB})
    in_order = _stored(env, a)
    assert set(in_order[0]) == {"claude:p1", "claude:p2"}          # no lines-before-the-first-prompt turn
    assert "toolu_S2" in in_order[0]["claude:p2"][0]               # a sub-agent line goes by its time
    assert in_order[1][4:] == ("/w", "2.0.2")                       # the first line's folder, the latest version
    # the agent's order: the sub-agent file (newest) first, then its parent's later piece (a result and a reply read
    # before their prompt and call), then the first piece; then the resumed chat's copy of the sub-agent file
    _push(env, b, {"key": "claude-code", "user": "u", "path": P_SUB, "lines": SUB},
          {"key": "claude-code", "user": "u", "path": P_MAIN, "lines": MAIN[2:]},
          {"key": "claude-code", "user": "u", "path": P_MAIN, "lines": MAIN[:2]},
          {"key": "claude-code", "user": "u", "path": P_COPY, "lines": SUB})
    assert _stored(env, b) == in_order


CUR = "C:/Users/u/.cursor/projects/w/agent-transcripts/" + SK


def _cur_file(path, line, lines):
    return {"key": "cursor-agent", "user": "u", "path": path,
            "lines": [{"$file": {"line": line, "mtime": "2026-12-10T12:00:00.000000Z", "siblings": {}}}] + lines}


def test_cursor_agent_file_cut_in_two_pieces_gives_the_same_times_as_one_piece(env):
    settings(env, capture_text=True)
    say = lambda t: {"role": "user", "message": {"content": [{"type": "text", "text":                  # noqa: E731
                                                                f"<timestamp>Thursday, Dec 10, 2026, {t} (UTC+0)</timestamp>\n<user_query>do it</user_query>"}]}}
    step = lambda n: {"role": "assistant", "message": {"content": [{"type": "text", "text": f"step {n}"},  # noqa: E731
                                                                   {"type": "tool_use", "name": "Read", "input": {"path": f"/w/{n}"}}]}}
    lines = [say("10:00 AM"), step(1), say("10:30 AM"), step(2), step(3)]
    whole = CUR + "/" + SK + ".jsonl"
    a, b = _host(77), _host(78)
    _push(env, a, _cur_file(whole, 0, lines))
    _push(env, b, _cur_file(whole, 0, lines[:4]), _cur_file(whole, 4, lines[4:]))   # the last step alone, no time in it
    assert _stored(env, b) == _stored(env, a)


def test_whole_file_change_log_keeps_a_line_with_a_raw_next_line_character():
    """VS Code writes U+0085 / U+2028 unescaped inside chat JSON: the line is still one line (as on the agent)."""
    src = LU._source_spec("vscode-copilot-chat", LU.USAGE_SOURCES["vscode-copilot-chat"])
    log = (json.dumps({"kind": 0, "v": {"sessionId": SK, "requests": []}}) + "\n"
           + json.dumps({"kind": 1, "k": ["customTitle"], "v": "a\u0085b\u2028c"}, ensure_ascii=False) + "\n").encode()
    lines = LU.whole_lines(log, src, LU.STRING_CAP_TEXT)
    assert len(lines) == 2 and lines[1]["v"] == "a\u0085b\u2028c"


def test_agentless_lines_split_at_newline_only_as_the_agent():
    lines, used = A.complete_lines(b'{"a": 1}\r\nold\rmac\n{"b"')
    assert lines == [b'{"a": 1}', b"old\rmac"] and used == len(b'{"a": 1}\r\nold\rmac\n')
