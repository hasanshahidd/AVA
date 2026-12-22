"""AI usage read off the AI programs on a PC: the agent (or an agentless rescan) sends the new lines of each program's
own session files, and they become AI Observability sessions, turns, steps and (when text capture is on) masked text.

One reader per file format, all on the server, so the agent and the agentless scan give the same answer and a new
program needs no new agent. Every line is stored idempotently (turns by prompt id, steps by message / call id, text by
line id), so a chunk sent twice changes nothing. Lines of one file arrive in order; a reply line whose prompt came in
an earlier chunk joins the session's latest turn that started before it."""
from __future__ import annotations

import bisect
import hashlib
import json
import logging
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import ingest, link, rules
from .models import AiObsPayload, AiObsRuleHit, AiObsSession, AiObsSource, AiObsSpan, AiObsTurn
from .stats import sync_view

logger = logging.getLogger(__name__)

# Where each program keeps its sessions, per OS ("~" = every user profile on the host). Served to the agent with the
# AI catalogue; the agentless scan reads the same list.
# keep: only lines whose top-level field has one of these values are sent (the rest is the program's own bookkeeping);
# pick: when set, only these fields (and what is under them) are sent; drop: fields never sent (duplicate copies, signatures, pictures); caps: strings under these paths ("*" = any list
# item) are cut to that many characters (tool input / output: file contents the AI read or wrote). Paths are dotted.
USAGE_SOURCES: Dict[str, Dict[str, Any]] = {
    "claude-code": {"name": "Claude Code", "format": "claude-code", "kind": "jsonl",
                    # ~/.config/claude: the home some Claude Code versions (1.0.30+) use instead of ~/.claude
                    "globs": [f"~/{d}/projects/{t}" for d in (".claude", ".config/claude")
                              for t in ("*/*.jsonl", "*/*/subagents/*.jsonl")],
                    # titles name the chat; cost-state = Claude Code's own totals; pr-link = a pull request it opened
                    # attachment: only its queued_command kind is used (messages that arrived while the AI worked)
                    "keep": {"type": ["user", "assistant", "attachment", "custom-title", "ai-title", "cost-state", "pr-link"]},
                    "recent_field": "timestamp",     # each line stands alone: the last RECENT_FIRST days are read first
                    "pick": ["type", "uuid", "promptId", "timestamp", "sessionId", "isSidechain", "isMeta", "agentId",
                             "origin.kind", "origin.name", "toolUseResult.agentId", "toolUseResult.isAsync", "attachment.type", "attachment.prompt",
                             "attachment.commandMode", "attachment.origin.kind", "attachment.origin.name",
                             "customTitle", "aiTitle", "totalCostUSD", "totalLinesAdded", "totalLinesRemoved",
                             "totalAPIDuration", "prUrl", "prNumber", "prRepository",
                             "isCompactSummary", "isApiErrorMessage", "error", "cwd", "version", "gitBranch", "message.id",
                             "message.model", "message.role", "message.content", "message.usage.input_tokens",
                             "message.usage.output_tokens", "message.usage.cache_read_input_tokens",
                             "message.usage.cache_creation_input_tokens", "message.usage.iterations"],
                    "drop": ["message.content.*.signature", "message.content.*.source.data",
                             "message.content.*.content.*.source.data", "message.usage.iterations.*.cache_creation"],
                    "caps": {"message.content.*.content": 8192, "message.content.*.content.*.text": 8192,
                             "message.content.*.input": 8192}},
    "codex": {"name": "Codex", "format": "codex", "kind": "jsonl",
              # session_index.jsonl: {id, thread_name, updated_at} per rename, the names Codex's thread list shows
              "globs": ["~/.codex/sessions/*/*/*/*.jsonl", "~/.codex/archived_sessions/*.jsonl",
                        "~/.codex/session_index.jsonl"],
              # None: the index lines have no "type" (the agent reads a null here as "", its missing-field value)
              "keep": {"type": ["session_meta", "turn_context", "event_msg", "response_item", None]},
              "pick": [],
              "drop": ["payload.base_instructions", "payload.encrypted_content", "payload.dynamic_tools"],
              "caps": {"payload.output": 8192, "payload.output.*.text": 8192, "payload.arguments": 8192,
                       "payload.input": 8192, "payload.last_agent_message": 512}},
}
STRING_CAP_TEXT, STRING_CAP_NO_TEXT = 32768, 512        # other strings, with / without text capture
TOOL_TEXT_CAP = 8192
MAX_MS = 2 ** 31 - 1          # durations are INTEGER columns (a step left open for weeks must not fail the push)                                     # tool input / output text kept per step
MAX_FILES = 200                  # per push
MAX_LINES = 40_000               # per push
MAX_TURNS_PER_PUSH = 20_000      # a history chunk is never cut by the OTLP per-batch caps
TEXT_BUDGET = 8_000_000          # characters scanned per push (the agent sends at most a few MB)
LIVE_WINDOW = timedelta(minutes=10)
ACTIVITY_KEEP = 200                 # files / commands / websites kept per session (most used)
ORIGINS = ("agent", "agentless")
# a call asked to run on in the background: Claude Code run_in_background, Gemini CLI is_background, Copilot isBackground
BG_FLAGS = ("run_in_background", "is_background", "isBackground")
BG_SUFFIX = " (background)"                         # on the step's name: kept with text capture off too
_LINE_META = ("cwd", "version", "branch")
SUB_BY_TIME = ("claude-code", "claude-cowork", "cursor-agent")   # lines filed by their time, whatever the reading order
COPY_FORMATS = ("claude-code", "claude-cowork")   # copies keep their lines' ids (prompt, message and call ids are unique)
COPY_SAMPLE = 200                                   # ids per session per chunk looked up in other chats
COPY_WINDOW = timedelta(hours=1)                    # a copied step is looked for this close to its line's time
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
# Claude Code lines that are not a person's prompt: tool output, slash-command echo, interruptions, injected notes
_NOT_PROMPT = ("<local-command-", "[Request interrupted", "<system-reminder>", "Caveat: The messages below")
# lines in the user's place that no person typed (older Claude Code writes no "origin" to tell)
_NOT_TYPED = ("<task-notification", "<cross-session-message", "<artifact-content", "[SYSTEM NOTIFICATION", "<agent-message",
              "Another Claude session sent a message",
              # the Claude app's own jobs run as a chat (a summary of a session for the next one)
              "Below is a conversation log from a Claude Code coding session")
# a whole file that is the Claude app's own job (its only prompt is this): not a chat, nothing of it is recorded
_PII_TAG = re.compile(r"<(?:CNIC|IBAN|CREDIT_CARD|US_SSN)>")     # personal data a stored (masked) text had
_APP_JOB = "Below is a conversation log from a Claude Code coding session"
_NOTICE_TAG = re.compile(r"<(task-id|tool-use-id|status|summary)>(.*?)</\1>", re.S)
_REMINDER = re.compile(r"<system-reminder>.*?(?:</system-reminder>|$)\s*", re.S)   # notes the app adds, not the user's words


# ─── normalised records ──────────────────────────────────────────────────────

@dataclass
class Rec:
    """One thing a line says. kind: session | turn | span | text | end."""
    kind: str
    session: str
    ts: Optional[datetime]
    turn: Optional[str] = None           # the program's own turn / prompt id; None = by time
    data: Dict[str, Any] = field(default_factory=dict)


_SURROGATE = re.compile("[\ud800-\udfff]")


def cut_utf8(s: str, n: int) -> str:
    """s cut to at most n UTF-8 bytes, never inside a character (the agent's usageCut does the same)."""
    b = s.encode("utf-8")
    return s if len(b) <= n else b[:n].decode("utf-8", "ignore")


def slim(v: Any, spec: Dict[str, Any], cap: int, path: str = "") -> Any:
    """The line as sent: dropped fields removed, long strings cut (the agent does the same in Go: ai_usage.go).
    A cap on a path also caps everything under it (a tool's input object)."""
    cap = min(spec.get("caps", {}).get(path, cap), cap) if path else cap
    if isinstance(v, dict):
        out = {}
        pick = spec.get("pick") or ()
        for k, x in v.items():
            p = f"{path}.{k}" if path else k
            if p in spec.get("drop", ()):
                continue
            if pick and not any(p == a or a.startswith(p + ".") or p.startswith(a + ".") for a in pick):
                continue
            out[k] = slim(x, spec, cap, p)
        return out
    if isinstance(v, list):
        return [slim(x, spec, cap, f"{path}.*") for x in v]
    if isinstance(v, str):
        if _SURROGATE.search(v):                    # a lone surrogate cannot be stored: replaced, as Go's encoder does
            v = _SURROGATE.sub("\ufffd", v)
        return cut_utf8(v, cap)
    return v


def kept(line: Dict[str, Any], spec: Dict[str, Any]) -> bool:
    return all(line.get(k) in vals for k, vals in (spec.get("keep") or {}).items())


# App data folders differ per OS; a glob names them with a token and is expanded per OS (all under the user's home)
OS_NAMES = ("windows", "darwin", "linux")
_TOKENS = {"windows": {"{appdata}": "~/AppData/Roaming", "{localappdata}": "~/AppData/Local"},
           "darwin": {"{appdata}": "~/Library/Application Support", "{localappdata}": "~/Library/Application Support"},
           "linux": {"{appdata}": "~/.config", "{localappdata}": "~/.local/share"}}


def os_globs(globs: Iterable[str], os_name: str) -> List[str]:
    out: List[str] = []
    for g in globs:
        for tok, val in _TOKENS[os_name].items():
            g = g.replace(tok, val)
        if g not in out:
            out.append(g)
    return out


def all_globs(globs: Iterable[str]) -> List[str]:
    return sorted({g for o in OS_NAMES for g in os_globs(globs, o)})


def _match_parts(parts: List[str], gp: List[str]) -> bool:
    import fnmatch
    if not gp:
        return not parts
    if gp[0] == "**":                       # any number of folders, none included
        return any(_match_parts(parts[i:], gp[1:]) for i in range(len(parts) + 1))
    return bool(parts) and fnmatch.fnmatchcase(parts[0], gp[0]) and _match_parts(parts[1:], gp[1:])


def match(rel: str, globs: Iterable[str]) -> bool:
    """rel ("a/b/c.jsonl", relative to the user's home) matches one of the "~/..." globs, segment by segment
    ("**" = any number of folders)."""
    parts = rel.replace("\\", "/").split("/")
    return any(_match_parts(parts, (g[2:] if g.startswith("~/") else g).split("/")) for g in globs)


def roots(globs: Iterable[str]) -> List[str]:
    """The folders under a home to list for these globs (the part before the first wildcard)."""
    out = []
    for g in globs:
        segs = (g[2:] if g.startswith("~/") else g).split("/")
        fixed = []
        for s in segs[:-1]:
            if any(c in s for c in "*?["):
                break
            fixed.append(s)
        r = "/".join(fixed)
        if r == "":                                 # the home itself (Aider: ~/*/...): its own, depth-limited walk
            if "" not in out:
                out.append("")
            continue
        if r not in out and not any(o and r.startswith(o + "/") for o in out):
            out = [o for o in out if not (o and o.startswith(r + "/"))] + [r]
    return out


def root_depth(globs: Iterable[str], root: str) -> Optional[int]:
    """How deep under root its files can be (None: any depth, a "**" glob). A walk never goes deeper, so a root
    like the home folder itself costs a few directory listings, not the whole disk."""
    rs = root.split("/") if root else []
    deepest = 0
    for g in globs:
        segs = (g[2:] if g.startswith("~/") else g).split("/")
        if segs[:len(rs)] != rs:
            continue
        if "**" in segs:
            return None
        deepest = max(deepest, len(segs) - len(rs))
    return deepest


def _ts(v: Any) -> Optional[datetime]:
    if not isinstance(v, str) or not v:
        return None
    try:
        d = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d.replace(tzinfo=None) - (d.utcoffset() or timedelta(0)) if d.tzinfo else d


def _sid(v: str) -> str:
    """A step id that fits the column (32)."""
    v = str(v)
    return v if len(v) <= 32 else hashlib.sha1(v.encode()).hexdigest()[:32]


def _int(v: Any) -> int:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else 0


def _blocks_text(content: Any, types: Tuple[str, ...] = ("text", "input_text", "output_text")) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    out = []
    for b in content:
        if isinstance(b, dict):
            if b.get("type") in types and isinstance(b.get("text"), str):
                out.append(b["text"])
            elif b.get("type") == "image":
                out.append("[image]")
    return "\n\n".join(out)


