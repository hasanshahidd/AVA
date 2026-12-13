"""AI usage read off Claude desktop (claude.ai sign-in, and the third-party "Claude-3p" build): the MCP tool calls its
chats made through local MCP servers and desktop extensions, from the app's own MCP logs.

What Claude desktop keeps on the PC, and what is read:
  - normal chats: kept on Anthropic's servers; the app only caches what it last showed, in the renderer's IndexedDB
    (Chromium LevelDB, Snappy-compressed V8 values, TanStack Query cache). Not read: no collector kind opens LevelDB.
  - Cowork sessions (and, on the 3P build, chats that run on the device): Claude Code transcripts under
    local-agent-mode-sessions, read by "claude-cowork" (readers_files).
  - Code sessions: Claude Code's own ~/.claude/projects, read by "claude-code".
  - MCP tool calls (this module): logs/mcp.log and logs/mcp-server-<server>.log, kind "markdown" (new text lines).
    The app logs every JSON-RPC message it exchanges with a local server, one per line:
      2026-12-10T10:00:00.000Z [server] [info] Message from client: {"method":"tools/call","params":{...},"id":5} {...}
      2026-12-10T10:00:00.400Z [server] [info] Message from server: {"jsonrpc":"2.0","id":5,"result":{...}} {...}
    Remote connectors added on claude.ai run on Anthropic's side and are not in these logs.

One session per server per day (the logs hold no chat id); every id comes from the line itself (server, time, call),
so a rotated copy (mcp1.log) or the same message in both mcp.log and mcp-server-<server>.log changes nothing stored."""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

from .local_usage import Rec, _json_text, _sid, _ts, register, tool_target

_LEVELS = {"info", "warn", "warning", "error", "debug", "verbose", "silly", "trace"}
# <time> [a] [b] Message from client|server: <json> - [a] / [b] are the server and the level, in either order
_LINE = re.compile(r"^(?P<ts>\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)\s+"
                   r"(?:\[(?P<a>[^\]]*)\]\s*)?(?:\[(?P<b>[^\]]*)\]\s*)?Message from (?P<dir>client|server):\s*(?P<body>.*)$")
# a line cut short (text capture off: 512 characters) no longer parses as JSON: the call's name and id still do
_NAME = re.compile(r'"params"\s*:\s*\{\s*"name"\s*:\s*"((?:[^"\\]|\\.){1,200})"')
_ID = re.compile(r'"jsonrpc"\s*:\s*"2\.0"\s*,\s*"id"\s*:\s*("(?:[^"\\]|\\.){1,100}"|-?\d+)')   # never an argument's "id"
_FILE_SERVER = re.compile(r"mcp-server-(.+)\.log$", re.I)


def _server(m: "re.Match[str]", path: str) -> Optional[str]:
    tags = [t.strip() for t in (m.group("a"), m.group("b")) if t is not None and t.strip()]
    names = [t for t in tags if t.lower() not in _LEVELS]
    if names:
        return names[0][:80]
    # shortcut: a rotated copy (mcp-server-x1.log) of a log whose lines carry no server tag reads as server "x1";
    # every known version tags its lines, so the file name is only a fallback
    f = _FILE_SERVER.search(path.replace("\\", "/").rsplit("/", 1)[-1])
    return f.group(1)[:80] if f else None


