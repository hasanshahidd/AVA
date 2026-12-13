"""readers_claude_desktop: Claude desktop's MCP tool calls, read off its mcp*.log files. All fixtures are small synthetic
log lines shaped like the app's own; nothing here reads a real user's files."""
import json
import os
from datetime import datetime

os.environ.setdefault("SESSION_SECRET", "test-readers-claude-desktop")

import pytest  # noqa: E402

from grc.modules.ai_observability import local_usage as LU  # noqa: E402
from grc.modules.ai_observability import readers_claude_desktop as CD  # noqa: E402

KEY = "claude-desktop-mcp"
LOG = "C:\\Users\\u\\AppData\\Roaming\\Claude\\logs\\mcp-server-files.log"


def _lines(*texts):
    return [{"text": t} for t in texts]


def _client(ts, rid, name, args, server="files", lvl_first=False):
    msg = {"method": "tools/call", "params": {"name": name, "arguments": args}, "jsonrpc": "2.0", "id": rid}
    tags = f"[info] [{server}]" if lvl_first else f"[{server}] [info]"
    return f"{ts} {tags} Message from client: {json.dumps(msg)} {{ metadata: undefined }}"


def _server(ts, rid, result=None, error=None, server="files"):
    msg = {"jsonrpc": "2.0", "id": rid}
    msg.update({"error": error} if error else {"result": result})
    return f"{ts} [{server}] [info] Message from server: {json.dumps(msg)} {{ metadata: undefined }}"


def _k(recs, rk, **m):
    return [r for r in recs if r.kind == rk and all(r.data.get(a) == b for a, b in m.items())]


# ─── registry ────────────────────────────────────────────────────────────────

def test_source_is_registered_as_a_markdown_source():
    s = CD.SOURCES[KEY]
    assert LU.USAGE_SOURCES[KEY] is s and LU.PARSERS[s["format"]] is CD.parse_mcp_log
    assert s["kind"] == "markdown"
    assert all("**" not in g and not g.startswith("~/*") for g in s["globs"])     # bounded globs only
    spec = LU._source_spec(KEY, s)
    assert spec["kind"] == "markdown" and "header" not in spec


@pytest.mark.parametrize("rel", [
    "AppData/Roaming/Claude/logs/mcp.log",
    "AppData/Roaming/Claude/logs/mcp-server-files.log",
    "AppData/Local/Claude/logs/mcp-server-files1.log",
    "AppData/Local/Claude-3p/logs/mcp.log",
    "AppData/Local/Packages/Claude_pzs8sxrjxfjjc/LocalCache/Local/Claude-3p/logs/mcp.log",
    "Library/Logs/Claude/mcp-server-github.log",
    "Library/Logs/Claude-3p/mcp.log",
    ".config/Claude/logs/mcp.log",
    ".config/Claude-3p/logs/mcp-server-x.log",
])
def test_globs_match_each_os(rel):
    assert LU.match(rel, LU.all_globs(CD.SOURCES[KEY]["globs"]))


def test_globs_skip_other_logs():
    g = LU.all_globs(CD.SOURCES[KEY]["globs"])
    assert not LU.match("AppData/Roaming/Claude/logs/main.log", g)
    assert not LU.match("AppData/Roaming/Claude/logs/sub/mcp.log", g)


# ─── parsing ─────────────────────────────────────────────────────────────────

