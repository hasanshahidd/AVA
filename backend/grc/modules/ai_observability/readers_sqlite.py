"""AI usage read off AI programs that keep their history in SQLite (Ollama app, Cursor, OpenCode, Kilo Code, Goose,
Zed, Open WebUI, AnythingLLM, Amazon Q / Kiro CLI).

The collectors (agent and agentless) copy the program's database (+ -wal / -shm), run each query below read-only as
`SELECT * FROM (<query>) WHERE <cursor> > ? ORDER BY <cursor> LIMIT ?` and send every row as one "line" (BLOBs as
"base64:..."). A query that fails on an older schema is skipped, so each schema version has its own query; queries
that would read the same rows twice are guarded so only one of them returns rows. Every id below comes from the
program's own ids (or its stable timestamps), so a row sent again - after the program updated it - changes nothing
it already stored and adds what is new (a reply's tokens filled in after streaming).
Every string the collectors send is cut at their string cap (32 KB), so a JSON column holding a whole message or chat
would arrive as broken JSON and be lost: the queries pull the fields they need out in SQL (json_extract / json_each),
one message or tool item per row, and tool arguments / results are cut to TOOL_CAP by the source's caps."""
from __future__ import annotations

import base64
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


def _jt(v: Any) -> Any:
    """A column holding JSON text that may have been cut at a cap: the parsed value, else the text as it came."""
    p = _j(v) if isinstance(v, str) else v
    return v if p is None else p


def _valid(col: str) -> str:
    """SQL: a JSON column as text, '{}' when it is not JSON (json_extract / json_each would fail the whole query)."""
    return f"CASE WHEN json_valid(CAST({col} AS TEXT)) THEN CAST({col} AS TEXT) ELSE '{{}}' END"


def _x(doc: str, **paths: str) -> str:
    """SQL: one column per JSON path of doc (name=path)."""
    return ", ".join(f"json_extract({doc}, '{p}') AS {n}" for n, p in paths.items())


# Tool text is kept to TOOL_TEXT_CAP by the store; these columns are cut to it before they are sent
TOOL_CAP = 8192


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
             line: Optional[str] = None, role: str = "prompt") -> None:
        """A new turn; role "event" = its opening message is not one a person typed."""
        self.append(Rec("turn", sk, ts, key, {"name": self.name, "model": _s(model)}))
        self.say(sk, ts, key, line or key, role, text)

    def say(self, sk: str, ts: Optional[datetime], turn: Optional[str], line: str, role: str, text: Any,
            span_id: Optional[str] = None, agent: Optional[str] = None) -> None:
        """One chat line. agent: a sub-agent's own line carries its id; the tool output that started it "@" + id."""
        if isinstance(text, str) and text.strip():
            d = {"line": line, "role": role, "text": text, "span_id": span_id}
            self.append(Rec("text", sk, ts, turn, {**d, "agent": agent} if agent else d))

    def reply(self, sk: str, ts: Optional[datetime], turn: Optional[str], line: str, text: Any,
              span_id: Optional[str] = None, agent: Optional[str] = None) -> None:
        self.say(sk, ts, turn, line, "reply", text, span_id, agent)

    def chat(self, sk: str, ts: Optional[datetime], turn: Optional[str], span_id: str, start: Optional[datetime] = None,
             model: Any = None, provider: Any = None, error: bool = False, **tokens: Any) -> None:
        self.append(Rec("span", sk, ts, turn, {
            "span_id": span_id, "kind": "chat", "name": "model call", "start": start if start and ts and start <= ts else None,
            "end": ts, "model": _s(model), "provider": _s(provider), "status": "error" if error else None,
            **{k: _int(v) for k, v in tokens.items()}}))

    def tool(self, sk: str, ts: Optional[datetime], turn: Optional[str], span_id: str, name: Any, args: Any,
             parent: Optional[str] = None, start: Optional[datetime] = None, error: bool = False, output: Any = None,
             agent: Optional[str] = None, started: Optional[str] = None) -> None:
        """A tool call (span + its input), ended by its output when given. started: the sub-agent the call ran."""
        name = str(name or "tool")[:200]
        st = start if start and ts and start <= ts else ts
        self.append(Rec("span", sk, st, turn, {
            "span_id": span_id, "parent_span_id": parent, "kind": "execute_tool", "name": name, "tool_name": name,
            "start": st, "end": ts, "target": tool_target(name, args), "status": "error" if error else None}))
        if args not in (None, "", {}):
            self.say(sk, st, turn, span_id, "tool_input", _json_text(args), span_id, agent)
        if output is not None:
            self.tool_end(sk, ts, turn, span_id, error, output, agent=agent, started=started)

    def tool_end(self, sk: str, ts: Optional[datetime], turn: Optional[str], span_id: str, error: bool = False,
                 output: Any = None, agent: Optional[str] = None, started: Optional[str] = None) -> None:
        # "result": filed with the call's turn (a message that arrived meanwhile may have begun a newer one)
        self.append(Rec("span", sk, ts, turn, {"span_id": span_id, "end": ts, "status": "error" if error else None,
                                               "result": True}))
        n = len(self)
        self.say(sk, ts, turn, span_id, "tool_output", _text(output), span_id, agent or (f"@{started}" if started else None))
        if len(self) > n:
            self[-1].data["result"] = True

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

# A tool's result is its own message (role "tool", after the assistant message that made the call, in call order);
# the calls are rows of tool_calls, one row each so a long argument or result never cuts the others.

_OLLAMA_TURN = """(SELECT CAST(u.created_at AS TEXT) FROM messages u WHERE u.chat_id = m.chat_id AND u.role = 'user'
   AND u.id <= m.id ORDER BY u.id DESC LIMIT 1) AS turn_at"""
