"""AI usage read off coding assistants: Sourcegraph Cody and Tabnine Chat (VS Code globalState), Tabnine CLI (a Gemini
CLI fork), Tabnine Agent (Tabnine's OpenCode build), Augment's Auggie CLI, Trae (older IDE builds) and TRAE CLI 2.0.

Not read, because no collector kind fits: the Augment VS Code extension (LevelDB:
workspaceStorage/<hash>/Augment.vscode-augment/augment-kv-store), current Trae IDE builds (SQLCipher:
ModularData/ai-agent/database.db, whose key exists only in the running program) and the Cody CLI (in-memory state, no
history on disk).

A VS Code globalState value is one JSON object per extension (an ItemTable row keyed by the extension id). The queries
split it with json_each so each row is one message: a column holding a whole history would be cut at the collectors'
string cap. Their cursor is (rowid, value length, json_each ids): VS Code rewrites a row with a new rowid (or the same
one, when it was the last row) whenever any of the extension's keys changes, and then every message is sent again;
the ids below come from the program's own ids, so a message sent again changes nothing.
A collector reads a file for the FIRST source whose globs name it, so VS Code's globalStorage/state.vscdb is one
source here for every extension read from it: add a query to "vscode-ext-chats" for another extension."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Dict, List, Optional

from . import readers_files as RF
from .local_usage import USAGE_SOURCES, Rec, _int, _sid, parse_codex, register
from .readers_files import _at, _chat, _meta, _result, _say, _stem, _text, _title, _tool, parse_gemini
from .readers_sqlite import _OPENCODE_CAPS, _OPENCODE_QUERIES, _d, _j, _k, _l, _opencode, _Recs, _s, _when

Parser = Callable[[List[Dict[str, Any]], str], List[Rec]]


def _renamed(parse: Parser, name: str) -> Parser:
    """Another program's parser for a fork that writes the same files: its turns carry the fork's name and its model
    calls no provider (the fork routes them through its own back end)."""
    def run(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
        out = []
        for r in parse(lines, path):
            if r.kind == "turn":
                r = replace(r, data={**r.data, "name": name})
            elif r.kind == "span" and r.data.get("kind") == "chat":
                r = replace(r, data={k: v for k, v in r.data.items() if k != "provider"})
            out.append(r)
        return out
    return run


# ─── SQL over VS Code ItemTable JSON values ──────────────────────────────────

def _items(where: str) -> str:
    """The ItemTable rows to split; a value that is not JSON becomes {} (json_each would fail the whole query)."""
    return ("(SELECT rowid AS rid, key, length(value) AS len, CASE WHEN json_valid(CAST(value AS TEXT)) "
            f"THEN CAST(value AS TEXT) ELSE '{{}}' END AS v FROM ItemTable WHERE {where}) i")


def _obj(alias: str) -> str:
    """A json_each row's value as JSON text (a primitive's value is not JSON)."""
    return f"CASE WHEN {alias}.type IN ('object', 'array') THEN {alias}.value ELSE '{{}}' END"


def _cur(*aliases: str) -> str:
    ids = "".join(f" || '.' || printf('%012d', {a}.id)" for a in aliases)
    return f"printf('%020d.%012d', i.rid, i.len){ids}"


def _pretty_ts(v: Any) -> Optional[datetime]:
    """Epoch / ISO text, or the RFC 1123 text Cody uses as a chat id ("Fri, 12 Dec 2026 10:00:00 GMT")."""
    t = _when(v)
    if t is not None or not isinstance(v, str):
        return t
    try:
        d = parsedate_to_datetime(v)
    except (TypeError, ValueError, IndexError):
        return None
    return d.replace(tzinfo=None) - (d.utcoffset() or timedelta(0)) if d.tzinfo else d


# ─── Sourcegraph Cody (globalState of sourcegraph.cody-ai: "cody-local-chatHistory-v2") ─────────────────────
# {"<endpoint>-<username>": {"chat": {"<chat id = RFC 1123 time>": {id, chatTitle, lastInteractionTimestamp,
#   interactions: [{humanMessage: {text, model, intent, content}, assistantMessage: {text, model, error, content}}]}}}}
# content parts: {type: tool_call, tool_call: {id, name, arguments}} (assistant) / {type: tool_result,
# tool_result: {id, content}} (the next human message). Source: sourcegraph/cody-public-snapshot
# vscode/src/services/LocalStorageProvider.ts, lib/shared/src/chat/transcript.

_CODY_FROM = f"""
FROM {_items("key = 'sourcegraph.cody-ai' COLLATE NOCASE")},
  json_each(i.v, '$."cody-local-chatHistory-v2"') a, json_each({_obj('a')}, '$.chat') c,
  json_each({_obj('c')}, '$.interactions') x"""
_CODY_Q = f"""
SELECT 'cody' AS app, {_cur('a', 'c', 'x')} AS cur, a.key AS account, c.key AS chat, x.key AS n,
  json_extract(c.value, '$.chatTitle') AS title,
  json_extract(x.value, '$.humanMessage.text') AS prompt, json_extract(x.value, '$.humanMessage.model') AS asked_model,
  json_extract(x.value, '$.assistantMessage.text') AS reply, json_extract(x.value, '$.assistantMessage.model') AS model,
  json_extract(x.value, '$.assistantMessage.error.message') AS error
{_CODY_FROM} WHERE x.type = 'object'"""
_CODY_TOOL_Q = f"""
SELECT 'cody-tool' AS app, {_cur('a', 'c', 'x')} || '.' || w.who || '.' || printf('%012d', p.id) AS cur,
  a.key AS account, c.key AS chat, x.key AS n, w.who AS who, json_extract(p.value, '$.type') AS type,
  coalesce(json_extract(p.value, '$.tool_call.id'), json_extract(p.value, '$.tool_result.id')) AS tool_id,
  json_extract(p.value, '$.tool_call.name') AS tool, json_extract(p.value, '$.tool_call.arguments') AS args,
  json_extract(p.value, '$.tool_result.content') AS output
{_CODY_FROM}, (SELECT 'assistantMessage' AS who UNION ALL SELECT 'humanMessage') w,
  json_each({_obj('x')}, '$.' || w.who || '.content') p