def _json_text(v: Any) -> str:
    if isinstance(v, str):
        return v
    try:
        return json.dumps(v, ensure_ascii=False, indent=1)
    except (TypeError, ValueError):
        return ""


# ─── Claude Code (~/.claude/projects/<project>/<session>.jsonl, sub-agents in <session>/subagents/) ─────────

def _cc_usage(u: Any) -> Dict[str, int]:
    """The call's token counts: the largest of the top-level usage and the sum of its iterations (streamed lines
    carry a partial top level and the real counts in iterations)."""
    if not isinstance(u, dict):
        return {}
    top = {"tokens_in": _int(u.get("input_tokens")), "tokens_out": _int(u.get("output_tokens")),
           "cache_read": _int(u.get("cache_read_input_tokens")), "cache_write": _int(u.get("cache_creation_input_tokens"))}
    its = [i for i in u.get("iterations") or [] if isinstance(i, dict)]
    if its:
        summed = {"tokens_in": sum(_int(i.get("input_tokens")) for i in its),
                  "tokens_out": sum(_int(i.get("output_tokens")) for i in its),
                  "cache_read": sum(_int(i.get("cache_read_input_tokens")) for i in its),
                  "cache_write": sum(_int(i.get("cache_creation_input_tokens")) for i in its)}
        top = {k: max(top[k], summed[k]) for k in top}
    return top


# who wrote a line in the user's place (Claude Code 2.x "origin"): human | peer (another session) | task-notification ...
_NOTICE_KINDS = ("peer", "task-notification")
_AGENT_ID = re.compile(r"\bagentId:\s*([A-Za-z0-9_-]{6,36})")


def _origin_kind(o: Dict[str, Any]) -> Optional[str]:
    origin = o.get("origin")
    return origin.get("kind") if isinstance(origin, dict) and isinstance(origin.get("kind"), str) else None


def _sub_agent(o: Dict[str, Any]) -> Optional[str]:
    a = o.get("agentId")
    return a[:36] if isinstance(a, str) and a else "sub-agent"


def _started_agent(o: Dict[str, Any], b: Dict[str, Any]) -> Optional[str]:
    """The sub-agent an Agent / Task call started (its tool result names it)."""
    r = o.get("toolUseResult")
    if isinstance(r, dict) and isinstance(r.get("agentId"), str) and r["agentId"]:
        return r["agentId"][:36]
    m = _AGENT_ID.search(_blocks_text(b.get("content"))[:4000])
    return m.group(1) if m else None


ASYNC_LAUNCH = "Async agent launched"     # how the result of an Agent call run in the background begins


def _launched_async(o: Dict[str, Any], b: Dict[str, Any]) -> bool:
    r = o.get("toolUseResult")
    return (isinstance(r, dict) and r.get("isAsync") is True) or \
        _blocks_text(b.get("content")).lstrip().startswith(ASYNC_LAUNCH)


def task_notice(text: str) -> Optional[Dict[str, str]]:
    """A background task's finish notice (<task-notification>): its task-id, tool-use-id, status and summary."""
    if "<task-notification>" not in (text or ""):
        return None
    body = text.split("<task-notification>", 1)[1].split("</task-notification>", 1)[0]
    found: Dict[str, str] = {}
    for k, v in _NOTICE_TAG.findall(body):
        found.setdefault(k, v.strip())
    return found or None


def _typed(text: str, origin_kind: Optional[str]) -> bool:
    no_person = text.lstrip().startswith(_NOT_TYPED)
    return origin_kind == "human" and not no_person if origin_kind else not no_person


def _cc_user(o, m, sk, ts, line_id, agent) -> List[Rec]:
    """A user line: tool results (filed with the call they answer), else a prompt or a notice (a new turn)."""
    out: List[Rec] = []
    content = m.get("content")
    results = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"] if isinstance(content, list) else []
    for b in results:
        tid = str(b.get("tool_use_id") or "")
        if not tid:
            continue
        if _launched_async(o, b):      # a sub-agent started in the background: it ends with its finish notice, not here
            out.append(Rec("span", sk, ts, None, {"span_id": _sid(tid), "result": True, "target": {"background": True}}))
        else:
            out.append(Rec("span", sk, ts, None, {"span_id": _sid(tid), "end": ts, "result": True,
                                                   "status": "error" if b.get("is_error") else None}))
        started = None if agent else _started_agent(o, b)
        out.append(Rec("text", sk, ts, None, {"line": _sid(f"{line_id}:{tid}"), "role": "tool_output", "result": True,
                                               "text": _blocks_text(b.get("content")), "span_id": _sid(tid), "at": ts,
                                               "agent": agent or (f"@{started}" if started else None)}))
    text = _REMINDER.sub("", _blocks_text(content)).strip() if not results else ""
    if not text or text == "[image]" or text.lstrip().startswith(_NOT_PROMPT):
        return out
    typed = _typed(text, _origin_kind(o))
    if agent:                                   # the task a sub-agent was given (or a message sent to it)
        out.append(Rec("text", sk, ts, None, {"line": _sid(line_id), "role": "prompt" if typed else "event", "text": text,
                                              "at": ts, "agent": agent}))
        return out
    pid = str(o.get("promptId") or line_id)
    out.append(Rec("turn", sk, ts, pid, {"name": "Claude Code"}))
    # a background task's notice or another session's message: shown apart, not counted as a prompt
    out.append(Rec("text", sk, ts, pid, {"line": _sid(line_id), "role": "prompt" if typed else "event", "text": text, "at": ts}))
    return out + _notice_step(text, sk, ts, pid, line_id)


def _notice_step(text: str, sk: str, ts: datetime, turn: Optional[str], line_id: str) -> List[Rec]:
    """A background task's finish notice as a step of its own (no text: kept with text capture off too): "task <status>",
    its parent the call that started the task."""
    n = task_notice(text)
    if not n or not n.get("tool-use-id"):
        return []                       # older notices name only the task id: matched through the call's text
    status = (n.get("status") or "unknown").lower()[:40]
    return [Rec("span", sk, ts, turn, {"span_id": _sid(f"notice:{line_id}"), "parent_span_id": _sid(n["tool-use-id"]),
                                       "kind": "other", "name": f"task {status}", "start": ts, "end": ts,
                                       "status": "error" if status == "failed" else None})]


def _cc_queued(a, sk, ts, line_id, agent) -> List[Rec]:
    """A message that arrived while the AI was working (the person's, a background task's notice, another session's):
    part of the turn under way, at the point it arrived."""
    if a.get("type") != "queued_command":
        return []
    text = _REMINDER.sub("", _blocks_text(a.get("prompt"))).strip()
    if not text or text == "[image]" or text.lstrip().startswith(_NOT_PROMPT):
        return []
    origin = a.get("origin") if isinstance(a.get("origin"), dict) else {}
    kind = origin.get("kind") if isinstance(origin.get("kind"), str) else None
    if kind is None and a.get("commandMode") == "task-notification":
        kind = "task-notification"
    role = "prompt" if _typed(text, kind) else "event"
    return [Rec("text", sk, ts, None, {"line": _sid(f"q:{line_id}"), "role": role, "text": text, "at": ts, "agent": agent,
                                       "queued": True})] + ([] if agent else _notice_step(text, sk, ts, None, f"q:{line_id}"))


def _cc_assistant(o, m, sk, ts, prev_ts, line_id, side, agent) -> List[Rec]:
    out: List[Rec] = []
    mid, model = _sid(m["id"]), m.get("model") if isinstance(m.get("model"), str) else None
    start = prev_ts if prev_ts is not None and prev_ts <= ts else None   # None: the store finds the line before
    failed = bool(o.get("isApiErrorMessage") or o.get("error"))
    out.append(Rec("span", sk, ts, None, {
        "span_id": mid, "kind": "chat", "name": "model call", "start": start, "end": ts,
        "model": None if model == "<synthetic>" else model, "provider": "anthropic",
        "agent_name": "sub-agent" if side else None, "status": "error" if failed else None,
        **_cc_usage(m.get("usage"))}))
    for b in m.get("content") or []:
        if not isinstance(b, dict):
            continue
        if b.get("type") in ("text", "thinking") and isinstance(b.get(b["type"]), str) and b[b["type"]].strip():
            # thinking: the model's reasoning before it answers (some versions keep only a signature: nothing to show)
            out.append(Rec("text", sk, ts, None, {"line": _sid(f"{line_id}:{len(out)}"),
                                                  "role": "reply" if b["type"] == "text" else "thinking",
                                                  "text": b[b["type"]], "span_id": mid, "at": ts, "agent": agent}))
        elif b.get("type") == "tool_use" and b.get("id"):
            tid = _sid(b["id"])
            out.append(Rec("span", sk, ts, None, {
                "span_id": tid, "parent_span_id": mid, "kind": "execute_tool", "name": str(b.get("name") or "tool")[:200],
                "tool_name": str(b.get("name") or "")[:200] or None, "start": ts, "end": ts,
                "agent_name": "sub-agent" if side else None, "target": tool_target(b.get("name"), b.get("input"))}))
            out.append(Rec("text", sk, ts, None, {"line": _sid(f"{line_id}:{tid}"), "role": "tool_input",
                                                  "text": _json_text(b.get("input")), "span_id": tid, "at": ts, "agent": agent}))
    return out