_OLLAMA_CUR = f"({_ms_sql('m.updated_at')} * 1000 + m.id % 1000)"
_OLLAMA_CALLER = "(SELECT max(a.id) FROM messages a WHERE a.chat_id = m.chat_id AND a.role = 'assistant' AND a.id < m.id)"
_OLLAMA_Q = f"""
SELECT 'msg' AS row, m.chat_id, m.role, m.content, m.thinking, m.model_name,
  CAST(m.created_at AS TEXT) AS created_at, CAST(m.updated_at AS TEXT) AS updated_at,
  CAST(m.thinking_time_start AS TEXT) AS thinking_start, {_OLLAMA_TURN},
  CASE WHEN m.role = 'tool' THEN (SELECT CAST(a.created_at AS TEXT) FROM messages a WHERE a.id = {_OLLAMA_CALLER}) END AS call_at,
  CASE WHEN m.role = 'tool' THEN (SELECT count(*) FROM messages t WHERE t.chat_id = m.chat_id AND t.role = 'tool'
    AND t.id < m.id AND t.id > {_OLLAMA_CALLER}) END AS call_n,
  (SELECT c.title FROM chats c WHERE c.id = m.chat_id) AS title,
  {_OLLAMA_CUR} AS cur
FROM messages m"""
_OLLAMA_CALLS_Q = f"""
SELECT 'call' AS row, m.chat_id, CAST(m.created_at AS TEXT) AS created_at, CAST(m.updated_at AS TEXT) AS updated_at,
  {_OLLAMA_TURN}, (SELECT count(*) FROM tool_calls u WHERE u.message_id = t.message_id AND u.id < t.id) AS n,
  t.function_name AS name, t.function_arguments AS args, t.function_result AS result,
  {_OLLAMA_CUR} * 1000 + t.id % 1000 AS cur
FROM tool_calls t JOIN messages m ON m.id = t.message_id"""


