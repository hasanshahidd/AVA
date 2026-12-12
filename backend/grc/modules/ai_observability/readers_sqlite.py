"""AI usage read off AI programs that keep their history in SQLite (Ollama app, Cursor, OpenCode, Kilo Code, Goose,
Zed, Open WebUI, AnythingLLM, Amazon Q / Kiro CLI).

The collectors (agent and agentless) copy the program's database (+ -wal / -shm), run each query below read-only as
`SELECT * FROM (<query>) WHERE <cursor> > ? ORDER BY <cursor> LIMIT ?` and send every row as one "line" (BLOBs as
"base64:..."). A query that fails on an older schema is skipped, so each schema version has its own query; queries
that would read the same rows twice are guarded so only one of them returns rows. Every id below comes from the
program's own ids (or its stable timestamps), so a row sent again - after the program updated it - changes nothing
it already stored and adds what is new (a reply's tokens filled in after streaming)."""
from __future__ import annotations

import base64
import hashlib
import html
import json
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from .local_usage import Rec, _int, _json_text, _sid, _ts, register, tool_target

# ─── helpers ─────────────────────────────────────────────────────────────────

_EPOCH = datetime(1970, 1, 1)
_FRACTION = re.compile(r"(\.\d{6})\d+")


def _when(v: Any) -> Optional[datetime]:
    """Epoch seconds / milliseconds, or ISO / SQLite / Go time text, as naive UTC."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, str) and re.fullmatch(r"\d+(\.\d+)?", v.strip()):
        v = float(v)
    if isinstance(v, (int, float)):
        if v <= 0:
            return None
        try:
            return _EPOCH + timedelta(seconds=v / 1000 if v > 1e11 else v)
        except OverflowError:
            return None
    if isinstance(v, str):
        return _ts(_FRACTION.sub(r"\1", v.strip()))
    return None


def _j(v: Any) -> Any:
    """A JSON column's value (text, or "base64:" bytes) parsed; other values as they are."""
    if isinstance(v, str) and v.startswith("base64:"):
        v = _blob(v)
    if isinstance(v, (bytes, bytearray)):
        v = bytes(v).decode("utf-8", "replace")
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return None
    return v


def _blob(v: Any) -> Optional[bytes]:
    if isinstance(v, (bytes, bytearray, memoryview)):
        return bytes(v)
    if isinstance(v, str):
        if v.startswith("base64:"):
            try:
                return base64.b64decode(v[7:])
            except ValueError:
                return None
        return v.encode("utf-8")
    return None


def _k(*parts: Any) -> str:
    """A stable id (turn key / step id / line id) from the program's own ids, at most 32 characters."""
    return _sid(":".join(str(p) for p in parts))


def _d(v: Any) -> Dict[str, Any]:
    return v if isinstance(v, dict) else {}


def _l(v: Any) -> List[Any]:
    return v if isinstance(v, list) else []


def _s(v: Any) -> Optional[str]:
    return v if isinstance(v, str) and v else None


def _text(v: Any) -> str:
    """Text out of the shapes tool results come in: a string, [{"text"}], [{"Text": ...}], {"type":"text","text"}."""
    if isinstance(v, str):
        return v
    if isinstance(v, list):
        return "\n\n".join(t for t in (_text(x) for x in v) if t)
    if isinstance(v, dict):
        for k in ("text", "Text", "output", "content"):
            if k in v:
                return _text(v[k])
        return _json_text(v) if "Json" not in v else _json_text(v["Json"])
    return "" if v is None else _json_text(v)


class _Recs(list):
    """Records of one chunk, sorted by time at the end (rows come in cursor order, not conversation order)."""

    def __init__(self, name: str):
        super().__init__()
        self.name = name

    def meta(self, sk: str, ts: Optional[datetime], **kw: Any) -> None:
        d = {k: v for k, v in kw.items() if isinstance(v, str) and v}
        if d:
            self.append(Rec("session", sk, ts, data=d))

    def title(self, sk: str, name: Any, *unnamed: str) -> None:
        """The chat's name as the program's list shows it; a placeholder (`unnamed`, "") is no name."""
        if isinstance(name, str) and name.strip() and name.strip() not in unnamed:
            self.append(Rec("session", sk, None, data={"title": name.strip()}))

    def turn(self, sk: str, ts: Optional[datetime], key: str, text: Any = None, model: Any = None,
             line: Optional[str] = None) -> None:
        self.append(Rec("turn", sk, ts, key, {"name": self.name, "model": _s(model)}))
        if isinstance(text, str) and text.strip():
            self.append(Rec("text", sk, ts, key, {"line": line or key, "role": "prompt", "text": text}))

    def reply(self, sk: str, ts: Optional[datetime], turn: Optional[str], line: str, text: Any,
              span_id: Optional[str] = None) -> None:
        if isinstance(text, str) and text.strip():
            self.append(Rec("text", sk, ts, turn, {"line": line, "role": "reply", "text": text, "span_id": span_id}))

    def chat(self, sk: str, ts: Optional[datetime], turn: Optional[str], span_id: str, start: Optional[datetime] = None,
             model: Any = None, provider: Any = None, error: bool = False, **tokens: Any) -> None:
        self.append(Rec("span", sk, ts, turn, {
            "span_id": span_id, "kind": "chat", "name": "model call", "start": start if start and ts and start <= ts else None,
            "end": ts, "model": _s(model), "provider": _s(provider), "status": "error" if error else None,
            **{k: _int(v) for k, v in tokens.items()}}))

    def tool(self, sk: str, ts: Optional[datetime], turn: Optional[str], span_id: str, name: Any, args: Any,
             parent: Optional[str] = None, start: Optional[datetime] = None, error: bool = False, output: Any = None) -> None:
        name = str(name or "tool")[:200]
        st = start if start and ts and start <= ts else ts
        self.append(Rec("span", sk, st, turn, {
            "span_id": span_id, "parent_span_id": parent, "kind": "execute_tool", "name": name, "tool_name": name,
            "start": st, "end": ts, "target": tool_target(name, args), "status": "error" if error else None}))
        if args not in (None, "", {}):
            self.append(Rec("text", sk, st, turn, {"line": span_id, "role": "tool_input", "text": _json_text(args),
                                                   "span_id": span_id}))
        if output is not None:
            self.tool_end(sk, ts, turn, span_id, error, output)

    def tool_end(self, sk: str, ts: Optional[datetime], turn: Optional[str], span_id: str, error: bool = False,
                 output: Any = None) -> None:
        self.append(Rec("span", sk, ts, turn, {"span_id": span_id, "end": ts, "status": "error" if error else None}))
        out = _text(output)
        if out.strip():
            self.append(Rec("text", sk, ts, turn, {"line": span_id, "role": "tool_output", "text": out, "span_id": span_id}))

    def out(self) -> List[Rec]:
        """Timeless session records (names, kept for the session however it is found) first, then by time."""
        return [r for r in self if r.ts is None and r.kind == "session"] + \
            sorted((r for r in self if r.ts is not None), key=lambda r: r.ts)