WHERE x.type = 'object' AND p.type = 'object' AND json_extract(p.value, '$.type') IN ('tool_call', 'tool_result')"""


def _cody(r: _Recs, o: Dict[str, Any]) -> None:
    sk = _k("cody", o.get("account"), o.get("chat"))
    start, n = _pretty_ts(o.get("chat")), o.get("n")
    if start is None or not isinstance(n, int):
        return
    # shortcut: Cody stores no time per message, only the chat's start (its id): message n sits at start + n ms
    ts = start + timedelta(milliseconds=n)
    turn = _k(sk, n)
    if o.get("app") == "cody":
        r.title(sk, o.get("title"))
        r.turn(sk, ts, turn, o.get("prompt"), o.get("model") or o.get("asked_model"))
        if _s(o.get("reply")) or _s(o.get("error")):
            call = _k(turn, "a")
            r.chat(sk, ts, turn, call, model=o.get("model"), error=bool(_s(o.get("error"))))
            r.reply(sk, ts, turn, call, o.get("reply") or o.get("error"), call)   # a failed answer: its error
        return
    if not _s(o.get("tool_id")):
        return
    tid = _k(sk, "t", o["tool_id"])
    if o.get("type") == "tool_call" and o.get("who") == "assistantMessage":
        args = o.get("args")
        parsed = _j(args) if isinstance(args, str) else None
        r.tool(sk, ts, turn, tid, o.get("tool"), parsed if parsed is not None else args, parent=_k(turn, "a"))
    elif o.get("type") == "tool_result" and n > 0:      # the result rides on the next human message
        r.tool_end(sk, ts, _k(sk, n - 1), tid, output=o.get("output") or "")


# ─── Tabnine Chat (globalState of TabNine.tabnine-vscode: "CHAT_CONVERSATIONS") ─────────────────────────────
# {"conversations": {"<id>": {id, messages: [{text, isBot, timestamp}]}}}, no name (the list shows the first
# message). Source: codota/tabnine-vscode
# src/tabnineChatWidget/ChatApi.ts (update_chat_conversation / get_chat_state).

_TABNINE_Q = f"""
SELECT 'tabnine' AS app, {_cur('c', 'm')} AS cur, c.key AS conv, m.key AS n,
  json_extract(m.value, '$.text') AS text, json_extract(m.value, '$.isBot') AS is_bot,
  json_extract(m.value, '$.timestamp') AS at