def test_tool_call_and_reply():
    recs = CD.parse_mcp_log(_lines(
        "2026-12-10T10:00:00.000Z [files] [info] Initializing server...",
        _client("2026-12-10T10:00:01.000Z", 3, "read_file", {"path": "C:\\w\\a.txt"}),
        _server("2026-12-10T10:00:01.500Z", 3, {"content": [{"type": "text", "text": "hello"}]}),
    ), LOG)
    sk = "mcp:files:2026-12-10"
    turns = _k(recs, "turn")
    assert {r.session for r in recs} == {sk} and turns and turns[0].turn == sk
    assert turns[0].data["name"] == "Claude desktop MCP: files"
    call = _k(recs, "span", kind="execute_tool")[0]
    assert call.data["tool_name"] == "mcp__files__read_file"
    assert call.data["target"] == {"mcp": "files", "file": "C:\\w\\a.txt"}
    assert call.ts == datetime(2026, 12, 10, 10, 0, 1)
    end = [r for r in _k(recs, "span") if "kind" not in r.data][0]
    assert end.data == {"span_id": call.data["span_id"], "end": datetime(2026, 12, 10, 10, 0, 1, 500000), "status": None}
    assert _k(recs, "text", role="tool_input")[0].data["text"] == json.dumps({"path": "C:\\w\\a.txt"}, indent=1)
    assert _k(recs, "text", role="tool_output")[0].data["text"] == "hello"


def test_error_replies_mark_the_step():
    recs = CD.parse_mcp_log(_lines(
        _client("2026-12-10T10:00:01Z", 1, "write_file", {}),
        _server("2026-12-10T10:00:02Z", 1, {"content": [{"type": "text", "text": "Error: bad"}], "isError": True}),
        _client("2026-12-10T10:00:03Z", 2, "list", {}),
        _server("2026-12-10T10:00:04Z", 2, error={"code": -32602, "message": "Invalid params"}),
    ), LOG)
    assert [r.data["status"] for r in _k(recs, "span") if "kind" not in r.data] == ["error", "error"]
    assert [r.data["text"] for r in _k(recs, "text", role="tool_output")] == ["Error: bad", "Invalid params"]
    assert not _k(recs, "text", role="tool_input")          # empty arguments: no input text


def test_level_first_tag_order_and_other_methods_ignored():
    recs = CD.parse_mcp_log(_lines(
        '2026-12-10T10:00:00Z [info] [gh] Message from client: {"method":"tools/list","jsonrpc":"2.0","id":1}',
        _server("2026-12-10T10:00:00.100Z", 1, {"tools": []}, server="gh"),
        _client("2026-12-10T10:00:05Z", 2, "search", {"q": "x"}, server="gh", lvl_first=True),
        "2026-12-10T10:00:06Z [gh] [info] Message from server: not json at all",
        "random stderr line from the server",
    ), "/Users/u/Library/Logs/Claude/mcp.log")
    calls = _k(recs, "span", kind="execute_tool")
    assert [c.data["tool_name"] for c in calls] == ["mcp__gh__search"]
    assert len(_k(recs, "span")) == 1                        # no reply for tools/list, the garbled reply ignored


def test_cut_line_still_gives_the_call():
    full = _client("2026-12-10T10:00:01Z", 7, "query", {"sql": "x" * 2000}, server="db")
    recs = CD.parse_mcp_log(_lines(LU.cut_utf8(full, LU.STRING_CAP_NO_TEXT)), LOG)
    call = _k(recs, "span", kind="execute_tool")[0]
    assert call.data["tool_name"] == "mcp__db__query" and call.session == "mcp:db:2026-12-10"
    sent = _k(recs, "text", role="tool_input")[0].data          # what it was asked, up to the cut
    assert sent["span_id"] == call.data["span_id"] and sent["text"].startswith('{"sql": "xxx')


def test_ids_are_stable_across_files_and_chunks():
    lines = _lines(_client("2026-12-10T10:00:01Z", 4, "read_file", {"path": "/a"}),
                   _server("2026-12-10T10:00:02Z", 4, {"content": []}))
    a = CD.parse_mcp_log(lines, LOG)
    b = CD.parse_mcp_log(lines, LOG.replace("mcp-server-files.log", "mcp1.log"))   # rotated / shared mcp.log copy
    assert [(r.kind, r.session, r.turn, json.dumps(r.data, sort_keys=True, default=str)) for r in a] == \
        [(r.kind, r.session, r.turn, json.dumps(r.data, sort_keys=True, default=str)) for r in b]
    # a reply whose call came in an earlier chunk is never attached to a wrong call (an empty one gives nothing)
    assert CD.parse_mcp_log(lines[1:], LOG) == []


