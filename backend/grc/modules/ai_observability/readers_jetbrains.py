"""AI usage read off JetBrains IDEs (IntelliJ IDEA, PyCharm, WebStorm, Rider, GoLand, CLion, ...): Junie, and the agent
chats of JetBrains AI Assistant. Both write the same "AUI" blocks (markdown, terminal, files viewed, file changes,
tool, result), each updated in place under its stepId: a step's first line creates it, later ones end it.

Junie (its CLI, and the agent the IDE's AI chat runs over ACP): ~/.junie/sessions/<session id>/events.jsonl, one event
per line {kind, timestampMs, ...}: UserPromptEvent (requestId, prompt), SessionA2uxEvent {event: {agentEvent}} (the
blocks, LlmResponseMetadataEvent {modelUsage[]} with tokens, CurrentDirectoryUpdatedEvent).

AI Assistant agent chats: <config>/JetBrains/<Product><version>/aia-task-history/<chat uid>.events: an AUI_EVENTS_V1
line, then one base64 JSON record per line {type, id: {id}, agentId: {id}, prompt | event}. No time, model or tokens:
read as "markdown" text lines (a base64 record is one line), timed by the file. A chat run by an agent whose own store
CAIVA reads (Junie, Claude, Codex, Copilot, ...) is left to that store. A line cut to the string cap (text capture
off) still gives its record's kind, step, status and command.

Not read here: AI Assistant's plain chats (only in workspace/<id>.xml, rewritten in place) and the GitHub Copilot
plugin's own store (Nitrite on an H2 MVStore). Copilot 1.19+ in JetBrains logs to ~/.copilot/session-state (copilot-cli)."""
from __future__ import annotations

import base64
import json
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from .ingest import provider_of
from .local_usage import TOOL_TEXT_CAP, Rec, _int, _sid, register
from .readers_files import _at, _base, _chat, _d, _head, _l, _meta, _parts, _result, _s, _say, _stem, _title, _tool

# ACP agents (registry id without "acp.registry.") whose own session store CAIVA already reads
_OWN_STORE = {"junie", "claude-acp", "codex-acp", "github-copilot", "cline", "kilo", "opencode"}
_UI_TOOLS = {"TermsOfService", "Authentication"}           # tool blocks that are the IDE asking, not the agent working


def _short(kind: Any) -> str:
    """com.intellij.ml.llm.aui.events.api.TerminalBlockUpdatedEvent -> TerminalBlockUpdatedEvent"""
    return str(kind or "").rsplit(".", 1)[-1]


class _Blocks:
    """One chunk's AUI blocks as steps. Markdown is streamed (textChunk pieces, joined) or re-sent whole (text, the
    last wins): one reply text per step and chunk."""

    def __init__(self, sk: str, agent: Optional[str] = None):
        self.sk, self.agent, self.out, self.md = sk, agent, [], {}     # md: step -> [ts, turn, line, text, by]

    def add(self, ts: datetime, turn: Optional[str], ev: Dict[str, Any], n: Any, by: Optional[str] = None) -> None:
        """One block event. by: the sub-agent whose step it is (its lines are shown inside the step that started it)."""
        sk, kind, step = self.sk, _short(ev.get("kind")), _s(ev.get("stepId")) or f"n{n}"
        sid, status = _sid(step), ev.get("status")
        err, done = status == "FAILED", status != "IN_PROGRESS"
        if kind == "MarkdownBlockUpdatedEvent":
            cur = self.md.setdefault(step, [ts, turn, f"md:{step}:{n}", "", by])
            cur[3] = cur[3] + ev["textChunk"] if isinstance(ev.get("textChunk"), str) else _s(ev.get("text")) or cur[3]
        elif kind == "TerminalBlockUpdatedEvent":
            self.out += _tool(sk, ts, turn, sid, "terminal", {"command": ev.get("command")}, agent=self.agent,
                              status="error" if err else None, by=by)
            if done and ev.get("output"):
                self.out += _result(sk, ts, turn, sid, ev["output"], err, by=by)
        elif kind == "ViewFilesBlockUpdatedEvent":
            for k, f in enumerate(_l(ev.get("files"))):
                path = _s(_d(f).get("path")) or _s(_d(f).get("relativePath"))
                if path:
                    self.out += _tool(sk, ts, turn, _sid(f"{step}:{k}"), "read", {"path": path}, agent=self.agent, by=by)
        elif kind == "FileChangesBlockUpdatedEvent":
            for k, c in enumerate(_l(ev.get("changes"))):
                c = _d(c)
                path = next((_s(c.get(x)) for x in ("afterPath", "afterRelativePath", "beforePath", "beforeRelativePath")
                             if _s(c.get(x))), None)
                if path:
                    self.out += _tool(sk, ts, turn, _sid(f"{step}:{k}"), "edit", {"path": path}, agent=self.agent, by=by)
        elif kind == "ToolBlockUpdatedEvent" and ev.get("toolType") not in _UI_TOOLS:
            args = {k: v for k, v in (("title", ev.get("text")), ("details", ev.get("details"))) if v not in (None, "")}
            self.out += _tool(sk, ts, turn, sid, _s(ev.get("toolType")) or "tool", args,
                              agent=self.agent, status="error" if err else None, by=by)
            if done and ev.get("output"):
                self.out += _result(sk, ts, turn, sid, ev["output"], err, by=by)
        elif kind == "ResultBlockUpdatedEvent":
            self.out += _say(sk, ts, turn, f"res:{step}", "reply", _s(ev.get("result")) or "", by=by)
            if ev.get("cancelled") is True and turn:
                self.out.append(Rec("end", sk, ts, turn, {"aborted": True}))
        elif kind == "LlmResponseMetadataEvent":
            for k, u in enumerate(_l(ev.get("modelUsage"))):
                u = _d(u)
                model = _s(u.get("model"))
                self.out.append(_chat(sk, ts, turn, _sid(f"llm:{n}:{k}"), model=model, provider=provider_of(model, None),
                                      tokens_in=_int(u.get("inputTokens")), tokens_out=_int(u.get("outputTokens")),
                                      cache_read=_int(u.get("cacheInputTokens")),
                                      cache_write=_int(u.get("cacheCreateTokens"))))

    def done(self) -> List[Rec]:
        for ts, turn, line, text, by in self.md.values():
            self.out += _say(self.sk, ts, turn, line, "reply", text, by=by)
        return self.out


