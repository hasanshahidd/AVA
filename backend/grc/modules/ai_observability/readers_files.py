"""AI usage read off AI programs that keep their history in plain files: VS Code GitHub Copilot Chat, Claude desktop
(Cowork), GitHub Copilot CLI, Gemini CLI, Qwen Code, Jan, Kiro, Cline / Roo Code / Kilo Code, Continue, LM Studio,
Aider and Cursor's agent transcripts.

kind "jsonl" / "markdown": the collectors send the lines added since the last read; "json": the whole file again when
it changed (a JSON array: one line per item; a .jsonl file under kind "json": all its lines). Every id below comes from
the program's own ids (or its stable timestamps), so a file sent again changes nothing already stored.

A chunk may start with a header line {"$file": {...}} added by the collector:
  line      index of the chunk's first line in the file (for programs whose lines carry no id)
  mtime     the file's modification time (for programs whose lines carry no time)
  siblings  {"<name as in the source's 'siblings'>": <that small JSON file next to it, parsed>}"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote

from .local_usage import (USAGE_SOURCES, Rec, _int, _json_text, _sid, _ts, _typed, parse_claude_code, register,
                          tool_target)

# ─── helpers ─────────────────────────────────────────────────────────────────

_EPOCH = datetime(1970, 1, 1)
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def _at(v: Any) -> Optional[datetime]:
    """Epoch seconds / milliseconds (number or digits) or ISO text, as naive UTC."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, str):
        s = v.strip()
        if not re.fullmatch(r"\d+(\.\d+)?", s):
            return _ts(s)
        v = float(s)
    if isinstance(v, (int, float)) and v > 0:
        try:
            return _EPOCH + timedelta(seconds=v / 1000 if v > 1e11 else v)
        except OverflowError:
            return None
    return None


def _d(v: Any) -> Dict[str, Any]:
    return v if isinstance(v, dict) else {}


def _l(v: Any) -> List[Any]:
    return v if isinstance(v, list) else []


def _s(v: Any) -> Optional[str]:
    return v if isinstance(v, str) and v else None


def _parts(path: str) -> List[str]:
    return [p for p in (path or "").replace("\\", "/").split("/") if p]


def _stem(path: str) -> str:
    p = _parts(path)
    return p[-1].split(".", 1)[0] if p else ""


