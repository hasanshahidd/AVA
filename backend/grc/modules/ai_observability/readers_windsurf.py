"""AI usage read off Windsurf (Codeium's VS Code fork, now shipped as Devin Desktop) and its Cascade agent.

What Windsurf keeps on disk, and what is read here:
- ~/.codeium/windsurf/cascade/<cascade-id>.pb (JetBrains / VS Code plugins: ~/.codeium/cascade): every Cascade
  conversation, an AES-256-GCM sealed protobuf. No collector kind reads binary files, so it is NOT read here.
- ~/.windsurf/transcripts/<trajectory_id>.jsonl: the whole conversation as JSON steps, written only while a
  `post_cascade_response_with_transcript` hook is configured (system / user / workspace hooks.json); Windsurf keeps
  the newest 100 files. -> source "windsurf-transcripts"
- <app data>/{Windsurf,Devin}/User/globalStorage/state.vscdb, ItemTable keys `windsurf.acp.metadataCache` /
  `devin.acp.metadataCache` ({"sessions": [...]}) and, in newer builds, one key per session
  `<windsurf|devin>.acp.sessioninfo.session.<id>` ({"providerId", "info": {...}}): the session list (id, title,
  workspace, times), no prompts; the title is the session's name. -> source "windsurf"
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from .local_usage import Rec, register
from .readers_files import _base, _head, _stem, _uri_path
from .readers_sqlite import TOOL_CAP, _d, _j, _k, _l, _Recs, _s, _valid, _when

# ─── session list (globalStorage/state.vscdb ItemTable) ──────────────────────────────────────────────
# VS Code writes ItemTable with INSERT OR REPLACE (new rowid), so rowid also catches an updated session list.
# '/' sorts right after '.': the key ranges are prefix matches that use the key index. The session list is split in
# SQL, one row per session: a long list is never cut at the collectors' string cap.

_WS_KEYS_Q = f"""
SELECT printf('%020d.%012d', i.rid, coalesce(s.id, 0)) AS cur, i.key, s.value AS value
FROM (SELECT rowid AS rid, key, {_valid('value')} AS v FROM ItemTable
      WHERE key IN ('windsurf.acp.metadataCache', 'devin.acp.metadataCache')) i
  LEFT JOIN json_each(i.v, '$.sessions') s
UNION ALL
SELECT printf('%020d', rowid) AS cur, key, CAST(value AS TEXT) AS value FROM ItemTable
WHERE (key >= 'windsurf.acp.sessioninfo.session.' AND key < 'windsurf.acp.sessioninfo.session/')
   OR (key >= 'devin.acp.sessioninfo.session.' AND key < 'devin.acp.sessioninfo.session/')"""


def _ws_session(out: List[Rec], s: Any) -> None:
    info = _d(_d(s).get("info")) or _d(s)
    sid = _s(info.get("sessionId"))
    if not sid:
        return
    ts = (_when(_d(info.get("_meta")).get("cognition.ai/createdAt")) or _when(info.get("createdAt"))
          or _when(info.get("updatedAt")))
    dirs = _l(info.get("workspaceDirs"))
    cwd = _uri_path(dirs[0] if dirs else info.get("cwd"))
    if ts is not None:
        out.append(Rec("session", sid, ts, data={"cwd": cwd} if cwd else {}))
    if _s(info.get("title")) and info["title"].strip():         # ACP SessionInfo.title: the name in the list
        out.append(Rec("session", sid, None, data={"title": info["title"].strip()}))


def parse_windsurf(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    out: List[Rec] = []
    for o in lines:
        key, v = str(o.get("key") or ""), _j(o.get("value"))
        if key.endswith(".acp.metadataCache") or ".acp.sessioninfo.session." in key:   # one session per row
            _ws_session(out, v)
    return sorted(out, key=lambda r: r.ts or datetime.min)


# ─── Cascade hook transcripts (~/.windsurf/transcripts/<trajectory_id>.jsonl) ──────────────────────────
# {"type": "<step>", "status": "done", "<step>": {...}}: user_input.user_response, planner_response.response,
# code_action.{path,new_content}, other step types (run_command, view_file, ...) carry their own body.
# Lines carry no time, id or model: steps are keyed by line number ($file.line) and timed by the file.

_NOT_TOOLS = {"user_input", "planner_response", "checkpoint", "ephemeral_message", "error_message"}
_NOTES = {"ephemeral_message", "error_message"}          # Windsurf's own notes in the chat: shown, never a prompt
_OUTPUTS = ("output", "stdout", "result")                # a step body's result fields (the rest is its input)
_NOTE_KEYS = ("message", "text", "content", "error", "error_message")


def _note(body: Dict[str, Any]) -> str:
    return next((body[k] for k in _NOTE_KEYS if isinstance(body.get(k), str) and body[k].strip()), "")


def parse_windsurf_transcript(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    head, lines = _head(lines)
    ts, base, sk = _when(head.get("mtime")), _base(head), _stem(path)
    if ts is None or not sk:
        return []
    r = _Recs("Windsurf Cascade")
    turn: Optional[str] = None
    for j, o in enumerate(lines):
        n, typ = base + j, _s(o.get("type"))
        body, err = _d(o.get(typ)) if typ else {}, o.get("status") == "error"
        if typ == "user_input":
            turn = _k(sk, n)
            r.turn(sk, ts, turn, body.get("user_response") or body.get("query"), line=f"u:{n}")
        elif typ == "planner_response":
            mid = _k(sk, "m", n)
            r.chat(sk, ts, turn, mid, error=err)
            r.reply(sk, ts, turn, f"a:{n}", body.get("response") or body.get("modified_response"), mid)
        elif typ in _NOTES:
            r.say(sk, ts, turn, f"e:{n}", "event", _note(body))
        # shortcut: any other step with a body counts as a tool call (step types are not documented); add
        # non-tool types to _NOT_TOOLS when real transcripts show them
        elif typ and typ not in _NOT_TOOLS and body:
            out = next((body[k] for k in _OUTPUTS if body.get(k) not in (None, "")), None)
            r.tool(sk, ts, turn, _k(sk, "t", n), typ, {k: v for k, v in body.items() if k not in _OUTPUTS},
                   error=err, output=out)
    return r.out()


# ─── registration ────────────────────────────────────────────────────────────

_APPS = ("Windsurf", "Windsurf - Next", "Devin", "Devin - Next")

SOURCES: Dict[str, Dict[str, Any]] = {
    "windsurf": {"name": "Windsurf", "format": "windsurf", "kind": "sqlite",
                 "globs": [f"{{appdata}}/{a}/User/globalStorage/state.vscdb" for a in _APPS],
                 "queries": [{"query": _WS_KEYS_Q, "cursor": "cur"}]},
    "windsurf-transcripts": {"name": "Windsurf Cascade", "header": True, "format": "windsurf-transcripts",
                             "kind": "jsonl", "globs": ["~/.windsurf/transcripts/*.jsonl"],
                             # shortcut: only the documented big field is capped; other step bodies fall under
                             # the per-string cap until their field names are known
                             "caps": {"code_action.new_content": TOOL_CAP,
                                      **{f"run_command.{k}": TOOL_CAP for k in _OUTPUTS}}},
}

PARSERS = {"windsurf": parse_windsurf, "windsurf-transcripts": parse_windsurf_transcript}

register(SOURCES, PARSERS)