FROM {_items("key = 'TabNine.tabnine-vscode' COLLATE NOCASE")},
  json_each(i.v, '$.CHAT_CONVERSATIONS.conversations') c, json_each({_obj('c')}, '$.messages') m
WHERE m.type = 'object'"""


def _tabnine(r: _Recs, o: Dict[str, Any], turns: Dict[str, str]) -> None:
    conv, ts = _s(o.get("conv")), _when(o.get("at"))
    if not conv or ts is None:
        return
    sk = _k("tabnine", conv)
    mid = _k(sk, o.get("n"), o.get("at"))
    if o.get("is_bot"):
        r.chat(sk, ts, turns.get(sk), mid)
        r.reply(sk, ts, turns.get(sk), mid, o.get("text"), mid)
    else:
        turns[sk] = mid
        r.turn(sk, ts, mid, o.get("text"))


def parse_vscode_ext_chats(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    cody, tab, turns = _Recs("Cody"), _Recs("Tabnine Chat"), {}
    for o in lines:
        if str(o.get("app")).startswith("cody"):
            _cody(cody, o)
        elif o.get("app") == "tabnine":
            _tabnine(tab, o, turns)
    return sorted(cody.out() + tab.out(), key=lambda x: x.ts or datetime.min)     # names (no time) first


# ─── Trae, older IDE builds (state.vscdb ItemTable "memento/icube-ai-agent-storage[-<user>]",
# "memento/icube-ai-ng-chat-storage-<n>", "...icube-ai-chat-storage-<n>": {"list": [{sessionId, messages: [{role,
# content, timestamp, status}]}]}). Current builds keep chat in an encrypted database instead (see the top).
# Field names from community exporters (jishuzhan.net/article/1892487609255464962, Nwflower/dsh-chat-import); a
# session's "title" (its name in the list) from Nwflower/dsh-chat-import and jhlee0409/omnilogue - not every build.

_TRAE_KEYS = ("(key LIKE 'memento/icube-ai-agent-storage%' OR key LIKE '%icube-ai-ng-chat-storage%' "
              "OR key LIKE '%icube-ai-chat-storage%') AND key NOT LIKE '%input-history%'")
_TRAE_Q = f"""
SELECT {_cur('s', 'm')} AS cur, i.key AS store,
  coalesce(json_extract(s.value, '$.sessionId'), json_extract(s.value, '$.session_id'), json_extract(s.value, '$.id'))
    AS session,
  json_extract(s.value, '$.messages[0].timestamp') AS first_at, json_extract(s.value, '$.title') AS title,
  coalesce(json_extract(s.value, '$.modelName'), json_extract(s.value, '$.modelId')) AS session_model,
  m.key AS n, coalesce(json_extract(m.value, '$.id'), json_extract(m.value, '$.messageId')) AS id,
  json_extract(m.value, '$.role') AS role, json_extract(m.value, '$.content') AS content,
  json_extract(m.value, '$.timestamp') AS at, json_extract(m.value, '$.status') AS status,
  coalesce(json_extract(m.value, '$.modelName'), json_extract(m.value, '$.modelId')) AS model
FROM {_items(_TRAE_KEYS)},
  json_each(i.v, '$.list') s, json_each({_obj('s')}, '$.messages') m