def parse_ollama(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    r = _Recs("Ollama")
    for o in lines:
        sk, created = _s(o.get("chat_id")), _s(o.get("created_at"))
        ts = _when(created)
        if not sk or ts is None:
            continue
        end = _when(o.get("updated_at")) or ts
        turn = _k(sk, o["turn_at"]) if _s(o.get("turn_at")) else None
        mid = _k(sk, "a", created)
        if o.get("row") == "call":
            r.tool(sk, end, turn, _k(mid, "t", o.get("n")), o.get("name"), _jt(o.get("args")), parent=mid,
                   output=_jt(o["result"]) if o.get("result") is not None else None)
            continue
        r.title(sk, o.get("title"))                  # '' until the app names the chat
        role = o.get("role")
        if role == "user":
            r.turn(sk, ts, _k(sk, created), o.get("content"), o.get("model_name"))
        elif role == "assistant":
            start = _when(o.get("thinking_start")) or _when(o.get("turn_at"))
            r.chat(sk, end, turn, mid, start=start, model=o.get("model_name"), provider="ollama")
            r.say(sk, end, turn, _k(mid, "th"), "thinking", o.get("thinking"), mid)
            r.reply(sk, end, turn, mid, o.get("content"), mid)
        elif role == "tool" and _s(o.get("call_at")):
            r.tool_end(sk, ts, turn, _k(_k(sk, "a", o["call_at"]), "t", o.get("call_n")), output=o.get("content"))
        else:                                        # a system note or a role this reader does not know: shown, not counted
            r.say(sk, ts, turn, _k(sk, "e", created), "event", o.get("content"))
    return r.out()


# ─── Cursor (globalStorage/state.vscdb: cursorDiskKV composerData:* / bubbleId:*; ItemTable old chat panel) ──
# Values are JSON (declared BLOB). The table replaces a row on write (new rowid), so rowid also catches updates.

# A bubble or composer value can be far past the collectors' string cap (attached context, tool results, inline
# conversations): the fields read are pulled out in SQL, each in its own column, so a cut never loses the message.

def _cursor_bubble_cols(v: str) -> str:
    return _x(v, bubble_id="$.bubbleId", alt_id="$.id", type="$.type", text="$.text", created_at="$.createdAt",
              is_thought="$.isThought", timing="$.timingInfo", tokens="$.tokenCount", model="$.modelInfo.modelName",
              error="$.errorDetails", call_id="$.modelCallId", tf_name="$.toolFormerData.name",
              tf_tool="$.toolFormerData.tool", tf_id="$.toolFormerData.toolCallId", tf_status="$.toolFormerData.status",
              tf_error="$.toolFormerData.error", tf_args="$.toolFormerData.rawArgs", tf_params="$.toolFormerData.params",
              tf_result="$.toolFormerData.result")


_CURSOR_KEYS = ("(key >= 'bubbleId:' AND key < 'bubbleId' || char(59)) OR "
                "(key >= 'composerData:' AND key < 'composerData' || char(59))")
_CURSOR_KV_Q = f"""
SELECT rid, key, {_cursor_bubble_cols('v')},
  {_x('v', composer_id='$.composerId', name='$.name', cwd='$.workspaceIdentifier.uri.fsPath')}
FROM (SELECT rowid AS rid, key, {_valid('value')} AS v FROM cursorDiskKV WHERE {_CURSOR_KEYS})"""
# older composers keep their messages inline (composerData.conversation): one row per message
_CURSOR_INLINE_Q = f"""
SELECT printf('%020d.%012d', i.rid, c.id) AS cur, i.key, c.key AS n,
  {_x('i.v', composer_id='$.composerId', composer_created='$.createdAt')}, {_cursor_bubble_cols('c.value')}
FROM (SELECT rowid AS rid, key, {_valid('value')} AS v FROM cursorDiskKV
      WHERE key >= 'composerData:' AND key < 'composerData' || char(59)) i, json_each(i.v, '$.conversation') c
WHERE c.type = 'object'"""
# the old chat panel: one value holding every tab; one row per message (a tab without messages: one row)
_CURSOR_ITEM_Q = f"""
SELECT printf('%020d.%012d.%012d', i.rid, t.id, coalesce(b.id, 0)) AS cur, 'tab' AS row,
  {_x('t.value', tab_id='$.tabId', title='$.chatTitle', last_send='$.lastSendTime')},
  json_array_length(t.value, '$.bubbles') AS nb, b.key AS n,
  {_x('b.value', bubble_id='$.id', type='$.type', text='$.text', created_at='$.timestamp', model='$.modelType')}
FROM (SELECT rowid AS rid, {_valid('value')} AS v FROM ItemTable
      WHERE key = 'workbench.panel.aichat.view.aichat.chatdata') i
  JOIN json_each(i.v, '$.tabs') t
  LEFT JOIN json_each(CASE WHEN t.type = 'object' THEN t.value ELSE '{{}}' END, '$.bubbles') b
WHERE t.type = 'object'"""
_CURSOR_CAPS = {"tf_args": TOOL_CAP, "tf_params": TOOL_CAP, "tf_result": TOOL_CAP, "tf_error": TOOL_CAP}


def _cursor_row_bubble(o: Dict[str, Any]) -> Dict[str, Any]:
    """A bubble as Cursor stores it, from its columns (a JSON column cut at its cap stays text)."""
    return {"bubbleId": o.get("bubble_id") or o.get("alt_id"), "type": o.get("type"), "text": o.get("text"),
            "createdAt": o.get("created_at"), "isThought": o.get("is_thought"), "timingInfo": _d(_j(o.get("timing"))),
            "tokenCount": _d(_j(o.get("tokens"))), "modelInfo": {"modelName": o.get("model")},
            "errorDetails": o.get("error"), "modelCallId": o.get("call_id"),
            "toolFormerData": {"name": o.get("tf_name"), "tool": o.get("tf_tool"), "toolCallId": o.get("tf_id"),
                               "status": o.get("tf_status"), "error": o.get("tf_error"), "rawArgs": o.get("tf_args"),
                               "params": o.get("tf_params"), "result": o.get("tf_result")}}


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
        args = _jt(tf.get("rawArgs"))
        if args in (None, ""):
            args = _jt(tf.get("params"))
        res = tf.get("result")
        r.tool(cid, end, None, _k(cid, "t", tf.get("toolCallId") or bid), name, args, start=ts,
               error=tf.get("status") == "error" or bool(tf.get("error")),
               output=_jt(res) if res is not None else tf.get("error"))


def _cursor_tab(r: _Recs, o: Dict[str, Any]) -> None:
    """One message of the old chat panel. No message time: n ms before the tab's last send, in order; each answer joins
    the user message before it."""
    sk, last, n, nb = _s(o.get("tab_id")), _when(o.get("last_send")), o.get("n"), _int(o.get("nb"))
    if not sk:
        return
    r.title(sk, o.get("title"))
    if not isinstance(n, int):
        return
    ts = _when(o.get("created_at")) or (last - timedelta(milliseconds=nb - n) if last else None)
    bid = _k(sk, o.get("bubble_id") or n)
    if o.get("type") == "user":
        r.turn(sk, ts, bid, o.get("text"))
    elif o.get("type") == "ai":
        # shortcut: by time - the turn is the latest user message at or before this one (they are 1 ms apart)
        r.chat(sk, ts, None, bid, model=o.get("model"))
        r.reply(sk, ts, None, bid, o.get("text"), bid)


def parse_cursor(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    r = _Recs("Cursor")
    for o in lines:
        key = str(o.get("key") or "")
        if o.get("row") == "tab":
            _cursor_tab(r, o)
        elif key.startswith("bubbleId:"):
            parts = key.split(":")
            if len(parts) >= 3:
                _cursor_bubble(r, parts[1], _cursor_row_bubble(o), None)
        elif key.startswith("composerData:") and "n" in o:
            # an inline message without its own time sits at the composer's creation (+1 ms each, in order), which
            # never changes when the composer is written again
            cid, created = _s(o.get("composer_id")) or key.split(":", 1)[1], _when(o.get("composer_created"))
            if isinstance(o.get("n"), int):
                _cursor_bubble(r, cid, _cursor_row_bubble(o), created + timedelta(milliseconds=o["n"]) if created else None)
        elif key.startswith("composerData:"):
            cid = _s(o.get("composer_id")) or key.split(":", 1)[1]
            r.title(cid, o.get("name"))
            r.meta(cid, _when(o.get("created_at")), cwd=o.get("cwd"))
    return r.out()


# ─── OpenCode / Kilo Code (drizzle: v1 session/message/part; OpenCode 2.x session_v2/session_message/session_part) ──
# OpenCode 2.x copies every v1 session into session_v2 (same ids) and leaves the v1 rows: v1 is read only while
# there is no session_v2. Times are epoch ms; ids are columns (not in data). The fields read are pulled out of the
# JSON in SQL: a tool part's output or a message's file diffs can be far past the collectors' string cap.
# A sub-agent (the task tool) runs in a child session (session.parent_id): its lines are shown in the session that
# started it (two levels up at most), marked with the child's id; the task call's output points at it.

_OC_NO_V2 = "NOT EXISTS (SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'session_v2')"


def _oc_parent(parent: bool) -> str:
    if not parent:
        return "NULL AS parent_session, NULL AS root_session"
    return "s.parent_id AS parent_session, (SELECT g.parent_id FROM session g WHERE g.id = s.parent_id) AS root_session"


def _oc_where(parent: bool) -> str:
    """The query without the parent columns runs only on a schema without session.parent_id."""
    return _OC_NO_V2 if parent else f"{_OC_NO_V2} AND {_missing('session', 'parent_id')}"


def _oc_v1_msg(parent: bool) -> str:
    return f"""
SELECT 'm1' AS row, m.id, m.session_id, m.time_created, s.directory, s.version, s.title, {_oc_parent(parent)},
  {_x('m.data', role='$.role', t_created='$.time.created', t_done='$.time.completed', parent_msg='$.parentID',
      model_id='$.modelID', user_model='$.model.modelID', provider='$.providerID', error='$.error.name',
      tokens='$.tokens', cwd='$.path.cwd')},
  json_type(m.data, '$.error') IS NOT NULL AS has_error, m.time_updated * 1000 + m.rowid % 1000 AS cur
FROM message m LEFT JOIN session s ON s.id = m.session_id WHERE {_oc_where(parent)}"""


def _oc_v1_part(parent: bool) -> str:
    return f"""
SELECT 'p1' AS row, p.id, p.message_id, p.session_id, p.time_created, m.time_created AS msg_created,
  {_x('m.data', role='$.role', parent_msg='$.parentID')}, {_oc_parent(parent)},
  {_x('p.data', type='$.type', text='$.text', synthetic='$.synthetic', ignored='$.ignored', call_id='$.callID',
      tool='$.tool', status='$.state.status', input='$.state.input', output='$.state.output', error='$.state.error',
      t_start='$.state.time.start', t_end='$.state.time.end', child='$.state.metadata.sessionId',
      sub_prompt='$.prompt', sub_desc='$.description', sub_agent='$.agent')},
  p.time_updated * 1000 + p.rowid % 1000 AS cur
FROM part p JOIN message m ON m.id = p.message_id LEFT JOIN session s ON s.id = p.session_id WHERE {_oc_where(parent)}"""


def _oc_v2_item(doc: str) -> str:
    return _x(doc, type="$.type", text="$.text", tool="$.name", status="$.state.status", input="$.state.input",
              output="$.state.content", error="$.state.error", t_start="$.time.created", t_end="$.time.completed")


_OC_V2_MSG = f"""
SELECT 'm2' AS row, m.id, m.session_id, m.type, m.time_created, s.directory, s.version, s.title,
  {_x('m.data', text='$.text', t_created='$.time.created', t_done='$.time.completed', model_id='$.model.id',
      provider='$.model.providerID', tokens='$.tokens')},
  json_type(m.data, '$.error') IS NOT NULL AS has_error, m.time_updated * 1000 + m.rowid % 1000 AS cur
FROM session_message m JOIN session_v2 s ON s.id = m.session_id"""
_OC_V2_PART = f"""
SELECT 'p2' AS row, p.message_id, p.session_id, p.ordinal, p.time_created, m.type AS role, {_oc_v2_item('p.data')},
  coalesce(json_extract(p.data, '$.id'), p.call_id) AS call_id, p.time_updated * 1000 + p.rowid % 1000 AS cur
FROM session_part p JOIN session_message m ON m.id = p.message_id"""
# an assistant message's own content list: one row per item
_OC_V2_CONTENT = f"""
SELECT 'c2' AS row, m.id AS message_id, m.session_id, c.key AS ordinal, m.time_created,
  json_extract(m.data, '$.time.completed') AS t_done, {_oc_v2_item('c.value')}, json_extract(c.value, '$.id') AS call_id,
  printf('%020d.%012d', m.time_updated * 1000 + m.rowid % 1000, c.id) AS cur
FROM session_message m JOIN session_v2 s ON s.id = m.session_id, json_each(m.data, '$.content') c
WHERE m.type = 'assistant' AND c.type = 'object'"""
_OPENCODE_CAPS = {"input": TOOL_CAP, "output": TOOL_CAP, "error": TOOL_CAP}


# the name OpenCode gives a session until it is titled (session-title-fallback.ts)
_OC_UNTITLED = re.compile(r"^(New session|Child session) - \d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")


def _oc_tokens(t: Any) -> Dict[str, Any]:
    t, c = _d(t), _d(_d(t).get("cache"))
    return {"tokens_in": t.get("input"), "tokens_out": _int(t.get("output")) + _int(t.get("reasoning")),
            "cache_read": c.get("read"), "cache_write": c.get("write")}


class _OcRow:
    """One row and where it is shown: sk = the session it is filed in, own = its own session, agent = the sub-agent
    (its own session id) when it runs in a child session."""

    def __init__(self, o: Dict[str, Any], ts: datetime):
        self.o, self.ts, self.own = o, ts, str(o["session_id"])
        sub = _s(o.get("parent_session"))
        self.sk, self.agent = ((_s(o.get("root_session")) or sub), self.own) if sub else (self.own, None)

    def turn(self, msg: Any) -> Optional[str]:
        """A sub-agent's lines join, by time, the turn under way in the session that started it."""
        return None if self.agent else _k(self.sk, msg)


def _oc_tool(r: _Recs, w: _OcRow, turn: Optional[str], parent: str, ts: datetime, parsed: bool) -> None:
    o = w.o
    status = o.get("status")
    out = o.get("output") if status == "completed" else o.get("error") if status == "error" else None
    r.tool(w.sk, _when(o.get("t_end")) or ts, turn, _k(w.own, "t", o.get("call_id")), o.get("tool"), _jt(o.get("input")),
           parent=parent, start=_when(o.get("t_start")), error=status == "error",
           output=_jt(out) if parsed and out is not None else out, agent=w.agent, started=_s(o.get("child")))


def _oc_m1(r: _Recs, w: _OcRow) -> None:
    o = w.o
    if o.get("role") == "user" and not w.agent:
        r.turn(w.sk, _when(o.get("t_created")) or w.ts, w.turn(o.get("id")), model=o.get("user_model"))
    elif o.get("role") == "assistant":
        if not w.agent:
            r.meta(w.sk, w.ts, cwd=o.get("cwd"))
        r.chat(w.sk, _when(o.get("t_done")) or w.ts, w.turn(o.get("parent_msg")), _k(w.own, o.get("id")),
               start=_when(o.get("t_created")), model=o.get("model_id"), provider=o.get("provider"),
               error=bool(o.get("has_error")) and o.get("error") != "MessageAbortedError", **_oc_tokens(_j(o.get("tokens"))))


def _oc_p1(r: _Recs, w: _OcRow) -> None:
    o = w.o
    user, typ, line = o.get("role") == "user", o.get("type"), _k(o.get("id"))
    turn = w.turn(o.get("message_id") if user else o.get("parent_msg"))
    if typ == "text" and user:
        at = _when(o.get("msg_created")) or w.ts
        added = bool(o.get("synthetic") or o.get("ignored"))       # text OpenCode added to the message, not typed
        if not added and not w.agent:
            r.turn(w.sk, at, turn, o.get("text"), line=line)
        else:                                                       # a sub-agent's task, or the program's own text
            r.say(w.sk, at, turn, line, "event" if added else "prompt", o.get("text"), agent=w.agent)
    elif typ == "text":
        r.reply(w.sk, w.ts, turn, line, o.get("text"), _k(w.own, o.get("message_id")), agent=w.agent)
    elif typ == "tool" and o.get("call_id"):
        _oc_tool(r, w, turn, _k(w.own, o.get("message_id")), w.ts, False)
    elif typ == "subtask":                                          # a command run as a sub-agent: what it was given
        text = "\n\n".join(x for x in (f"@{o['sub_agent']}" if _s(o.get("sub_agent")) else None, o.get("sub_desc"),
                                       o.get("sub_prompt")) if isinstance(x, str) and x)
        r.say(w.sk, w.ts, turn, line, "event", text, agent=w.agent)


def _oc_m2(r: _Recs, w: _OcRow) -> None:
    o = w.o
    if o.get("type") == "user":
        r.turn(w.sk, _when(o.get("t_created")) or w.ts, w.turn(o.get("id")), o.get("text"))
    elif o.get("type") == "assistant":
        r.chat(w.sk, _when(o.get("t_done")) or w.ts, None, _k(w.own, o.get("id")), start=_when(o.get("t_created")),
               model=o.get("model_id"), provider=o.get("provider"), error=bool(o.get("has_error")),
               **_oc_tokens(_j(o.get("tokens"))))


def _oc_item(r: _Recs, w: _OcRow, line: str, ts: datetime) -> None:
    mid = _k(w.own, w.o.get("message_id"))
    if w.o.get("type") == "text":
        r.reply(w.sk, ts, None, line, w.o.get("text"), mid, agent=w.agent)
    elif w.o.get("type") == "tool" and w.o.get("call_id"):
        _oc_tool(r, w, None, mid, ts, True)


def _oc_c2(r: _Recs, w: _OcRow) -> None:
    _oc_item(r, w, _k(_k(w.own, w.o.get("message_id")), w.o.get("ordinal")), _when(w.o.get("t_done")) or w.ts)


def _oc_p2(r: _Recs, w: _OcRow) -> None:
    if w.o.get("role") == "assistant":
        _oc_item(r, w, _k(_k(w.own, w.o.get("message_id")), "p", w.o.get("ordinal")), w.ts)


_OC_ROWS = {"m1": _oc_m1, "p1": _oc_p1, "m2": _oc_m2, "p2": _oc_p2, "c2": _oc_c2}


def _opencode(name: str):
    def parse(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
        r = _Recs(name)
        for o in lines:
            ts, handle = _when(o.get("time_created")), _OC_ROWS.get(o.get("row"))
            if not _s(o.get("session_id")) or ts is None or handle is None:
                continue
            w = _OcRow(o, ts)
            if not w.agent:                       # a child session's folder and name are not its parent's
                r.meta(w.sk, ts, cwd=o.get("directory"), version=o.get("version"))
                if isinstance(o.get("title"), str) and not _OC_UNTITLED.match(o["title"]):
                    r.title(w.sk, o["title"])
            handle(r, w)
        return r.out()
    return parse


# the first four keep their place (a collector's cursor is kept per query position)
_OPENCODE_QUERIES = [{"query": q, "cursor": "cur"} for q in (
    _OC_V2_MSG, _OC_V2_PART, _oc_v1_msg(True), _oc_v1_part(True), _OC_V2_CONTENT, _oc_v1_msg(False), _oc_v1_part(False))]


# ─── Goose (sessions.db: sessions / messages; content_json = [{"type": text|toolRequest|toolResponse|...}]) ──
# messages.message_id (schema 7+) is the message's own id, kept when Goose rewrites a conversation (new row ids).
# One row per content block (a tool's long output never cuts the rest of its message); a person's prompt (the text
# blocks of a user message) is joined in SQL.

# name (schema 4+) wins over description, as in Goose's own session list; schema 7+ (message_id) always has name
_GOOSE_BLOCK = f"""b.key AS n, {_x('b.value', type='$.type', text='$.text', call_id='$.id', call_status='$.toolCall.status',
      tool='$.toolCall.value.name', args='$.toolCall.value.arguments', res_status='$.toolResult.status',
      res_error='$.toolResult.error', is_error='$.toolResult.value.isError')},
  (SELECT group_concat(json_extract(c.value, '$.text'), char(10) || char(10)) FROM json_each(b.value,
     CASE json_type(b.value, '$.toolResult.value') WHEN 'array' THEN '$.toolResult.value'
     ELSE '$.toolResult.value.content' END) c WHERE json_extract(c.value, '$.type') = 'text') AS output,
  (SELECT group_concat(json_extract(x.value, '$.text'), char(10) || char(10)) FROM json_each(m.cj) x
   WHERE json_extract(x.value, '$.type') = 'text') AS prompt"""
_GOOSE_FROM = f"""FROM (SELECT *, {_valid('content_json')} AS cj FROM messages) m JOIN sessions s ON s.id = m.session_id,
  json_each(m.cj) b"""
_GOOSE_Q = f"""
SELECT m.id * 100000 + b.key AS rid, m.message_id, m.session_id, m.role, m.created_timestamp, m.metadata_json,
  s.working_dir, s.provider_name, s.model_config_json, COALESCE(NULLIF(s.name, ''), s.description) AS title, {_GOOSE_BLOCK}
{_GOOSE_FROM}"""
# no message id: the message is known by its time, role and size
_GOOSE_OLD_Q = f"""
SELECT m.id * 100000 + b.key AS rid, m.created_timestamp || ':' || m.role || ':' || length(m.content_json) AS message_id,
  m.session_id, m.role, m.created_timestamp, NULL AS metadata_json, s.working_dir, NULL AS provider_name,
  NULL AS model_config_json, s.description AS title, {_GOOSE_BLOCK}
{_GOOSE_FROM} WHERE {_missing('messages', 'message_id')}"""
_GOOSE_CAPS = {"args": TOOL_CAP, "output": TOOL_CAP, "res_error": TOOL_CAP}


_GOOSE_UNTITLED = ("New Chat", "CLI Session", "ACP Session")     # names a new session has until Goose names it
_GOOSE_CALLS = ("toolRequest", "frontendToolRequest")


def _goose_user(r: _Recs, o: Dict[str, Any], sk: str, ts: datetime, mid: str, meta: Dict[str, Any]) -> None:
    if o.get("type") == "toolResponse" and o.get("call_id"):
        failed = o.get("res_status") == "error"
        r.tool_end(sk, ts, None, _k(sk, "t", o["call_id"]), failed or bool(o.get("is_error")),
                   o.get("res_error") if failed else o.get("output"))
    elif o.get("type") == "text" and meta.get("userVisible") is False:
        # a message Goose put in the user's place (context, a summary): shown, not counted as a prompt
        r.say(sk, ts, None, _k(mid, o.get("n")), "event", o.get("text"))
    elif o.get("type") == "text":
        r.turn(sk, ts, mid, o.get("prompt"))       # every text block gives the same joined prompt: stored once


def _goose_assistant(r: _Recs, o: Dict[str, Any], sk: str, ts: datetime, mid: str, meta: Dict[str, Any]) -> None:
    inf, use = _d(meta.get("inference")), _d(meta.get("usage"))
    cfg = _d(_j(o.get("model_config_json")))
    el = _int(use.get("elapsedMs"))
    if use or o.get("type") == "text" or o.get("type") in _GOOSE_CALLS:
        r.chat(sk, ts, None, mid, start=ts - timedelta(milliseconds=el) if el else None,
               model=inf.get("resolvedModel") or inf.get("requestedModel") or cfg.get("model_name"),
               provider=inf.get("provider") or o.get("provider_name"),
               tokens_in=use.get("inputTokens"), tokens_out=use.get("outputTokens"),
               cache_read=use.get("cacheReadTokens"), cache_write=use.get("cacheWriteTokens"))
    if o.get("type") == "text":
        r.reply(sk, ts, None, _k(mid, o.get("n")), o.get("text"), mid)
    elif o.get("type") in _GOOSE_CALLS and o.get("call_id"):
        r.tool(sk, ts, None, _k(sk, "t", o["call_id"]), o.get("tool"), _jt(o.get("args")), parent=mid,
               error=o.get("call_status") == "error")


def parse_goose(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    r = _Recs("Goose")
    for o in lines:
        sk, ts = _s(o.get("session_id")), _when(o.get("created_timestamp"))
        if not sk or ts is None or not o.get("message_id"):
            continue
        mid = _k(sk, o["message_id"])
        r.meta(sk, ts, cwd=o.get("working_dir"))
        r.title(sk, o.get("title"), *_GOOSE_UNTITLED)
        meta = _d(_j(o.get("metadata_json")))
        if o.get("role") == "user":
            _goose_user(r, o, sk, ts, mid, meta)
        elif o.get("role") == "assistant":
            _goose_assistant(r, o, sk, ts, mid, meta)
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
# A chat's history is one JSON value: it is split in SQL, one row per message and one per tool item ("output"),
# so a long chat is never cut at the collectors' string cap. Cursors are (updated_at, row, item): rows that share a
# second never fall between two reads.

_OWUI_DOC = """(SELECT rowid AS rid, id, title, updated_at, CASE WHEN json_valid(chat) AND json_type(chat) = 'text'
    AND json_valid(json_extract(chat, '$')) THEN json_extract(chat, '$') WHEN json_valid(chat) THEN chat ELSE '{}' END AS doc
  FROM chat) c"""                                  # very old rows: JSON text inside the JSON column
_OWUI_MSG_COLS = _x("e.value", mid="$.id", role="$.role", parent_id="$.parentId", created_at="$.timestamp",
                    model_id="$.model", first_model="$.models[0]", usage="$.usage", info="$.info", error="$.error",
                    content="$.content") + ", json_type(e.value, '$.content') AS content_type"
_OWUI_ITEM_COLS = _x("x.value", type="$.type", call_id="$.call_id", name="$.name", arguments="$.arguments",
                     status="$.status", output="$.output")
_OWUI_CHAT_Q = f"""
SELECT printf('%015d.%012d.%012d', CAST(c.updated_at AS INTEGER), c.rid, coalesce(e.id, 0)) AS cur, 'chat' AS row,
  c.id, c.title, e.key AS mkey, {_OWUI_MSG_COLS}
FROM {_OWUI_DOC} LEFT JOIN json_each(c.doc, '$.history.messages') e"""
_OWUI_MSG_Q = """
SELECT printf('%015d.%s', CAST(updated_at AS INTEGER), id) AS cur, 'msg' AS row, id, chat_id, role, parent_id,
  CASE WHEN json_valid(content) AND json_type(content) = 'text' THEN json_extract(content, '$') ELSE content END AS content,
  CASE WHEN json_valid(content) THEN json_type(content) END AS content_type, model_id, usage, error, created_at
FROM chat_message"""
_OWUI_MSG_OUT_Q = f"""
SELECT printf('%015d.%s.%012d', CAST(m.updated_at AS INTEGER), m.id, x.id) AS cur, 'out' AS row, m.id, m.chat_id,
  m.parent_id, m.created_at, {_OWUI_ITEM_COLS}
FROM chat_message m, json_each(CASE WHEN json_valid(m.output) AND json_type(m.output) = 'array' THEN m.output ELSE '[]' END) x
WHERE x.type = 'object'"""
_OWUI_CHAT_OUT_Q = f"""
SELECT printf('%015d.%012d.%012d.%012d', CAST(c.updated_at AS INTEGER), c.rid, e.id, x.id) AS cur, 'out' AS row,
  json_extract(e.value, '$.id') AS id, c.id AS chat_id, json_extract(e.value, '$.parentId') AS parent_id,
  json_extract(e.value, '$.timestamp') AS created_at, {_OWUI_ITEM_COLS}
FROM {_OWUI_DOC}, json_each(c.doc, '$.history.messages') e,
  json_each(CASE WHEN json_type(e.value, '$.output') = 'array' THEN json_extract(e.value, '$.output') ELSE '[]' END) x
WHERE e.type = 'object' AND x.type = 'object'"""
_OWUI_CAPS = {"arguments": TOOL_CAP, "output": TOOL_CAP}
_DETAILS = re.compile(r"<details\b([^>]*)>.*?</details>", re.S)
_ATTR = re.compile(r'(\w+)="([^"]*)"')


def _owui_usage(u: Any) -> Dict[str, Any]:
    u = _d(u)
    first = lambda *ks: next((u[k] for k in ks if _int(u.get(k))), None)  # noqa: E731
    return {"tokens_in": first("input_tokens", "prompt_tokens", "prompt_eval_count"),
            "tokens_out": first("output_tokens", "completion_tokens", "eval_count", "predicted_n")}


def _owui_ids(o: Dict[str, Any]) -> tuple:
    """(chat id, message id, the turn = its parent message): chat_message ids are "<chat id>-<message id>"."""
    if o.get("row") == "chat":
        cid, mid = str(o.get("id") or ""), str(o.get("mid") or o.get("mkey") or "")
    else:
        cid, mid = str(o.get("chat_id") or ""), str(o.get("id") or "")
        mid = mid[len(cid) + 1:] if mid.startswith(cid + "-") else mid
    return cid, mid, (_k(cid, o["parent_id"]) if _s(o.get("parent_id")) else None)


def _owui_message(r: _Recs, o: Dict[str, Any]) -> None:
    cid, mid, turn = _owui_ids(o)
    ts = _when(o.get("created_at"))
    if not cid or not mid or ts is None:
        return
    raw = o.get("content")
    content = _text(_jt(raw)) if o.get("content_type") in ("array", "object") else raw if isinstance(raw, str) else ""
    if o.get("role") == "user":
        r.turn(cid, ts, _k(cid, mid), content, o.get("first_model"), line=_k(mid))
        return
    if o.get("role") != "assistant":
        r.say(cid, ts, turn, _k(mid), "event", content)        # a system note: shown, not counted as a prompt
        return
    span = _k(mid)
    err = o.get("error")
    r.chat(cid, ts, turn, span, model=o.get("model_id"), error=bool(_j(err) if isinstance(err, str) else err),
           **_owui_usage(_j(o.get("usage")) or _j(o.get("info"))))
    r.reply(cid, ts, turn, span, _DETAILS.sub("", content).strip(), span)
    for d in _DETAILS.finditer(content):                  # tool calls written into the reply (before "output")
        a = {k: html.unescape(v) for k, v in _ATTR.findall(d.group(1))}
        if a.get("type") == "tool_calls" and a.get("id"):
            r.tool(cid, ts, turn, _k("t", a["id"]), a.get("name"), _jt(a.get("arguments")), parent=span,
                   output=_jt(a["result"]) if "result" in a else None)


def _owui_item(r: _Recs, o: Dict[str, Any]) -> None:
    """One item of a reply's "output": a function call or its result."""
    cid, mid, turn = _owui_ids(o)
    ts = _when(o.get("created_at"))
    if not cid or not mid or ts is None or not _s(o.get("call_id")):
        return
    if o.get("type") == "function_call":
        r.tool(cid, ts, turn, _k("t", o["call_id"]), o.get("name"), _jt(o.get("arguments")), parent=_k(mid),
               error=o.get("status") == "failed")
    elif o.get("type") == "function_call_output":
        r.tool_end(cid, ts, turn, _k("t", o["call_id"]), o.get("status") == "failed", _jt(o.get("output")))


def parse_open_webui(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    r = _Recs("Open WebUI")
    for o in lines:
        if o.get("row") == "chat":
            r.title(str(o.get("id")), o.get("title"), "New Chat")
            if o.get("mkey") is not None:
                _owui_message(r, o)
        elif o.get("row") == "msg":
            _owui_message(r, o)
        elif o.get("row") == "out":
            _owui_item(r, o)
    return r.out()


# ─── AnythingLLM (anythingllm.db: workspace_chats = one prompt + its reply per row) ──────────────────────────
# Prisma stores DateTime as epoch ms (older rows: SQL text); reply JSON carries metrics {prompt_tokens, ...}. The
# reply's text and metrics are pulled out in SQL: its sources (document chunks) can be far past the string cap.

_ALLM_RESP = "(CASE WHEN json_valid(c.response) THEN c.response END)"
_ALLM_COLS = f"""c.id, c.workspaceId AS workspace_id, c.prompt, {_x(_ALLM_RESP, resp_text='$.text', metrics='$.metrics')},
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
        mt = _d(_j(o.get("metrics")))
        end = _when(o.get("updated_ms")) or ts
        dur = mt.get("duration") if isinstance(mt.get("duration"), (int, float)) else None
        if mt or _s(o.get("resp_text")):
            r.chat(sk, end, turn, turn, start=end - timedelta(seconds=dur) if dur else ts,
                   model=mt.get("model") or o.get("ws_model"), provider=o.get("ws_provider"),
                   tokens_in=mt.get("prompt_tokens"), tokens_out=mt.get("completion_tokens"))
            r.reply(sk, end, turn, turn, o.get("resp_text"), turn)
    return r.out()


# ─── Amazon Q Developer CLI / Kiro CLI (data.sqlite3: conversations(key = folder, value = ConversationState)) ──
# Rows are written with INSERT OR REPLACE (new rowid each save). Entries without any time (before mid-2025) are
# not read: the program kept none. A conversation is one JSON value: it is split in SQL (one row per exchange, per
# tool call and per tool result), so a long conversation is never cut at the collectors' string cap.
# History entries: {user, assistant, request_metadata} or, in old versions, [user, assistant].

_AQ_U = "(CASE WHEN e.type = 'array' THEN '$[0]' ELSE '$.user' END)"
_AQ_A = "(CASE WHEN e.type = 'array' THEN '$[1]' ELSE '$.assistant' END)"


def _aq_from(v2: bool) -> str:
    src = (f"(SELECT key, conversation_id, updated_at * 1000 + rowid % 1000 AS rid, {_valid('value')} AS v "
           "FROM conversations_v2)") if v2 else \
        f"(SELECT rowid AS rid, key, NULL AS conversation_id, {_valid('value')} AS v FROM conversations)"
    return f"{src} c, json_each(c.v, '$.history') e"


def _aq_cols() -> str:
    """The exchange's ids and times, on every row."""
    u = lambda p: f"json_extract(e.value, {_AQ_U} || '{p}')"            # noqa: E731
    a = lambda p: f"json_extract(e.value, {_AQ_A} || '{p}')"            # noqa: E731
    return f"""c.key, coalesce(json_extract(c.v, '$.conversation_id'), c.conversation_id) AS conversation_id,
  {u('.timestamp')} AS u_ts, {_x('e.value', md_start='$.request_metadata.request_start_timestamp_ms',
                                     md_end='$.request_metadata.stream_end_timestamp_ms',
                                     md_msg='$.request_metadata.message_id')},
  coalesce({a('.Response.message_id')}, {a('.ToolUse.message_id')}) AS a_msg"""


def _aq_exchange(v2: bool) -> str:
    u = lambda p: f"json_extract(e.value, {_AQ_U} || '{p}')"            # noqa: E731
    a = lambda p: f"json_extract(e.value, {_AQ_A} || '{p}')"            # noqa: E731
    return f"""
SELECT printf('%020d.%012d', c.rid, e.id) AS cur, 'entry' AS row, {_aq_cols()},
  coalesce(json_extract(c.v, '$.model_info.model_id'), json_extract(c.v, '$.model')) AS model,
  json_extract(e.value, '$.request_metadata.model_id') AS md_model,
  coalesce({u('.content.Prompt.prompt')}, {u('.content.CancelledToolUses.prompt')}) AS prompt,
  coalesce({a('.Response.content')}, {a('.ToolUse.content')}) AS a_text
FROM {_aq_from(v2)}"""


def _aq_uses(v2: bool) -> str:
    return f"""
SELECT printf('%020d.%012d.%012d', c.rid, e.id, t.id) AS cur, 'use' AS row, {_aq_cols()},
  {_x('t.value', call_id='$.id', tool='$.name', args='$.args')}
FROM {_aq_from(v2)}, json_each(e.value, {_AQ_A} || '.ToolUse.tool_uses') t"""


def _aq_results(v2: bool) -> str:
    kind = f"coalesce((SELECT k.key FROM json_each(e.value, {_AQ_U} || '.content') k LIMIT 1), 'none')"
    return f"""
SELECT printf('%020d.%012d.%012d', c.rid, e.id, t.id) AS cur, 'result' AS row, {_aq_cols()},
  {_x('t.value', call_id='$.tool_use_id', status='$.status')},
  (SELECT group_concat(coalesce(json_extract(b.value, '$.Text'), json_extract(b.value, '$.Json')), char(10))
   FROM json_each(t.value, '$.content') b) AS output
FROM {_aq_from(v2)}, json_each(e.value, {_AQ_U} || '.content.' || {kind} || '.tool_use_results') t"""


# conversations first, then conversations_v2 (a collector's cursor is kept per query position)
_AQ_QUERIES = [{"query": q(v2), "cursor": "cur"} for q in (_aq_exchange, _aq_uses, _aq_results) for v2 in (False, True)]
_AQ_CAPS = {"args": TOOL_CAP, "output": TOOL_CAP}


def parse_amazon_q(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    r = _Recs("Amazon Q")
    for o in lines:
        sk = _s(o.get("conversation_id"))
        ts = _when(o.get("u_ts")) or _when(o.get("md_start"))
        if not sk or ts is None:
            continue
        end = _when(o.get("md_end")) or ts
        span = _k(sk, o.get("md_msg") or o.get("a_msg") or ts.isoformat())
        if o.get("row") == "use":
            r.tool(sk, end, None, _k(sk, "t", o.get("call_id")), o.get("tool"), _jt(o.get("args")), parent=span)
        elif o.get("row") == "result":
            r.tool_end(sk, ts, None, _k(sk, "t", o.get("call_id")), o.get("status") == "Error", o.get("output"))
        elif o.get("row") == "entry":
            r.meta(sk, ts, cwd=o.get("key"))
            if _s(o.get("prompt")):
                r.turn(sk, ts, _k(sk, o.get("u_ts") or o.get("md_start")), o["prompt"], o.get("model"))
            r.chat(sk, end, None, span, start=_when(o.get("md_start")) or ts, model=o.get("md_model") or o.get("model"))
            r.reply(sk, end, None, span, o.get("a_text"), span)
    return r.out()


# ─── registration ────────────────────────────────────────────────────────────

SOURCES: Dict[str, Dict[str, Any]] = {
    "ollama": {"name": "Ollama", "format": "ollama", "kind": "sqlite",
               "globs": ["{localappdata}/Ollama/db.sqlite"],
               "queries": [{"query": _OLLAMA_Q, "cursor": "cur"}, {"query": _OLLAMA_CALLS_Q, "cursor": "cur"}],
               "caps": {"args": TOOL_CAP, "result": TOOL_CAP}},
    "cursor": {"name": "Cursor", "format": "cursor", "kind": "sqlite",
               "globs": ["{appdata}/Cursor/User/globalStorage/state.vscdb",
                         "{appdata}/Cursor/User/workspaceStorage/*/state.vscdb"],
               "queries": [{"query": _CURSOR_KV_Q, "cursor": "rid"}, {"query": _CURSOR_ITEM_Q, "cursor": "cur"},
                           {"query": _CURSOR_INLINE_Q, "cursor": "cur"}], "caps": _CURSOR_CAPS},
    "opencode": {"name": "OpenCode", "format": "opencode", "kind": "sqlite",
                 "globs": ["~/.local/share/opencode/opencode*.db"], "queries": _OPENCODE_QUERIES,
                 "caps": _OPENCODE_CAPS},
    "kilo-code": {"name": "Kilo Code", "format": "kilo-code", "kind": "sqlite",
                  "globs": ["~/.local/share/kilo/kilo*.db", "~/.local/share/kilo/opencode-*.db"],
                  "queries": _OPENCODE_QUERIES, "caps": _OPENCODE_CAPS},
    "goose": {"name": "Goose", "format": "goose", "kind": "sqlite",
              "globs": ["~/.local/share/goose/sessions/sessions.db", "{appdata}/Block/goose/data/sessions/sessions.db"],
              "queries": [{"query": _GOOSE_Q, "cursor": "rid"}, {"query": _GOOSE_OLD_Q, "cursor": "rid"}],
              "caps": _GOOSE_CAPS},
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
                   "queries": [{"query": _OWUI_CHAT_Q, "cursor": "cur"}, {"query": _OWUI_MSG_Q, "cursor": "cur"},
                               {"query": _OWUI_MSG_OUT_Q, "cursor": "cur"}, {"query": _OWUI_CHAT_OUT_Q, "cursor": "cur"}],
                   "caps": _OWUI_CAPS},
    "anythingllm": {"name": "AnythingLLM", "format": "anythingllm", "kind": "sqlite",
                    "globs": ["{appdata}/anythingllm-desktop/storage/anythingllm.db"],
                    "queries": [{"query": _ALLM_Q, "cursor": "cur"}, {"query": _ALLM_OLD_Q, "cursor": "cur"},
                                {"query": _ALLM_THREAD_Q, "cursor": "cur"}]},
    "amazon-q": {"name": "Amazon Q Developer CLI", "format": "amazon-q", "kind": "sqlite",
                 "globs": ["{localappdata}/amazon-q/data.sqlite3"], "queries": _AQ_QUERIES, "caps": _AQ_CAPS},
    "kiro-cli": {"name": "Kiro CLI", "format": "amazon-q", "kind": "sqlite",
                 "globs": ["{localappdata}/kiro-cli/data.sqlite3", "{appdata}/kiro-cli/data.sqlite3"],
                 "queries": _AQ_QUERIES, "caps": _AQ_CAPS},
}

PARSERS = {"ollama": parse_ollama, "cursor": parse_cursor, "opencode": _opencode("OpenCode"),
           "kilo-code": _opencode("Kilo Code"), "goose": parse_goose, "zed": parse_zed, "open-webui": parse_open_webui,
           "anythingllm": parse_anythingllm, "amazon-q": parse_amazon_q}

register(SOURCES, PARSERS)