def _ms_sql(col: str) -> str:
    """SQL: a date column as integer epoch ms, whether stored as a number or as text (and never as a bare DATETIME
    column, which the agent's Go driver would turn into a time value)."""
    return (f"(CASE WHEN typeof({col}) IN ('integer', 'real') THEN CAST({col} AS INTEGER) "
            f"ELSE CAST((julianday({col}) - 2440587.5) * 86400000 AS INTEGER) END)")


def _missing(table: str, column: str) -> str:
    return f"NOT EXISTS (SELECT 1 FROM pragma_table_info('{table}') WHERE name = '{column}')"


# ─── Ollama desktop app (db.sqlite: chats / messages / tool_calls) ────────────────────────────────────────
# Saving a chat deletes and re-inserts its messages (new ids, same created_at), so ids come from created_at.

_OLLAMA_Q = f"""
SELECT m.chat_id, m.role, m.content, m.model_name,
  CAST(m.created_at AS TEXT) AS created_at, CAST(m.updated_at AS TEXT) AS updated_at,
  CAST(m.thinking_time_start AS TEXT) AS thinking_start, CAST(m.thinking_time_end AS TEXT) AS thinking_end,
  (SELECT CAST(u.created_at AS TEXT) FROM messages u WHERE u.chat_id = m.chat_id AND u.role = 'user' AND u.id <= m.id
   ORDER BY u.id DESC LIMIT 1) AS turn_at,
  (SELECT json_group_array(json_object('name', t.function_name, 'args', t.function_arguments,
                                       'result', t.function_result)) FROM tool_calls t WHERE t.message_id = m.id) AS tools,
  (SELECT c.title FROM chats c WHERE c.id = m.chat_id) AS title,
  {_ms_sql('m.updated_at')} * 1000 + m.id % 1000 AS cur
FROM messages m"""