def _message(body: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """The JSON-RPC message (None when the line was cut), and the raw text for the fallbacks."""
    body = body.strip()
    try:
        msg, _ = json.JSONDecoder().raw_decode(body)      # the logger appends " { metadata: undefined }"
    except ValueError:
        return None, body
    return (msg if isinstance(msg, dict) else None), body


def _rpc_id(msg: Optional[Dict[str, Any]], raw: str) -> Optional[str]:
    if msg is not None:
        v = msg.get("id")
        return None if v is None or isinstance(v, bool) else str(v)
    m = _ID.search(raw)
    return m.group(1).strip('"') if m else None


def _output(result: Any) -> str:
    if not isinstance(result, dict):
        return _json_text(result) if result is not None else ""
    parts = result.get("content")
    if isinstance(parts, list):
        texts = [p["text"] for p in parts if isinstance(p, dict) and isinstance(p.get("text"), str)]
        if texts:
            return "\n\n".join(texts)
    return _json_text(result.get("structuredContent") or parts or "")


def parse_mcp_log(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    out: List[Rec] = []
    open_calls: Dict[Tuple[str, str], Tuple[str, str]] = {}     # (server, rpc id) -> (span id, session key)
    for o in lines:
        text = o.get("text") if isinstance(o, dict) else None
        m = _LINE.match(text) if isinstance(text, str) else None
        if not m:
            continue
        # shortcut: a time written without a zone (local time, newer app builds) is taken as UTC
        ts, server = _ts(m.group("ts")), _server(m, path)
        if ts is None or not server:
            continue
        msg, raw = _message(m.group("body"))
        rid = _rpc_id(msg, raw)
        if m.group("dir") == "client":
            method = msg.get("method") if msg is not None else ("tools/call" if '"tools/call"' in raw[:200] else None)
            if method == "initialize":                   # the server (re)started: its call ids count from 0 again
                open_calls = {k: v for k, v in open_calls.items() if k[0] != server}
                continue
            if method != "tools/call":
                continue
            params = msg.get("params") if msg is not None and isinstance(msg.get("params"), dict) else {}
            name = params.get("name") if isinstance(params.get("name"), str) else None
            if name is None:
                nm = _NAME.search(raw)
                name = nm.group(1) if nm else None      # tool names are plain identifiers: no unescaping
            if not name:
                continue
            sk = f"mcp:{server}:{ts.date().isoformat()}"
            sid = _sid(f"mcp|{server}|{m.group('ts')}|{rid or name}")
            tool = f"mcp__{server}__{name}"[:200]
            args = params.get("arguments")
            out.append(Rec("turn", sk, ts, sk, {"name": f"Claude desktop MCP: {server}"}))
            out.append(Rec("span", sk, ts, sk, {"span_id": sid, "kind": "execute_tool", "name": tool, "tool_name": tool,
                                                "start": ts, "end": ts, "target": tool_target(tool, args)}))
            if args not in (None, "", {}):
                out.append(Rec("text", sk, ts, sk, {"line": sid, "role": "tool_input", "text": _json_text(args),
                                                    "span_id": sid}))
            if rid is not None:
                open_calls[(server, rid)] = (sid, sk)
        elif rid is not None and (server, rid) in open_calls:
            # shortcut: a reply is paired with its call only within one chunk (the id alone repeats after a server
            # restart); a reply read in the next chunk leaves the call without its end time and status
            sid, sk = open_calls.pop((server, rid))
            err = msg is not None and (isinstance(msg.get("error"), dict)
                                       or (isinstance(msg.get("result"), dict) and msg["result"].get("isError") is True))
            out.append(Rec("span", sk, ts, sk, {"span_id": sid, "end": ts, "status": "error" if err else None}))
            if msg is not None:
                body = _json_text(msg["error"].get("message")) if isinstance(msg.get("error"), dict) else _output(msg.get("result"))
                if body:
                    out.append(Rec("text", sk, ts, sk, {"line": sid, "role": "tool_output", "text": body, "span_id": sid}))
    return out


_LOGS = ["{appdata}/Claude/logs",                    # Windows (classic install), Linux
         "{localappdata}/Claude/logs",               # Windows (current Store / MSIX build)
         "~/Library/Logs/Claude",                    # macOS
         "{localappdata}/Claude-3p/logs",            # 3P build: Windows, macOS
         "{appdata}/Claude-3p/logs",                 # 3P build: Linux; Windows before 1.5186.0
         "~/Library/Logs/Claude-3p",                 # 3P build: macOS
         "{localappdata}/Packages/Claude_*/LocalCache/Local/Claude-3p/logs"]   # 3P MSIX before Windows 11

SOURCES: Dict[str, Dict[str, Any]] = {
    "claude-desktop-mcp": {
        "name": "Claude desktop (MCP tool calls)", "format": "claude-desktop-mcp", "kind": "markdown",
        "globs": [f"{d}/mcp*.log" for d in _LOGS]},
}

PARSERS = {"claude-desktop-mcp": parse_mcp_log}

register(SOURCES, PARSERS)