WHERE s.type = 'object' AND m.type = 'object'"""


def _plain(v: Any) -> Optional[str]:
    """A text column that may hold JSON (an object picked by json_extract) as its text."""
    if isinstance(v, str) and v[:1] in "{[":
        t = _text(_j(v))
        return t or v
    return _s(v)


def parse_trae(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    r, turns = _Recs("Trae"), {}
    for o in lines:
        ts = _when(o.get("at"))
        sk = _s(o.get("session")) or (_k(o.get("store"), o.get("first_at")) if _when(o.get("first_at")) else None)
        if not sk or ts is None or o.get("status") == "deleted":
            continue
        r.title(sk, o.get("title"))
        mid = _k(sk, o.get("id") or f"{o.get('role')}:{o.get('at')}")
        model = next((m for m in (_s(o.get("model")), _s(o.get("session_model"))) if m and m[:1] not in "{["), None)
        role = str(o.get("role") or "").lower()
        if role in ("user", "human"):
            turns[sk] = mid
            r.turn(sk, ts, mid, _plain(o.get("content")), model)
        elif role in ("assistant", "ai", "bot", "agent"):
            r.chat(sk, ts, turns.get(sk), mid, model=model)
            r.reply(sk, ts, turns.get(sk), mid, _plain(o.get("content")), mid)
    return r.out()


# ─── Auggie CLI (~/.augment/sessions-v2/<cwd slug>/<session id>.jsonl: pi session format v3) ─────────────────
# {"type":"session", id, cwd, timestamp}; {"type":"session_info", name} (pi's /name, the latest wins);
# {"type":"custom_message", customType, content, display} (an extension's or hook's note sent to the model);
# {"type":"message", id, timestamp, message: {role: user | assistant |
# toolResult | bashExecution, ...}}; assistant content [text | thinking | toolCall {id, name, arguments}], model,
# provider, usage {input, output, cacheRead, cacheWrite}, stopReason, errorMessage. Sources: bordenet/spindle
# docs/agents/augment.md, badlogic/pi-mono packages/coding-agent/docs/session-format.md.

def parse_auggie(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    sk, out = _stem(path), []
    turn: Optional[str] = None
    for o in lines:
        ts = _at(o.get("timestamp"))
        if o.get("type") == "session_info":           # /name: the session's name in the resume list
            out += _title(sk, o.get("name"))
            continue
        if not sk or ts is None:
            continue
        if o.get("type") == "session":
            out += _meta(sk, ts, cwd=_s(o.get("cwd")))
            continue
        m, eid = _d(o.get("message")), str(o.get("id") or o.get("timestamp"))
        if o.get("type") == "custom_message":      # an extension's / hook's note put in the AI's context: no person's
            out += _say(sk, ts, turn, f"c:{eid}", "event", _text(o.get("content")))
            continue
        role = m.get("role") if o.get("type") == "message" else None
        if role == "user":
            turn = eid
            out.append(Rec("turn", sk, ts, turn, {"name": "Auggie CLI"}))
            out += _say(sk, ts, turn, f"u:{eid}", "prompt", _text(m.get("content")))
        elif role == "assistant":
            sid, u = _sid(f"a:{eid}"), _d(m.get("usage"))
            err = m.get("stopReason") == "error" or bool(_s(m.get("errorMessage")))
            out.append(_chat(sk, ts, turn, sid, model=_s(m.get("model")), provider=_s(m.get("provider")),
                             tokens_in=_int(u.get("input")), tokens_out=_int(u.get("output")),
                             cache_read=_int(u.get("cacheRead")), cache_write=_int(u.get("cacheWrite")),
                             status="error" if err else None))
            out += _say(sk, ts, turn, f"th:{eid}", "thinking", "\n\n".join(
                b["thinking"] for b in map(_d, _l(m.get("content"))) if b.get("type") == "thinking"
                and isinstance(b.get("thinking"), str)), sid)
            out += _say(sk, ts, turn, f"a:{eid}", "reply", _text(m.get("content")), sid)
            for b in _l(m.get("content")):
                if isinstance(b, dict) and b.get("type") == "toolCall" and _s(b.get("id")):
                    out += _tool(sk, ts, turn, _sid(b["id"]), b.get("name"), b.get("arguments"), parent=sid)
        elif role == "toolResult" and _s(m.get("toolCallId")):
            out += _result(sk, ts, turn, _sid(m["toolCallId"]), m.get("content"), m.get("isError") is True)
        elif role == "bashExecution":          # a shell command the person ran in the session (not a model call)
            bid, code = _sid(f"b:{eid}"), m.get("exitCode")
            out += _tool(sk, ts, turn, bid, "bash", {"command": m.get("command")})
            out += _result(sk, ts, turn, bid, m.get("output"), isinstance(code, int) and code != 0)
    return out


# ─── sources ─────────────────────────────────────────────────────────────────

_VS_APPS = ("{appdata}/Code", "{appdata}/Code - Insiders", "{appdata}/Code - OSS", "{appdata}/VSCodium",
            "~/.var/app/com.visualstudio.code/config/Code", "~/.var/app/com.vscodium.codium/config/VSCodium")
_TRAE_APPS = ("Trae", "Trae CN", "TRAE SOLO", "TRAE SOLO CN")
_GM, _CX = RF.SOURCES, USAGE_SOURCES["codex"]

SOURCES: Dict[str, Dict[str, Any]] = {
    "vscode-ext-chats": {
        "name": "Cody / Tabnine Chat (VS Code)", "format": "vscode-ext-chats", "kind": "sqlite",
        "globs": [g for d in _VS_APPS for g in (f"{d}/User/globalStorage/state.vscdb",
                                                f"{d}/User/profiles/*/globalStorage/state.vscdb")],
        "queries": [{"query": q, "cursor": "cur"} for q in (_CODY_Q, _CODY_TOOL_Q, _TABNINE_Q)]},
    "trae": {
        "name": "Trae", "format": "trae", "kind": "sqlite",
        "globs": [g for a in _TRAE_APPS for g in (f"{{appdata}}/{a}/User/globalStorage/state.vscdb",
                                                  f"{{appdata}}/{a}/User/workspaceStorage/*/state.vscdb")],
        "queries": [{"query": _TRAE_Q, "cursor": "cur"}]},
    "trae-cli": {
        **{k: _CX[k] for k in ("keep", "pick", "drop", "caps")},
        "name": "TRAE CLI", "format": "trae-cli", "kind": "jsonl",
        # session_index.jsonl: Codex's thread names, kept by TRAE CLI too (read by parse_codex)
        "globs": ["~/.trae/cli/sessions/*/*/*/*.jsonl", "~/.trae/cli/archived_sessions/*.jsonl",
                  "~/.trae/cli/session_index.jsonl"]},
    "tabnine-cli": {
        **_GM["gemini-cli"], "name": "Tabnine CLI", "format": "tabnine-cli",
        "globs": ["~/.tabnine/agent/tmp/*/chats/session-*.jsonl", "~/.tabnine/agent/tmp/*/chats/*/*.jsonl"]},
    "tabnine-cli-legacy": {
        **_GM["gemini-cli-legacy"], "name": "Tabnine CLI", "format": "tabnine-cli",
        "globs": ["~/.tabnine/agent/tmp/*/chats/session-*.json"]},
    "tabnine-agent": {
        "name": "Tabnine Agent", "format": "tabnine-agent", "kind": "sqlite",
        # shortcut: Tabnine documents only "~/.tabnine/opencode" (6.7.7); the database sits at most two folders down
        "globs": ["~/.tabnine/opencode/opencode*.db", "~/.tabnine/opencode/*/opencode*.db",
                  "~/.tabnine/opencode/*/opencode/opencode*.db"],
        "queries": _OPENCODE_QUERIES, "caps": _OPENCODE_CAPS},
    "auggie-cli": {
        "name": "Auggie CLI (Augment)", "format": "auggie-cli", "kind": "jsonl",
        "globs": ["~/.augment/sessions-v2/*/*.jsonl"],
        "keep": {"type": ["session", "message", "session_info", "custom_message"]},
        "drop": ["details", "message.details", "message.sections", "message.toolsAdded", "message.toolsRemoved",
                 "message.content.*.thinkingSignature",
                 "message.content.*.thoughtSignature", "message.content.*.data", "message.nestedCalls"],
        "caps": {"message.content.*.arguments": 8192, "message.output": 8192}},
}

PARSERS = {"vscode-ext-chats": parse_vscode_ext_chats, "trae": parse_trae, "trae-cli": _renamed(parse_codex, "TRAE CLI"),
           "tabnine-cli": _renamed(parse_gemini, "Tabnine CLI"), "tabnine-agent": _opencode("Tabnine Agent"),
           "auggie-cli": parse_auggie}

register(SOURCES, PARSERS)