def _sub_agent(ae: Dict[str, Any]) -> Optional[str]:
    """The sub-agent an event comes from: Junie tags each event with its agent ({"kind": "MainAgent"} for the main one).
    shortcut: a sub-agent is known by its id, name or kind (the only field seen so far is kind)."""
    a = ae.get("agent")
    if not isinstance(a, dict) or _short(a.get("kind")) in ("", "MainAgent"):
        return None
    return str(a.get("id") or a.get("name") or _short(a.get("kind")))[:36]


# ─── Junie (~/.junie/sessions/<session id>/events.jsonl) ─────────────────────

def parse_junie(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    head, lines = _head(lines)
    p = _parts(path)
    if p and p[-1] == "index.jsonl":
        # ~/.junie/sessions/index.jsonl: {sessionId, createdAt, updatedAt, projectDir, taskName} per session (the
        # latest line wins). shortcut: a name for a session not stored yet is skipped (the index can be read first)
        return [r for o in lines if _s(o.get("sessionId")) for r in _title(o["sessionId"], o.get("taskName"))]
    sk = p[-2] if len(p) > 1 else _stem(path)
    base, mtime = _base(head), _at(head.get("mtime"))      # old sessions have no timestampMs: the file's time
    b = _Blocks(sk)
    turn: Optional[str] = None
    for i, o in enumerate(lines):
        n, ts, kind = base + i, _at(o.get("timestampMs")) or mtime, o.get("kind")
        if ts is None:
            continue
        if kind == "UserPromptEvent":
            turn = _s(o.get("requestId")) or f"L{n}"
            b.out.append(Rec("turn", sk, ts, turn, {"name": "Junie"}))
            b.out += _say(sk, ts, turn, f"u:{turn}", "prompt", _s(o.get("presentablePrompt")) or _s(o.get("prompt")) or "")
        elif kind == "TaskStartedEvent" and turn is None and base == 0:
            # shortcut: a headless run (`junie "task"`) has no prompt line, so its first task opens the turn; its words
            # are only in state.json (not read)
            turn = _s(o.get("taskId")) or f"L{n}"
            b.out.append(Rec("turn", sk, ts, turn, {"name": "Junie"}))
        elif kind == "SessionA2uxEvent":
            ae = _d(_d(o.get("event")).get("agentEvent"))
            if _short(ae.get("kind")) == "CurrentDirectoryUpdatedEvent":
                b.out += _meta(sk, ts, cwd=_s(ae.get("currentDirectory")))
            else:
                b.add(ts, turn, ae, n, _sub_agent(ae))
    return b.done()


# ─── AI Assistant agent chats (<config>/JetBrains/<Product><version>/aia-task-history/<chat uid>.events) ───

_STR = r'"%s"\s*:\s*"((?:[^"\\]|\\.)*)"'
_REC_ID = re.compile(r'"id"\s*:\s*\{\s*"id"\s*:\s*(\d+)')
_AGENT_ID = re.compile(r'"agentId"\s*:\s*(?:\{\s*"id"\s*:\s*)?"([^"]*)"')


def _field(raw: str, key: str) -> Optional[str]:
    m = re.search(_STR % key, raw)
    try:
        return json.loads(f'"{m.group(1)}"') if m else None
    except ValueError:
        return None


def _aui_record(text: Any) -> Optional[Dict[str, Any]]:
    """One .events line: the base64 JSON record, or what its kept start says when the line was cut."""
    s = text.strip() if isinstance(text, str) else ""
    if not s or s.startswith("AUI_EVENTS"):
        return None
    try:
        raw = base64.b64decode(s[: len(s) // 4 * 4]).decode("utf-8", "replace")
    except ValueError:
        return None
    try:
        o = json.loads(raw)
        return o if isinstance(o, dict) else None
    except ValueError:
        pass
    # cut: fields come in this order (type, id, agentId, event{kind, stepId, status, command, ...}); texts are lost
    m, a = _REC_ID.search(raw), _AGENT_ID.search(raw)
    return {"type": _field(raw, "type"), "id": {"id": int(m.group(1))} if m else None, "agentId": a.group(1) if a else None,
            "event": {k: _field(raw, k) for k in ("kind", "stepId", "status", "toolType", "command")}}


def _agent(r: Dict[str, Any]) -> str:
    a = r.get("agentId")
    return str((_d(a).get("id") if isinstance(a, dict) else a) or "").replace("acp.registry.", "")


def parse_ai_assistant(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    head, lines = _head(lines)
    ts, base, sk, p = _at(head.get("mtime")), _base(head), _stem(path), _parts(path)
    if ts is None or not sk:
        return []
    recs = [(base + i, _aui_record(o.get("text"))) for i, o in enumerate(lines)]
    recs = [(n, r) for n, r in recs if r]
    agents = {_agent(r) for _, r in recs} - {""}
    if agents & _OWN_STORE:
        return []
    agent = next(iter(agents), None)
    out = _meta(sk, ts, version=p[-3] if len(p) >= 3 else None)        # the IDE: IntelliJIdea2026.2
    b = _Blocks(sk, agent)
    turn: Optional[str] = None
    for n, r in recs:
        rid = _d(r.get("id")).get("id") if isinstance(r.get("id"), dict) else r.get("id")
        rid = rid if isinstance(rid, int) and not isinstance(rid, bool) else n
        typ = _short(r.get("type"))
        if typ == "ChatSessionUserPromptEvent":
            turn = f"p{rid}"
            b.out.append(Rec("turn", sk, ts, turn, {"name": f"AI Assistant ({agent})" if agent else "AI Assistant"}))
            b.out += _say(sk, ts, turn, f"u:{rid}", "prompt", _s(r.get("prompt")) or "")
        elif typ == "ChatSessionMessageBlockEvent":
            b.add(ts, turn, _d(r.get("event")), rid)
    return out + b.done()


# ─── sources ─────────────────────────────────────────────────────────────────

_JUNIE_EV = "event.agentEvent"

SOURCES: Dict[str, Dict[str, Any]] = {
    "junie": {
        "name": "Junie", "header": True, "format": "junie", "kind": "jsonl",
        "globs": ["~/.junie/sessions/*/events.jsonl", "~/.junie/sessions/index.jsonl"],
        "drop": ["attachments", "customAttachments", f"{_JUNIE_EV}.patch", f"{_JUNIE_EV}.presentableOutput",
                 f"{_JUNIE_EV}.changes.*.beforeContent", f"{_JUNIE_EV}.changes.*.afterContent"],
        "caps": {f"{_JUNIE_EV}.output": TOOL_TEXT_CAP, f"{_JUNIE_EV}.details": TOOL_TEXT_CAP}},
    "jetbrains-ai-assistant": {
        "name": "JetBrains AI Assistant", "header": True, "format": "jetbrains-ai-assistant", "kind": "markdown",
        "globs": ["{appdata}/JetBrains/*/aia-task-history/*.events"]},
}

PARSERS = {"junie": parse_junie, "jetbrains-ai-assistant": parse_ai_assistant}

register(SOURCES, PARSERS)