def _head(lines: List[Dict[str, Any]]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    if lines and isinstance(lines[0], dict) and isinstance(lines[0].get("$file"), dict):
        return lines[0]["$file"], lines[1:]
    return {}, lines


def _sibling(head: Dict[str, Any], name: str) -> Dict[str, Any]:
    return _d(_d(head.get("siblings")).get(name))


def _base(head: Dict[str, Any]) -> int:
    return head["line"] if isinstance(head.get("line"), int) and head["line"] >= 0 else 0


def _text(v: Any) -> str:
    """Text out of a string or a list of parts ({"text"}, {"type":"text","text"}, Jan's {"text":{"value"}});
    thought parts are left out."""
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        v = [v]
    out = []
    for p in _l(v):
        if isinstance(p, str):
            out.append(p)
        elif isinstance(p, dict) and not p.get("thought") and p.get("type") not in ("thinking", "reasoning"):
            t = p.get("text")
            t = t.get("value") if isinstance(t, dict) else t
            if isinstance(t, str):
                out.append(t)
    return "\n\n".join(x for x in out if x)


def _uri_path(u: Any) -> Optional[str]:
    """file:///c%3A/w/p -> C:\\w\\p ; other strings as they are."""
    if not isinstance(u, str) or not u:
        return None
    if not u.startswith("file://"):
        return u
    p = unquote(u[7:])
    m = re.match(r"^/([A-Za-z]):(/.*)?$", p)
    return f"{m.group(1).upper()}:{(m.group(2) or '/')}".replace("/", "\\") if m else p


def _meta(sk: str, ts: Optional[datetime], **kw: Any) -> List[Rec]:
    data = {k: v for k, v in kw.items() if isinstance(v, str) and v}
    return [Rec("session", sk, ts, data=data)] if data and ts is not None else []


def _title(sk: str, name: Any, *unnamed: str) -> List[Rec]:
    """The chat's name as the program's list shows it; a placeholder (`unnamed`, "") is no name. Timeless: it is
    kept for the session however the chunk finds it."""
    if isinstance(name, str) and name.strip() and name.strip() not in unnamed:
        return [Rec("session", sk, None, data={"title": name.strip()})]
    return []


def _tool(sk: str, ts: datetime, turn: Optional[str], sid: str, name: Any, args: Any, *, parent: Optional[str] = None,
          end: Optional[datetime] = None, agent: Optional[str] = None, status: Optional[str] = None,
          text: bool = True, by: Optional[str] = None) -> List[Rec]:
    """A tool call step (+ its input text). agent: the step's agent name ("sub-agent"); by: the sub-agent whose line
    this is (its own id), so the chat shows it inside the step that started it."""
    n = str(name or "tool")[:200]
    out = [Rec("span", sk, ts, turn, {"span_id": sid, "parent_span_id": parent, "kind": "execute_tool", "name": n,
                                      "tool_name": n if name else None, "start": ts, "end": end or ts,
                                      "agent_name": agent, "status": status, "target": tool_target(n, args)})]
    if text and args not in (None, "", {}):
        out.append(Rec("text", sk, ts, turn, {"line": sid, "role": "tool_input", "text": _json_text(args), "span_id": sid,
                                              **({"agent": by} if by else {})}))
    return out


def _result(sk: str, ts: datetime, turn: Optional[str], sid: str, output: Any, error: bool = False,
            text: bool = True, by: Optional[str] = None) -> List[Rec]:
    """A tool call's end (+ its output text), filed with the call's turn ("result"). by: the sub-agent whose line
    this is, or "@<id>" on the call that started sub-agent <id>."""
    out = [Rec("span", sk, ts, turn, {"span_id": sid, "end": ts, "status": "error" if error else None, "result": True})]
    body = output if isinstance(output, str) else (_text(output) if isinstance(output, list) else
                                                   _json_text(output) if output is not None else "")
    if text and body:
        out.append(Rec("text", sk, ts, turn, {"line": sid, "role": "tool_output", "text": body, "span_id": sid,
                                              "result": True, **({"agent": by} if by else {})}))
    return out


def _say(sk: str, ts: datetime, turn: Optional[str], line: str, role: str, text: str,
         span: Optional[str] = None, by: Optional[str] = None, queued: bool = False) -> List[Rec]:
    """One chat line. by: the sub-agent whose line it is; queued: a message that arrived while the AI worked."""
    if not isinstance(text, str) or not text.strip():
        return []
    d: Dict[str, Any] = {"line": _sid(line), "role": role, "text": text}
    if span:
        d["span_id"] = span
    if by:
        d["agent"] = by[:40]
    if queued:
        d["queued"] = True
    return [Rec("text", sk, ts, turn, d)]


def _who(text: Any) -> str:
    """"prompt" for a person's words, "event" for a notice no person typed (a background task's, another session's)."""
    return "prompt" if _typed(text if isinstance(text, str) else "", None) else "event"


def _chat(sk: str, ts: datetime, turn: Optional[str], sid: str, **kw: Any) -> Rec:
    d = {"span_id": sid, "kind": "chat", "name": kw.pop("name", "model call"), "end": ts}
    d.update({k: v for k, v in kw.items() if v is not None and not (isinstance(v, int) and v == 0)})   # 0 tokens = not counted
    return Rec("span", sk, ts, turn, d)


# ─── 1. VS Code GitHub Copilot Chat (workspaceStorage/<hash>/chatSessions/<id>.json | .jsonl) ─────────────
# .json: the whole session (version 3). .jsonl: VS Code's mutation log - {kind:0, v:<session>} then
# {kind:1 set, k:path, v}, {kind:2 push, k:path, v:[...], i:truncate-at}, {kind:3 delete, k:path}; it is compacted
# back to one kind-0 line every ~512 entries (the file shrinks).

def _child(cur: Any, k: Any) -> Any:
    if isinstance(cur, dict) and isinstance(k, str):
        return cur.get(k)
    if isinstance(cur, list) and isinstance(k, int) and 0 <= k < len(cur):
        return cur[k]
    return None


def _put(cur: Any, k: Any, v: Any) -> None:
    if isinstance(cur, dict) and isinstance(k, str):
        cur[k] = v
    elif isinstance(cur, list) and isinstance(k, int) and 0 <= k < len(cur):
        cur[k] = v
    elif isinstance(cur, list) and k == len(cur):
        cur.append(v)


def _vs_apply(state: Dict[str, Any], e: Dict[str, Any]) -> None:
    k = e.get("k")
    if not isinstance(k, list) or not k:
        return
    cur = state
    for x in k[:-1]:
        cur = _child(cur, x)
        if cur is None:
            return                                   # a path this state does not have: skipped, never guessed
    if e["kind"] == 2:
        arr = _child(cur, k[-1])
        arr = arr if isinstance(arr, list) else []
        if isinstance(e.get("i"), int) and e["i"] >= 0:
            del arr[e["i"]:]
        arr.extend(copy.deepcopy(_l(e.get("v"))))
        _put(cur, k[-1], arr)
    else:
        _put(cur, k[-1], copy.deepcopy(e.get("v")) if e["kind"] == 1 else None)


def _vs_session(lines: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The session: the legacy whole-file dict, or the log replayed from its kind-0 entry. A chunk without a kind-0
    entry (only new lines) yields just the requests it appends whole."""
    state: Optional[Dict[str, Any]] = None
    loose: List[Dict[str, Any]] = []
    for o in lines:
        if o.get("kind") in (0, 1, 2, 3) and ("v" in o or "k" in o):
            if o["kind"] == 0:
                state = copy.deepcopy(o["v"]) if isinstance(o.get("v"), dict) else None
            elif state is not None:
                _vs_apply(state, o)
            elif o["kind"] == 2 and o.get("k") == ["requests"]:
                loose.extend(r for r in _l(o.get("v")) if isinstance(r, dict))
        elif isinstance(o.get("requests"), list):
            state = o
    return state if state is not None else {"requests": loose}


_VS_INVOKED = ("toolInvocationSerialized", "toolInvocation")
_VS_ROUND_SUFFIX = re.compile(r"__vscode-\d+$")          # a round's call id = the invocation's id + "__vscode-<n>"


def _vs_invocations(r: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {p["toolCallId"]: p for p in _l(r.get("response"))
            if isinstance(p, dict) and p.get("kind") in _VS_INVOKED and _s(p.get("toolCallId"))}


def _vs_outcome(p: Dict[str, Any], ts: datetime) -> Tuple[datetime, datetime, Optional[str], bool]:
    """A tool invocation's (start, end, output text, failed) as the chat shows it."""
    tsd = _d(p.get("toolSpecificData"))
    st = _d(tsd.get("terminalCommandState"))
    start = _at(st.get("timestamp")) or ts
    end = start + timedelta(milliseconds=_int(st.get("duration"))) if _int(st.get("duration")) else start
    rd = p.get("resultDetails")
    err = (isinstance(rd, dict) and rd.get("isError") is True) or bool(p.get("resultError")) or \
        (isinstance(st.get("exitCode"), int) and st["exitCode"] != 0)
    outp = _d(tsd.get("terminalCommandOutput")).get("text")
    if outp is None and isinstance(rd, dict):
        outp = "\n".join(o.get("value") for o in _l(rd.get("output"))
                         if isinstance(o, dict) and o.get("isText") and isinstance(o.get("value"), str))
    if not outp and isinstance(p.get("resultError"), str):
        outp = p["resultError"]
    return start, end, outp or None, err


def _vs_tools_from_response(sk: str, ts: datetime, rid: str, mid: str, r: Dict[str, Any],
                            skip: Tuple[str, ...] = ()) -> List[Rec]:
    out: List[Rec] = []
    for tid, p in _vs_invocations(r).items():
        if tid in skip:
            continue
        sid, tsd = _sid(tid), _d(p.get("toolSpecificData"))
        cmd = _s(_d(tsd.get("commandLine")).get("original"))
        args = {"command": cmd} if cmd else (_d(tsd.get("rawInput")) or _d(p.get("resultDetails")).get("input") or None)
        start, end, outp, err = _vs_outcome(p, ts)
        out += _tool(sk, start, rid, sid, p.get("toolId"), args, parent=mid, end=end)
        out += _result(sk, end, rid, sid, outp, err)
    return out


def _vs_rounds(sk: str, ts: datetime, rid: str, mid: str, r: Dict[str, Any], rounds: List[Dict[str, Any]]) -> List[Rec]:
    """The model's tool calls (with their arguments), each ended with its invocation's output when the response has it."""
    inv = _vs_invocations(r)
    used: List[str] = []
    out: List[Rec] = []
    for rd in rounds:
        rts = _at(rd.get("timestamp")) or ts
        for tc in _l(rd.get("toolCalls")):
            if not (isinstance(tc, dict) and _s(tc.get("id"))):
                continue
            sid, p = _sid(tc["id"]), inv.get(_VS_ROUND_SUFFIX.sub("", tc["id"])) or inv.get(tc["id"])
            if p is None:
                out += _tool(sk, rts, rid, sid, tc.get("name"), tc.get("arguments"), parent=mid)
                continue
            used.append(p["toolCallId"])
            start, end, outp, err = _vs_outcome(p, rts)
            out += _tool(sk, start, rid, sid, tc.get("name") or p.get("toolId"), tc.get("arguments"), parent=mid, end=end)
            out += _result(sk, end, rid, sid, outp, err)
    return out + _vs_tools_from_response(sk, ts, rid, mid, r, tuple(used))    # calls no round names: kept too


def _vs_reply(r: Dict[str, Any]) -> str:
    """The answer as shown: its text, the files it names inline, the questions it asked."""
    out = []
    for p in _l(r.get("response")):
        if not isinstance(p, dict):
            continue
        k = p.get("kind")
        if k in (None, "markdownContent") and isinstance(p.get("value"), str):
            out.append(p["value"])
        elif k == "markdownContent" and isinstance(_d(p.get("content")).get("value"), str):
            out.append(p["content"]["value"])
        elif k == "inlineReference":
            ref = _d(p.get("inlineReference"))
            ref = _d(ref.get("uri")) or ref                 # a Location {uri, range} or a URI
            name = _s(p.get("name")) or (_parts(_s(ref.get("path")) or _s(ref.get("fsPath")) or "") or [""])[-1]
            out.append(f"`{name}`" if name else "")
        elif k == "questionCarousel":
            out += ["\n\n" + (_s(q.get("message")) or _s(q.get("title")) or "") for q in map(_d, _l(p.get("questions")))]
    return "".join(out)


def _vs_thinking(sk: str, ts: datetime, rid: str, mid: str, r: Dict[str, Any], rounds: List[Dict[str, Any]]) -> List[Rec]:
    """The model's thinking as the chat shows it (response parts of kind "thinking", one per tool round, each timed
    by its round). The rounds' own copy of it is not sent (it carries an encrypted twin)."""
    parts = [p.get("value") for p in map(_d, _l(r.get("response"))) if p.get("kind") == "thinking"]
    texts = [v if isinstance(v, str) else _text(v) for v in parts]
    texts = [t for t in texts if t.strip()]
    times = [_at(rd.get("timestamp")) or ts for rd in rounds] if len(rounds) == len(texts) else [ts] * len(texts)
    return [x for i, t in enumerate(texts) for x in _say(sk, times[i], rid, f"th:{rid}:{i}", "thinking", t, mid)]


def _vs_edits(sk: str, ts: datetime, rid: str, mid: str, r: Dict[str, Any]) -> List[Rec]:
    """Files an edit-mode answer changed (no tool call records them)."""
    out: List[Rec] = []
    for i, p in enumerate(_l(r.get("response"))):
        p = _d(p)
        if p.get("kind") in ("textEditGroup", "notebookEditGroup") or (p.get("kind") == "codeblockUri" and p.get("isEdit")):
            f = _s(_d(p.get("uri")).get("fsPath")) or _s(_d(p.get("uri")).get("path"))
            if f:
                out += _tool(sk, ts, rid, _sid(f"edit:{rid}:{i}"), "edit_file", {"path": f}, parent=mid)
    return out


def _vs_request(sk: str, r: Dict[str, Any], cwd: Optional[str]) -> List[Rec]:
    rid, ts = _s(r.get("requestId")), _at(r.get("timestamp"))
    if not rid or ts is None:
        return []
    res = _d(r.get("result"))
    md = _d(res.get("metadata"))
    model = _s(md.get("resolvedModel")) or _s(r.get("modelId"))
    model = model.split("/", 1)[1] if model and model.startswith("copilot/") else model
    out = _meta(sk, ts, cwd=cwd, version=_d(r.get("agent")).get("extensionVersion"))
    out.append(Rec("turn", sk, ts, rid, {"name": "GitHub Copilot Chat", "model": model}))
    # a request VS Code sent itself (isSystemInitiated: a follow-up it started) is no person's prompt
    prompt = _d(r.get("message")).get("text")
    out += _say(sk, ts, rid, f"p:{rid}", "event" if r.get("isSystemInitiated") else _who(prompt), prompt)
    tm = _d(res.get("timings"))
    total = _int(tm.get("totalElapsed")) or _int(r.get("elapsedMs"))
    end = _at(_d(r.get("modelState")).get("completedAt")) or (ts + timedelta(milliseconds=total) if total else ts)
    end = max(end, ts)
    # before the model call: the program's own first-progress time wins over "prompt -> first reply"
    out.append(Rec("end", sk, ts, rid, {"duration_ms": total or None, "first_token_ms": _int(tm.get("firstProgress")) or None,
                                        "aborted": bool(r.get("isCanceled"))}))
    mid = _sid(f"m:{rid}")
    chat = _chat(sk, end, rid, mid, start=ts, model=model, provider="github-copilot",
                 tokens_in=_int(r.get("promptTokens")) or _int(md.get("promptTokens")),
                 tokens_out=_int(r.get("completionTokens")) or _int(md.get("outputTokens")),
                 status="error" if res.get("errorDetails") else None)
    if isinstance(r.get("copilotCredits"), (int, float)):
        chat.data["credits"] = float(r["copilotCredits"])
    out.append(chat)
    out += _say(sk, end, rid, f"r:{rid}", "reply", _vs_reply(r), mid)
    rounds = [x for x in _l(md.get("toolCallRounds")) if isinstance(x, dict)]
    out += _vs_thinking(sk, ts, rid, mid, r, rounds)
    tools = _vs_rounds(sk, ts, rid, mid, r, rounds) if rounds else _vs_tools_from_response(sk, ts, rid, mid, r)
    out += tools or _vs_edits(sk, end, rid, mid, r)
    for s in _l(md.get("summaries")):
        u = _d(_d(s).get("usage"))
        if u:
            cached = _int(_d(u.get("prompt_tokens_details")).get("cached_tokens"))
            out.append(_chat(sk, end, rid, _sid(f"sum:{rid}:{s.get('toolCallRoundId')}"), name="summarize", start=ts,
                             model=_s(s.get("model")) or model, provider="github-copilot",
                             tokens_in=max(0, _int(u.get("prompt_tokens")) - cached), cache_read=cached,
                             tokens_out=_int(u.get("completion_tokens"))))
    return out


def parse_vscode_chat(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    head, lines = _head(lines)
    st = _vs_session(lines)
    found = _UUID.findall(_parts(path)[-1] if _parts(path) else "")
    sk = _s(st.get("sessionId")) or (found[-1].lower() if found else _stem(path))
    ws = _sibling(head, "../workspace.json")
    cwd = _uri_path(ws.get("folder") or ws.get("workspace"))
    out = _title(sk, st.get("customTitle"))         # set by the chat (or the person); the list falls back to the prompt
    for r in _l(st.get("requests")):
        if isinstance(r, dict):
            out += _vs_request(sk, r, cwd)
    return out


# ─── 2. Claude desktop Cowork (local-agent-mode-sessions/<org>/<account>/local_<id>/.claude/projects/...) ───
# Under the hood Claude Code: the transcript is Claude Code's own JSON lines.

def parse_cowork(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    recs = parse_claude_code(lines, path)
    for r in recs:
        if r.kind == "turn":
            r.data = {**r.data, "name": "Claude Cowork"}
    return recs


# ─── 3. GitHub Copilot CLI (~/.copilot/session-state/<id>/events.jsonl) ─────────────────────────────────────

def _cp_usage(sk: str, ts: datetime, d: Dict[str, Any]) -> List[Rec]:
    """session.shutdown: the only place input / cache tokens are written (per model, for the session so far).
    One step per model, taken at its largest value, so a later shutdown of the same session never counts twice."""
    out = []
    for model, mm in _d(d.get("modelMetrics")).items():
        u = _d(_d(mm).get("usage"))
        if u:
            out.append(_chat(sk, ts, None, _sid(f"usage:{model}"), name="session usage", start=ts, model=model,
                             provider="github-copilot", tokens_in=_int(u.get("inputTokens")),
                             cache_read=_int(u.get("cacheReadTokens")), cache_write=_int(u.get("cacheWriteTokens"))))
    return out


_CP_MIDTURN = ("steering", "queued")              # user.message delivery: arrived while the AI was working


def _cp_user(sk: str, ts: datetime, o: Dict[str, Any], d: Dict[str, Any], st: Dict[str, Any]) -> List[Rec]:
    """A user.message: the person's prompt (a new turn, or mid-turn when it arrived while the AI worked), a message
    no person typed (a skill's, another agent's, autopilot's: shown, never counted), or a sub-agent's task."""
    sub, text = _s(o.get("agentId")), d.get("content")
    if sub:
        return _say(sk, ts, st["turn"], f"u:{o.get('id')}", "prompt", text, by=sub)
    person = d.get("source") in (None, "user") and not d.get("agentAuthored") and not d.get("isAutopilotContinuation")
    role = _who(text) if person else "event"
    if d.get("delivery") in _CP_MIDTURN and st["turn"]:
        return _say(sk, ts, st["turn"], f"u:{o.get('id')}", role, text, queued=True)
    st["turn"] = _s(d.get("interactionId")) or _s(o.get("id"))
    if not st["turn"]:
        return []
    return [Rec("turn", sk, ts, st["turn"], {"name": "GitHub Copilot CLI", "model": st["model"]})] + \
        _say(sk, ts, st["turn"], f"u:{o.get('id') or st['turn']}", role, text)


def _cp_event(sk: str, ts: datetime, o: Dict[str, Any], st: Dict[str, Any]) -> List[Rec]:
    typ, d = o.get("type"), _d(o.get("data"))
    sub = _s(o.get("agentId"))
    key = _s(d.get("interactionId")) or st["turn"]
    tag = "sub-agent" if sub else None
    if typ in ("session.start", "session.resume"):
        ctx = _d(d.get("context"))
        st["model"] = _s(d.get("selectedModel")) or st["model"]
        return _meta(sk, ts, cwd=ctx.get("cwd"), branch=ctx.get("branch"), version=d.get("copilotVersion"))
    if typ == "session.model_change":
        st["model"] = _s(d.get("newModel")) or st["model"]
    elif typ == "user.message":
        return _cp_user(sk, ts, o, d, st)
    elif typ == "assistant.message":
        mid = _sid(d.get("messageId") or o.get("id") or f"m:{o.get('timestamp')}")
        out = [_chat(sk, ts, key, mid, model=_s(d.get("model")) or st["model"], provider="github-copilot",
                     tokens_out=_int(d.get("outputTokens")), agent_name=tag)]
        out += _say(sk, ts, key, f"th:{mid}", "thinking", d.get("reasoningText"), mid, by=sub)
        out += _say(sk, ts, key, f"a:{mid}", "reply", d.get("content"), mid, by=sub)
        for tr in _l(d.get("toolRequests")):
            if isinstance(tr, dict) and _s(tr.get("toolCallId")):
                out += _tool(sk, ts, key, _sid(tr["toolCallId"]), tr.get("name"), tr.get("arguments"), parent=mid,
                             agent=tag, by=sub)
        return out
    elif typ == "subagent.started" and sub and _s(d.get("toolCallId")):
        st["started"][d["toolCallId"]] = sub                # the task call that started this sub-agent
    elif typ == "tool.execution_start" and _s(d.get("toolCallId")):
        return _tool(sk, ts, key, _sid(d["toolCallId"]), d.get("toolName"), d.get("arguments"), agent=tag, by=sub)
    elif typ == "tool.execution_complete" and _s(d.get("toolCallId")):
        cid, res = d["toolCallId"], _d(d.get("result"))
        child = st["started"].get(cid)
        body = res.get("content") if res.get("content") not in (None, "") else _d(d.get("error")).get("message")
        return _result(sk, ts, key, _sid(cid), body, d.get("success") is False,
                       by=sub or (f"@{child}" if child else None))
    elif typ in ("session.error", "session.warning") and _s(d.get("message")):
        return _say(sk, ts, key, f"n:{o.get('id')}", "event", d["message"], by=sub)
    elif typ == "abort" and st["turn"]:
        return [Rec("end", sk, ts, st["turn"], {"aborted": True})]
    elif typ == "session.shutdown":
        return _cp_usage(sk, ts, d)
    return []


def parse_copilot_cli(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    p = _parts(path)
    sk = (p[-2] if p and p[-1] == "events.jsonl" and len(p) > 1 else _stem(path)) or None
    out: List[Rec] = []
    st: Dict[str, Any] = {"model": None, "turn": None, "started": {}}
    for o in lines:
        if o.get("ephemeral") or o.get("checkpoint"):
            continue
        sk = sk or _s(_d(o.get("data")).get("sessionId"))
        ts = _at(o.get("occurredAt")) or _at(o.get("timestamp"))     # occurredAt: a sub-agent's event copied later
        if ts is not None and sk:
            out += _cp_event(sk, ts, o, st)
    return out


# ─── 4. Gemini CLI (~/.gemini/tmp/<project>/chats/session-*.jsonl; legacy whole-file .json) ─────────────────
# JSON lines: a metadata line, message lines (the same id written again when it changes: the last one wins),
# {"$set": {...}} metadata updates, {"$rewindTo": id}, {"$patch": {...}}. Steps already stored stay stored.

def _gm_project(path: str) -> Optional[str]:
    p = _parts(path)
    i = len(p) - 1 - p[::-1].index("chats") if "chats" in p else -1
    name = p[i - 1] if i > 0 else None
    return None if not name or re.fullmatch(r"[0-9a-f]{64}", name) else name     # a hash names no project


def _gm_patch(msgs: Dict[str, Dict[str, Any]], patch: Dict[str, Any]) -> None:
    """A $patch's tool results for calls that had none yet (a result written after its call); other edits of
    stored messages are left alone."""
    for u in [patch] + [_d(x) for x in _l(patch.get("updates"))]:
        m = msgs.get(u.get("id")) if isinstance(u.get("id"), str) else None
        got = {_d(t).get("id"): _d(t).get("result") for t in _l(u.get("toolCalls")) if _d(t).get("result") is not None}
        if m is None or not got:
            continue
        msgs[u["id"]] = {**m, "toolCalls": [{**tc, "result": got[tc.get("id")]}
                                            if isinstance(tc, dict) and tc.get("result") is None and tc.get("id") in got
                                            else tc for tc in _l(m.get("toolCalls"))]}


def _gm_messages(lines: List[Dict[str, Any]]) -> Tuple[Dict[str, Dict[str, Any]], Optional[str]]:
    msgs: Dict[str, Dict[str, Any]] = {}
    name = None                                      # "summary": the session's name in /resume (metadata, $set)
    for o in lines:
        if isinstance(o.get("$rewindTo"), str):
            continue
        if isinstance(o.get("$patch"), dict):
            _gm_patch(msgs, o["$patch"])
            continue
        if isinstance(o.get("id"), str) and "type" in o:
            msgs[o["id"]] = o
            continue
        name = _s(_d(o.get("$set")).get("summary")) or _s(o.get("summary")) or name
        if isinstance(o.get("$set"), dict) or isinstance(o.get("messages"), list):
            for m in _l(_d(o.get("$set")).get("messages")) + _l(o.get("messages")):
                if isinstance(m, dict) and isinstance(m.get("id"), str):
                    msgs[m["id"]] = m
    return msgs, name


def _gm_calls(sk: str, ts: datetime, turn: Optional[str], sid: str, m: Dict[str, Any], tag: Optional[str],
              by: Optional[str]) -> List[Rec]:
    out: List[Rec] = []
    for tc in _l(m.get("toolCalls")):
        if not isinstance(tc, dict) or not _s(tc.get("id")):
            continue
        tts = _ts(tc.get("timestamp")) or ts
        tid = _sid(tc["id"])
        out += _tool(sk, tts, turn, tid, tc.get("name"), tc.get("args"), parent=sid, agent=tag, by=by)
        shown = tc.get("resultDisplay")
        body = shown if isinstance(shown, str) and shown else [
            {"text": _json_text(_d(x.get("functionResponse")).get("response"))} for x in _l(tc.get("result"))
            if isinstance(x, dict) and x.get("functionResponse")]
        if tc.get("status") in ("success", "error", "cancelled"):
            out += _result(sk, tts, turn, tid, body, tc.get("status") == "error", by=by)
    return out


def _gm_thoughts(m: Dict[str, Any]) -> str:
    """The model's thinking: its thoughts ({subject, description}) and any thought parts of the content."""
    out = []
    for t in map(_d, _l(m.get("thoughts"))):
        head, body = _s(t.get("subject")), _s(t.get("description"))
        out.append(f"**{head}**\n{body}" if head and body else head or body or "")
    content = m.get("content")
    out += [p["text"] for p in map(_d, [content] if isinstance(content, dict) else _l(content))
            if p.get("thought") and isinstance(p.get("text"), str)]
    return "\n\n".join(x for x in out if x.strip())


def parse_gemini(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    msgs, name = _gm_messages(lines)
    sk, proj, p = _stem(path), _gm_project(path), _parts(path)
    # a sub-agent's own chat: chats/<parent session id>/<agent id>.jsonl; its lines are tagged with its id
    by = sk if len(p) > 1 and p[-2] != "chats" else None
    tag = "sub-agent" if by else None
    out: List[Rec] = []
    turn: Optional[str] = None
    for mid, m in msgs.items():
        ts = _ts(m.get("timestamp"))
        if ts is None:
            continue
        if not out:
            out += _meta(sk, ts, cwd=proj)
        typ = m.get("type")
        if typ == "user":
            text = _text(m.get("displayContent")) or _text(m.get("content"))   # displayContent: as the person typed it
            if not by:
                turn = mid
                out.append(Rec("turn", sk, ts, turn, {"name": "Gemini CLI"}))
            out += _say(sk, ts, turn, f"u:{mid}", "prompt" if by else _who(text), text, by=by)
        elif typ in ("info", "error", "warning"):                              # the CLI's own notices
            out += _say(sk, ts, turn, f"n:{mid}", "event", _text(m.get("content")), by=by)
        elif typ == "gemini":
            sid, t = _sid(mid), _d(m.get("tokens"))
            cached = _int(t.get("cached"))
            out.append(_chat(sk, ts, turn, sid, model=_s(m.get("model")), provider="google", agent_name=tag,
                             tokens_in=max(0, _int(t.get("input")) - cached) + _int(t.get("tool")), cache_read=cached,
                             tokens_out=_int(t.get("output")) + _int(t.get("thoughts"))))
            out += _say(sk, ts, turn, f"th:{mid}", "thinking", _gm_thoughts(m), sid, by=by)
            out += _say(sk, ts, turn, f"a:{mid}", "reply", _text(m.get("content")), sid, by=by)
            out += _gm_calls(sk, ts, turn, sid, m, tag, by)
    return out + _title(sk, name)


# ─── 5. Qwen Code (~/.qwen/projects/<cwd>/chats/<sessionId>.jsonl) ──────────────────────────────────────────

_QW_IN_TURN = ("mid_turn_user_message", "agent_mention", "agent_message")   # user records inside the turn under way


def _qw_user(sk: str, ts: datetime, o: Dict[str, Any], parts: List[Any], st: Dict[str, Any],
             by: Optional[str]) -> List[Rec]:
    """A user record: the person's prompt (a new turn), a message the person typed mid-turn, a sub-agent's task, or
    a record no person wrote (a background task's notice, a cron job, another agent's message, a mod's prompt)."""
    pay, uid, sub = _d(o.get("systemPayload")), str(o.get("uuid") or ""), o.get("subtype")
    text = _s(pay.get("displayText")) or _text([p for p in parts if isinstance(p, dict) and "text" in p])
    if not text.strip():
        return []
    if by:
        return _say(sk, ts, st["turn"], f"u:{uid}", "prompt", text, by=by)
    typed = o.get("provenance") in (None, "real_user") and sub in (None, "mid_turn_user_message")
    role = _who(text) if typed else "event"
    if sub in _QW_IN_TURN and st["turn"]:
        return _say(sk, ts, st["turn"], f"u:{uid}", role, text, queued=sub == "mid_turn_user_message")
    st["turn"] = _s(o.get("promptId")) or uid
    return [Rec("turn", sk, ts, st["turn"], {"name": "Qwen Code", "model": _s(o.get("model"))})] + \
        _say(sk, ts, st["turn"], f"u:{uid}", role, text)


def _qw_system(sk: str, ts: Optional[datetime], o: Dict[str, Any], st: Dict[str, Any]) -> List[Rec]:
    pay, sub = _d(o.get("systemPayload")), o.get("subtype")
    if sub == "custom_title":                        # /rename or the automatic title; the latest one wins
        return _title(sk, pay.get("customTitle"))
    if ts is None:
        return []
    if _s(o.get("agentId")) and _s(pay.get("callId")):
        st["started"][pay["callId"]] = o["agentId"]  # the agent call that started this sub-agent
    if sub == "slash_command" and pay.get("phase") == "invocation" and not o.get("agentId"):
        return _say(sk, ts, st["turn"], f"c:{o.get('uuid')}", "event", pay.get("rawCommand"))
    return []


def _qw_line(sk: str, ts: datetime, o: Dict[str, Any], st: Dict[str, Any]) -> List[Rec]:
    typ, uid = o.get("type"), str(o.get("uuid") or "")
    by = _s(o.get("agentId")) or ("sub-agent" if o.get("isSidechain") else None)
    tag = "sub-agent" if by else None
    parts = _l(_d(o.get("message")).get("parts"))
    key = _s(o.get("promptId")) if not by and _s(o.get("promptId")) else st["turn"]
    if typ == "user":
        return _qw_user(sk, ts, o, parts, st, by)
    out: List[Rec] = []
    if typ == "assistant" and uid:
        sid, u = _sid(uid), _d(o.get("usageMetadata"))
        cached = _int(u.get("cachedContentTokenCount"))
        out.append(_chat(sk, ts, key, sid, model=_s(o.get("model")), provider="qwen", agent_name=tag,
                         tokens_in=max(0, _int(u.get("promptTokenCount")) - cached), cache_read=cached,
                         tokens_out=_int(u.get("candidatesTokenCount")) + _int(u.get("thoughtsTokenCount"))))
        out += _say(sk, ts, key, f"th:{uid}", "thinking", "\n\n".join(
            p["text"] for p in map(_d, parts) if p.get("thought") and isinstance(p.get("text"), str)), sid, by=by)
        out += _say(sk, ts, key, f"a:{uid}", "reply", _text(parts), sid, by=by)
        for p in parts:
            fc = _d(_d(p).get("functionCall"))
            if _s(fc.get("id")):
                out += _tool(sk, ts, key, _sid(fc["id"]), fc.get("name"), fc.get("args"), parent=sid, agent=tag, by=by)
    elif typ == "tool_result":
        r = _d(o.get("toolCallResult"))
        fr = next((_d(p.get("functionResponse")) for p in parts if isinstance(p, dict) and p.get("functionResponse")), {})
        cid = _s(r.get("callId")) or _s(fr.get("id"))
        if cid:
            body = r.get("resultDisplay") if isinstance(r.get("resultDisplay"), str) else fr.get("response")
            child = st["started"].get(cid)
            out += _result(sk, ts, key, _sid(cid), body, r.get("status") == "error" or bool(r.get("error")),
                           by=by or (f"@{child}" if child else None))
    return out


def parse_qwen(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    out: List[Rec] = []
    st: Dict[str, Any] = {"turn": None, "started": {}}
    for o in lines:
        sk, ts = _s(o.get("sessionId")), _ts(o.get("timestamp"))
        if not sk:
            continue
        if o.get("type") == "system":
            out += _qw_system(sk, ts, o, st)
            continue
        if ts is None:
            continue
        ver = o.get("version") if o.get("version") != "unknown" else None
        out += _meta(sk, ts, cwd=o.get("cwd"), version=ver, branch=o.get("gitBranch"))
        out += _qw_line(sk, ts, o, st)
    return out


# ─── 6. Jan ({appdata}/Jan/data/threads/<thread>/messages.jsonl + thread.json) ──────────────────────────────

_THINK = re.compile(r"<(think|thought)>.*?(?:</\1>|$)\s*", re.S)       # older replies keep reasoning inline
_THOUGHT = re.compile(r"<(think|thought)>(.*?)(?:</\1>|$)", re.S)        # that reasoning, shown as thinking


def _jan_text(content: List[Any]) -> str:
    text = _text([c for c in content if _d(c).get("type") == "text"])
    pics = sum(1 for c in content if _d(c).get("type") in ("image_url", "input_audio", "input_video"))
    return "\n\n".join(x for x in (_THINK.sub("", text).strip(), "[image]" * min(pics, 1)) if x)


def _jan_tools(sk: str, ts: datetime, end: datetime, turn: Optional[str], sid: str, m: Dict[str, Any]) -> List[Rec]:
    """Tool calls: content items (Jan 0.6+) and, in older messages, metadata.tool_calls; a failed call's error is
    kept in metadata.toolErrors."""
    out: List[Rec] = []
    md = _d(m.get("metadata"))
    errs = _d(md.get("toolErrors"))
    for c in map(_d, _l(m.get("content"))):
        if c.get("type") == "tool_call" and _s(c.get("tool_call_id")):
            tid, cid = _sid(c["tool_call_id"]), c["tool_call_id"]
            out += _tool(sk, ts, turn, tid, c.get("tool_name"), c.get("input"), parent=sid)
            if c.get("output") is not None or errs.get(cid):
                out += _result(sk, end, turn, tid, c.get("output") if c.get("output") is not None else errs[cid],
                               c.get("output") is None)
    for tc in map(_d, _l(md.get("tool_calls"))):
        t = _d(tc.get("tool"))
        cid = _s(t.get("id")) or _s(tc.get("id"))
        if not cid:
            continue
        fn = _d(t.get("function"))
        out += _tool(sk, ts, turn, _sid(cid), fn.get("name") or tc.get("name"), fn.get("arguments") or tc.get("args"),
                     parent=sid)
        res = _d(tc.get("response")).get("content")
        if res is not None or errs.get(cid):
            out += _result(sk, end, turn, _sid(cid), res if res is not None else errs[cid], res is None)
    return out


def parse_jan(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    head, lines = _head(lines)
    p = _parts(path)
    sk = p[-2] if len(p) > 1 else _stem(path)
    thread = _sibling(head, "thread.json")
    asst = next((a for a in _l(thread.get("assistants")) if isinstance(a, dict)), {})
    mdl = _d(asst.get("model"))
    model, provider = _s(mdl.get("id")), _s(mdl.get("engine")) or _s(mdl.get("provider"))
    out = _title(sk, thread.get("title"), "New Thread")
    turn: Optional[str] = None
    for m in lines:
        mid, ts = _s(m.get("id")), _at(m.get("created_at")) or _at(m.get("created"))
        if not mid or ts is None:
            continue
        content, role = _l(m.get("content")), m.get("role")
        end = max(_at(m.get("completed_at")) or ts, ts)
        if role == "user":
            turn = mid
            text = _jan_text(content)
            out.append(Rec("turn", sk, ts, turn, {"name": "Jan", "model": model}))
            out += _say(sk, ts, turn, f"u:{mid}", _who(text), text)
        elif role == "assistant":
            sid, u = _sid(mid), _d(_d(m.get("metadata")).get("usage"))
            out.append(_chat(sk, end, turn, sid, start=ts, model=model, provider=provider,
                             tokens_in=_int(u.get("inputTokens")), tokens_out=_int(u.get("outputTokens")),
                             status="error" if m.get("status") == "error" else None))
            said = _text([c for c in content if _d(c).get("type") == "text"])
            out += _say(sk, ts, turn, f"t:{mid}", "thinking", "\n\n".join(x.strip() for _, x in _THOUGHT.findall(said)), sid)
            out += _say(sk, ts, turn, f"a:{mid}", "reply", _jan_text(content), sid)
            out += _jan_tools(sk, ts, end, turn, sid, m)
        elif role == "tool" and _s(m.get("tool_call_id")):          # a call's output as its own message
            out += _result(sk, ts, turn, _sid(m["tool_call_id"]), _jan_text(content))
    return out


# ─── 7. Kiro (~/.kiro/sessions/<bucket>/sess_<id>/messages.jsonl + session.json; CLI ~/.kiro/sessions/cli/<id>.jsonl
# + <id>.json). Usage is in credits (no token counts): kept as the step's "credits", never as tokens. ────────

def _credits(items: Any) -> Optional[float]:
    vals = [float(x.get("usage", x.get("value"))) for x in _l(items) if isinstance(x, dict)
            and str(x.get("unit") or "").startswith("credit") and isinstance(x.get("usage", x.get("value")), (int, float))]
    return round(sum(vals), 6) if vals else None


def _kiro_v3(sk: str, o: Dict[str, Any], turn: Optional[str], model: Optional[str], by: Optional[str]) -> Tuple[List[Rec], Optional[str]]:
    """One messages.jsonl line; by: the sub-execution (sub-agent) whose file it is."""
    p, ts, oid = _d(o.get("payload")), _at(o.get("timestamp")), str(o.get("id") or "")
    typ, out = p.get("type"), []
    tag = "sub-agent" if by else None
    if ts is None:
        return [], turn
    if typ == "user":
        text = _text(p.get("content"))
        if not by:
            turn = oid or turn
            out.append(Rec("turn", sk, ts, turn, {"name": "Kiro", "model": model}))
        out += _say(sk, ts, turn, f"u:{oid}", "prompt" if by else _who(text), text, by=by)
    elif typ == "assistant":
        out += _say(sk, ts, turn, f"a:{oid}", "reply", _text(p.get("content")), by=by)
    elif typ == "tool_call" and _s(p.get("toolCallId")):
        out += _tool(sk, ts, turn, _sid(p["toolCallId"]), p.get("toolName"), p.get("args"), agent=tag, by=by)
    elif typ == "tool_result" and _s(p.get("toolCallId")):
        out += _result(sk, ts, turn, _sid(p["toolCallId"]), p.get("content"), p.get("success") is False, by=by)
    elif typ == "usage_summary":
        ch = _chat(sk, ts, turn, _sid(f"u:{p.get('executionId') or oid}"), model=model, provider="kiro", agent_name=tag,
                   status="error" if p.get("status") not in (None, "success") else None)
        c = _credits(p.get("promptTurnSummaries"))
        if c is not None:
            ch.data["credits"] = c
        out.append(ch)
        if turn and _int(p.get("elapsedTime")) and not by:
            out.append(Rec("end", sk, ts, turn, {"duration_ms": _int(p.get("elapsedTime"))}))
    return out, turn


def _kiro_cli(sk: str, o: Dict[str, Any], turn: Optional[str], last: Optional[datetime]) -> Tuple[List[Rec], Optional[str], Optional[datetime]]:
    d, kind = _d(o.get("data")), o.get("kind")
    mid = str(d.get("message_id") or "")
    ts = _at(_d(d.get("meta")).get("timestamp")) or last
    if ts is None or not mid:
        return [], turn, last
    content = [_d(c) for c in _l(d.get("content"))]
    texts = "\n\n".join(c["data"] for c in content if c.get("kind") == "text" and isinstance(c.get("data"), str))
    out: List[Rec] = []
    if kind == "Prompt":
        turn = mid
        out.append(Rec("turn", sk, ts, turn, {"name": "Kiro CLI"}))
        out += _say(sk, ts, turn, f"u:{mid}", "prompt", texts)
    elif kind == "AssistantMessage":
        out += _say(sk, ts, turn, f"a:{mid}", "reply", texts)
        for c in content:
            tu = _d(c.get("data")) if c.get("kind") == "toolUse" else {}
            if _s(tu.get("toolUseId")):
                out += _tool(sk, ts, turn, _sid(tu["toolUseId"]), tu.get("name"), tu.get("input"))
    elif kind == "ToolResults":
        for c in content:
            tr = _d(c.get("data")) if c.get("kind") == "toolResult" else {}
            if _s(tr.get("toolUseId")):
                body = [{"text": x.get("data") if isinstance(x.get("data"), str) else _json_text(x.get("data"))}
                        for x in _l(tr.get("content")) if isinstance(x, dict)]
                out += _result(sk, ts, turn, _sid(tr["toolUseId"]), body, tr.get("status") == "error")
    return out, turn, ts


def _kiro_cli_turns(sk: str, meta: Dict[str, Any]) -> List[Rec]:
    """The CLI's companion <id>.json: per prompt the model, credits and (when the CLI counts them) tokens."""
    st = _d(meta.get("session_state"))
    out: List[Rec] = []
    for t in _l(_d(st.get("conversation_metadata")).get("user_turn_metadatas")):
        t = _d(t)
        ids, end = [i for i in _l(t.get("message_ids")) if isinstance(i, str)], _at(t.get("end_timestamp"))
        if not ids or end is None:
            continue
        ch = _chat(sk, end, ids[0], _sid(f"u:{ids[0]}"), model=_s(t.get("model")), provider="kiro",
                   tokens_in=_int(t.get("input_token_count")), tokens_out=_int(t.get("output_token_count")),
                   cache_read=_int(t.get("cache_read_input_token_count")),
                   cache_write=_int(t.get("cache_write_input_token_count")))
        c = _credits(t.get("metering_usage"))
        if c is not None:
            ch.data["credits"] = c
        out.append(ch)
    return out


def parse_kiro(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    head, lines = _head(lines)
    p = _parts(path)
    out: List[Rec] = []
    turn: Optional[str] = None
    if len(p) > 1 and p[-2] == "cli":
        sk, meta = _stem(path), _sibling(head, "{stem}.json")
        last: Optional[datetime] = None
        for o in lines:
            recs, turn, last = _kiro_cli(sk, o, turn, last)
            out += recs
        ts0 = _at(meta.get("created_at")) or last
        return _meta(sk, ts0, cwd=meta.get("cwd")) + out + _kiro_cli_turns(sk, meta) + _title(sk, meta.get("title"))
    sub = _stem(path) if "sub-executions" in p else None    # a sub-agent's run: its lines carry its id
    i = p.index("sub-executions") - 1 if sub else len(p) - 2
    sk = p[i] if i >= 0 else _stem(path)
    meta = _sibling(head, "session.json")
    model = _s(meta.get("modelId")) if meta.get("modelId") != "auto" else None
    ws = [w for w in _l(meta.get("workspacePaths")) if isinstance(w, str)]
    for o in lines:
        if not out:
            out += _meta(sk, _at(o.get("timestamp")), cwd=ws[0] if ws else None)
        recs, turn = _kiro_v3(sk, o, turn, model, sub)
        out += recs
    return out + ([] if sub else _title(sk, meta.get("title")))


# ─── 8. Cline / Roo Code / Kilo Code (globalStorage/<ext>/tasks/<task>/ui_messages.json; ~/.cline/data/tasks;
# Cline's newer ~/.cline/data/sessions/<sid>/<sid>.messages.json) ──────────────────────────────────────────

def _cl_json(text: Any) -> Dict[str, Any]:
    try:
        v = json.loads(text) if isinstance(text, str) else None
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}


def _cline_sdk(name: str, doc: Dict[str, Any], path: str) -> List[Rec]:
    sk = _s(doc.get("sessionId")) or _stem(path)
    out: List[Rec] = []
    turn: Optional[str] = None
    for m in _l(doc.get("messages")):
        m = _d(m)
        mid, ts, blocks = _s(m.get("id")), _at(m.get("ts")), [_d(b) for b in _l(m.get("content"))]
        if not mid or ts is None:
            continue
        results = [b for b in blocks if b.get("type") == "tool_result" and _s(b.get("tool_use_id"))]
        for b in results:
            out += _result(sk, ts, turn, _sid(b["tool_use_id"]), b.get("content"), b.get("is_error") is True)
        text = _text([b for b in blocks if b.get("type") == "text"])
        # text beside tool results is the program's own context (environment details), not the person's words
        if m.get("role") == "user" and text.strip() and not results:
            turn = mid
            out.append(Rec("turn", sk, ts, turn, {"name": name}))
            out += _say(sk, ts, turn, f"u:{mid}", _who(text), text)
        elif m.get("role") == "assistant":
            sid, mi, mt = _sid(mid), _d(m.get("modelInfo")), _d(m.get("metrics"))
            out.append(_chat(sk, ts, turn, sid, model=_s(mi.get("id")), provider=_s(mi.get("provider")),
                             tokens_in=_int(mt.get("inputTokens")), tokens_out=_int(mt.get("outputTokens")),
                             cache_read=_int(mt.get("cacheReadTokens")), cache_write=_int(mt.get("cacheWriteTokens"))))
            out += _say(sk, ts, turn, f"th:{mid}", "thinking", "\n\n".join(
                b["thinking"] for b in blocks if b.get("type") == "thinking" and isinstance(b.get("thinking"), str)), sid)
            out += _say(sk, ts, turn, f"a:{mid}", "reply", text, sid)
            for b in blocks:
                if b.get("type") == "tool_use" and _s(b.get("id")):
                    out += _tool(sk, ts, turn, _sid(b["id"]), b.get("name"), b.get("input"), parent=sid)
    return out


_CL_EVENTS = ("error", "diff_error", "mistake_limit_reached", "api_req_failed", "shell_integration_warning",
              "clineignore_error", "rooignore_error", "condense_context_error", "too_many_tools_warning")
_CL_PROMPTS = ("user_feedback", "user_feedback_diff")


def _cl_kind(m: Dict[str, Any]) -> Any:
    return m.get(m.get("type")) if isinstance(m.get("type"), str) else None


def _cl_merge(lines: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """A command's output is saved in pieces (one message per batch of lines): joined into one."""
    out: List[Dict[str, Any]] = []
    for m in lines:
        if _cl_kind(m) == "command_output" and out and _cl_kind(out[-1]) == "command_output" \
                and not m.get("partial") and not out[-1].get("partial"):
            out[-1] = {**out[-1], "text": "\n".join(x for x in (out[-1].get("text"), m.get("text")) if isinstance(x, str))}
        else:
            out.append(m)
    return out


def _cl_prompt(name: str, sk: str, ts: datetime, key: str, text: Any, st: Dict[str, Any]) -> List[Rec]:
    if st.get("by"):                                 # a sub-task's own task: shown inside the call that started it
        return _say(sk, ts, None, f"u:{key}", "prompt", text, by=st["by"])
    st["turn"] = key
    return [Rec("turn", sk, ts, key, {"name": name, "model": st.get("model")})] + \
        _say(sk, ts, key, f"u:{key}", _who(text), text)


def _cl_tool(sk: str, ts: datetime, m: Dict[str, Any], sub: Any, text: Any, st: Dict[str, Any]) -> List[Rec]:
    """A tool the AI used: a file / search / sub-task tool (JSON), a command, an MCP tool, the browser."""
    sid, turn, by = _sid(f"x{m.get('ts')}"), st.get("turn"), st.get("by")
    info = _cl_json(text)
    if sub == "command":
        st["cmd"] = sid
        name, args = "execute_command", {"command": text}
    elif sub == "use_mcp_server":
        st["mcp"] = sid
        name = f"mcp__{info.get('serverName') or 'server'}__{info.get('toolName') or info.get('type') or 'tool'}"
        args = info.get("arguments") or info.get("uri") or info
    elif sub in ("browser_action_launch", "browser_action"):
        st["browser"] = sid
        name, args = "browser_action", ({"action": "launch", "url": text} if sub == "browser_action_launch" else info or text)
    else:
        name, args = info.get("tool"), info or text
        if name == "newTask":                        # a sub-task: its id is the parent's next child id
            kids = st.get("children") or []
            st.setdefault("tasks", []).append((sid, kids[st.get("spawned", 0)] if st.get("spawned", 0) < len(kids) else None))
            st["spawned"] = st.get("spawned", 0) + 1
    return _tool(sk, ts, turn, sid, name, args, agent="sub-agent" if by else None, by=by)


def _cl_output(sk: str, ts: datetime, sub: Any, text: Any, st: Dict[str, Any]) -> List[Rec]:
    turn, by = st.get("turn"), st.get("by")
    if sub == "subtask_result" and st.get("tasks"):
        sid, child = st["tasks"].pop(0)
        return _result(sk, ts, turn, sid, text, by=by or (f"@{child}" if child else None))
    call = {"command_output": "cmd", "mcp_server_response": "mcp", "browser_action_result": "browser"}.get(sub)
    if not call or not st.get(call):
        return []
    if sub == "browser_action_result":               # the page's log and address, never its screenshot
        info = _cl_json(text)
        text = "\n".join(str(info[k]) for k in ("currentUrl", "logs") if info.get(k)) if info else text
    return _result(sk, ts, turn, st[call], text, by=by)


def _cline_msg(name: str, sk: str, m: Dict[str, Any], i: int, nxt: Optional[datetime], st: Dict[str, Any]) -> List[Rec]:
    """One ui_messages.json entry; st carries the current turn, model, last command / MCP / browser step and, in a
    sub-task, its own id ("by")."""
    ts, typ, sub = _at(m.get("ts")), m.get("type"), _cl_kind(m)
    if ts is None or m.get("partial"):
        return []
    key, text, by = f"t{m.get('ts')}", m.get("text"), st.get("by")
    if (typ == "say" and (sub == "task" or (sub == "text" and i == 0))) or sub in _CL_PROMPTS:
        return _cl_prompt(name, sk, ts, key, text, st)
    if sub == "api_req_started":
        info, mi = _cl_json(text), _d(m.get("modelInfo"))
        ch = _chat(sk, ts, st.get("turn"), _sid(f"r{m.get('ts')}"), start=ts, model=_s(mi.get("modelId")) or st.get("model"),
                   provider=_s(mi.get("providerId")) or st.get("provider"), tokens_in=_int(info.get("tokensIn")),
                   tokens_out=_int(info.get("tokensOut")), cache_read=_int(info.get("cacheReads")),
                   cache_write=_int(info.get("cacheWrites")), agent_name="sub-agent" if by else None,
                   status="error" if info.get("cancelReason") or info.get("streamingFailedMessage") else None)
        ch.data["end"] = max(nxt or ts, ts)
        if isinstance(info.get("cost"), (int, float)):
            ch.data["cost_usd"] = float(info["cost"])
        return [ch]
    if sub in ("tool", "command", "use_mcp_server", "browser_action_launch", "browser_action"):
        return _cl_tool(sk, ts, m, sub, text, st)
    if sub in ("command_output", "mcp_server_response", "browser_action_result", "subtask_result"):
        return _cl_output(sk, ts, sub, text, st)
    if sub == "reasoning":
        return _say(sk, ts, st.get("turn"), f"th:{key}", "thinking", text, by=by)
    if sub in ("text", "completion_result"):
        return _say(sk, ts, st.get("turn"), f"th:{key}", "thinking", m.get("reasoning"), by=by) + \
            _say(sk, ts, st.get("turn"), f"a:{key}", "reply", text, by=by)
    if sub in ("followup", "plan_mode_respond"):     # the AI's question to the person / its plan
        info = _cl_json(text)
        return _say(sk, ts, st.get("turn"), f"a:{key}", "reply", _s(info.get("question")) or _s(info.get("response"))
                    or text, by=by)
    if sub in _CL_EVENTS:
        return _say(sk, ts, st.get("turn"), f"n:{key}", "event", text, by=by)
    return []


def _cline(name: str):
    def parse(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
        head, lines = _head(lines)
        if lines and isinstance(lines[0].get("messages"), list):
            return _cline_sdk(name, lines[0], path)
        p = _parts(path)
        sk = p[-2] if len(p) > 1 else _stem(path)
        use = [_d(u) for u in _l(_sibling(head, "task_metadata.json").get("model_usage"))]
        hist = _sibling(head, "history_item.json")
        # Roo / Kilo sub-task: filed in its root task's chat, its lines carrying its own id
        root = _s(hist.get("rootTaskId")) or _s(hist.get("parentTaskId"))
        st: Dict[str, Any] = {"model": _s(use[-1].get("model_id")) if use else None,
                              "provider": _s(use[-1].get("model_provider_id")) if use else None,
                              "by": sk if root and root != sk else None,
                              "children": [c for c in _l(hist.get("childIds")) if isinstance(c, str)]}
        sk = root or sk
        out: List[Rec] = []
        lines = _cl_merge(lines)
        for i, m in enumerate(lines):
            if not out and not st["by"]:
                out += _meta(sk, _at(m.get("ts")), cwd=hist.get("workspace"))
            nxt = _at(lines[i + 1].get("ts")) if i + 1 < len(lines) else None
            out += _cline_msg(name, sk, m, i, nxt, st)
        return out
    return parse


# ─── 9. Continue (~/.continue/sessions/<sessionId>.json) - messages carry no time: the file's time is used ──

def _ct_tools(sk: str, ts: datetime, turn: Optional[str], sid: str, item: Dict[str, Any], msg: Dict[str, Any]) -> List[Rec]:
    """The answer's tool calls: their states (call, status, output), or only the calls when no state was kept."""
    out: List[Rec] = []
    states = [_d(tc) for tc in _l(item.get("toolCallStates")) if _s(_d(tc).get("toolCallId"))]
    for tc in states:
        tid, fn = _sid(tc["toolCallId"]), _d(_d(tc.get("toolCall")).get("function"))
        out += _tool(sk, ts, turn, tid, fn.get("name"), fn.get("arguments"), parent=sid)
        if tc.get("status") in ("done", "errored", "canceled"):
            body = [{"text": c.get("content")} for c in _l(tc.get("output")) if isinstance(c, dict)]
            out += _result(sk, ts, turn, tid, body, tc.get("status") == "errored")
    if not states:
        for tc in map(_d, _l(msg.get("toolCalls"))):
            fn = _d(tc.get("function"))
            if _s(tc.get("id")):
                out += _tool(sk, ts, turn, _sid(tc["id"]), fn.get("name"), fn.get("arguments"), parent=sid)
    return out


def parse_continue(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    head, lines = _head(lines)
    s = lines[0] if lines else {}
    if not isinstance(s.get("history"), list):
        return []                                    # sessions.json (the index)
    ts = _at(head.get("mtime")) or _at(s.get("dateCreated"))
    sk = _s(s.get("sessionId")) or _stem(path)
    if ts is None:
        return []
    out = _meta(sk, ts, cwd=_uri_path(s.get("workspaceDirectory"))) + _title(sk, s.get("title"), "New Session")
    turn: Optional[str] = None
    any_usage = False
    for idx, item in enumerate(s["history"]):
        msg = _d(_d(item).get("message"))
        mid = _s(msg.get("id")) or f"h{idx}"     # shortcut: positional when the message has no id (older versions)
        if msg.get("role") == "user":
            turn, text = mid, _text(msg.get("content"))
            out.append(Rec("turn", sk, ts, turn, {"name": "Continue", "model": _s(s.get("chatModelTitle"))}))
            out += _say(sk, ts, turn, f"u:{mid}", _who(text), text)
        elif msg.get("role") == "tool" and _s(msg.get("toolCallId")):     # a call's output as its own message
            out += _result(sk, ts, turn, _sid(msg["toolCallId"]), _text(msg.get("content")))
        elif msg.get("role") == "assistant":
            sid, u = _sid(f"a:{mid}"), _d(msg.get("usage"))
            log = next((_d(x) for x in _l(item.get("promptLogs")) if isinstance(x, dict)), {})
            cached = _int(_d(u.get("promptTokensDetails")).get("cachedTokens"))
            any_usage = any_usage or bool(u)
            out.append(_chat(sk, ts, turn, sid, model=_s(log.get("modelTitle")) or _s(_d(log.get("completionOptions")).get("model"))
                             or _s(s.get("chatModelTitle")), provider=_s(log.get("modelProvider")),
                             tokens_in=max(0, _int(u.get("promptTokens")) - cached), cache_read=cached,
                             cache_write=_int(_d(u.get("promptTokensDetails")).get("cacheWriteTokens")),
                             tokens_out=_int(u.get("completionTokens"))))
            out += _say(sk, ts, turn, f"a:{mid}", "reply", _text(msg.get("content")), sid)
            out += _ct_tools(sk, ts, turn, sid, item, msg)
    u = _d(s.get("usage"))
    if u and not any_usage:                          # the CLI keeps only the session's total
        cached = _int(_d(u.get("promptTokensDetails")).get("cachedTokens"))
        out.append(_chat(sk, ts, turn, _sid("usage:session"), name="session usage", model=_s(s.get("chatModelTitle")),
                         tokens_in=max(0, _int(u.get("promptTokens")) - cached), cache_read=cached,
                         tokens_out=_int(u.get("completionTokens"))))
    return out


# ─── 10. LM Studio (~/.lmstudio/conversations/**/<createdAt>.conversation.json) ─────────────────────────────

def _lm_version(m: Any) -> Dict[str, Any]:
    vs = [_d(v) for v in _l(_d(m).get("versions"))]
    sel = _d(m).get("currentlySelected")
    return vs[sel] if isinstance(sel, int) and 0 <= sel < len(vs) else (vs[-1] if vs else {})


def _lm_step_at(step: Dict[str, Any]) -> Optional[datetime]:
    return _at(str(step.get("stepIdentifier") or "").split("-", 1)[0] or None)


def _lm_assistant(sk: str, v: Dict[str, Any], turn: Optional[str], ts: datetime, model: Optional[str]) -> List[Rec]:
    out: List[Rec] = []
    parent: Optional[str] = None
    first = True
    for step in [_d(x) for x in _l(v.get("steps"))]:
        ts = _lm_step_at(step) or ts
        gi = _d(step.get("genInfo"))
        stats = _d(gi.get("stats"))
        if step.get("type") == "contentBlock" and gi:
            parent = _sid(step.get("stepIdentifier") or f"{turn}:{len(out)}")
            took = stats.get("totalTimeSec")
            end = ts + timedelta(seconds=took) if isinstance(took, (int, float)) and took > 0 else ts
            if first and turn and isinstance(stats.get("timeToFirstTokenSec"), (int, float)):
                out.append(Rec("end", sk, ts, turn, {"first_token_ms": int(stats["timeToFirstTokenSec"] * 1000) or None}))
            first = False
            out.append(_chat(sk, end, turn, parent, start=ts, model=_s(gi.get("identifier")) or model, provider="lmstudio",
                             tokens_in=_int(stats.get("promptTokensCount")), tokens_out=_int(stats.get("predictedTokensCount"))))
        if step.get("type") == "contentBlock":
            text = _text([c for c in _l(step.get("content")) if _d(c).get("type") == "text"])
            role = "thinking" if _d(step.get("style")).get("type") == "thinking" else "reply"
            out += _say(sk, ts, turn, f"a:{step.get('stepIdentifier') or ts.isoformat()}", role, text, parent)
        for c in [_d(x) for x in _l(step.get("content"))]:
            if c.get("type") == "toolCallRequest" and c.get("callId") is not None:
                out += _tool(sk, ts, turn, _sid(f"c{c['callId']}"), c.get("name"),
                             c.get("parameters", c.get("arguments")), parent=parent)
            elif c.get("type") == "toolCallResult" and c.get("callId") is not None:
                out += _result(sk, ts, turn, _sid(f"c{c['callId']}"), c.get("content"))
        if step.get("type") == "toolStatus" and step.get("callId") is not None:
            if _d(_d(step.get("statusState")).get("status")).get("type") == "toolCallFailed":
                out += _result(sk, ts, turn, _sid(f"c{step['callId']}"), None, True)
    return out


def parse_lmstudio(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    c = lines[-1] if lines else {}
    msgs = _l(c.get("messages"))
    sk, created = _stem(path), _at(c.get("createdAt"))
    model = _s(_d(c.get("lastUsedModel")).get("identifier"))
    out = _title(sk, c.get("name"), "New Chat", "Untitled", "Untitled Chat")
    turn: Optional[str] = None
    ts = created
    for idx, m in enumerate(msgs):
        v = _lm_version(m)
        if v.get("role") == "user":
            nxt = _lm_version(msgs[idx + 1]) if idx + 1 < len(msgs) else {}
            steps = [_d(x) for x in _l(nxt.get("steps"))]
            ts = (_lm_step_at(steps[0]) if steps else None) or ts or _at(c.get("userLastMessagedAt"))
            if ts is None:
                continue
            turn = f"m{idx}"                         # shortcut: positional (user messages carry no id), stable unless one is deleted
            out.append(Rec("turn", sk, ts, turn, {"name": "LM Studio", "model": model}))
            text = _text([x for x in _l(v.get("content")) if _d(x).get("type") == "text"])
            out += _say(sk, ts, turn, f"u:{idx}", _who(text), text)
        elif v.get("role") == "assistant" and ts is not None:
            out += _lm_assistant(sk, v, turn, ts, model)
    return out


# ─── 11. Aider (<repo>/.aider.chat.history.md, kind "markdown": each line {"text": ...}) ────────────────────
# The whole file is one session (lines carry no session id); steps are keyed by line number ($file.line).

_AI_START = re.compile(r"^# aider chat started at (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)")
_AI_MODEL = re.compile(r"^> (?:Main model|Model|Models): (\S+)")
_AI_TOKENS = re.compile(r"Tokens: ([\d.,]+k?) sent(?:, ([\d.,]+k?) cache write)?(?:, ([\d.,]+k?) cache hit)?, ([\d.,]+k?) received")
_AI_COST = re.compile(r"Cost: \$([\d.]+) message")


def _ai_num(s: Optional[str]) -> int:
    if not s:
        return 0
    s = s.replace(",", "")
    try:
        return int(round(float(s[:-1]) * 1000)) if s.endswith("k") else int(float(s))
    except ValueError:
        return 0


_AI_TOOLS = ("> Applied edit to ", "> Running ", "> Commit ")


def _ai_known(s: str) -> bool:
    """A line read for the model, its tokens / cost or a step it took (the rest of aider's notes are shown as is)."""
    return bool(_AI_MODEL.match(s) or _AI_TOKENS.search(s) or _AI_COST.search(s) or s.startswith(_AI_TOOLS))


class _Aider:
    def __init__(self, path: str, head: Dict[str, Any]):
        self.sk = "aider:" + hashlib.sha1(path.replace("\\", "/").encode()).hexdigest()[:24]
        self.ts, self.model, self.turn = _at(head.get("mtime")), None, None
        self.out: List[Rec] = []
        self.buf: List[str] = []
        self.buf_role, self.buf_line, self.last_tokens = "", 0, None

    def flush(self) -> None:
        if self.buf and self.ts is not None and self.turn:
            role = self.buf_role if self.buf_role in ("prompt", "event") else "reply"
            self.out += _say(self.sk, self.ts, self.turn, f"L{self.buf_line}", role, "\n".join(self.buf).strip())
        self.buf, self.buf_role = [], ""

    def add(self, role: str, n: int, s: str) -> None:
        if self.buf_role != role:
            self.flush()
            self.buf_role, self.buf_line = role, n
        self.buf.append(s)

    def info(self, n: int, s: str) -> None:
        sk, ts, sid = self.sk, self.ts, _sid(f"L{n}")
        m = _AI_MODEL.match(s)
        if m:
            self.model = m.group(1)
        t = _AI_TOKENS.search(s)
        if t:
            sent, cw, hit, got = (_ai_num(t.group(i)) for i in range(1, 5))
            self.last_tokens = _chat(sk, ts, self.turn, sid, model=self.model, provider=None, tokens_in=max(0, sent - cw),
                                     cache_write=cw, cache_read=hit, tokens_out=got)
            self.out.append(self.last_tokens)
        c = _AI_COST.search(s)
        if c and self.last_tokens is not None:
            self.last_tokens.data["cost_usd"] = float(c.group(1))
        if s.startswith("> Applied edit to "):
            self.out += _tool(sk, ts, self.turn, sid, "edit", {"path": s[18:].strip()})
        elif s.startswith("> Running "):
            self.out += _tool(sk, ts, self.turn, sid, "run", {"command": s[10:].strip()})
        elif s.startswith("> Commit "):
            self.out += _tool(sk, ts, self.turn, sid, "git commit", {"command": "git commit"}, text=False)

    def line(self, n: int, raw: str) -> None:
        s = raw.rstrip("\n").rstrip()
        m = _AI_START.match(s)
        if m:
            self.flush()
            self.ts, self.turn = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"), None
            return
        if self.ts is None:
            return
        if s.startswith("####"):
            if self.buf_role != "prompt":
                self.flush()
                self.turn, self.buf_role, self.buf_line = f"L{n}", "prompt", n
                self.out.append(Rec("turn", self.sk, self.ts, self.turn, {"name": "Aider", "model": self.model}))
            self.buf.append(s[4:].strip())
        elif (s.startswith(">") or _AI_COST.match(s)) and (_ai_known(s) or not self.turn):
            self.flush()
            self.info(n, s)
        elif s.startswith(">"):                      # aider's own notes in a turn (warnings, errors, the person's y/n answers)
            self.add("event", n, s[1:].strip())
        elif self.turn:
            self.add("reply", n, s)


def parse_aider(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    head, lines = _head(lines)
    a = _Aider(path, head)
    base = _base(head)
    for i, o in enumerate(lines):
        if isinstance(o.get("text"), str):
            a.line(base + i, o["text"])
    a.flush()
    return a.out


# ─── 12. Cursor agent transcripts (~/.cursor/projects/<project>/agent-transcripts/<id>/<id>.jsonl) ──────────
# Lines carry no id and no model: steps are keyed by line number ($file.line). A person's message carries the minute it
# was sent (<timestamp>Thursday, Jul 10, 2026, 3:45 PM (UTC+5)</timestamp>); the lines after it are timed by it, and
# a chunk's lines before its first such time just before it (they belong to the turn under way). No time at all: the
# file's. Sub-agents write their own file (subagents/<id>.jsonl): their lines carry that id. Tool results are not kept.

_CUR_TIME = re.compile(r"<timestamp>\s*(?:[A-Za-z]+,\s*)?([A-Za-z]{3})[a-z]*\.? (\d{1,2}), (\d{4}),? (\d{1,2}):(\d{2})\s*"
                       r"([AaPp][Mm])?\s*(?:\(\s*(?:UTC|GMT)\s*(?:([+-])(\d{1,2})(?::?(\d{2}))?)?\s*\))?\s*</timestamp>\s*")
_CUR_QUERY = re.compile(r"<user_query>\s*(.*?)\s*</user_query>", re.S)


def _cur_time(text: str) -> Optional[datetime]:
    m = _CUR_TIME.search(text)
    if not m:
        return None
    mon, day, year, hh, mm, ap, sign, oh, om = m.groups()
    try:
        t = datetime.strptime(f"{mon.title()} {day} {year} {hh}:{mm}", "%b %d %Y %H:%M")
    except ValueError:
        return None
    if ap and ap.upper() == "PM" and t.hour < 12:
        t += timedelta(hours=12)
    elif ap and ap.upper() == "AM" and t.hour == 12:
        t -= timedelta(hours=12)
    off = timedelta(hours=int(oh or 0), minutes=int(om or 0)) * (-1 if sign == "-" else 1)
    return t - off                                   # naive UTC


def _cur_user(text: str) -> Tuple[str, str]:
    """(role, text): the person's query (with a note of attached pictures), or "event" for what the app added on its
    own (an MCP tool catalogue, a bare time)."""
    q = [x for x in _CUR_QUERY.findall(text) if x.strip()]
    if q:
        body = "\n\n".join(q)
        body = f"[image]\n{body}" if "<image_files>" in text else body
        return _who(body), body
    body = _CUR_TIME.sub("", text).strip()
    return ("event" if body.startswith("<") else _who(body)), body


def _cur_line(sk: str, ts: datetime, n: str, o: Dict[str, Any], st: Dict[str, Any]) -> List[Rec]:
    by = st["by"]
    tag = "sub-agent" if by else None
    role, blocks = o.get("role"), [_d(b) for b in _l(_d(o.get("message")).get("content"))]
    text = _text([b for b in blocks if b.get("type") == "text"])
    out: List[Rec] = []
    if role == "user":
        who, body = _cur_user(text)
        if not body.strip():                         # only a time: nothing was said
            return []
        if by:
            return _say(sk, ts, None, f"u:{n}", "prompt", body, by=by)
        if who == "prompt":
            st["turn"] = n
            out.append(Rec("turn", sk, ts, n, {"name": "Cursor Agent"}))
        return out + _say(sk, ts, st["turn"], f"u:{n}", who, body)
    if role == "assistant":
        mid = _sid(f"{'s' if by else 'm'}{n}")
        out.append(_chat(sk, ts, st["turn"], mid, start=ts, agent_name=tag))
        out += _say(sk, ts, st["turn"], f"a:{n}", "reply", text, mid, by=by)
        for k, b in enumerate(blocks):
            if b.get("type") == "tool_use":
                out += _tool(sk, ts, st["turn"], _sid(f"{mid}:{k}"), b.get("name"), b.get("input"), parent=mid,
                             agent=tag, by=by)
    elif o.get("type") == "turn_ended" and st["turn"] and not by and o.get("status") == "error":
        out.append(Rec("end", sk, ts, st["turn"], {"aborted": True}))
    return out


def _cur_texts(o: Dict[str, Any]) -> str:
    return "".join(_d(b).get("text") or "" for b in _l(_d(o.get("message")).get("content")) if isinstance(_d(b).get("text"), str))


def parse_cursor_agent(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    head, lines = _head(lines)
    p = _parts(path)
    if "agent-transcripts" not in p:
        return []
    i = p.index("agent-transcripts")
    if i < 1 or i + 1 >= len(p):
        return []
    proj, sk = p[i - 1], (p[i + 1] if i + 2 < len(p) else _stem(path))
    mtime, base = _at(head.get("mtime")), _base(head)
    first = next((t for t in (_cur_time(_cur_texts(o)) for o in lines if o.get("role") == "user") if t), None)
    ts = first - timedelta(milliseconds=1) if first else mtime
    if ts is None:
        return []
    out = _meta(sk, first or ts, cwd=proj)
    st: Dict[str, Any] = {"turn": None, "by": _stem(path) if "subagents" in p[i:] else None}
    f = _stem(path)[:8]                              # a session folder can hold more than one transcript
    if first is None and base > 0:                  # a later piece with no time in it: goes on at the file's last time
        out.append(Rec("session", sk, None, data={"resume": {"steps": f"{'s' if st['by'] else 'm'}{f}:", "at": ts}}))
    for j, o in enumerate(lines):
        if o.get("role") == "user":
            ts = _cur_time(_cur_texts(o)) or ts
        out += _cur_line(sk, ts, f"{f}:{base + j}", o, st)
    return out


# ─── sources ─────────────────────────────────────────────────────────────────

_VSC = ("Code", "Code - Insiders", "Code - OSS", "VSCodium")      # Code - OSS: Linux distro builds (Arch, ...)
# VS Code user folders outside the app data folder: the remote / WSL / SSH servers (.vscode-server,
# .vscode-server-insiders, .cursor-server, .windsurf-server, .trae-server, .vscodium-server) and Linux Flatpak builds
_VS_ELSEWHERE = ("~/.*-server*/data", "~/.var/app/com.visualstudio.code/config/Code",
                 "~/.var/app/com.vscodium.codium/config/VSCodium")


def _vs_user_dirs(editors) -> List[str]:
    """Each editor's folder holding User/ (globalStorage, workspaceStorage), plus the server and Flatpak ones."""
    return [f"{{appdata}}/{e}" for e in editors] + list(_VS_ELSEWHERE)


_VS_DROP = [f"{pre}{x}" for pre in ("", "v.") for x in (
    "requests.*.variableData", "requests.*.agent", "requests.*.contentReferences", "requests.*.codeCitations",
    "requests.*.followups", "requests.*.response.*.edits", "requests.*.response.*.baseUri",
    "requests.*.result.metadata.toolCallResults", "requests.*.result.metadata.renderedUserMessage",
    "requests.*.result.metadata.renderedGlobalContext", "requests.*.result.metadata.codeBlocks",
    "requests.*.result.metadata.toolCallRounds.*.thinking", "inputState")] + [
    # journal entries: a pushed request (v.*), a pushed response part (v.*), a set result (v.metadata...)
    "v.*.variableData", "v.*.agent", "v.*.contentReferences", "v.*.response.*.edits", "v.*.edits",
    "v.metadata.toolCallResults", "v.metadata.renderedUserMessage", "v.metadata.renderedGlobalContext",
    "v.metadata.codeBlocks", "v.metadata.toolCallRounds.*.thinking", "v.variables"]
_CLINE_EXT = {"cline": "saoudrizwan.claude-dev", "roo-code": "rooveterinaryinc.roo-cline",
              "kilo-code-tasks": "kilocode.kilo-code"}
_CLINE_EDITORS = ("Code", "Code - Insiders", "Code - OSS", "VSCodium", "Cursor", "Windsurf", "Trae", "Kiro")
_CC = USAGE_SOURCES["claude-code"]
_TOOL_CAP = 8192                                  # tool input / output kept per step (as Claude Code's)

SOURCES: Dict[str, Dict[str, Any]] = {
    "vscode-copilot-chat": {
        "name": "GitHub Copilot Chat (VS Code)", "format": "vscode-copilot-chat", "kind": "json",
        "globs": [g for d in _vs_user_dirs(_VSC) for g in (f"{d}/User/workspaceStorage/*/chatSessions/*.json",
                                                             f"{d}/User/workspaceStorage/*/chatSessions/*.jsonl",
                                                             f"{d}/User/globalStorage/emptyWindowChatSessions/*.json",
                                                             f"{d}/User/globalStorage/emptyWindowChatSessions/*.jsonl")],
        "siblings": ["../workspace.json"], "drop": _VS_DROP,
        "caps": {"requests.*.response.*.toolSpecificData.terminalCommandOutput.text": _TOOL_CAP,
                 "requests.*.result.metadata.toolCallRounds.*.toolCalls.*.arguments": _TOOL_CAP,
                 "v.requests.*.response.*.toolSpecificData.terminalCommandOutput.text": _TOOL_CAP,
                 "v.requests.*.result.metadata.toolCallRounds.*.toolCalls.*.arguments": _TOOL_CAP,
                 "v.*.toolSpecificData.terminalCommandOutput.text": _TOOL_CAP,
                 "v.metadata.toolCallRounds.*.toolCalls.*.arguments": _TOOL_CAP,
                 # a tool's output as the chat shows it (resultDetails), in the whole file and in journal entries
                 "requests.*.response.*.resultDetails.output": _TOOL_CAP,
                 "v.requests.*.response.*.resultDetails.output": _TOOL_CAP, "v.*.resultDetails.output": _TOOL_CAP,
                 "v.resultDetails.output": _TOOL_CAP}},
    "claude-cowork": {
        **{k: _CC[k] for k in ("keep", "pick", "drop", "caps")},
        "name": "Claude Cowork (Claude desktop)", "format": "claude-cowork", "kind": "jsonl",
        "globs": [f"{root}/local-agent-mode-sessions/**/.claude/projects/*/{tail}"
                  # Microsoft Store (MSIX) Claude: its own Claude-Data/<package> folder, or Roaming / Local virtualised
                  # inside its package (3P before Windows 11); ~/.config/Claude-3p: the Linux 3P build
                  for root in ("{appdata}/Claude", "{localappdata}/Claude-3p", "~/.config/Claude-3p",
                               "{localappdata}/Claude-Data/*",
                               "~/AppData/Local/Packages/Claude_*/LocalCache/Roaming/Claude",
                               "~/AppData/Local/Packages/Claude_*/LocalCache/Local/Claude-3p")
                  for tail in ("*.jsonl", "*/subagents/*.jsonl")]},
    "copilot-cli": {
        "name": "GitHub Copilot CLI", "format": "copilot-cli", "kind": "jsonl",
        "globs": ["~/.copilot/session-state/*/events.jsonl", "~/.copilot/session-state/*.jsonl"],
        "drop": ["data.transformedContent", "data.reasoningOpaque", "data.attachments", "data.toolTelemetry",
                 "data.result.detailedContent", "data.result.contents"],
        "caps": {"data.arguments": _TOOL_CAP, "data.result.content": _TOOL_CAP, "data.toolRequests.*.arguments": _TOOL_CAP}},
    "gemini-cli": {
        "name": "Gemini CLI", "format": "gemini-cli", "kind": "jsonl",
        "globs": ["~/.gemini/tmp/*/chats/session-*.jsonl", "~/.gemini/tmp/*/chats/*/*.jsonl"],
        "drop": ["$set.memoryScratchpad"],
        "caps": {"toolCalls.*.args": _TOOL_CAP, "toolCalls.*.result": _TOOL_CAP, "toolCalls.*.resultDisplay": _TOOL_CAP,
                 "$patch.toolCalls.*.result": _TOOL_CAP, "$patch.updates.*.toolCalls.*.result": _TOOL_CAP}},
    "gemini-cli-legacy": {
        "name": "Gemini CLI", "format": "gemini-cli", "kind": "json",
        "globs": ["~/.gemini/tmp/*/chats/session-*.json"],
        "drop": ["memoryScratchpad"],
        "caps": {"messages.*.toolCalls.*.args": _TOOL_CAP, "messages.*.toolCalls.*.result": _TOOL_CAP,
                 "messages.*.toolCalls.*.resultDisplay": _TOOL_CAP}},
    "qwen-code": {
        "name": "Qwen Code", "format": "qwen-code", "kind": "jsonl",
        "globs": ["~/.qwen/projects/*/chats/*.jsonl"],
        "keep": {"type": ["user", "assistant", "tool_result", "system"]},     # system: only its chat name is sent
        "pick": ["sessionId", "timestamp", "type", "subtype", "uuid", "promptId", "version", "cwd", "gitBranch",
                 "isSidechain", "agentId", "provenance", "model", "message", "usageMetadata", "toolCallResult",
                 "systemPayload.customTitle", "systemPayload.displayText", "systemPayload.rawCommand",
                 "systemPayload.phase", "systemPayload.callId"],
        "drop": ["toolCallResult.responseParts"],
        "caps": {"message.parts.*.functionCall.args": _TOOL_CAP, "message.parts.*.functionResponse.response": _TOOL_CAP,
                 "toolCallResult.resultDisplay": _TOOL_CAP}},
    "jan": {
        "name": "Jan", "format": "jan", "kind": "jsonl",
        # ~/jan: the data folder of Jan 0.4 (before the per-OS app data folder)
        "globs": ["{appdata}/Jan/data/threads/*/messages.jsonl", "{localappdata}/Jan/data/threads/*/messages.jsonl",
                  "~/jan/threads/*/messages.jsonl"],
        "siblings": ["thread.json"],
        "caps": {"content.*.input": _TOOL_CAP, "content.*.output": _TOOL_CAP,
                 "metadata.tool_calls.*.tool.function.arguments": _TOOL_CAP,
                 "metadata.tool_calls.*.response.content": _TOOL_CAP}},
    "kiro": {
        "name": "Kiro", "format": "kiro", "kind": "jsonl",
        "globs": ["~/.kiro/sessions/*/sess_*/messages.jsonl", "~/.kiro/sessions/*/sess_*/sub-executions/*.jsonl",
                  "~/.kiro/sessions/cli/*.jsonl"],
        "siblings": ["session.json", "{stem}.json"],
        "drop": ["payload.documents", "payload.images"],
        "caps": {"payload.args": _TOOL_CAP, "payload.content": 32768, "data.content.*.data.input": _TOOL_CAP,
                 "data.content.*.data.content": _TOOL_CAP}},
    **{key: {"name": name, "format": key, "kind": "json",
             "globs": [f"{d}/User/globalStorage/{ext}/tasks/*/ui_messages.json" for d in _vs_user_dirs(_CLINE_EDITORS)]
             + (["~/.cline/data/tasks/*/ui_messages.json", "~/.cline/data/sessions/*/*.messages.json"] if key == "cline" else []),
             "siblings": ["task_metadata.json", "history_item.json"],
             "drop": ["images", "files", "media"]}
       for key, name, ext in (("cline", "Cline", _CLINE_EXT["cline"]), ("roo-code", "Roo Code", _CLINE_EXT["roo-code"]),
                              ("kilo-code-tasks", "Kilo Code", _CLINE_EXT["kilo-code-tasks"]))},
    "continue": {
        "name": "Continue", "header": True, "format": "continue", "kind": "json",
        "globs": ["~/.continue/sessions/*.json"],
        "drop": ["history.*.contextItems", "history.*.editorState", "history.*.promptLogs.*.prompt",
                 "history.*.promptLogs.*.completion"],
        "caps": {"history.*.toolCallStates.*.output": _TOOL_CAP,
                 "history.*.toolCallStates.*.toolCall.function.arguments": _TOOL_CAP,
                 "history.*.message.toolCalls.*.function.arguments": _TOOL_CAP}},
    "lmstudio": {
        "name": "LM Studio", "format": "lmstudio", "kind": "json",
        "globs": ["~/.lmstudio/conversations/*.conversation.json", "~/.lmstudio/conversations/**/*.conversation.json",
                  "~/.cache/lm-studio/conversations/*.conversation.json"],
        "drop": ["systemPrompt", "perChatPredictionConfig", "clientInputFiles", "looseFiles", "notes", "plugins",
                 "pluginConfigs", "messages.*.versions.*.steps.*.genInfo.loadModelConfig",
                 "messages.*.versions.*.steps.*.genInfo.predictionConfig", "messages.*.versions.*.preprocessed"],
        "caps": {"messages.*.versions.*.steps.*.content.*.content": _TOOL_CAP,
                 "messages.*.versions.*.steps.*.content.*.parameters": _TOOL_CAP}},
    "aider": {
        "name": "Aider", "header": True, "format": "aider", "kind": "markdown",
        "globs": ["~/*/.aider.chat.history.md", "~/*/*/.aider.chat.history.md", "~/*/*/*/.aider.chat.history.md"]},
    "cursor-agent": {
        "name": "Cursor Agent", "header": True, "format": "cursor-agent", "kind": "jsonl",
        "globs": ["~/.cursor/projects/*/agent-transcripts/*/*.jsonl",
                  "~/.cursor/projects/*/agent-transcripts/*/subagents/*.jsonl"],
        "caps": {"message.content.*.input": _TOOL_CAP}},
}

PARSERS = {"vscode-copilot-chat": parse_vscode_chat, "claude-cowork": parse_cowork, "copilot-cli": parse_copilot_cli,
           "gemini-cli": parse_gemini, "qwen-code": parse_qwen, "jan": parse_jan, "kiro": parse_kiro,
           "cline": _cline("Cline"), "roo-code": _cline("Roo Code"), "kilo-code-tasks": _cline("Kilo Code"),
           "continue": parse_continue, "lmstudio": parse_lmstudio, "aider": parse_aider,
           "cursor-agent": parse_cursor_agent}

register(SOURCES, PARSERS)