def test_server_restart_resets_call_ids():
    recs = CD.parse_mcp_log(_lines(
        _client("2026-12-10T10:00:01Z", 1, "a", {}),
        '2026-12-10T11:00:00Z [files] [info] Message from client: {"method":"initialize","params":{},"jsonrpc":"2.0","id":0}',
        _server("2026-12-10T11:00:01Z", 1, {"content": []}),   # the new connection's id 1, not the old call
    ), LOG)
    assert len(_k(recs, "span", kind="execute_tool")) == 1
    assert [r for r in _k(recs, "span") if "kind" not in r.data] == []


def test_server_name_from_file_when_the_line_has_none_and_local_time():
    recs = CD.parse_mcp_log(_lines(
        '2026-12-10 15:00:00 [info] Message from client: {"method":"tools/call","params":{"name":"go"},"jsonrpc":"2.0","id":9}',
    ), LOG)
    call = _k(recs, "span", kind="execute_tool")[0]
    assert call.data["tool_name"] == "mcp__files__go" and call.ts == datetime(2026, 12, 10, 15, 0, 0)


def test_nothing_from_lines_without_a_time_or_server():
    assert CD.parse_mcp_log(_lines('[files] [info] Message from client: {"method":"tools/call"}', "", "x"),
                            "/h/.config/Claude/logs/mcp.log") == []
    assert CD.parse_mcp_log([{"other": 1}, "not a dict"], LOG) == []


def test_cut_line_never_takes_an_arguments_id_for_the_call_id():
    full = _client("2026-12-10T10:00:01Z", 8, "get", {"id": 3, "pad": "x" * 2000})
    recs = CD.parse_mcp_log(_lines(LU.cut_utf8(full, LU.STRING_CAP_NO_TEXT),
                                   _server("2026-12-10T10:00:02Z", 3, {"content": []})), LOG)
    assert len(_k(recs, "span", kind="execute_tool")) == 1
    assert [r for r in _k(recs, "span") if "kind" not in r.data] == []     # reply 3 is not this call's


def test_reply_in_a_later_chunk_still_shows_its_output():
    first = _lines(_client("2026-12-10T10:00:01Z", 4, "read_file", {"path": "/a"}))
    later = _lines(_server("2026-12-10T10:00:09Z", 4, {"content": [{"type": "text", "text": "file body"}]}),
                   _server("2026-12-10T10:00:09.100Z", 5, {"tools": [{"name": "x"}]}))     # tools/list: not a result
    a, b = CD.parse_mcp_log(first, LOG), CD.parse_mcp_log(later, LOG)
    call, step = _k(a, "span", kind="execute_tool")[0], _k(b, "span", kind="execute_tool")
    assert len(step) == 1 and step[0].data["span_id"] != call.data["span_id"]   # never joined by the id alone
    assert step[0].data.get("tool_name") is None and not step[0].data.get("target")   # the call already counted
    out = _k(b, "text", role="tool_output")
    assert [o.data["text"] for o in out] == ["file body"] and out[0].data["span_id"] == step[0].data["span_id"]
    assert out[0].ts == datetime(2026, 12, 10, 10, 0, 9) and _k(b, "turn")[0].turn == "mcp:files:2026-12-10"
    assert b == CD.parse_mcp_log(later, LOG)                 # the same ids when read again


def test_cut_reply_keeps_the_output_up_to_the_cut():
    body = "line one\n" + "y" * 3000
    full = _server("2026-12-10T10:00:02Z", 3, {"content": [{"type": "text", "text": body}]})
    recs = CD.parse_mcp_log(_lines(_client("2026-12-10T10:00:01Z", 3, "read_file", {"path": "/big"}),
                                   LU.cut_utf8(full, 600)), LOG)
    out = _k(recs, "text", role="tool_output")[0].data["text"]
    assert out.startswith("line one\nyyy") and len(out) < len(body)
    # a cut inside an escape (\n) still decodes what came before it
    cut = LU.cut_utf8(full, full.index("\\n") + 1)
    assert CD._reply_text(None, cut.split("Message from server: ", 1)[1]) == "line one"