def parse_ollama(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    r = _Recs("Ollama")
    for o in lines:
        sk, created = _s(o.get("chat_id")), _s(o.get("created_at"))
        ts = _when(created)
        if not sk or ts is None:
            continue
        end = _when(o.get("updated_at")) or ts
        r.title(sk, o.get("title"))                  # '' until the app names the chat
        turn = _k(sk, o["turn_at"]) if _s(o.get("turn_at")) else None
        if o.get("role") == "user":
            r.turn(sk, ts, _k(sk, created), o.get("content"), o.get("model_name"))
        elif o.get("role") == "assistant":
            mid = _k(sk, "a", created)
            start = _when(o.get("thinking_start")) or _when(o.get("turn_at"))
            r.chat(sk, end, turn, mid, start=start, model=o.get("model_name"), provider="ollama")
            r.reply(sk, end, turn, mid, o.get("content"), mid)
            for i, t in enumerate(_l(_j(o.get("tools")))):
                t = _d(t)
                r.tool(sk, end, turn, _k(mid, "t", i), t.get("name"), _j(t.get("args")), parent=mid,
                       output=_j(t.get("result")) if t.get("result") is not None else None)
    return r.out()


# ─── Cursor (globalStorage/state.vscdb: cursorDiskKV composerData:* / bubbleId:*; ItemTable old chat panel) ──
# Values are JSON (declared BLOB). The table replaces a row on write (new rowid), so rowid also catches updates.

# name: the composer's name pulled out in SQL, so it survives a value cut at the string cap
_CURSOR_KV_Q = """
SELECT rowid AS rid, key, CAST(value AS TEXT) AS value,
  CASE WHEN key >= 'composerData:' AND json_valid(CAST(value AS TEXT)) THEN json_extract(CAST(value AS TEXT), '$.name')
  END AS name FROM cursorDiskKV
WHERE (key >= 'bubbleId:' AND key < 'bubbleId' || char(59)) OR (key >= 'composerData:' AND key < 'composerData' || char(59))"""
_CURSOR_ITEM_Q = """
SELECT rowid AS rid, key, CAST(value AS TEXT) AS value FROM ItemTable
WHERE key = 'workbench.panel.aichat.view.aichat.chatdata'"""


def _epoch_ms(v: Any) -> Optional[datetime]:
    """Cursor timing values: epoch ms only (clientStartTime can be a relative counter)."""
    return _when(v) if isinstance(v, (int, float)) and v > 1e12 else None


def _cursor_bubble(r: _Recs, cid: str, b: Dict[str, Any], fallback: Optional[datetime]) -> None:
    bid = _s(b.get("bubbleId")) or _s(b.get("id"))
    if not bid:
        return
    ti = _d(b.get("timingInfo"))
    ts = (_when(b.get("createdAt")) or _epoch_ms(ti.get("clientRpcSendTime")) or _epoch_ms(ti.get("clientSettleTime"))
          or _epoch_ms(ti.get("clientEndTime")) or fallback)
    if ts is None:
        return
    if b.get("type") == 1:
        r.turn(cid, ts, _k(cid, bid), b.get("text"), line=_k(bid))
        return
    if b.get("type") != 2:
        return
    end = _epoch_ms(ti.get("clientEndTime")) or ts
    tc = _d(b.get("tokenCount"))
    text = b.get("text") if not b.get("isThought") else None
    call = _k(cid, b.get("modelCallId") or bid)
    if (isinstance(text, str) and text.strip()) or _int(tc.get("inputTokens")) or _int(tc.get("outputTokens")):
        r.chat(cid, end, None, call, start=_epoch_ms(ti.get("clientStartTime")) or ts,
               model=_d(b.get("modelInfo")).get("modelName"), tokens_in=tc.get("inputTokens"),
               tokens_out=tc.get("outputTokens"), error=bool(b.get("errorDetails")))
        r.reply(cid, end, None, _k(bid), text, call)
    tf = _d(b.get("toolFormerData"))
    name = _s(tf.get("name")) or (str(tf["tool"]) if tf.get("tool") is not None else None)
    if name:
        args = _j(tf.get("rawArgs")) if isinstance(tf.get("rawArgs"), str) else tf.get("rawArgs")
        if args is None:
            args = _j(tf.get("params")) if isinstance(tf.get("params"), str) else tf.get("params")
        res = tf.get("result")
        r.tool(cid, end, None, _k(cid, "t", tf.get("toolCallId") or bid), name, args, start=ts,
               error=tf.get("status") == "error" or bool(tf.get("error")),
               output=(_j(res) if isinstance(res, str) else res) if res is not None else None)


def parse_cursor(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    r = _Recs("Cursor")
    for o in lines:
        key, v = str(o.get("key") or ""), _j(o.get("value"))
        if key.startswith("bubbleId:") and isinstance(v, dict):
            parts = key.split(":")
            if len(parts) >= 3:
                _cursor_bubble(r, parts[1], v, None)
        elif key.startswith("composerData:"):
            v = v if isinstance(v, dict) else {}
            cid = _s(v.get("composerId")) or key.split(":", 1)[1]
            r.title(cid, o.get("name") or v.get("name"))
            created = _when(v.get("createdAt"))
            ws = _d(_d(v.get("workspaceIdentifier")).get("uri")).get("fsPath")
            r.meta(cid, created, cwd=ws)
            # older composers keep their messages inline: a message without its own time sits at the composer's
            # creation (+1 ms each, in order), which never changes when the composer is written again
            for i, b in enumerate(_l(v.get("conversation"))):
                if isinstance(b, dict):
                    _cursor_bubble(r, cid, b, created + timedelta(milliseconds=i) if created else None)
        elif key == "workbench.panel.aichat.view.aichat.chatdata" and isinstance(v, dict):
            for tab in _l(v.get("tabs")):
                tab = _d(tab)
                sk, last = _s(tab.get("tabId")), _when(tab.get("lastSendTime"))
                if not sk:
                    continue
                r.title(sk, tab.get("chatTitle"))
                turn = None
                for i, b in enumerate(_l(tab.get("bubbles"))):
                    b = _d(b)
                    ts = _when(b.get("timestamp")) or (last - timedelta(milliseconds=len(tab["bubbles"]) - i) if last else None)
                    bid = _k(sk, b.get("id") or i)
                    if b.get("type") == "user":
                        turn = bid
                        r.turn(sk, ts, turn, b.get("text"))
                    elif b.get("type") == "ai":
                        r.chat(sk, ts, turn, bid, model=b.get("modelType"))
                        r.reply(sk, ts, turn, bid, b.get("text"), bid)
    return r.out()


# ─── OpenCode / Kilo Code (drizzle: v1 session/message/part; OpenCode 2.x session_v2/session_message/session_part) ──
# OpenCode 2.x copies every v1 session into session_v2 (same ids) and leaves the v1 rows: v1 is read only while
# there is no session_v2. Times are epoch ms; ids are columns (not in data).

_OC_NO_V2 = "NOT EXISTS (SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'session_v2')"
_OC_V1_MSG = f"""
SELECT 'm1' AS row, m.id, m.session_id, m.time_created, m.data, s.directory, s.version, s.title,
  m.time_updated * 1000 + m.rowid % 1000 AS cur
FROM message m LEFT JOIN session s ON s.id = m.session_id WHERE {_OC_NO_V2}"""
_OC_V1_PART = f"""
SELECT 'p1' AS row, p.id, p.message_id, p.session_id, p.time_created, p.data, m.time_created AS msg_created,
  json_extract(m.data, '$.role') AS role, json_extract(m.data, '$.parentID') AS parent,
  p.time_updated * 1000 + p.rowid % 1000 AS cur
FROM part p JOIN message m ON m.id = p.message_id WHERE {_OC_NO_V2}"""
_OC_V2_MSG = """
SELECT 'm2' AS row, m.id, m.session_id, m.type, m.time_created, m.data, s.directory, s.version, s.title,
  m.time_updated * 1000 + m.rowid % 1000 AS cur
FROM session_message m JOIN session_v2 s ON s.id = m.session_id"""
_OC_V2_PART = """
SELECT 'p2' AS row, p.message_id, p.session_id, p.ordinal, p.call_id, p.time_created, p.data, m.type AS role,
  p.time_updated * 1000 + p.rowid % 1000 AS cur
FROM session_part p JOIN session_message m ON m.id = p.message_id"""


# the name OpenCode gives a session until it is titled (session-title-fallback.ts)
_OC_UNTITLED = re.compile(r"^(New session|Child session) - \d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")


def _oc_tokens(t: Any) -> Dict[str, Any]:
    t, c = _d(t), _d(_d(t).get("cache"))
    return {"tokens_in": t.get("input"), "tokens_out": _int(t.get("output")) + _int(t.get("reasoning")),
            "cache_read": c.get("read"), "cache_write": c.get("write")}


def _oc_v1_tool(r: _Recs, sk: str, turn: Optional[str], parent: str, p: Dict[str, Any], ts: datetime) -> None:
    st = _d(p.get("state"))
    tm = _d(st.get("time"))
    status = st.get("status")
    end = _when(tm.get("end")) or ts
    r.tool(sk, end, turn, _k(sk, "t", p.get("callID")), p.get("tool"), st.get("input"), parent=parent,
           start=_when(tm.get("start")), error=status == "error",
           output=st.get("output") if status == "completed" else st.get("error") if status == "error" else None)


def _oc_v2_item(r: _Recs, sk: str, mid: str, line: str, c: Dict[str, Any], ts: datetime) -> None:
    if c.get("type") == "text":
        r.reply(sk, ts, None, line, c.get("text"), mid)
    elif c.get("type") == "tool" and c.get("id"):
        st, tm = _d(c.get("state")), _d(c.get("time"))
        status = st.get("status")
        r.tool(sk, _when(tm.get("completed")) or ts, None, _k(sk, "t", c["id"]), c.get("name"), st.get("input"),
               parent=mid, start=_when(tm.get("created")), error=status == "error",
               output=st.get("content") if status == "completed" else st.get("error") if status == "error" else None)


def _opencode(name: str):
    def parse(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
        r = _Recs(name)
        for o in lines:
            sk, d, row = _s(o.get("session_id")), _d(_j(o.get("data"))), o.get("row")
            ts = _when(o.get("time_created"))
            if not sk or ts is None:
                continue
            r.meta(sk, ts, cwd=o.get("directory"), version=o.get("version"))
            if isinstance(o.get("title"), str) and not _OC_UNTITLED.match(o["title"]):
                r.title(sk, o["title"])
            if row == "m1" and d.get("role") == "user":
                r.turn(sk, _when(_d(d.get("time")).get("created")) or ts, _k(sk, o.get("id")),
                       model=_d(d.get("model")).get("modelID"))
            elif row == "m1" and d.get("role") == "assistant":
                tm, err = _d(d.get("time")), _d(d.get("error"))
                r.meta(sk, ts, cwd=_d(d.get("path")).get("cwd"))
                r.chat(sk, _when(tm.get("completed")) or ts, _k(sk, d.get("parentID")), _k(sk, o.get("id")),
                       start=_when(tm.get("created")), model=d.get("modelID"), provider=d.get("providerID"),
                       error=bool(err) and err.get("name") != "MessageAbortedError", **_oc_tokens(d.get("tokens")))
            elif row == "p1":
                turn = _k(sk, o.get("message_id")) if o.get("role") == "user" else _k(sk, o.get("parent"))
                if d.get("type") == "text" and not d.get("synthetic") and not d.get("ignored"):
                    if o.get("role") == "user":
                        r.turn(sk, _when(o.get("msg_created")) or ts, turn, d.get("text"), line=_k(o.get("id")))
                    else:
                        r.reply(sk, ts, turn, _k(o.get("id")), d.get("text"), _k(sk, o.get("message_id")))
                elif d.get("type") == "tool" and d.get("callID"):
                    _oc_v1_tool(r, sk, turn, _k(sk, o.get("message_id")), d, ts)
            elif row == "m2" and o.get("type") == "user":
                r.turn(sk, _when(_d(d.get("time")).get("created")) or ts, _k(sk, o.get("id")), d.get("text"))
            elif row == "m2" and o.get("type") == "assistant":
                tm, mid, model = _d(d.get("time")), _k(sk, o.get("id")), _d(d.get("model"))
                end = _when(tm.get("completed")) or ts
                r.chat(sk, end, None, mid, start=_when(tm.get("created")), model=model.get("id"),
                       provider=model.get("providerID"), error=bool(d.get("error")), **_oc_tokens(d.get("tokens")))
                for i, c in enumerate(_l(d.get("content"))):
                    _oc_v2_item(r, sk, mid, _k(mid, i), _d(c), end)
            elif row == "p2" and o.get("role") == "assistant":
                mid = _k(sk, o.get("message_id"))
                _oc_v2_item(r, sk, mid, _k(mid, "p", o.get("ordinal")), d, ts)
        return r.out()
    return parse


_OPENCODE_QUERIES = [{"query": q, "cursor": "cur"} for q in (_OC_V2_MSG, _OC_V2_PART, _OC_V1_MSG, _OC_V1_PART)]


# ─── Goose (sessions.db: sessions / messages; content_json = [{"type": text|toolRequest|toolResponse|...}]) ──
# messages.message_id (schema 7+) is the message's own id, kept when Goose rewrites a conversation (new row ids).

# name (schema 4+) wins over description, as in Goose's own session list; schema 7+ (message_id) always has name
_GOOSE_Q = """
SELECT m.id AS rid, m.message_id, m.session_id, m.role, m.content_json, m.created_timestamp, m.metadata_json,
  s.working_dir, s.provider_name, s.model_config_json, COALESCE(NULLIF(s.name, ''), s.description) AS title
FROM messages m JOIN sessions s ON s.id = m.session_id"""
_GOOSE_OLD_Q = f"""
SELECT m.id AS rid, NULL AS message_id, m.session_id, m.role, m.content_json, m.created_timestamp,
  NULL AS metadata_json, s.working_dir, NULL AS provider_name, NULL AS model_config_json, s.description AS title
FROM messages m JOIN sessions s ON s.id = m.session_id WHERE {_missing('messages', 'message_id')}"""


_GOOSE_UNTITLED = ("New Chat", "CLI Session", "ACP Session")     # names a new session has until Goose names it


def parse_goose(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    r = _Recs("Goose")
    for o in lines:
        sk, ts = _s(o.get("session_id")), _when(o.get("created_timestamp"))
        if not sk or ts is None:
            continue
        raw = o.get("content_json") if isinstance(o.get("content_json"), str) else ""
        blocks = [_d(b) for b in _l(_j(raw))]
        meta = _d(_j(o.get("metadata_json")))
        mid = _k(sk, o.get("message_id") or f"{o.get('created_timestamp')}:{o.get('role')}:"
                                            f"{hashlib.sha1(raw.encode()).hexdigest()}")
        r.meta(sk, ts, cwd=o.get("working_dir"))
        r.title(sk, o.get("title"), *_GOOSE_UNTITLED)
        if o.get("role") == "user":
            for b in blocks:
                if b.get("type") == "toolResponse" and b.get("id"):
                    res = _d(b.get("toolResult"))
                    val = _d(res.get("value"))
                    r.tool_end(sk, ts, None, _k(sk, "t", b["id"]), res.get("status") == "error" or bool(val.get("isError")),
                               val.get("content") if res.get("status") != "error" else res.get("error"))
            text = "\n\n".join(b["text"] for b in blocks if b.get("type") == "text" and isinstance(b.get("text"), str))
            if text.strip() and meta.get("userVisible") is not False:
                r.turn(sk, ts, mid, text)
        elif o.get("role") == "assistant":
            inf, use = _d(meta.get("inference")), _d(meta.get("usage"))
            cfg = _d(_j(o.get("model_config_json")))
            el = _int(use.get("elapsedMs"))
            if use or any(b.get("type") in ("text", "toolRequest") for b in blocks):
                r.chat(sk, ts, None, mid, start=ts - timedelta(milliseconds=el) if el else None,
                       model=inf.get("resolvedModel") or inf.get("requestedModel") or cfg.get("model_name"),
                       provider=inf.get("provider") or o.get("provider_name"),
                       tokens_in=use.get("inputTokens"), tokens_out=use.get("outputTokens"),
                       cache_read=use.get("cacheReadTokens"), cache_write=use.get("cacheWriteTokens"))
            for i, b in enumerate(blocks):
                if b.get("type") == "text":
                    r.reply(sk, ts, None, _k(mid, i), b.get("text"), mid)
                elif b.get("type") == "toolRequest" and b.get("id"):
                    call = _d(b.get("toolCall"))
                    val = _d(call.get("value"))
                    r.tool(sk, ts, None, _k(sk, "t", b["id"]), val.get("name"), val.get("arguments"), parent=mid,
                           error=call.get("status") == "error")
    return r.out()


# ─── Zed (threads/threads.db: one row per thread, the whole thread as zstd- or plain JSON) ──────────────────
# Zed keeps no per-message times: every message sits at the thread's creation time (+1 ms each, in order), which
# never changes when the thread is written again; the latest activity is the thread's updated_at.

# summary: the thread's name in Zed's history list (every schema has it)
_ZED_Q = """
SELECT id, summary, CAST(updated_at AS TEXT) AS updated_at, CAST(created_at AS TEXT) AS created_at, data_type, data
FROM threads"""
_ZED_OLD_Q = f"""
SELECT id, summary, CAST(updated_at AS TEXT) AS updated_at, NULL AS created_at, data_type, data FROM threads
WHERE {_missing('threads', 'created_at')}"""


def _zstd(b: bytes) -> Optional[bytes]:
    import io

    import zstandard
    try:
        with zstandard.ZstdDecompressor().stream_reader(io.BytesIO(b)) as f:   # the frame may not record its size
            return f.read()
    except zstandard.ZstdError:
        return None


def _zed_input(v: Any) -> Any:
    return v["value"] if isinstance(v, dict) and set(v) == {"type", "value"} else v


def _zed_v3(r: _Recs, sk: str, t: Dict[str, Any], at, model: Optional[str], provider: Optional[str]) -> None:
    usage, turn = _d(t.get("request_token_usage")), None
    for i, m in enumerate(_l(t.get("messages"))):
        ts = at(i)
        if isinstance(m, dict) and "User" in m:
            u = _d(m["User"])
            turn = _k(sk, u.get("id"))
            text = "\n\n".join(c["Text"] for c in _l(u.get("content")) if isinstance(c, dict) and isinstance(c.get("Text"), str))
            r.turn(sk, ts, turn, text, model)
            tu = _d(usage.get(str(u.get("id"))))
            r.chat(sk, ts, turn, _k(turn, "llm"), start=ts, model=model, provider=provider,
                   tokens_in=tu.get("input_tokens"), tokens_out=tu.get("output_tokens"),
                   cache_read=tu.get("cache_read_input_tokens"), cache_write=tu.get("cache_creation_input_tokens"))
        elif isinstance(m, dict) and "Agent" in m:
            a = _d(m["Agent"])
            results = _d(a.get("tool_results"))
            for j, c in enumerate(_l(a.get("content"))):
                c = _d(c)
                if isinstance(c.get("Text"), str):
                    r.reply(sk, ts, turn, _k(sk, i, j), c["Text"], _k(turn, "llm") if turn else None)
                elif isinstance(c.get("ToolUse"), dict):
                    u = c["ToolUse"]
                    res = results.get(u.get("id"))
                    r.tool(sk, ts, turn, _k(sk, "t", u.get("id")), u.get("name"), _zed_input(u.get("input")),
                           parent=_k(turn, "llm") if turn else None, error=bool(_d(res).get("is_error")),
                           output=_d(res).get("content") if res is not None else None)


def _zed_legacy(r: _Recs, sk: str, t: Dict[str, Any], at, model: Optional[str], provider: Optional[str]) -> None:
    msgs = [_d(m) for m in _l(t.get("messages"))]
    usage = _l(t.get("request_token_usage"))
    results = {x.get("tool_use_id"): x for m in msgs for x in (_d(y) for y in _l(m.get("tool_results")))}
    turn = None
    for i, m in enumerate(msgs):
        ts = at(i)
        text = m.get("text") if isinstance(m.get("text"), str) else "\n\n".join(
            s["text"] for s in (_d(x) for x in _l(m.get("segments"))) if s.get("type") == "text" and isinstance(s.get("text"), str))
        if m.get("role") == "user":
            turn = _k(sk, m.get("id"))
            r.turn(sk, ts, turn, text, model)
        elif m.get("role") == "assistant":
            span = _k(sk, "llm", m.get("id"))
            tu = _d(usage[i]) if i < len(usage) else {}
            r.chat(sk, ts, turn, span, start=ts, model=model, provider=provider,
                   tokens_in=tu.get("input_tokens"), tokens_out=tu.get("output_tokens"),
                   cache_read=tu.get("cache_read_input_tokens"), cache_write=tu.get("cache_creation_input_tokens"))
            r.reply(sk, ts, turn, span, text, span)
            for u in (_d(x) for x in _l(m.get("tool_uses"))):
                res = results.get(u.get("id"))
                r.tool(sk, ts, turn, _k(sk, "t", u.get("id")), u.get("name"), u.get("input"), parent=span,
                       error=bool(_d(res).get("is_error")), output=_d(res).get("content") if res is not None else None)


def parse_zed(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    r = _Recs("Zed")
    for o in lines:
        sk, updated = _s(o.get("id")), _when(o.get("updated_at"))
        raw = _blob(o.get("data"))
        if not sk or updated is None or raw is None:
            continue
        if o.get("data_type") == "zstd":
            raw = _zstd(raw)
        t = _d(_j(raw))
        if not t:
            continue
        created = min(_when(o.get("created_at")) or updated, updated)
        snap = _d((_l(_d(t.get("initial_project_snapshot")).get("worktree_snapshots")) or [None])[0])
        r.meta(sk, updated, cwd=snap.get("worktree_path"), branch=_d(snap.get("git_state")).get("current_branch"))
        r.title(sk, o.get("summary") or t.get("title") or t.get("summary"), "New Thread")
        mdl = _d(t.get("model"))
        (_zed_v3 if t.get("version") == "0.3.0" else _zed_legacy)(
            r, sk, t, lambda i: created + timedelta(milliseconds=i), _s(mdl.get("model")), _s(mdl.get("provider")))
    return r.out()


# ─── Open WebUI (webui.db: chat.chat JSON history before 0.13.5; chat_message rows from 0.8.0) ──────────────
# Both forms carry the same message ids, so a chat stored in both is read once. Times are epoch seconds.

_OWUI_CHAT_Q = "SELECT 'chat' AS row, id, title, chat, updated_at FROM chat"
_OWUI_MSG_Q = """
SELECT 'msg' AS row, id, chat_id, role, parent_id, content, output, model_id, usage, error, created_at, updated_at
FROM chat_message"""
_DETAILS = re.compile(r"<details\b([^>]*)>.*?</details>", re.S)
_ATTR = re.compile(r'(\w+)="([^"]*)"')


def _owui_usage(u: Any) -> Dict[str, Any]:
    u = _d(u)
    first = lambda *ks: next((u[k] for k in ks if _int(u.get(k))), None)  # noqa: E731
    return {"tokens_in": first("input_tokens", "prompt_tokens", "prompt_eval_count"),
            "tokens_out": first("output_tokens", "completion_tokens", "eval_count", "predicted_n")}


def _owui_message(r: _Recs, cid: str, m: Dict[str, Any]) -> None:
    mid, ts = _s(m.get("id")), _when(m.get("timestamp"))
    if not mid or ts is None:
        return
    content = m.get("content") if isinstance(m.get("content"), str) else _text(m.get("content"))
    if m.get("role") == "user":
        r.turn(cid, ts, _k(cid, mid), content, (_l(m.get("models")) or [None])[0], line=_k(mid))
        return
    if m.get("role") != "assistant":
        return
    turn, span = (_k(cid, m["parentId"]) if _s(m.get("parentId")) else None), _k(mid)
    r.chat(cid, ts, turn, span, model=m.get("model"), error=bool(m.get("error")),
           **_owui_usage(m.get("usage") or m.get("info")))
    r.reply(cid, ts, turn, span, _DETAILS.sub("", content or "").strip(), span)
    for d in _DETAILS.finditer(content or ""):            # tool calls written into the reply (before "output")
        a = {k: html.unescape(v) for k, v in _ATTR.findall(d.group(1))}
        if a.get("type") == "tool_calls" and a.get("id"):
            r.tool(cid, ts, turn, _k("t", a["id"]), a.get("name"), _j(a.get("arguments")), parent=span,
                   output=_j(a["result"]) if "result" in a else None)
    for it in (_d(x) for x in _l(m.get("output"))):
        if it.get("type") == "function_call" and it.get("call_id"):
            r.tool(cid, ts, turn, _k("t", it["call_id"]), it.get("name"), _j(it.get("arguments")), parent=span,
                   error=it.get("status") == "failed")
        elif it.get("type") == "function_call_output" and it.get("call_id"):
            r.tool_end(cid, ts, turn, _k("t", it["call_id"]), it.get("status") == "failed", it.get("output"))


def parse_open_webui(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    r = _Recs("Open WebUI")
    for o in lines:
        if o.get("row") == "chat":
            r.title(str(o.get("id")), o.get("title"), "New Chat")
            c = _j(o.get("chat"))
            c = _j(c) if isinstance(c, str) else _d(c)      # very old rows: JSON text inside the JSON column
            for m in _d(_d(_d(c).get("history")).get("messages")).values():
                _owui_message(r, str(o.get("id")), _d(m))
        elif o.get("row") == "msg" and _s(o.get("chat_id")):
            cid = o["chat_id"]
            mid = str(o.get("id") or "")
            _owui_message(r, cid, {"id": mid[len(cid) + 1:] if mid.startswith(cid + "-") else mid, "role": o.get("role"),
                                   "parentId": o.get("parent_id"), "content": _j(o.get("content")),
                                   "output": _j(o.get("output")), "model": o.get("model_id"), "usage": _j(o.get("usage")),
                                   "error": _j(o.get("error")), "timestamp": o.get("created_at")})
    return r.out()


# ─── AnythingLLM (anythingllm.db: workspace_chats = one prompt + its reply per row) ──────────────────────────
# Prisma stores DateTime as epoch ms (older rows: SQL text); reply JSON carries metrics {prompt_tokens, ...}.

_ALLM_COLS = f"""c.id, c.workspaceId AS workspace_id, c.prompt, c.response,
  {_ms_sql('c.createdAt')} AS created_ms, {_ms_sql('c.lastUpdatedAt')} AS updated_ms,
  w.slug AS workspace, w.chatModel AS ws_model, w.chatProvider AS ws_provider,
  {_ms_sql('c.lastUpdatedAt')} * 1000 + c.id % 1000 AS cur"""
_ALLM_Q = f"""SELECT c.thread_id, {_ALLM_COLS}
FROM workspace_chats c LEFT JOIN workspaces w ON w.id = c.workspaceId"""
_ALLM_OLD_Q = f"""SELECT NULL AS thread_id, {_ALLM_COLS}
FROM workspace_chats c LEFT JOIN workspaces w ON w.id = c.workspaceId WHERE {_missing('workspace_chats', 'thread_id')}"""
# a thread's name: "Thread" until its first prompt renames it (older builds: "New thread"); its own query, so a
# database without threads loses nothing else
_ALLM_THREAD_Q = f"""SELECT 'thread' AS row, id AS thread_id, workspace_id, name AS thread_name,
  {_ms_sql('lastUpdatedAt')} * 1000 + id % 1000 AS cur
FROM workspace_threads"""


def parse_anythingllm(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    r = _Recs("AnythingLLM")
    for o in lines:
        if o.get("row") == "thread":
            r.title(f"{o.get('workspace_id')}:{o.get('thread_id')}", o.get("thread_name"), "Thread", "New thread")
            continue
        ts = _when(o.get("created_ms"))
        if o.get("id") is None or ts is None:
            continue
        sk = f"{o.get('workspace_id')}:{o.get('thread_id') or 'default'}"
        turn = _k("chat", o["id"])
        r.meta(sk, ts, cwd=o.get("workspace"))
        r.turn(sk, ts, turn, o.get("prompt"))
        resp = _d(_j(o.get("response")))
        mt = _d(resp.get("metrics"))
        end = _when(o.get("updated_ms")) or ts
        dur = mt.get("duration") if isinstance(mt.get("duration"), (int, float)) else None
        if mt or _s(resp.get("text")):
            r.chat(sk, end, turn, turn, start=end - timedelta(seconds=dur) if dur else ts,
                   model=mt.get("model") or o.get("ws_model"), provider=o.get("ws_provider"),
                   tokens_in=mt.get("prompt_tokens"), tokens_out=mt.get("completion_tokens"))
            r.reply(sk, end, turn, turn, resp.get("text"), turn)
    return r.out()


# ─── Amazon Q Developer CLI / Kiro CLI (data.sqlite3: conversations(key = folder, value = ConversationState)) ──
# Rows are written with INSERT OR REPLACE (new rowid each save). Entries without any time (before mid-2025) are
# not read: the program kept none.

_AQ_Q = "SELECT rowid AS rid, key, value FROM conversations"
_AQ_V2_Q = "SELECT key, conversation_id, value, updated_at * 1000 + rowid % 1000 AS cur FROM conversations_v2"


def _tagged(v: Any) -> tuple:
    """A serde externally tagged enum: ("Prompt", {...})."""
    if isinstance(v, dict) and len(v) == 1:
        k = next(iter(v))
        return k, _d(v[k])
    return (v, {}) if isinstance(v, str) else ("", {})


def parse_amazon_q(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    r = _Recs("Amazon Q")
    for o in lines:
        c = _d(_j(o.get("value")))
        sk = _s(c.get("conversation_id")) or _s(o.get("conversation_id"))
        if not sk:
            continue
        model = _d(c.get("model_info")).get("model_id") or c.get("model")
        first = True
        for e in _l(c.get("history")):
            user, asst, md = (e[0], e[1], {}) if isinstance(e, list) and len(e) == 2 else \
                (_d(e).get("user"), _d(e).get("assistant"), _d(_d(e).get("request_metadata")))
            user = _d(user)
            ts = _when(user.get("timestamp")) or _when(md.get("request_start_timestamp_ms"))
            if ts is None:
                continue
            if first:
                r.meta(sk, ts, cwd=o.get("key"))
                first = False
            end = _when(md.get("stream_end_timestamp_ms")) or ts
            kind, body = _tagged(user.get("content"))
            if kind == "Prompt" or (kind == "CancelledToolUses" and _s(body.get("prompt"))):
                r.turn(sk, ts, _k(sk, user.get("timestamp") or md.get("request_start_timestamp_ms")), body.get("prompt"), model)
            for res in (_d(x) for x in _l(body.get("tool_use_results"))):
                r.tool_end(sk, ts, None, _k(sk, "t", res.get("tool_use_id")), res.get("status") == "Error",
                           res.get("content"))       # [{"Text": ...} | {"Json": ...}]
            akind, a = _tagged(asst)
            span = _k(sk, md.get("message_id") or a.get("message_id") or ts.isoformat())
            r.chat(sk, end, None, span, start=_when(md.get("request_start_timestamp_ms")) or ts,
                   model=md.get("model_id") or model)
            r.reply(sk, end, None, span, a.get("content"), span)
            for u in (_d(x) for x in _l(a.get("tool_uses"))):
                r.tool(sk, end, None, _k(sk, "t", u.get("id")), u.get("name"), u.get("args"), parent=span)
    return r.out()


# ─── registration ────────────────────────────────────────────────────────────

SOURCES: Dict[str, Dict[str, Any]] = {
    "ollama": {"name": "Ollama", "format": "ollama", "kind": "sqlite",
               "globs": ["{localappdata}/Ollama/db.sqlite"],
               "query": _OLLAMA_Q, "cursor": "cur"},
    "cursor": {"name": "Cursor", "format": "cursor", "kind": "sqlite",
               "globs": ["{appdata}/Cursor/User/globalStorage/state.vscdb",
                         "{appdata}/Cursor/User/workspaceStorage/*/state.vscdb"],
               "queries": [{"query": _CURSOR_KV_Q, "cursor": "rid"}, {"query": _CURSOR_ITEM_Q, "cursor": "rid"}]},
    "opencode": {"name": "OpenCode", "format": "opencode", "kind": "sqlite",
                 "globs": ["~/.local/share/opencode/opencode*.db"], "queries": _OPENCODE_QUERIES},
    "kilo-code": {"name": "Kilo Code", "format": "kilo-code", "kind": "sqlite",
                  "globs": ["~/.local/share/kilo/kilo*.db", "~/.local/share/kilo/opencode-*.db"],
                  "queries": _OPENCODE_QUERIES},
    "goose": {"name": "Goose", "format": "goose", "kind": "sqlite",
              "globs": ["~/.local/share/goose/sessions/sessions.db", "{appdata}/Block/goose/data/sessions/sessions.db"],
              "queries": [{"query": _GOOSE_Q, "cursor": "rid"}, {"query": _GOOSE_OLD_Q, "cursor": "rid"}]},
    "zed": {"name": "Zed", "format": "zed", "kind": "sqlite",
            # the Flathub builds (dev.zed.Zed, dev.zed.Zed-Preview) keep their data under ~/.var/app
            "globs": ["{localappdata}/Zed/threads/threads.db", "~/.local/share/zed/threads/threads.db",
                      "~/.var/app/dev.zed.Zed*/data/zed/threads/threads.db"],
            "queries": [{"query": _ZED_Q, "cursor": "updated_at"}, {"query": _ZED_OLD_Q, "cursor": "updated_at"}]},
    "open-webui": {"name": "Open WebUI", "format": "open-webui", "kind": "sqlite",
                   # shortcut: pip installs in the usual places only (a ~/** search would walk the whole home every
                   # run); a venv elsewhere or Docker is not found - add its path here when a customer needs it
                   "globs": ["~/.local/lib/*/site-packages/open_webui/data/webui.db",
                             "~/.local/share/pipx/venvs/open-webui/lib/*/site-packages/open_webui/data/webui.db",
                             # pipx: macOS default, legacy (any OS), Windows default and legacy
                             "~/Library/Application Support/pipx/venvs/open-webui/lib/*/site-packages/open_webui/data/webui.db",
                             "~/.local/pipx/venvs/open-webui/lib/*/site-packages/open_webui/data/webui.db",
                             "~/AppData/Local/pipx/pipx/venvs/open-webui/Lib/site-packages/open_webui/data/webui.db",
                             "~/pipx/venvs/open-webui/Lib/site-packages/open_webui/data/webui.db",
                             # uv tool install: Linux / macOS, Windows
                             "~/.local/share/uv/tools/open-webui/lib/*/site-packages/open_webui/data/webui.db",
                             "~/AppData/Roaming/uv/data/tools/open-webui/Lib/site-packages/open_webui/data/webui.db",
                             "~/.venv/lib/*/site-packages/open_webui/data/webui.db",
                             "~/.venv/Lib/site-packages/open_webui/data/webui.db",          # a Windows venv
                             "~/AppData/Local/Programs/Python/*/Lib/site-packages/open_webui/data/webui.db",
                             "~/AppData/Roaming/Python/*/site-packages/open_webui/data/webui.db",
                             "{appdata}/open-webui/data/webui.db", "{appdata}/Open WebUI/data/webui.db"],
                   # shortcut: second-resolution cursors (the columns are indexed / cheap); rows sharing the second
                   # at a read's row limit wait for that chat's next update
                   "queries": [{"query": _OWUI_CHAT_Q, "cursor": "updated_at"},
                               {"query": _OWUI_MSG_Q, "cursor": "updated_at"}]},
    "anythingllm": {"name": "AnythingLLM", "format": "anythingllm", "kind": "sqlite",
                    "globs": ["{appdata}/anythingllm-desktop/storage/anythingllm.db"],
                    "queries": [{"query": _ALLM_Q, "cursor": "cur"}, {"query": _ALLM_OLD_Q, "cursor": "cur"},
                                {"query": _ALLM_THREAD_Q, "cursor": "cur"}]},
    "amazon-q": {"name": "Amazon Q Developer CLI", "format": "amazon-q", "kind": "sqlite",
                 "globs": ["{localappdata}/amazon-q/data.sqlite3"],
                 "queries": [{"query": _AQ_Q, "cursor": "rid"}, {"query": _AQ_V2_Q, "cursor": "cur"}]},
    "kiro-cli": {"name": "Kiro CLI", "format": "amazon-q", "kind": "sqlite",
                 "globs": ["{localappdata}/kiro-cli/data.sqlite3", "{appdata}/kiro-cli/data.sqlite3"],
                 "queries": [{"query": _AQ_Q, "cursor": "rid"}, {"query": _AQ_V2_Q, "cursor": "cur"}]},
}

PARSERS = {"ollama": parse_ollama, "cursor": parse_cursor, "opencode": _opencode("OpenCode"),
           "kilo-code": _opencode("Kilo Code"), "goose": parse_goose, "zed": parse_zed, "open-webui": parse_open_webui,
           "anythingllm": parse_anythingllm, "amazon-q": parse_amazon_q}

register(SOURCES, PARSERS)