def parse_claude_code(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    out: List[Rec] = []
    firsts: Dict[str, str] = {}          # each session's first prompt in this chunk
    prev_ts: Optional[datetime] = None
    for o in lines:
        sk, ts = o.get("sessionId"), _ts(o.get("timestamp"))
        name = o.get("customTitle") or o.get("aiTitle")
        if isinstance(sk, str) and sk and isinstance(name, str) and o.get("type") in ("custom-title", "ai-title"):
            out.append(Rec("session", sk, None, data={"title": name}))
            continue
        if isinstance(sk, str) and sk and o.get("type") == "cost-state":
            rep = {k: o[f] for k, f in (("cost_usd", "totalCostUSD"), ("lines_added", "totalLinesAdded"),
                                        ("lines_removed", "totalLinesRemoved"), ("api_ms", "totalAPIDuration"))
                   if isinstance(o.get(f), (int, float)) and not isinstance(o.get(f), bool)}
            if rep:
                out.append(Rec("session", sk, None, data={"reported": rep}))
            continue
        if isinstance(sk, str) and sk and o.get("type") == "pr-link" and isinstance(o.get("prUrl"), str):
            out.append(Rec("session", sk, None, data={"pr": o["prUrl"][:300]}))
            continue
        if not isinstance(sk, str) or not sk or ts is None:
            continue
        side = bool(o.get("isSidechain"))
        agent = _sub_agent(o) if side else None          # a sub-agent's own line: shown inside the step that started it
        meta = {k: v for k, v in (("cwd", o.get("cwd")), ("version", o.get("version")), ("branch", o.get("gitBranch")))
                if isinstance(v, str) and v}
        if meta and not side:       # no time: details of a chat its turns make; lines with nothing else make no chat
            out.append(Rec("session", sk, None, data={**meta, "at": ts}))
        m = o.get("message") if isinstance(o.get("message"), dict) else {}
        kind, line_id = o.get("type"), str(o.get("uuid") or "")
        if kind == "user" and not side and not o.get("isMeta") and sk not in firsts:
            first = _blocks_text(m.get("content")).lstrip()
            if first and not first.startswith(("[image]",) + _NOT_PROMPT):
                firsts[sk] = first
        if kind == "user" and not o.get("isCompactSummary") and (not o.get("isMeta") or _origin_kind(o) in _NOTICE_KINDS):
            out.extend(_cc_user(o, m, sk, ts, line_id, agent))
        elif kind == "attachment" and isinstance(o.get("attachment"), dict):
            out.extend(_cc_queued(o["attachment"], sk, ts, line_id, agent))
        elif kind == "assistant" and m.get("id"):
            out.extend(_cc_assistant(o, m, sk, ts, prev_ts, line_id, side, agent))
        prev_ts = ts
    # a chunk that begins with the app's own job: the store leaves it out unless the chat holds a person's prompts
    # (shortcut: a job file is written in a few seconds, so its prompt and reply come in one chunk; a reply read on its
    # own later would make a chat with no prompt, which is not listed)
    return out + [Rec("session", sk, None, data={"app_job": True}) for sk, t in firsts.items() if t.startswith(_APP_JOB)]


# ─── Codex (~/.codex/sessions/YYYY/MM/DD/rollout-...-<session uuid>.jsonl) ─────────────────────────────────

def _cx_session(path: str) -> Optional[str]:
    found = _UUID.findall(path.replace("\\", "/").rsplit("/", 1)[-1])
    return found[-1].lower() if found else None


def _cx_turn(p: Dict[str, Any]) -> Optional[str]:
    t = p.get("turn_id") or (p.get("internal_chat_message_metadata_passthrough") or {}).get("turn_id")
    return str(t) if t else None


def parse_codex(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    if path.replace("\\", "/").endswith("/session_index.jsonl"):
        # shortcut: a name for a session not stored yet is skipped (the index can be read before that rollout);
        # the session then shows its first prompt until it is renamed again
        return [Rec("session", o["id"].lower(), None, data={"title": o["thread_name"]}) for o in lines
                if isinstance(o.get("id"), str) and o["id"] and isinstance(o.get("thread_name"), str)
                and o["thread_name"].strip()]
    out: List[Rec] = []
    sk = _cx_session(path)
    prev_ts: Optional[datetime] = None
    for i, o in enumerate(lines):
        p = o.get("payload") if isinstance(o.get("payload"), dict) else {}
        ts, typ, ptyp = _ts(o.get("timestamp")), o.get("type"), p.get("type")
        if typ == "session_meta" and not sk:
            sk = str(p.get("session_id") or p.get("id") or "") or None
        if not sk or ts is None:
            continue
        turn = _cx_turn(p)
        if typ == "session_meta":
            git = p.get("git") if isinstance(p.get("git"), dict) else {}
            out.append(Rec("session", sk, ts, data={k: v for k, v in (("cwd", p.get("cwd")), ("version", p.get("cli_version")),
                                                                      ("branch", git.get("branch"))) if isinstance(v, str) and v}))
        elif typ == "turn_context" and turn:
            out.append(Rec("turn", sk, ts, turn, {"name": "Codex", "model": p.get("model")}))
            if isinstance(p.get("cwd"), str):
                out.append(Rec("session", sk, ts, data={"cwd": p["cwd"]}))
        elif typ == "event_msg" and ptyp == "task_started" and turn:
            started = datetime.utcfromtimestamp(p["started_at"]) if isinstance(p.get("started_at"), (int, float)) else ts
            out.append(Rec("turn", sk, started, turn, {"name": "Codex"}))
        elif typ == "event_msg" and ptyp in ("user_message", "item_completed"):
            item = p.get("item") if isinstance(p.get("item"), dict) else {}
            if ptyp == "item_completed" and item.get("type") != "UserMessage":
                continue
            text = p.get("message") if ptyp == "user_message" else _blocks_text(item.get("content"))
            if isinstance(text, str) and text.strip():
                out.append(Rec("text", sk, ts, turn, {"line": _sid(f"u:{turn}:{item.get('id') or o.get('ordinal') or i}"),
                                                      "role": "prompt", "text": text}))
        elif typ == "response_item" and ptyp == "message" and p.get("role") == "assistant":
            text = _blocks_text(p.get("content"))
            if text.strip():
                out.append(Rec("text", sk, ts, turn, {"line": _sid(str(p.get("id") or f"a:{o.get('timestamp')}:{i}")),
                                                      "role": "reply", "text": text}))
        elif typ == "response_item" and ptyp == "reasoning":
            text = _blocks_text(p.get("summary"), ("summary_text",))      # the summary Codex shows (the rest is encrypted)
            if text.strip():
                out.append(Rec("text", sk, ts, turn, {"line": _sid(str(p.get("id") or f"r:{o.get('timestamp')}:{i}")),
                                                      "role": "thinking", "text": text}))
        elif typ == "response_item" and ptyp in ("function_call", "custom_tool_call", "local_shell_call") and p.get("call_id"):
            cid = _sid(p["call_id"])
            args = p.get("arguments") if "arguments" in p else p.get("input")
            if ptyp == "local_shell_call":
                args = p.get("action") if isinstance(p.get("action"), dict) else args
            out.append(Rec("span", sk, ts, turn, {"span_id": cid, "kind": "execute_tool", "name": str(p.get("name") or "tool")[:200],
                                                  "tool_name": str(p.get("name") or "")[:200] or None, "start": ts, "end": ts,
                                                  "target": tool_target(p.get("name") or ptyp, args)}))
            out.append(Rec("text", sk, ts, turn, {"line": _sid(f"in:{p['call_id']}"), "role": "tool_input", "span_id": cid,
                                                  "text": _json_text(p.get("arguments") if "arguments" in p else p.get("input"))}))
        elif typ == "response_item" and ptyp in ("function_call_output", "custom_tool_call_output") and p.get("call_id"):
            cid = _sid(p["call_id"])
            out.append(Rec("span", sk, ts, turn, {"span_id": cid, "end": ts}))
            outp = p.get("output")
            out.append(Rec("text", sk, ts, turn, {"line": _sid(f"out:{p['call_id']}"), "role": "tool_output", "span_id": cid,
                                                  "text": _blocks_text(outp) if isinstance(outp, list) else _json_text(outp)}))
        elif typ == "event_msg" and ptyp == "token_count":
            u = ((p.get("info") or {}) if isinstance(p.get("info"), dict) else {}).get("last_token_usage")
            if isinstance(u, dict):
                cached = _int(u.get("cached_input_tokens"))
                out.append(Rec("span", sk, ts, turn, {
                    "span_id": _sid(f"tc:{o.get('timestamp')}:{o.get('ordinal', i)}"), "kind": "chat", "name": "model call",
                    "start": prev_ts if prev_ts is not None and prev_ts <= ts else None, "end": ts, "provider": "openai",
                    "tokens_in": max(0, _int(u.get("input_tokens")) - cached), "cache_read": cached,
                    "cache_write": _int(u.get("cache_write_input_tokens")), "tokens_out": _int(u.get("output_tokens"))}))
        elif typ == "event_msg" and ptyp in ("task_complete", "turn_aborted") and turn:
            out.append(Rec("end", sk, ts, turn, {"duration_ms": _int(p.get("duration_ms")) or None,
                                                 "first_token_ms": _int(p.get("time_to_first_token_ms")) or None,
                                                 "aborted": ptyp == "turn_aborted"}))
        prev_ts = ts
    return out


# ─── what a tool call touched (file, command, website, MCP server): metadata kept even without text capture ──

_SHELL_WRAPPERS = {"bash", "sh", "zsh", "-lc", "-c", "/c", "cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "-command",
                   "-noprofile", "sudo", "env", "time", "nohup"}
_FILE_KEYS = ("file_path", "path", "notebook_path", "filePath", "target_file")
_ENV_SET = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_PATCH_FILE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", re.M)


def _program(cmd: Any) -> Optional[str]:
    """The program a shell command runs (git, npm, curl, ...), never its arguments."""
    toks = cmd if isinstance(cmd, list) else str(cmd or "").split()
    for tok in toks:
        if not isinstance(tok, str):
            continue
        if tok.lower() in _SHELL_WRAPPERS or _ENV_SET.match(tok):
            continue
        if " " in tok.strip():                      # bash -lc "git status": the program of the inner command
            return _program(tok)
        name = re.split(r"[\\/]", tok.strip("'\""))[-1]
        return name[:64] or None
    return None


def tool_target(name: Any, args: Any) -> Dict[str, Any]:
    name = str(name or "")
    if isinstance(args, str):
        s = args.strip()
        if s.startswith("{"):
            try:
                args = json.loads(s)
            except ValueError:
                pass
    out: Dict[str, Any] = {}
    if name.startswith("mcp__"):
        out["mcp"] = name.split("__")[1][:100] if name.count("__") >= 2 else name[5:105]
    if name in ("Task", "Agent", "spawn_agent", "subagent"):
        out["subagent"] = True
    if isinstance(args, dict):
        f = next((args[k] for k in _FILE_KEYS if isinstance(args.get(k), str) and args[k]), None)
        if f:
            out["file"] = f[:300]
        cmd = args.get("command") or args.get("cmd")
        if cmd and name not in ("Task", "Agent"):
            prog = _program(cmd)
            if prog:
                out["command"] = prog
        if any(args.get(k) is True for k in BG_FLAGS):
            out["background"] = True
        url = args.get("url")
        if isinstance(url, str) and "://" in url:
            out["web"] = url.split("://", 1)[1].split("/", 1)[0].split("@")[-1][:200]
    elif isinstance(args, str):
        m = _PATCH_FILE.search(args)
        if m:
            out["file"] = m.group(1).strip()[:300]
    return out


PARSERS = {"claude-code": parse_claude_code, "codex": parse_codex}


# ─── cost (list prices; cached input billed at the providers' cache rates) ───────────────────────────

_CACHE_READ = {"anthropic": 0.1, "openai": 0.1}
_CACHE_WRITE = {"anthropic": 1.25, "openai": 0.0}


def _cost(b: ingest.Batch, sp: AiObsSpan) -> Optional[float]:
    from grc.modules.ai_models import pricing
    if sp.kind != "chat" or not sp.model or not sp.provider:
        return None
    p = pricing.price(sp.provider, sp.model, b.overrides)
    if p is None:
        return None
    pin = p["input"]
    return round(((sp.tokens_in or 0) * pin + (sp.tokens_out or 0) * p["output"]
                  + (sp.cache_read or 0) * pin * _CACHE_READ.get(sp.provider, 1.0)
                  + (sp.cache_write or 0) * pin * _CACHE_WRITE.get(sp.provider, 1.0)) / 1_000_000, 8)


# ─── storing ─────────────────────────────────────────────────────────────────

def source_for(b: ingest.Batch, host, key: str, now: datetime) -> AiObsSource:
    """The host's source for one program: linked to the host at once (the agent is on it, so the link is certain)."""
    from grc.modules.ai_inventory.service import row_id
    fp = hashlib.sha256(f"local|{host.id}|{key}".encode()).hexdigest()
    if fp in b.sources:
        return b.sources[fp]
    db = b.db
    src = db.query(AiObsSource).filter(AiObsSource.tenant_id == b.tid, AiObsSource.fingerprint == fp).first()
    if src is None:
        src = AiObsSource(tenant_id=b.tid, fingerprint=fp, service_name=USAGE_SOURCES[key]["name"], host_name=(host.host_name or host.name or None),
                          host_ip=host.ip_address, first_seen=now, last_seen=now, models_seen=[], approval="unreviewed",
                          has_traces=True, catalogue_key=key, host_asset_id=host.id, host_link="confirmed",
                          host_link_by="CAIVA agent (on the host)", host_link_at=now, ai_item_ref=row_id(host.id, {"key": key}),
                          read_rev=READ_REV)
        db.add(src)
        db.flush()
        b.new_sources.add(src.id)
    src.has_traces = True
    return b._touch(fp, src, now)


class _Store:
    """Applies one file chunk's records."""

    def __init__(self, b: ingest.Batch, src: AiObsSource, f: Dict[str, Any], origin: str):
        self.b, self.src, self.f, self.origin = b, src, f, origin
        self.db = b.db
        self.timeline: Dict[str, List[Tuple[datetime, int, AiObsTurn]]] = {}   # session key -> (start, id, turn)
        self.by_key: Dict[Tuple[str, str], AiObsTurn] = {}
        self.spans: Dict[Tuple[int, str], AiObsSpan] = {}
        self.texts: set = set()
        self.titled: set = set()                                                # session ids whose title was looked at
        self.last: Dict[int, datetime] = {}                                     # turn id -> latest line seen
        self.activity: Dict[int, Dict[str, Counter]] = {}                       # session id -> bucket -> counts
        self.fresh: Dict[str, datetime] = {}                                    # session key -> earliest new prompt turn

    def title(self, raw: str) -> Optional[str]:
        """A chat's name as shown: its first line, masked like its text, kept only when text capture is on."""
        if not self.b.cfg["capture_text"]:
            return None
        first = next((x.strip() for x in raw.splitlines() if x.strip()), "")
        masked = ingest.scan_text(first[:400], self.b.cfg["pii_mask"], 400)[0]
        return (masked[:117] + "...") if len(masked) > 120 else (masked or None)

    # sessions
    def session(self, sk: str, ts: datetime) -> Optional[AiObsSession]:
        s = self.b.session(self.src, sk, ts, None)
        if s is None:
            return None
        f, path = self.f, self.f.get("path") or ""
        s.user_name = s.user_name or f.get("user")
        if path and re.match(r"^[A-Za-z]:[\\/]", path):
            path = path.replace("/", "\\")       # one Windows path style, whatever the sender used
        # a sub-agent's or sub-task's file is filed in its parent's session: it never replaces the session's own path
        own = not s.file_path or sk in path
        if path and own and "/subagents/" not in path.replace("\\", "/") and s.file_path != path:
            s.file_path = path[:500]
        s.origin = self.origin
        return s

    def _timeline(self, s: AiObsSession, sk: str) -> List[Tuple[datetime, int, AiObsTurn]]:
        if sk not in self.timeline:
            rows = self.db.query(AiObsTurn).filter(AiObsTurn.tenant_id == self.b.tid, AiObsTurn.session_id == s.id).all()
            # a turn begins at its prompt (its root step's start): its started_at moves earlier when a step that began
            # before the prompt (a sub-agent's model call) is filed in it
            begin = dict(self.db.query(AiObsSpan.turn_id, func.min(AiObsSpan.started_at)).filter(
                AiObsSpan.turn_id.in_([t.id for t in rows]), AiObsSpan.kind == "invoke_agent").group_by(AiObsSpan.turn_id)) \
                if rows else {}
            self.timeline[sk] = sorted(((begin.get(t.id) or t.started_at, t.id, t) for t in rows), key=lambda r: (r[0], r[1]))
            for t in rows:
                self.b.turns.setdefault((self.src.id, t.trace_id), t)
        return self.timeline[sk]

    def turn(self, sk: str, key: Optional[str], ts: datetime, name: str = "", model: Optional[str] = None) -> Optional[AiObsTurn]:
        """The turn named `key`, or (key None) the session's latest turn that started at or before ts."""
        s = self.session(sk, ts)
        if s is None:
            return None
        line = self._timeline(s, sk)
        if key is None:
            i = bisect.bisect_right([r[0] for r in line], ts) - 1
            if i >= 0:
                return line[i][2]
            key = f"start:{sk}"              # lines before the first prompt (a resumed or truncated file)
        trace = f"{self.f['key'][:6]}:{key}"[:64]
        t = self.by_key.get((sk, trace))
        if t is None:
            t = self.b.turn(self.src, trace, sk, ts, None)
            if t is None:
                raise RuntimeError("turn cap reached")      # never lose lines: the agent re-sends the chunk
            if t.by_person is None and t.prompt_length is None:
                t.by_person = False                  # a person's prompt line (text()) makes it True
            self.by_key[(sk, trace)] = t
            if all(r[2] is not t for r in line):
                bisect.insort(line, (t.started_at, t.id, t), key=lambda r: (r[0], r[1]))
                if not key.startswith("start:"):
                    self.fresh[sk] = min(self.fresh.get(sk, t.started_at), t.started_at)
            root = self.span(t, {"span_id": _sid(f"turn:{key}"), "kind": "invoke_agent", "name": name or self.f["key"],
                                 "start": ts, "end": ts})
            root.agent_name = None
        if model:
            t.model = t.model or model
        return t

    def call_turn(self, t: AiObsTurn, sid: str) -> AiObsTurn:
        """The turn of the tool call a result answers (a message that arrived meanwhile may have begun a newer turn)."""
        sp = self.spans.get((t.session_id, sid))
        if sp is None:
            sp = (self.db.query(AiObsSpan).join(AiObsTurn, AiObsTurn.id == AiObsSpan.turn_id)
                  .filter(AiObsTurn.session_id == t.session_id, AiObsSpan.span_id == sid).first())
        if sp is None or sp.turn_id == t.id:
            return t
        return self.db.get(AiObsTurn, sp.turn_id) or t

    # steps
    def span(self, t: AiObsTurn, d: Dict[str, Any]) -> AiObsSpan:
        sid = d["span_id"]
        sp = self.spans.get((t.session_id, sid)) or self.b.__dict__.setdefault("usage_spans", {}).get((t.session_id, sid))
        if sp is None:
            sp = (self.db.query(AiObsSpan).join(AiObsTurn, AiObsTurn.id == AiObsSpan.turn_id)
                  .filter(AiObsTurn.session_id == t.session_id, AiObsSpan.span_id == sid).first())
        start, end = d.get("start"), d.get("end")
        if sp is None:
            if d.get("kind") is None:                        # a result whose call is not stored (cut history)
                return SimpleNamespace(span_id=sid)          # type: ignore[return-value]
            st = start or end or datetime.utcnow()
            sp = AiObsSpan(tenant_id=self.b.tid, turn_id=t.id, span_id=sid, parent_span_id=d.get("parent_span_id"),
                           kind=d["kind"], name=d.get("name") or d["kind"], started_at=st, duration_ms=0,
                           model=d.get("model") or (t.model if d["kind"] == "chat" else None), provider=d.get("provider"),
                           agent_name=d.get("agent_name"), tool_name=d.get("tool_name"), status="ok")
            self.db.add(sp)
            if d["kind"] == "execute_tool":
                self._activity(t.session_id, d.get("tool_name"), d.get("target") or {})
            self.b.new_spans.append((sp, t, {"secrets": 0, "pii": 0}))
            self.b.counts["spans"] += 1
            self.b.span_ids.setdefault(t.id, set()).add(sid)
        elif start is not None and start < sp.started_at:
            sp.started_at = start
        if (d.get("target") or {}).get("background") and not sp.name.endswith(BG_SUFFIX):
            sp.name = sp.name[:200 - len(BG_SUFFIX)] + BG_SUFFIX     # stored before the flag was kept: a re-read adds it
        self.spans[(t.session_id, sid)] = sp
        self.b.__dict__.setdefault("usage_spans", {})[(t.session_id, sid)] = sp
        if end is not None:
            sp.duration_ms = min(max(sp.duration_ms or 0, int((end - sp.started_at).total_seconds() * 1000)), MAX_MS)
        for k in ("tokens_in", "tokens_out", "cache_read", "cache_write"):
            if d.get(k):
                setattr(sp, k, max(getattr(sp, k) or 0, d[k]))
        if d.get("status") == "error":
            sp.status = "error"
        if d.get("model") and not sp.model:
            sp.model = d["model"]
        if sp.kind == "chat":
            sp.model = sp.model or t.model
            sp.cost_usd, sp.cost_source = _cost(self.b, sp), "priced"
            if sp.cost_usd is None:
                sp.cost_source = None
            self.b.saw_model(self.src, sp.model)
        self.b.dirty_turns.add(t.id)
        return sp

    def _activity(self, session_id: int, tool: Optional[str], target: Dict[str, Any]) -> None:
        a = self.activity.setdefault(session_id, defaultdict(Counter))
        if tool:
            a["tools"][tool[:100]] += 1
        for k, bucket in (("mcp", "mcp"), ("file", "files"), ("command", "commands"), ("web", "web")):
            if target.get(k):
                a[bucket][target[k]] += 1
        if target.get("subagent"):
            a["subagents"]["count"] += 1

    def save_activity(self) -> None:
        """Add this push's tool activity to each session's running totals (largest first, bounded)."""
        for sid, a in self.activity.items():
            s = self.db.get(AiObsSession, sid)
            if s is None:
                continue
            cur = dict(s.activity or {})
            for bucket, cnt in a.items():
                merged = Counter(cur.get(bucket) or {})
                merged.update(cnt)
                cur[bucket] = dict(merged.most_common(ACTIVITY_KEEP))
            s.activity = cur
        self.activity.clear()

    # text
    def text(self, t: AiObsTurn, d: Dict[str, Any]) -> None:
        raw, role, line = (d.get("text") or "").replace("\x00", ""), d["role"], d["line"]   # PostgreSQL text has no NUL
        if role.startswith("tool") and d.get("span_id"):
            line = d["span_id"]                     # one input and one output per tool call: keyed by the call
        if not raw.strip():
            return
        s = self.db.get(AiObsSession, t.session_id)
        if s is not None and s.content_deleted_at is not None:
            return                                   # an administrator deleted this session's text: never re-read it
        at, agent = d.get("at"), (d.get("agent") or None)
        sub = bool(agent) and not agent.startswith("@")   # a sub-agent's own line: never the person's prompt
        if sub:
            pass                                     # a sub-agent's task or step: the turn stays as it was
        elif role == "prompt":
            t.by_person = True
        elif role == "event" and t.by_person is None:
            t.by_person = False
        if role == "prompt" and not sub and t.prompt_length is None:
            t.prompt_length = len(raw)               # set once: a re-sent line never counts twice
        if role == "prompt" and not sub and not d.get("queued") and t.session_id not in self.titled:
            self.titled.add(t.session_id)
            s = self.db.get(AiObsSession, t.session_id)
            if s is not None and not s.title:
                s.title = self.title(raw)
        if (t.id, line, role) in self.texts:
            return
        self.texts.add((t.id, line, role))
        b = self.b
        old = self.db.query(AiObsPayload).filter(AiObsPayload.turn_id == t.id, AiObsPayload.span_id == line,
                                                 AiObsPayload.role == role).first()
        if old is not None:                          # stored before times and sub-agents were kept: fill them in
            if old.at is None and at is not None:
                old.at = at
            if old.agent is None and agent:
                old.agent = agent[:40]
            if old.secrets_masked or _PII_TAG.search(old.text or ""):    # read again: the strict leak check sees it
                self._leak_step(t, d, line, role, raw, store=False)
            return
        self._leak_step(t, d, line, role, raw, store=True, at=at, agent=agent)

    def _leak_step(self, t: AiObsTurn, d: Dict[str, Any], line: str, role: str, raw: str, store: bool,
                   at: Optional[datetime] = None, agent: Optional[str] = None) -> None:
        """Scan one text: store it masked (store, with capture on) and hand what the leak rule counts to the rules."""
        b = self.b
        if b.text_left <= 0:
            b.counts["texts_unscanned"] += 1
            b.unscanned[t.source_id] += 1
            return
        cap = TOOL_TEXT_CAP if role.startswith("tool") else b.text_left
        kinds, found = Counter(), {}
        masked, cut, n, pii = ingest.scan_text(raw, b.cfg["pii_mask"], min(cap, b.text_left), kinds, found)
        b.text_left -= min(len(raw), ingest.TEXT_CAP, b.text_left)
        if not store:
            if found:
                b.new_spans.append((self._text_step(d, line, role), t, {"secrets": n, "pii": pii, "kinds": kinds,
                                                                        "found": found}))
            return
        if b.cfg["capture_text"] and at is not None:
            # the same line stored before the line keys changed (no time then): give it this key and time, never a copy
            legacy = self.db.query(AiObsPayload).filter(AiObsPayload.turn_id == t.id, AiObsPayload.role == role,
                                                        AiObsPayload.at.is_(None), AiObsPayload.text == masked).first()
            if legacy is not None:
                legacy.span_id, legacy.at = line, at
                legacy.agent = legacy.agent or (agent[:40] if agent else None)
                return
        if b.cfg["capture_text"]:
            self.db.add(AiObsPayload(tenant_id=b.tid, turn_id=t.id, span_id=line, role=role, text=masked, truncated=cut,
                                     secrets_masked=n, pii_masked=b.cfg["pii_mask"], at=at, agent=agent[:40] if agent else None))
            t.has_content = True
        if n or pii:
            b.leaks[t.id]["secrets"] += n
            b.leaks[t.id]["pii"] += pii
            b.new_spans.append((self._text_step(d, line, role), t, {"secrets": n, "pii": pii, "kinds": kinds, "found": found}))

    @staticmethod
    def _text_step(d: Dict[str, Any], line: str, role: str) -> SimpleNamespace:
        return SimpleNamespace(kind="text", name=f"{role.replace('_', ' ')} text", span_id=d.get("span_id") or line,
                               model=None, tool_name=None, status="ok")

    # one chat per conversation: a copy of a chat's file (a resumed or forked session) is filed under the chat
    def _row(self, sk: str) -> Optional[AiObsSession]:
        s = self.b.sessions.get((self.src.id, sk[:128]))
        if s is None:
            s = (self.db.query(AiObsSession).filter(AiObsSession.tenant_id == self.b.tid, AiObsSession.source_id == self.src.id,
                                                    AiObsSession.session_key == sk[:128]).first())
        return s

    def _has_people(self, s: Optional[AiObsSession]) -> bool:
        """A stored row holds a person's prompt (an app's job holds only its own, even when its model call made a turn)."""
        if s is None or not s.turns or s.id is None:
            return False
        T, P = AiObsTurn, AiObsPayload
        if self.db.query(T.id).filter(T.session_id == s.id, T.by_person.is_(True)).first() is not None:
            return True
        prompts = self.db.query(P.text).join(T, T.id == P.turn_id).filter(T.session_id == s.id, P.role == "prompt")
        texts = [t or "" for (t,) in prompts.limit(50)]
        # no prompt text stored (text capture off): its turns are taken as a person's, as before
        return not texts or any(not t.startswith(_APP_JOB) for t in texts)

    def _root(self, s: Optional[AiObsSession]) -> Optional[AiObsSession]:
        """The chat a row is part of (the row itself when it is one); None: not a chat, or its chat was deleted."""
        for _ in range(8):
            if s is None or s.merged_into is None:
                return s
            if s.merged_into == 0:
                return None
            s = self.db.get(AiObsSession, s.merged_into)
        return None

    def _shared(self, rs: List[Rec], own: Optional[AiObsSession]) -> Optional[AiObsSession]:
        """Another chat of this source that already holds some of these lines: the same prompt id, or the same model
        message / tool call id (the app keeps them when it copies lines into a new session's file)."""
        T, S, tid = AiObsTurn, AiObsSpan, self.b.tid
        not_own = [T.session_id != own.id] if own is not None else []
        found: Counter = Counter()
        traces = sorted({f"{self.f['key'][:6]}:{r.turn}"[:64] for r in rs if r.kind == "turn" and r.turn})[:COPY_SAMPLE]
        if traces:
            found.update(sid for (sid,) in self.db.query(T.session_id).filter(
                T.tenant_id == tid, T.source_id == self.src.id, T.trace_id.in_(traces), *not_own))
        steps = [r for r in rs if r.kind == "span" and r.ts and r.data.get("kind") in ("chat", "execute_tool")][:COPY_SAMPLE]
        if steps:   # bounded by time: the span time index, never a scan of every step
            lo, hi = min(r.ts for r in steps) - COPY_WINDOW, max(r.ts for r in steps) + COPY_WINDOW
            found.update(sid for (sid,) in self.db.query(T.session_id).join(S, S.turn_id == T.id).filter(
                S.tenant_id == tid, S.started_at >= lo, S.started_at <= hi,
                S.span_id.in_({r.data["span_id"] for r in steps}), T.source_id == self.src.id, *not_own))
        for sid, _ in found.most_common():
            root = self._root(self.db.get(AiObsSession, sid))
            if root is not None and (own is None or root.id != own.id):
                return root
        return None

    def _alias(self, sk: str, chat: AiObsSession, rs: List[Rec]) -> None:
        """A row for the copy's own id that points at its chat: the file's later lines are filed there too."""
        at = min((r.ts for r in rs if r.ts), default=datetime.utcnow())
        row = AiObsSession(tenant_id=self.b.tid, source_id=self.src.id, session_key=sk[:128], started_at=at, last_at=at,
                           merged_into=chat.id, origin=self.origin, user_name=self.f.get("user"),
                           file_path=(self.f.get("path") or "")[:500] or None)
        self.db.add(row)
        self.db.flush()
        self.b.sessions[(self.src.id, sk[:128])] = row

    def _merge(self, child: AiObsSession, parent: AiObsSession) -> None:
        """Two stored rows of one chat: the smaller one's turns move to the other. Reversible: the moved turn ids stay
        on the row (activity.moved_turns); moving them back and clearing merged_into undoes it."""
        moved = []
        for t in self.db.query(AiObsTurn).filter(AiObsTurn.tenant_id == self.b.tid, AiObsTurn.session_id == child.id):
            if ":start:" not in t.trace_id:      # lines before the copy's first prompt: copies of the chat's own lines
                t.session_id = parent.id
                moved.append(t.id)
                self.b.dirty_turns.add(t.id)
        if moved:
            self.db.query(AiObsRuleHit).filter(AiObsRuleHit.tenant_id == self.b.tid, AiObsRuleHit.turn_id.in_(moved)) \
                .update({"session_id": parent.id}, synchronize_session=False)
        self.db.query(AiObsSession).filter(AiObsSession.tenant_id == self.b.tid, AiObsSession.merged_into == child.id) \
            .update({"merged_into": parent.id}, synchronize_session=False)
        child.merged_into = parent.id
        child.activity = {**(child.activity or {}), "moved_turns": [*((child.activity or {}).get("moved_turns") or []), *moved]}
        parent.title = parent.title or child.title
        self.timeline.pop(child.session_key, None)
        self.timeline.pop(parent.session_key, None)
        self.db.flush()
        ingest.refresh_session(self.db, child)
        ingest.refresh_session(self.db, parent)

    def _file_under_chats(self, recs: List[Rec]) -> List[Rec]:
        """Each record under the chat it belongs to: a copy's under its chat; none of an app's own job."""
        if USAGE_SOURCES.get(self.f["key"], {}).get("format") not in COPY_FORMATS:
            return recs
        by: Dict[str, List[Rec]] = defaultdict(list)
        for r in recs:
            by[r.session].append(r)
        keys: Dict[str, Optional[str]] = {}
        for sk, rs in by.items():
            own = self._row(sk)
            if any(r.kind == "session" and r.data.get("app_job") for r in rs) and not self._has_people(own):
                if own is not None and own.merged_into is None:
                    own.merged_into = 0           # stored before jobs were told apart: kept, no longer listed
                keys[sk] = None
                continue
            if own is not None and own.merged_into is not None:
                root = self._root(own)
                keys[sk] = root.session_key if root is not None else None
                continue
            other = self._shared(rs, own)
            if other is None:
                continue
            if own is None:
                self._alias(sk, other, rs)
                keys[sk] = other.session_key
                continue
            # the smaller row (fewer prompts; the later one on a tie) is the copy
            child, parent = sorted((own, other), key=lambda s: (s.turns or 0, -s.started_at.timestamp()))
            self._merge(child, parent)
            if child is own:
                keys[sk] = parent.session_key
        return [r if r.session not in keys else replace(r, session=keys[r.session])
                for r in recs if keys.get(r.session, r.session) is not None]

    # reading order and chunk size never change the result (the agent reads the newest file first in 2 MB pieces,
    # the agentless scan 1 MB of each file in turn)
    def _resume(self, recs: List[Rec]) -> List[Rec]:
        """A piece of a file whose lines carry no time of their own (Cursor transcripts: a Rec("session") with
        data["resume"] = {"steps": the file's step id prefix, "at": the stand-in time used}) goes on at the time of that
        file's steps stored before it, as it would read in one piece."""
        out = recs
        for r in [r for r in recs if r.kind == "session" and isinstance(r.data.get("resume"), dict)]:
            s, old = self._row(r.session), r.data["resume"].get("at")
            if s is None or old is None:
                continue
            prev = (self.db.query(func.max(AiObsSpan.started_at)).join(AiObsTurn, AiObsTurn.id == AiObsSpan.turn_id)
                    .filter(AiObsTurn.session_id == s.id, AiObsSpan.span_id.like(r.data["resume"]["steps"] + "%")).scalar())
            if prev is None or prev == old:
                continue
            swap = lambda v: prev if v == old else v                                  # noqa: E731
            out = [x if x.session != r.session else
                   replace(x, ts=swap(x.ts), data={k: swap(v) for k, v in x.data.items()}) for x in out]
        return [x for x in out if not (x.kind == "session" and "resume" in x.data)]

    def _settle(self) -> None:
        """Lines with no prompt id of their own (Claude Code's replies and steps; Cursor's sub-agent lines) are filed
        under the latest turn begun at or before them. One stored before that turn's prompt was read (the agent reads a
        file's last day first; a sub-agent's file may come before its parent's) moves to it, and a
        lines-before-the-first-prompt turn left empty goes."""
        fmt = USAGE_SOURCES.get(self.f["key"], {}).get("format")
        if fmt not in SUB_BY_TIME:
            return
        for sk, line in self.timeline.items():
            # only chats this chunk gave a new prompt turn, or lines filed before the first prompt (no cost otherwise)
            starts = [r[0] for r in line if ":start:" in r[2].trace_id and r[2].id in self.last] + \
                ([self.fresh[sk]] if sk in self.fresh else [])
            real = [(r[0], r[2]) for r in line if ":start:" not in r[2].trace_id]
            if starts and real:
                self._settle_chat(line, real, min(starts) - ingest.IDLE_GAP, every=fmt in COPY_FORMATS)

    def _settle_chat(self, line, real, since: datetime, every: bool) -> None:
        """every: all lines placed by time move (Claude Code); else only sub-agent lines (Cursor keys its own)."""
        at = [x[0] for x in real]
        home = lambda ts: real[bisect.bisect_right(at, ts) - 1][1] if ts is not None and ts >= at[0] else None  # noqa: E731
        by_id = {r[2].id: r[2] for r in line}
        moved: Dict[str, AiObsTurn] = {}
        touched: set = set()
        S, P = AiObsSpan, AiObsPayload
        q = self.db.query(S).filter(S.turn_id.in_(list(by_id)), S.started_at >= since)
        q = q.filter(S.kind.in_(("chat", "execute_tool"))) if every else q.filter(S.agent_name == "sub-agent")
        spans = q.all()
        held = {(sp.turn_id, sp.span_id) for sp in spans}   # each turn's steps: a step moves in at most once
        for sp in spans:
            end = sp.started_at + timedelta(milliseconds=sp.duration_ms or 0)
            t = home(end if sp.kind == "chat" else sp.started_at)        # the line's own time: a call's end, a tool's start
            if t is None or t.id == sp.turn_id:
                continue
            touched |= {sp.turn_id, t.id}
            moved[sp.span_id] = t
            if (t.id, sp.span_id) in held or self.db.query(S.id).filter(
                    S.turn_id == t.id, S.span_id == sp.span_id).first() is not None:
                self.db.delete(sp)                   # the same step already there (a copy read earlier)
            else:
                held.discard((sp.turn_id, sp.span_id))
                held.add((t.id, sp.span_id))
                sp.turn_id = t.id
        step_turn = dict(self.db.query(S.span_id, S.turn_id).filter(S.turn_id.in_(list(by_id))))
        for p in self.db.query(P).filter(P.turn_id.in_(list(by_id)), P.at >= since):
            own = p.agent and not p.agent.startswith("@")
            if p.span_id in moved:
                t = moved[p.span_id]                 # a step's text, a call's result: with the step
            elif p.role.startswith("tool"):          # a call's input / result: with its call (read before it, too)
                t = by_id.get(step_turn.get(p.span_id))
            elif not (own or every):
                continue                             # Cursor's own lines keep their turn
            elif every and not own and p.role in ("prompt", "event") and p.at == by_id[p.turn_id].started_at:
                continue                             # the line that began its turn
            else:
                t = home(p.at)
            if t is None or t.id == p.turn_id:
                continue
            touched |= {p.turn_id, t.id}
            moved.setdefault(p.span_id, t)
            if (t.id, p.span_id, p.role) in self.texts or self.db.query(P.id).filter(
                    P.turn_id == t.id, P.span_id == p.span_id, P.role == p.role).first() is not None:
                self.db.delete(p)                    # the same line already there (a copy read earlier)
            else:
                p.turn_id = t.id
                self.texts.add((t.id, p.span_id, p.role))
        if not touched:
            return
        for h in self.db.query(AiObsRuleHit).filter(AiObsRuleHit.turn_id.in_(list(touched)),
                                                    AiObsRuleHit.span_id.in_(list(moved))):
            old, new = by_id.get(h.turn_id), moved[h.span_id]
            if old is not None and old is not new:
                old.rule_hits, new.rule_hits = max(0, (old.rule_hits or 0) - 1), (new.rule_hits or 0) + 1
                h.turn_id = new.id
        # this push's own rule checks (run after the chunk) see each step in its new turn
        self.b.new_spans = [(x, moved.get(getattr(x, "span_id", None), t) if t.id in touched else t, *rest)
                            for x, t, *rest in self.b.new_spans]
        self.db.flush()
        for tid in touched:
            self._fit_root(by_id[tid])

    def _fit_root(self, t: AiObsTurn) -> None:
        """A turn whose lines moved: it lasts until its latest stored line; a lines-before-the-first-prompt turn left
        with nothing goes."""
        rows = self.db.query(AiObsSpan).filter(AiObsSpan.turn_id == t.id).all()
        root = next((x for x in rows if x.kind == "invoke_agent"), None)
        steps = [x for x in rows if x is not root]
        last_text = self.db.query(func.max(AiObsPayload.at)).filter(AiObsPayload.turn_id == t.id).scalar()
        if ":start:" in t.trace_id and not steps and last_text is None and not t.rule_hits:
            cache = self.b.__dict__.get("usage_spans", {})
            for k in [k for k, v in {**cache, **self.spans}.items() if v in rows]:
                cache.pop(k, None)
                self.spans.pop(k, None)
            for x in rows:
                self.db.delete(x)
            for sk, line in self.timeline.items():
                line[:] = [r for r in line if r[2] is not t]
            for k in [k for k, v in self.b.turns.items() if v is t]:
                del self.b.turns[k]
            self.b.new_spans = [x for x in self.b.new_spans if x[1] is not t]
            self.b.dirty_turns.discard(t.id)
            self.last.pop(t.id, None)
            self.db.delete(t)
            self.db.flush()
            return
        self.b.dirty_turns.add(t.id)
        if root is None:
            return
        ends = [x.started_at + timedelta(milliseconds=x.duration_ms or 0) for x in steps] + ([last_text] if last_text else [])
        root.duration_ms = min(max(0, int((max(ends) - root.started_at).total_seconds() * 1000)), MAX_MS) if ends else 0

    @staticmethod
    def _line_meta(s: AiObsSession, m: Dict[str, Any]) -> None:
        """Details read off timed lines, kept whatever order the file is read in: the folder of the chat's first line,
        the version and branch of its latest. Those that do not win are dropped from m."""
        seen = m.pop("at", None)
        if not seen:
            return
        kept = dict((s.activity or {}).get("meta_at") or {})
        for k, cur in (("cwd", s.project), ("version", s.app_version), ("branch", s.git_branch)):
            if k not in seen:
                continue
            old = datetime.fromisoformat(kept[k]) if isinstance(kept.get(k), str) else None
            if k == "cwd":
                wins = cur is None or (old is not None and seen[k] < old)   # a chat stored before: keeps its folder
            else:
                wins = old is None or seen[k] >= old
            if wins:
                kept[k] = seen[k].isoformat()
                if k == "cwd":
                    s.project = None                 # set from m below
            else:
                m.pop(k, None)
        s.activity = {**(s.activity or {}), "meta_at": kept}

    # one chunk
    def apply(self, recs: Iterable[Rec]) -> None:
        recs = self._resume(self._file_under_chats(list(recs)))
        meta: Dict[str, Dict[str, Any]] = defaultdict(dict)
        for r in recs:
            if r.kind == "session":
                d = dict(r.data)
                if d.get("pr"):                      # several pull requests in one chunk: keep them all
                    meta[r.session].setdefault("prs", []).append(d.pop("pr"))
                when, m = d.pop("at", None), meta[r.session]
                for k in _LINE_META if isinstance(when, datetime) else ():
                    if k in d:                       # a line's details: the earliest folder, the latest version / branch
                        v, seen = d.pop(k), m.setdefault("at", {})
                        if k not in seen or (when < seen[k] if k == "cwd" else when >= seen[k]):
                            m[k], seen[k] = v, when
                m.update(d)
        for r in recs:
            if r.ts is None:
                continue
            if r.kind == "session":
                self.session(r.session, r.ts)
                continue
            if r.kind == "turn":
                t = self.turn(r.session, r.turn, r.ts, r.data.get("name", ""), r.data.get("model"))
            elif r.kind == "end":
                t = self.turn(r.session, r.turn, r.ts)
                if t is not None:
                    root = self.spans.get((t.session_id, _sid(f"turn:{r.turn}"))) or self.span(
                        t, {"span_id": _sid(f"turn:{r.turn}"), "kind": "invoke_agent", "name": self.f["key"],
                            "start": t.started_at})
                    if r.data.get("duration_ms"):
                        root.duration_ms = min(max(root.duration_ms or 0, int(r.data["duration_ms"])), MAX_MS)
                    if r.data.get("aborted"):
                        root.error_type = "stopped by the user"
                    if r.data.get("first_token_ms"):
                        t.first_token_ms = r.data["first_token_ms"]
                continue
            else:
                t = self.turn(r.session, r.turn, r.ts)
                # a result, or a step's text: with its step (a copy of a sub-agent file read later, when other turns
                # exist, must not store the step's text a second time in another turn)
                if t is not None and r.data.get("span_id") and (r.data.get("result") or r.kind == "text"):
                    t = self.call_turn(t, r.data["span_id"])
            if t is None:
                continue
            if r.kind == "span" and r.data.get("kind") == "chat" and r.data.get("start") is None:
                # first model call of a chunk: it started at the turn's latest line before it (stored or in this chunk),
                # so the agent's and the agentless scan's different chunk sizes give the same timing
                before = [x for x in (self.last.get(t.id), t.ended_at, t.started_at) if x is not None and x <= r.ts]
                r.data["start"] = max(before) if before else r.ts
            if r.kind == "span" and r.data.get("kind") == "chat" and r.data.get("start") is not None \
                    and r.ts - r.data["start"] > ingest.IDLE_GAP:
                r.data["start"] = r.ts      # the line before is from an earlier sitting: no model call takes that long
            self.last[t.id] = max(self.last.get(t.id, r.ts), r.ts)
            if r.kind == "span":
                sp = self.span(t, r.data)
                if getattr(sp, "kind", None) == "chat" and t.first_token_ms is None and r.data.get("end"):
                    first = (r.data["end"] - t.started_at).total_seconds() * 1000   # prompt -> first model reply
                    if 0 <= first <= ingest.IDLE_GAP.total_seconds() * 1000:
                        t.first_token_ms = int(first)
            elif r.kind == "text":
                # every reader's line keeps its time (the chat is shown in the order things happened)
                self.text(t, r.data if r.data.get("at") else {**r.data, "at": r.ts})
        self.db.flush()
        for t_id, last in self.last.items():          # the turn lasts until its latest line (answer time)
            root = self.db.query(AiObsSpan).filter(AiObsSpan.turn_id == t_id, AiObsSpan.kind == "invoke_agent").first()
            if root is not None and last > root.started_at:
                root.duration_ms = min(max(root.duration_ms or 0, int((last - root.started_at).total_seconds() * 1000)), MAX_MS)
        self._settle()
        for sk, m in meta.items():
            s = self.b.sessions.get((self.src.id, sk[:128]))
            if s is None and (m.get("title") or m.get("reported") or m.get("prs")):
                s = self.db.query(AiObsSession).filter(AiObsSession.tenant_id == self.b.tid,
                                                       AiObsSession.source_id == self.src.id,
                                                       AiObsSession.session_key == sk[:128]).first()
            if s is not None:
                self._line_meta(s, m)
                s.git_branch = m["branch"][:200] if m.get("branch") else s.git_branch
                s.project = s.project or (m.get("cwd") or "")[:500] or None
                s.app_version = m.get("version", s.app_version)[:64] if m.get("version") else s.app_version
                if isinstance(m.get("title"), str) and m["title"].strip():
                    s.title = self.title(m["title"]) or s.title
                if isinstance(m.get("reported"), dict) or m.get("prs"):
                    cur = dict(s.activity or {})
                    if isinstance(m.get("reported"), dict):
                        cur["reported"] = m["reported"]
                    if m.get("prs"):
                        cur["prs"] = {**(cur.get("prs") or {}), **{u: 1 for u in m["prs"]}}
                    s.activity = cur
        self.db.flush()
        self.save_activity()


# ─── one push ────────────────────────────────────────────────────────────────

def _clean_files(payload: Any) -> List[Dict[str, Any]]:
    files = payload.get("files") if isinstance(payload, dict) else None
    out, lines = [], 0
    for f in files if isinstance(files, list) else []:
        if not isinstance(f, dict) or f.get("key") not in USAGE_SOURCES or not isinstance(f.get("lines"), list):
            continue
        ls = [x for x in f["lines"] if isinstance(x, dict)][: max(0, MAX_LINES - lines)]
        lines += len(ls)
        out.append({"key": f["key"], "path": str(f.get("path") or "")[:500], "user": (str(f.get("user") or "")[:128] or None),
                    "lines": ls})
        if len(out) >= MAX_FILES or lines >= MAX_LINES:
            break
    return out


def _progress(srcs: Dict[str, AiObsSource], payload: Dict[str, Any], origin: str, now: datetime) -> None:
    prog = payload.get("progress") if isinstance(payload.get("progress"), dict) else {}
    for key, src in srcs.items():
        p = prog.get(key) if isinstance(prog.get(key), dict) else {}
        total, done = _int(p.get("total")), _int(p.get("done"))
        if total:
            src.sync_total, src.sync_done = total, min(done, total)
        src.sync_files = _int(p.get("files")) or src.sync_files
        # agents >= 1.4.4 / agentless: what of the new and last-24-hour part is still unread (None: not reported)
        src.sync_ahead = _int(p.get("ahead")) if "ahead" in p else None
        if "range" in p:                            # the asked-for days (agents >= 1.4.5 / agentless)
            src.sync_range, src.sync_range_left = _int(p.get("range")), _int(p.get("range_left"))
        elif "ahead" in p and src.want_since is not None and src.want_sent_at is not None:
            # the PC already had the request and sends no size: none of this program's files are in those days
            src.sync_range = src.sync_range_left = 0
        src.synced_at, src.sync_origin = now, origin
        if origin == "agentless":
            src.want_error = None                   # this read went through


DEADLOCK = "40P01"   # Postgres deadlock_detected


def store_push(db: Session, tenant_id: int, host, payload: Any, origin: str = "agent") -> Dict[str, Any]:
    """Store one push of session-file lines for `host`. Raises on any failure (nothing committed), so the sender keeps
    its read position and sends the chunk again. A push that overlaps another carrying the same lines (a resend while
    the first is still being stored, e.g. after the sender's timeout on a slow link) loses the race on a unique key:
    it is stored once more from the start, when the lines the other one committed are skipped as already held."""
    try:
        return _store_push_once(db, tenant_id, host, payload, origin)
    except IntegrityError:
        db.rollback()
        logger.info("AI usage push for host %s overlapped another; storing it again", getattr(host, "id", None))
        return _store_push_once(db, tenant_id, host, payload, origin)
    except OperationalError as exc:
        # two pushes settling the same chat can deadlock (live 2026-12-14): Postgres cancels one, which is stored again
        if getattr(getattr(exc, "orig", None), "pgcode", None) != DEADLOCK:
            raise
        db.rollback()
        logger.info("AI usage push for host %s deadlocked with another; storing it again", getattr(host, "id", None))
        return _store_push_once(db, tenant_id, host, payload, origin)


def _store_push_once(db: Session, tenant_id: int, host, payload: Any, origin: str) -> Dict[str, Any]:
    if origin not in ORIGINS:
        raise ValueError("origin")
    now = datetime.utcnow()
    b = ingest.Batch(db, tenant_id, None, None)
    b.text_left, b.max_new_turns, b.max_new_sessions = TEXT_BUDGET, MAX_TURNS_PER_PUSH, MAX_TURNS_PER_PUSH
    files = _clean_files(payload)
    # sources with a sink (browser histories) are counted there: no AI Observability app, session or rule check
    sunk = [f for f in files if USAGE_SOURCES[f["key"]].get("sink")]
    sunk_rows = sum(sink(db, tenant_id, host, [f for f in sunk if USAGE_SOURCES[f["key"]]["sink"] is sink], origin)
                    for sink in {USAGE_SOURCES[f["key"]]["sink"] for f in sunk})
    files = [f for f in files if not USAGE_SOURCES[f["key"]].get("sink")]
    srcs: Dict[str, AiObsSource] = {}
    for key in {f["key"] for f in files} | set((payload.get("progress") or {}) if isinstance(payload, dict) else {}):
        if key in USAGE_SOURCES and not USAGE_SOURCES[key].get("sink"):
            srcs[key] = source_for(b, host, key, now)
    if sunk and not files and not srcs:     # only sunk rows (browser histories): no AI Observability work
        db.commit()
        return {"files": len(sunk), "lines": sum(len(f["lines"]) for f in sunk), "sunk": sunk_rows}
    for f in files:
        recs = PARSERS[USAGE_SOURCES[f["key"]]["format"]](f["lines"], f["path"])
        _Store(b, srcs[f["key"]], f, origin).apply(recs)
    _progress(srcs, payload if isinstance(payload, dict) else {}, origin, now)
    db.flush()
    hosts = link.link_batch(db, list(b.sources.values()), b.new_sources)
    hits = rules.evaluate(db, b, max_hits=None)    # read lines are never sent again, so a capped hit would be lost
    ingest.finish(b)
    rules.budgets(db, b, hits)
    db.commit()
    if hits.rows:
        try:
            rules.write_findings(db, tenant_id, hits)
        except Exception:  # noqa: BLE001 - the usage is stored; a finding write failure must not lose it
            db.rollback()
            logger.warning("AI usage: findings not written", exc_info=True)
    if hosts:
        from grc.modules.ai_inventory.service import sync_after_commit
        sync_after_commit(db, hosts)
    return {"files": len(files), "lines": sum(len(f["lines"]) for f in files), **b.counts, "rule_hits": len(hits.rows)}


SQLITE_MAX_ROWS = 5000            # rows per query per read; the rest follow on the next read (cursor)
WHOLE_FILE_MAX = 32 << 20         # a "json" history file larger than this is not read (reported as unreadable)


RECENT_FIRST = timedelta(days=1)


def _note_wish(db: Session, srcs, since: datetime, now: datetime, tenant_id: int, host_id: int,
               who: str) -> Dict[str, Any]:
    """A user confirmed reading further back than the collectors have read: they read that part next (agent: its next
    push reply; agentless: a read of this host's AI history starts now, with the host's saved scan login)."""
    asked, done = [], []
    for s in srcs:
        if (s.sync_total or 0) <= (s.sync_done or 0):
            done.append(s)                           # nothing older left on the PC: already all read
        elif s.want_since is None or since < s.want_since:
            s.want_since, s.want_at, s.want_by, s.want_sent_at = since, now, who[:200], None
            s.want_error = None
            s.sync_range = s.sync_range_left = None  # unknown until the next read measures the new range
            asked.append(s)
        else:
            asked.append(s)                          # already asked for these days (or more): still being read
    db.commit()
    origin = next((s.sync_origin for s in srcs if s.sync_origin), None)
    note = None
    if origin == "agentless" and asked:
        from grc.modules.compliance_plugins.services.ai_usage_agentless import read_now
        if read_now(db, tenant_id, host_id):
            for s in asked:
                s.want_sent_at = s.want_sent_at or now
            db.commit()
        else:
            note = "No saved login covers this PC, so the next scan reads these days."
            for s in asked:
                s.want_error = "no saved scan login covers this PC: add one, or the days are read at its next scan"
            db.commit()
    elif asked:
        note = "Its agent gets the request at its next check-in (about every minute)."
    names = lambda xs: sorted({USAGE_SOURCES.get(k, {}).get("name", k) for k in (_key_of(s) for s in xs) if k})
    return {"host_id": host_id, "host_name": srcs[0].host_name, "origin": origin, "apps": names(asked),
            "all_read": names(done), "note": note}


def _key_of(s: AiObsSource) -> Optional[str]:
    return next((k for k in USAGE_SOURCES
                 if hashlib.sha256(f"local|{s.host_asset_id}|{k}".encode()).hexdigest() == s.fingerprint), None)


def ask_range(db: Session, tenant_id: int, since: datetime, host_id: Optional[int] = None,
              source_id: Optional[int] = None, who: str = "") -> List[Dict[str, Any]]:
    """A user confirmed: each PC whose AI history is read (agent / agentless) reads its days back to since next (the
    last day is read anyway). One entry per PC: which apps were asked, which are already all read."""
    now = datetime.utcnow()
    if since >= now - RECENT_FIRST:
        return []
    out: List[Dict[str, Any]] = []
    try:
        q = db.query(AiObsSource).filter(AiObsSource.tenant_id == tenant_id, AiObsSource.sync_origin.isnot(None),
                                         AiObsSource.host_asset_id.isnot(None))
        if host_id:
            q = q.filter(AiObsSource.host_asset_id == host_id)
        if source_id:
            q = q.filter(AiObsSource.id == source_id)
        by_host: Dict[int, list] = {}
        for s in q.all():
            by_host.setdefault(s.host_asset_id, []).append(s)
        for hid, srcs in by_host.items():
            out.append(_note_wish(db, srcs, since, now, tenant_id, hid, who))
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.warning("AI usage: older days not requested", exc_info=True)
        raise
    return out


def note_read_error(db: Session, tenant_id: int, host_id: int, reason: str) -> None:
    """An agentless read of a PC whose older days were asked for failed: say why on its request (never raises)."""
    try:
        for s in db.query(AiObsSource).filter(AiObsSource.tenant_id == tenant_id, AiObsSource.host_asset_id == host_id,
                                              AiObsSource.want_since.isnot(None), AiObsSource.sync_origin == "agentless"):
            s.want_error = reason[:200]
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.info("AI usage: read error not noted for host %s", host_id, exc_info=True)


def cancel_range(db: Session, tenant_id: int, host_id: Optional[int] = None, source_id: Optional[int] = None) -> int:
    """A user stopped a request for older days: the PCs stop reading them at their next check-in (what was read
    stays). Returns how many programs had a request."""
    q = db.query(AiObsSource).filter(AiObsSource.tenant_id == tenant_id, AiObsSource.want_since.isnot(None))
    if host_id:
        q = q.filter(AiObsSource.host_asset_id == host_id)
    if source_id:
        q = q.filter(AiObsSource.id == source_id)
    n = 0
    for s in q.all():
        s.want_since = s.want_at = s.want_by = s.want_sent_at = s.want_error = None
        s.sync_range = s.sync_range_left = None
        n += 1
    return n


# Raised when a program's reading rules change so that history already read holds less than a new read would
# (2: Claude Code messages that arrived while the AI worked, notices, sub-agents' own lines, line times;
# 3: the model's thinking, in every reader that has it as plain text; 4: a chat's copies filed under the chat, the app's
# own jobs left out, background calls and their finish notices kept as steps).
READ_REV = 4
REREAD_KEYS = ("claude-code", "claude-cowork", "codex", "trae-cli", "lmstudio", "jan", "vscode-copilot-chat", "copilot-cli",
               "gemini-cli", "gemini-cli-legacy", "qwen-code", "tabnine-cli", "tabnine-cli-legacy", "cline", "roo-code",
               "kilo-code-tasks", "auggie-cli", "cherry-studio", "ollama")


def reread_keys(db: Session, tenant_id: int, host_id: int) -> List[str]:
    """The programs whose history on this host was read with older rules: read again once (what is stored already is
    not stored twice, it gains what it lacked). Marked at once, so it is asked for one time only."""
    from grc.modules.ai_observability.models import AiObsSource
    keys: List[str] = []
    for k in REREAD_KEYS:
        fp = hashlib.sha256(f"local|{host_id}|{k}".encode()).hexdigest()
        src = db.query(AiObsSource).filter(AiObsSource.tenant_id == tenant_id, AiObsSource.fingerprint == fp).first()
        if src is not None and (src.read_rev or 0) < READ_REV:
            src.read_rev = READ_REV
            keys.append(k)
    if keys:
        db.commit()
    return keys


def holds_history(db: Session, tenant_id: int, host_id: int) -> bool:
    """Whether any of this host's AI programs has a source here (its history was received before)."""
    fps = [hashlib.sha256(f"local|{host_id}|{k}".encode()).hexdigest() for k in USAGE_SOURCES]
    return db.query(AiObsSource.id).filter(AiObsSource.tenant_id == tenant_id, AiObsSource.fingerprint.in_(fps)).first() \
        is not None


def wants_reading(db: Session, tenant_id: int, host_id: int) -> bool:
    """A user asked for older days of this host's AI history and some of them are still unread (or not measured)."""
    fps = [hashlib.sha256(f"local|{host_id}|{k}".encode()).hexdigest() for k in USAGE_SOURCES]
    return db.query(AiObsSource.id).filter(
        AiObsSource.tenant_id == tenant_id, AiObsSource.fingerprint.in_(fps), AiObsSource.want_since.isnot(None),
        (AiObsSource.sync_range_left.is_(None)) | (AiObsSource.sync_range_left > 0)).first() is not None


def note_sent(db: Session, tenant_id: int, host_id: int) -> None:
    """The agent's reply carried the older-days request: it has it now."""
    fps = [hashlib.sha256(f"local|{host_id}|{k}".encode()).hexdigest() for k in USAGE_SOURCES]
    db.query(AiObsSource).filter(AiObsSource.tenant_id == tenant_id, AiObsSource.fingerprint.in_(fps),
                                 AiObsSource.want_since.isnot(None), AiObsSource.want_sent_at.is_(None)) \
        .update({"want_sent_at": datetime.utcnow()}, synchronize_session=False)
    db.commit()


def wanted_since(db: Session, tenant_id: int, host_id: int) -> Optional[str]:
    """How far back a user asked to see this host's history, while some of it is still unread (RFC 3339, or None)."""
    from sqlalchemy import func
    fps = [hashlib.sha256(f"local|{host_id}|{k}".encode()).hexdigest() for k in USAGE_SOURCES]
    w = (db.query(func.min(AiObsSource.want_since))
         .filter(AiObsSource.tenant_id == tenant_id, AiObsSource.fingerprint.in_(fps),
                 AiObsSource.sync_total > func.coalesce(AiObsSource.sync_done, 0)).scalar())
    return w.replace(microsecond=0).isoformat() + "Z" if w else None


def _source_spec(k: str, v: Dict[str, Any], full: bool = False) -> Dict[str, Any]:
    """One program as the collectors see it: where (globs and listing roots per OS), how (kind) and what to keep.
    kind jsonl / markdown: new lines since the last read; json: the whole file again when it changed;
    sqlite: the rows of each query past its cursor, on a copy of the database (+ its -wal)."""
    out = {"key": k, "kind": v.get("kind", "jsonl"),
           "globs": {o: os_globs(v["globs"], o) for o in OS_NAMES},
           "roots": {o: roots(os_globs(v["globs"], o)) for o in OS_NAMES},
           "keep": v.get("keep") or {}, "pick": v.get("pick") or [], "drop": v.get("drop") or [], "caps": v.get("caps") or {}}
    out["depths"] = {o: {r: root_depth(out["globs"][o], r) for r in out["roots"][o]} for o in OS_NAMES}
    if v.get("recent_field"):                       # lines stand alone: the collectors read the last days first
        out["recent_field"] = v["recent_field"]
    if v.get("siblings") or v.get("header"):        # the reader wants a {"$file": ...} first line (header_line)
        out["header"], out["siblings"] = True, list(v.get("siblings") or [])
    if v.get("every"):                              # read one file at most this often (seconds): a busy browser history
        out["every"] = int(v["every"])
    if out["kind"] == "sqlite":
        qs = (full and v.get("queries_full")) or v.get("queries") or [{"query": v["query"], "cursor": v["cursor"]}]
        out["queries"] = [{"query": q["query"], "cursor": q["cursor"]} for q in qs]
        out["max_rows"] = SQLITE_MAX_ROWS
    if out["kind"] == "json":
        out["max_bytes"] = WHOLE_FILE_MAX
    return out


SIBLING_MAX = 256 << 10           # a side file (workspace.json, thread.json, ...) larger than this is not sent


SIBLING_NAME = re.compile(r"^(\.\./)?[A-Za-z0-9_{}][A-Za-z0-9_.{}-]*\.json$")   # beside the file or one folder up


def sibling_path(path: str, name: str) -> str:
    """The side file `name` ("../workspace.json", "{stem}.json") next to `path`, in path's own separator style."""
    sep = "\\" if "\\" in path and "/" not in path else "/"
    parts = path.replace("\\", "/").split("/")
    stem = parts[-1].split(".", 1)[0]
    out = parts[:-1]
    for seg in name.replace("{stem}", stem).split("/"):
        if seg == "..":
            out = out[:-1]
        elif seg not in ("", "."):
            out.append(seg)
    return sep.join(out)


def header_line(line: int, mtime: float, siblings: Dict[str, Any]) -> Dict[str, Any]:
    """The first line a collector sends for a source with "header": where the chunk starts and the file's time."""
    at = datetime.utcfromtimestamp(mtime).strftime("%Y-%m-%dT%H:%M:%S.%fZ") if mtime else None
    return {"$file": {"line": int(line), "mtime": at, "siblings": siblings}}


def whole_lines(data: bytes, src: Dict[str, Any], cap: int) -> Optional[List[Dict[str, Any]]]:
    """A whole-file (kind json) source as lines: one JSON document, a JSON array (one line per item), or JSON lines
    (VS Code's change log). None when nothing parses yet (caught mid-write: read it next time)."""
    text = data.decode("utf-8", "replace")
    try:
        doc = json.loads(text)
        docs = doc if isinstance(doc, list) else [doc]
    except ValueError:
        docs = []
        # "\n" only, as the agent: splitlines() would also cut at a raw U+0085 / U+2028 inside a JSON string (VS Code
        # writes them unescaped), dropping that line here but not on the agent
        for raw in text.split("\n"):
            try:
                docs.append(json.loads(raw.rstrip("\r")))
            except ValueError:
                continue
        if not docs:
            return None
    return [slim(d, src, cap) for d in docs if isinstance(d, dict) and kept(d, src)]


CURSOR_START = -(2 ** 63)          # below every value: SQLite orders numbers before text


def sqlite_value(v: Any) -> Any:
    """A database value as JSON: binary becomes "base64:..." (the agent's Go sends the same)."""
    if isinstance(v, (bytes, bytearray, memoryview)):
        import base64
        return "base64:" + base64.b64encode(bytes(v)).decode("ascii")
    return v


SQLITE_QUERY_SECONDS = 20         # one query on a (possibly hostile) copied database; then it is abandoned
_CURSOR_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def safe_query(q: Dict[str, Any]) -> bool:
    """One read-only SELECT with a plain cursor column: no second statement (ATTACH, PRAGMA) can ride along.
    The agent checks the same (ai_usage_db.go usageSafeQuery)."""
    text = str(q.get("query") or "").strip()
    return (";" not in text and re.match(r"(?is)^(select|with)\b", text) is not None
            and _CURSOR_NAME.match(str(q.get("cursor") or "")) is not None)


def sqlite_rows(db_file: str, src: Dict[str, Any], cursors: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Run a source's queries on a COPY of the program's database (writable: SQLite folds the copied -wal into it).
    Returns the rows past each query's cursor (oldest first, at most max_rows per query) and the new cursors.
    A query that fails on this schema version is skipped (another query covers it)."""
    import sqlite3
    out, nxt = [], dict(cursors)
    con = sqlite3.connect(db_file, timeout=5)
    con.text_factory = lambda b: b.decode("utf-8", "replace")      # invalid bytes replaced, as the agent's Go does
    try:
        con.execute("PRAGMA query_only=1")
        con.execute("PRAGMA trusted_schema=OFF")          # a view or trigger planted in the file runs no functions
        for qi, q in enumerate(src["queries"]):
            ck = str(qi)
            if not safe_query(q):
                continue
            stop = time.monotonic() + SQLITE_QUERY_SECONDS
            con.set_progress_handler(lambda: time.monotonic() > stop, 100_000)   # a crafted view cannot spin forever
            try:
                cur = con.execute(f"SELECT * FROM ({q['query']}) WHERE \"{q['cursor']}\" > ? "
                                  f"ORDER BY \"{q['cursor']}\" LIMIT ?", (nxt.get(ck, CURSOR_START), src["max_rows"]))
                rows = cur.fetchall()
            except sqlite3.Error:                         # this schema version, or the time limit
                continue
            cols = [d[0] for d in cur.description]
            for row in rows:
                d = {c: sqlite_value(v) for c, v in zip(cols, row)}
                d["_q"] = qi
                out.append(d)
                nxt[ck] = row[cols.index(q["cursor"])]
    finally:
        con.close()
    return out, nxt


def register(sources: Dict[str, Dict[str, Any]], parsers: Dict[str, Any]) -> None:
    """A reader module adds its programs (readers_files, readers_sqlite)."""
    USAGE_SOURCES.update(sources)
    PARSERS.update(parsers)


def _version(v: Optional[str]) -> tuple:
    return tuple(int(x) if x.isdigit() else 0 for x in (v or "").split("."))


def agent_spec(db: Session, tenant_id: int, agent_version: Optional[str] = None) -> Dict[str, Any]:
    """What the agent reads: each program's files, how far back (the telemetry retention) and the longest string kept
    per field (short when text capture is off: model names and ids survive, prompts do not). agent_version: the
    asking agent's (a source with min_agent goes only to agents that new); None = the agentless scan, which reads all."""
    from . import keys as K
    from grc.modules.ai_inventory.browser_history import full_urls_on
    full = full_urls_on(db, tenant_id)
    cfg = K.settings_of(K.tenant_row(db))
    # with text capture, history older than the text retention would only be deleted again: start there
    days = min(cfg["retention_days"], cfg["payload_retention_days"]) if cfg["capture_text"] else cfg["retention_days"]
    return {"sources": [_source_spec(k, v, full) for k, v in USAGE_SOURCES.items()
                        if agent_version is None or _version(agent_version) >= _version(v.get("min_agent"))],
            "since": (datetime.utcnow() - timedelta(days=days)).replace(microsecond=0).isoformat() + "Z",
            "text": cfg["capture_text"], "string_cap": STRING_CAP_TEXT if cfg["capture_text"] else STRING_CAP_NO_TEXT,
            # the agent reads these days first (newest activity shows at once), then the older history
            "recent": (datetime.utcnow() - RECENT_FIRST).replace(microsecond=0).isoformat() + "Z"}


# ─── read side: one host's AI usage (AI item page) ───────────────────────────

def _folder(path: Optional[str], key: str) -> Optional[str]:
    """The program's storage folder in a session file path (the glob's fixed part under the user's home)."""
    if not path:
        return None
    norm = path.replace("\\", "/")
    for r in roots(all_globs(USAGE_SOURCES[key]["globs"])):
        i = norm.find("/" + r + "/")
        if i >= 0:
            out = path[:i + len(r) + 1]
            return out.replace("/", "\\") if re.match(r"^[A-Za-z]:\\", path) else out
    return None


USAGE_PAGE = 25


def _range(since: Optional[datetime], until: Optional[datetime], now: datetime) -> Tuple[datetime, datetime]:
    until = min(until or now, now + timedelta(minutes=1))
    return (since or until - timedelta(days=7)), until


def _catalogue_of(k: str) -> Optional[str]:
    """The AI catalogue entry (the AI item) a usage source belongs to."""
    from .link import catalogue_key_for
    return catalogue_key_for(USAGE_SOURCES[k]["name"])


def usage_keys(key: Optional[str]) -> set:
    """The usage sources an app key stands for: itself, or every source of an AI item (catalogue key "claude": the
    Claude desktop MCP log and Claude Cowork)."""
    if key is None or key in USAGE_SOURCES:
        return {key} if key else set()
    return {k for k in USAGE_SOURCES if _catalogue_of(k) == key}


def host_usage(db: Session, tenant_id: int, host_id: int, key: Optional[str] = None, since: Optional[datetime] = None,
               until: Optional[datetime] = None, user: Optional[str] = None, offset: int = 0,
               limit: int = USAGE_PAGE) -> Dict[str, Any]:
    """One host's AI usage over a time range: per program (sync progress + totals), the whole host, and a page of its
    sessions newest first. A session is in the range when it was active in it; its numbers are the whole session."""
    from sqlalchemy import func
    from .stats import iso
    now = datetime.utcnow()
    since, until = _range(since, until, now)
    base = {"host_id": host_id, "live_window_minutes": int(LIVE_WINDOW.total_seconds() // 60),
            "range": {"since": iso(since), "until": iso(until)}, "programs": [], "users": [], "models": [], "folders": [],
            "totals": None, "sessions": [], "total_sessions": 0, "offset": offset, "limit": limit}
    keys = usage_keys(key)
    if key is not None and not keys:                     # an AI item whose history CAIVA does not read
        return base
    fps = {hashlib.sha256(f"local|{host_id}|{k}".encode()).hexdigest(): k for k in USAGE_SOURCES}
    srcs = db.query(AiObsSource).filter(AiObsSource.tenant_id == tenant_id, AiObsSource.fingerprint.in_(list(fps))).all()
    if not srcs:
        return base
    S, T = AiObsSession, AiObsTurn
    by_id = {src.id: fps[src.fingerprint] for src in srcs}

    def scoped(q, model, ids):
        q = q.filter(model.tenant_id == tenant_id, model.source_id.in_(ids))
        if model is S:
            q = q.filter(S.last_at >= since, S.started_at <= until)
            if user:
                q = q.filter(S.user_name == user)
        return q

    def totals(ids) -> Dict[str, Any]:
        r = (scoped(db.query(func.count(S.id), func.coalesce(func.sum(S.turns), 0), func.coalesce(func.sum(S.tokens_in), 0),
                             func.coalesce(func.sum(S.tokens_out), 0), func.coalesce(func.sum(S.cache_read), 0),
                             func.coalesce(func.sum(S.cache_write), 0), func.sum(S.cost_usd), func.max(S.last_at),
                             func.count(S.id).filter(S.last_at >= now - LIVE_WINDOW),
                             func.coalesce(func.sum(S.rule_hits), 0), func.coalesce(func.sum(S.errors), 0),
                             func.coalesce(func.sum(S.duration_ms), 0)), S, ids).one())
        # medians: a message typed while the AI is still busy makes the mean meaningless
        med = (lambda c: func.percentile_cont(0.5).within_group(c)) if db.get_bind().dialect.name == "postgresql" \
            else func.avg
        tq = db.query(med(T.duration_ms), med(T.first_token_ms)).filter(T.tenant_id == tenant_id, T.source_id.in_(ids),
                                                                         T.started_at >= since, T.started_at <= until)
        if user:
            tq = tq.join(S, S.id == T.session_id).filter(S.user_name == user)
        sp = tq.one()
        return {"sessions": int(r[0]), "turns": int(r[1]), "tokens_in": int(r[2]), "tokens_out": int(r[3]),
                "cache_read": int(r[4]), "cache_write": int(r[5]),
                "cost_usd": round(float(r[6]), 4) if r[6] is not None else None, "last_activity": iso(r[7]),
                "live": int(r[8]), "rule_hits": int(r[9]), "errors": int(r[10]), "active_ms": int(r[11]),
                "median_turn_ms": int(sp[0]) if sp[0] is not None else None,
                "median_first_token_ms": int(sp[1]) if sp[1] is not None else None}

    for src in srcs:
        k = by_id[src.id]
        base["programs"].append({
            "key": k, "name": USAGE_SOURCES[k]["name"], "catalogue": _catalogue_of(k), "source_id": src.id,
            "models": list(src.models_seen or []),
            "sync": sync_view(src),
            "totals": totals([src.id])})
    base["programs"].sort(key=lambda p: (-p["totals"]["sessions"], p["name"]))
    ids = [src.id for src in srcs if key is None or by_id[src.id] in keys]
    if not ids:
        return base
    base["totals"] = totals(ids)
    base["users"] = sorted(u for (u,) in db.query(S.user_name).filter(S.tenant_id == tenant_id, S.source_id.in_(ids),
                                                                       S.user_name.isnot(None)).distinct() if u)
    base["models"] = sorted({m for src in srcs if src.id in ids for m in (src.models_seen or [])})
    q = scoped(db.query(S), S, ids)
    base["total_sessions"] = q.count()
    rows = q.order_by(S.last_at.desc(), S.id.desc()).offset(offset).limit(limit).all()
    base["folders"] = sorted({f for f in (_folder(r.file_path, by_id[r.source_id]) for r in rows) if f})
    base["sessions"] = [{
        "id": str(r.id), "session_key": r.session_key, "app": by_id[r.source_id], "app_name": USAGE_SOURCES[by_id[r.source_id]]["name"],
        "user": r.user_name, "project": r.project, "file_path": r.file_path, "app_version": r.app_version,
        "origin": r.origin, "git_branch": r.git_branch, "title": r.title,
        "files_touched": len((r.activity or {}).get("files") or {}),
        "commands_run": sum(((r.activity or {}).get("commands") or {}).values()),
        "started_at": iso(r.started_at), "last_activity": iso(r.last_at),
        "live": r.last_at is not None and r.last_at >= now - LIVE_WINDOW, "turns": r.turns, "active_ms": r.duration_ms,
        "tokens_in": r.tokens_in, "tokens_out": r.tokens_out, "cache_read": r.cache_read, "cost_usd": r.cost_usd,
        "errors": r.errors, "rule_hits": r.rule_hits} for r in rows]
    return base


def _load_readers() -> None:
    import importlib
    for name in ("readers_files", "readers_sqlite", "readers_chatgpt_copilot", "readers_claude_desktop", "readers_jetbrains",
                 "readers_windsurf", "readers_ide_assistants", "readers_chat_apps"):
        try:
            importlib.import_module(f"{__package__}.{name}")   # each registers itself
        except ModuleNotFoundError as e:
            if e.name != f"{__package__}.{name}":
                raise


_load_readers()
from grc.modules.ai_inventory import browser_history as _browser_history  # noqa: E402  browser histories (Shadow AI)
register(_browser_history.sources(), {})
