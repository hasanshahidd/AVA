"""AI usage read off desktop AI chat apps that keep their history on the PC: Open Interpreter (classic Python CLI),
Msty (1.x and Studio), Cherry Studio (2.x) and Warp (terminal Agent Mode).

All of them use the collectors' existing kinds ("json" whole files, "sqlite" queries), so no agent change is needed.
Columns the reader needs are pulled out in SQL (json_extract) rather than sent as whole JSON text, because the
collectors cut every string to the string cap (512 characters without text capture): a number or a short id in its
own column survives, a cut JSON document does not.

Not read here (they need a new collector kind; see each note): GPT4All (binary Qt .chat files), Chatbox desktop
(Chromium IndexedDB / LevelDB) and Cherry Studio 1.x (Chromium IndexedDB / LevelDB). The new Rust Open Interpreter
("interpreter", a Codex fork) writes Codex rollouts to ~/.codex (INTERPRETER_HOME / CODEX_HOME), which the "codex"
reader already reads."""
from __future__ import annotations

import base64
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from .local_usage import Rec, _sid, register, tool_target
from .readers_files import _head
from .readers_sqlite import _Recs, _j, _k, _missing, _ms_sql, _s, _when

_EPOCH = datetime(1970, 1, 1)


def _num(v: Any) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


def _model(v: Any) -> Tuple[Optional[str], Optional[str]]:
    """'providerId::modelId' (Msty, Cherry Studio) -> (provider, model)."""
    s = _s(v)
    if not s:
        return None, None
    p, _, m = s.rpartition("::")
    return (p or None), m


# ─── 1. Open Interpreter, classic Python CLI (<config>/conversations/<first words>__<date>.json) ──────────────
# platformdirs.user_config_dir("open-interpreter") (0.2.x+: appdirs "Open Interpreter"); the file is the whole
# message list, rewritten after every answer. Messages carry no id, time or model: steps are keyed by position and
# timed by the file ($file.mtime), as Continue is.

_OI_SHELLS = {"shell", "bash", "sh", "zsh", "powershell", "pwsh", "cmd", "bat", "applescript"}


def _oi_step(sk: str, ts: datetime, turn: Optional[str], sid: str, **d: Any) -> Rec:
    # no "end": a file sent again (new mtime) must not stretch the steps it already stored
    return Rec("span", sk, ts, turn, {"span_id": sid, "start": ts, **d})


def _oi_tool(sk: str, ts: datetime, turn: Optional[str], sid: str, lang: str, code: str) -> List[Rec]:
    lang = (lang or "code").lower()
    args = {"command": code} if lang in _OI_SHELLS else {"language": lang, "code": code}
    out = [_oi_step(sk, ts, turn, sid, kind="execute_tool", name=f"run {lang}", tool_name=f"run {lang}",
                    target=tool_target(f"run {lang}", args))]
    if code.strip():
        out.append(Rec("text", sk, ts, turn, {"line": sid, "role": "tool_input", "text": code, "span_id": sid}))
    return out


def parse_open_interpreter(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    head, lines = _head(lines)
    ts = _when(head.get("mtime"))
    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    sk = name[:-5] if name.endswith(".json") else name
    if ts is None or not sk:
        return []
    out: List[Rec] = []
    turn: Optional[str] = None
    tool: Optional[str] = None
    outputs: List[str] = []

    def flush() -> None:
        if tool and outputs:
            out.append(Rec("text", sk, ts, turn, {"line": tool, "role": "tool_output", "text": "\n".join(outputs),
                                                  "span_id": tool}))
        outputs.clear()

    for i, m in enumerate(lines):
        role, typ = m.get("role"), m.get("type") or "message"
        text = m.get("content") if isinstance(m.get("content"), str) else m.get("message")   # 0.1.x: "message"
        if typ == "console" or (role == "computer" and typ != "message"):
            if m.get("format") in (None, "output") and isinstance(text, str) and text:
                outputs.append(text)
            continue
        flush()
        if role == "user" and typ == "message":
            turn, tool = f"m{i}", None
            out.append(Rec("turn", sk, ts, turn, {"name": "Open Interpreter"}))
            if isinstance(text, str) and text.strip():
                out.append(Rec("text", sk, ts, turn, {"line": f"u{i}", "role": "prompt", "text": text}))
        elif role == "user" and typ in ("image", "file"):          # sent with the prompt before it
            if turn is None:
                turn, tool = f"m{i}", None
                out.append(Rec("turn", sk, ts, turn, {"name": "Open Interpreter"}))
            shown = text if typ == "file" or m.get("format") == "path" else ""   # never an image's base64 bytes
            out.append(Rec("text", sk, ts, turn, {"line": f"u{i}", "role": "prompt",
                                                  "text": f"[{typ}] {shown or ''}".strip()}))
        elif role == "assistant" and typ == "message" and isinstance(text, str) and text.strip():
            sid = _sid(f"a{i}")
            out.append(_oi_step(sk, ts, turn, sid, kind="chat", name="model call"))
            out.append(Rec("text", sk, ts, turn, {"line": f"a{i}", "role": "reply", "text": text, "span_id": sid}))
        if role == "assistant" and (typ == "code" or isinstance(m.get("code"), str)):
            tool = _sid(f"c{i}")
            code = m["code"] if isinstance(m.get("code"), str) else (text or "")
            out += _oi_tool(sk, ts, turn, tool, m.get("format") or m.get("language") or "", code)
            if isinstance(m.get("output"), str) and m["output"]:            # 0.1.x: output on the same message
                outputs.append(m["output"])
    flush()
    return out


# ─── 2. Msty (1.x: <appdata>/Msty/msty.db; Studio: <appdata>/MstyStudio/data/workspaces/<slug>/msty.cloud.db, or
# before file storage <appdata>/MstyStudio/File System/000/t/00/00000000 - an SQLite file in Chromium's file area) ─
# 1.x: chat_sessions > chats (one per split) > chat_messages (role user / ai), tokens in prompt_response_metrics
# {"current"|"previous": {model, prompt_eval_count, eval_count, time_to_first_token, ...}} (UTC "YYYY-MM-DD HH:MM:SS").
# Studio: conversationTexts > conversationTextChatSplits > conversationTextMessages; tokens per model call in
# insightsLanguageModelUsage (read as the steps; the messages give the text only, so nothing is counted twice).

def _msty_metric(k: str) -> str:
    col = "m.prompt_response_metrics"
    return (f"CASE WHEN json_valid({col}) THEN COALESCE(json_extract({col}, '$.current.{k}'), "
            f"json_extract({col}, '$.previous.{k}')) END")


def _msty_turn(table: str, by: str) -> str:
    """SQL: the id of the latest user message at or before this one in its chat (replies carry no parent)."""
    return (f"(SELECT u.id FROM {table} u WHERE u.{by} = m.{by} AND u.role = 'user' AND u.rowid <= m.rowid "
            f"ORDER BY u.rowid DESC LIMIT 1)")


def _msty_v1(metrics: bool) -> str:
    met = (f"""{_msty_metric('model')} AS m_model, {_msty_metric('prompt_eval_count')} AS tokens_in,
  {_msty_metric('eval_count')} AS tokens_out, {_msty_metric('time_to_first_token')} AS first_ms,
  {_msty_metric('total_duration')} AS took_ns, {_msty_metric('created_at')} AS done_at""" if metrics else
           "NULL AS m_model, NULL AS tokens_in, NULL AS tokens_out, NULL AS first_ms, NULL AS took_ns, NULL AS done_at")
    return f"""SELECT 'v1' AS src, m.rowid AS rid, m.id, c.chat_session_id AS session_id, m.role, m.text,
  COALESCE(m.model_name, c.model_name) AS model, c.model_vendor AS provider, {_ms_sql('m.created_at')} AS at_ms,
  {_msty_turn('chat_messages', 'chat_id')} AS turn_id, {met}
FROM chat_messages m JOIN chats c ON c.id = m.chat_id""" + ("" if metrics else
                                                          f" WHERE {_missing('chat_messages', 'prompt_response_metrics')}")


_MSTY_INFO = ("CASE WHEN json_valid({c}) THEN COALESCE(json_extract({c}, '$.modelId'), json_extract({c}, '$.model'), "
              "json_extract({c}, '$.id')) END")


def _msty_studio(updated: bool) -> str:
    at = "COALESCE(m.updatedAt, m.createdAt)" if updated else "m.createdAt"
    return f"""SELECT 'studio' AS src, m.id, s.conversationId AS session_id, m.role, m.content AS text,
  COALESCE({_MSTY_INFO.format(c='m.modelInfo')}, {_MSTY_INFO.format(c='s.modelInfo')}) AS model,
  {_ms_sql('m.createdAt')} AS at_ms, {_msty_turn('conversationTextMessages', 'chatSplitId')} AS turn_id,
  {_ms_sql(at)} * 1000 + m.rowid % 1000 AS cur
FROM conversationTextMessages m JOIN conversationTextChatSplits s ON s.id = m.chatSplitId""" + (
        "" if updated else f" WHERE {_missing('conversationTextMessages', 'updatedAt')}")


_MSTY_USAGE_Q = f"""SELECT 'usage' AS src, i.rowid AS rid, i.id, i.conversationId AS session_id, i.providerType AS provider,
  i.modelId AS model, i.promptTokens AS tokens_in, i.completionTokens AS tokens_out,
  i.totalTimeInSec AS took_s, {_ms_sql('i.createdAt')} AS at_ms
FROM insightsLanguageModelUsage i"""

# the conversation's name (1.x chat_sessions.title, Studio conversationTexts.title), sent again with each new message
# (a rename alone, or a chat without messages, waits for the next one); own queries, so a schema without the column
# loses only the names
_MSTY_TITLE_V1_Q = """SELECT 'title' AS src, cs.id AS session_id, cs.title,
  (SELECT max(m.rowid) FROM chat_messages m JOIN chats c ON c.id = m.chat_id WHERE c.chat_session_id = cs.id) AS rid
FROM chat_sessions cs"""
_MSTY_TITLE_STUDIO_Q = """SELECT 'title' AS src, t.id AS session_id, t.title,
  (SELECT max(m.rowid) FROM conversationTextMessages m JOIN conversationTextChatSplits s ON s.id = m.chatSplitId
   WHERE s.conversationId = t.id) AS rid
FROM conversationTexts t"""

_MSTY_QUERIES = [{"query": _msty_v1(True), "cursor": "rid"}, {"query": _msty_v1(False), "cursor": "rid"},
                 {"query": _msty_studio(True), "cursor": "cur"}, {"query": _msty_studio(False), "cursor": "cur"},
                 {"query": _MSTY_USAGE_Q, "cursor": "rid"}, {"query": _MSTY_TITLE_V1_Q, "cursor": "rid"},
                 {"query": _MSTY_TITLE_STUDIO_Q, "cursor": "rid"}]
_REPLY_ROLES = ("ai", "assistant", "model", "bot")


def _msty_reply(r: _Recs, sk: str, ts: datetime, turn: Optional[str], o: Dict[str, Any]) -> None:
    span = _k(o["id"])
    if o.get("src") == "v1":
        took = _num(o.get("took_ns"))
        end = _when(o.get("done_at")) or (ts + timedelta(seconds=took / 1e9) if took else ts)
        end = max(end, ts)
        prov, model = _model(o.get("m_model") or o.get("model"))
        r.chat(sk, end, turn, span, start=ts, model=model, provider=o.get("provider") or prov,
               tokens_in=o.get("tokens_in"), tokens_out=o.get("tokens_out"))
        if turn and _num(o.get("first_ms")):
            r.append(Rec("end", sk, ts, turn, {"first_token_ms": int(o["first_ms"])}))
        r.reply(sk, end, turn, span, o.get("text"), span)
    else:
        r.reply(sk, ts, turn, span, o.get("text"))         # Studio: the model call is its usage row


def parse_msty(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    r = _Recs("Msty")
    for o in lines:
        if o.get("src") == "title":
            if _s(o.get("session_id")):
                r.title(o["session_id"], o.get("title"), "New Chat", "Untitled")
            continue
        ts, sk = _when(o.get("at_ms")), _s(o.get("session_id"))
        if ts is None or not sk or o.get("id") is None:
            continue
        if o.get("src") == "usage":
            took = _num(o.get("took_s"))
            r.chat(sk, ts, None, _k("u", o["id"]), start=ts - timedelta(seconds=took) if took else None,
                   model=_model(o.get("model"))[1], provider=o.get("provider"),
                   tokens_in=o.get("tokens_in"), tokens_out=o.get("tokens_out"))
            continue
        turn = _k(sk, o["turn_id"]) if o.get("turn_id") is not None else None
        if o.get("role") == "user":
            r.turn(sk, ts, _k(sk, o["id"]), o.get("text"), _model(o.get("m_model") or o.get("model"))[1],
                   line=_k(o["id"]))
        elif o.get("role") in _REPLY_ROLES:
            _msty_reply(r, sk, ts, turn, o)
    return r.out()


# ─── 3. Cherry Studio 2.x (<appdata>/CherryStudio/Data/cherrystudio.sqlite) ────────────────────────────────────
# message (chat topics) and agent_session_message (agents): one row per message, role user / assistant, parent_id =
# the message it answers, data = AI SDK UIMessage {parts: [{type: text|reasoning|tool-<name>|dynamic-tool, ...}]},
# model_id 'providerId::modelId', stats {inputTokens, outputTokens, inputTokenDetails, timeFirstTokenMs, runtimeTiming},
# times in epoch ms; the name is topic.name / agent_session.name. 1.x (before 2.0, Aug 2026) kept topics in Chromium
# IndexedDB: not readable here.

def _cs_stat(path: str, alias: str) -> str:
    return f"CASE WHEN json_valid(m.stats) THEN json_extract(m.stats, '$.{path}') END AS {alias}"


_CS_DATA = "CASE WHEN json_valid(m.data) THEN m.data ELSE '{}' END"


def _cs_messages(table: str, session: str, deleted: str) -> str:
    stats = ", ".join(_cs_stat(p, a) for p, a in (
        ("inputTokens", "tokens_all"), ("outputTokens", "tokens_out"), ("inputTokenDetails.noCacheTokens", "no_cache"),
        ("inputTokenDetails.cacheReadTokens", "cache_read"), ("inputTokenDetails.cacheWriteTokens", "cache_write"),
        ("timeFirstTokenMs", "first_ms"), ("timeCompletionMs", "took_ms"), ("runtimeTiming.startedAt", "started"),
        ("runtimeTiming.completedAt", "completed")))
    return f"""SELECT 'msg' AS src, m.id, m.{session} AS session_id, m.parent_id, m.role, m.status, m.model_id,
  (SELECT group_concat(json_extract(p.value, '$.text'), char(10) || char(10)) FROM json_each({_CS_DATA}, '$.parts') p
   WHERE json_extract(p.value, '$.type') = 'text') AS text,
  (SELECT group_concat(json_extract(p.value, '$.text'), char(10) || char(10)) FROM json_each({_CS_DATA}, '$.parts') p
   WHERE json_extract(p.value, '$.type') = 'reasoning') AS reasoning,
  CASE WHEN json_valid(m.message_snapshot) THEN json_extract(m.message_snapshot, '$.model.id') END AS snap_model,
  {stats}, m.created_at, m.updated_at, {deleted} AS deleted_at,
  m.updated_at * 1000 + COALESCE(m.fts_rowid, 0) % 1000 AS cur
FROM {table} m WHERE m.role IN ('user', 'assistant')"""


def _cs_tools(table: str, session: str) -> str:
    return f"""SELECT 'tool' AS src, m.id, m.{session} AS session_id, m.parent_id, p.key AS part,
  json_extract(p.value, '$.type') AS type, json_extract(p.value, '$.toolName') AS tool_name,
  json_extract(p.value, '$.toolCallId') AS call_id, json_extract(p.value, '$.state') AS state,
  json_extract(p.value, '$.input') AS input, json_extract(p.value, '$.output') AS output,
  json_extract(p.value, '$.errorText') AS error_text, m.created_at, m.updated_at,
  m.updated_at * 100000 + COALESCE(m.fts_rowid, 0) % 100 * 1000 + p.key AS cur
FROM {table} m, json_each({_CS_DATA}, '$.parts') p
WHERE m.role = 'assistant' AND (json_extract(p.value, '$.type') LIKE 'tool-%'
                                OR json_extract(p.value, '$.type') = 'dynamic-tool')"""


def _cs_title(table: str, messages: str, session: str) -> str:
    """A topic's / agent session's name ('' until named), sent again with each new message of it."""
    return f"""SELECT 'title' AS src, t.id AS session_id, t.name AS title,
  (SELECT max(m.updated_at * 1000 + COALESCE(m.fts_rowid, 0) % 1000) FROM {messages} m WHERE m.{session} = t.id) AS cur
FROM {table} t"""


_CS_QUERIES = [{"query": _cs_messages("message", "topic_id", "m.deleted_at"), "cursor": "cur"},
               {"query": _cs_tools("message", "topic_id"), "cursor": "cur"},
               {"query": _cs_messages("agent_session_message", "session_id", "NULL"), "cursor": "cur"},
               {"query": _cs_tools("agent_session_message", "session_id"), "cursor": "cur"},
               {"query": _cs_title("topic", "message", "topic_id"), "cursor": "cur"},
               {"query": _cs_title("agent_session", "agent_session_message", "session_id"), "cursor": "cur"}]


def _cs_reply(r: _Recs, sk: str, ts: datetime, o: Dict[str, Any]) -> None:
    turn = _k("m", o["parent_id"]) if _s(o.get("parent_id")) else None
    span = _k(o["id"])
    start = _when(o.get("started")) or ts
    took = _num(o.get("took_ms"))
    end = _when(o.get("completed")) or (start + timedelta(milliseconds=took) if took else _when(o.get("updated_at")) or ts)
    end = max(end, start)
    prov, model = _model(o.get("model_id"))
    total, cr, cw = _num(o.get("tokens_all")) or 0, _num(o.get("cache_read")) or 0, _num(o.get("cache_write")) or 0
    fresh = o.get("no_cache") if _num(o.get("no_cache")) else max(0, total - cr - cw)   # inputTokens counts the cache
    r.chat(sk, end, turn, span, start=start, model=model or o.get("snap_model"), provider=prov,
           error=o.get("status") == "error", tokens_in=fresh, tokens_out=o.get("tokens_out"), cache_read=cr, cache_write=cw)
    if turn and _num(o.get("first_ms")):
        r.append(Rec("end", sk, ts, turn, {"first_token_ms": int(o["first_ms"])}))
    r.say(sk, end, turn, _k("th", o["id"]), "thinking", o.get("reasoning"), span)
    r.reply(sk, end, turn, span, o.get("text"), span)


def _cs_tool(r: _Recs, sk: str, ts: datetime, o: Dict[str, Any]) -> None:
    typ = str(o.get("type") or "")
    name = _s(o.get("tool_name")) or (typ[5:] if typ.startswith("tool-") else typ)
    turn = _k("m", o["parent_id"]) if _s(o.get("parent_id")) else None
    sid = _k("t", o.get("call_id") or f"{o['id']}:{o.get('part')}")
    done = o.get("state") in ("output-available", "output-error") or o.get("error_text") is not None
    out = o.get("output") if o.get("output") is not None else o.get("error_text")
    r.tool(sk, _when(o.get("updated_at")) or ts, turn, sid, name, _j(o.get("input")) or o.get("input"), parent=_k(o["id"]),
           start=ts, error=o.get("state") == "output-error", output=(_j(out) or out) if done and out is not None else None)


def parse_cherry_studio(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    r = _Recs("Cherry Studio")
    for o in lines:
        if o.get("src") == "title":
            if _s(o.get("session_id")):
                r.title(o["session_id"], o.get("title"))
            continue
        ts, sk = _when(o.get("created_at")), _s(o.get("session_id"))
        if ts is None or not sk or not _s(o.get("id")) or o.get("deleted_at") is not None:
            continue
        if o.get("src") == "tool":
            _cs_tool(r, sk, ts, o)
        elif o.get("role") == "user":
            r.turn(sk, ts, _k("m", o["id"]), o.get("text"), _model(o.get("model_id"))[1], line=_k(o["id"]))
        elif o.get("role") == "assistant":
            _cs_reply(r, sk, ts, o)
    return r.out()


# ─── 4. Warp terminal Agent Mode (warp.sqlite) ───────────────────────────────────────────────────────────────
# ai_queries: one row per prompt (exchange_id, conversation_id, start_ts UTC, input = [{"Query": {"text"}}],
# model_id). agent_tasks.task: protobuf warp.multi_agent.v1.Task (public warp-proto-apis task.proto) holding the whole
# conversation - name (the root task's description), replies, tool calls + results, model used and per-request
# token charges. The blob is read in 24,000-byte slices (each fits the 32,768-character string cap once base64'd)
# and decoded here by field number.
# shortcut: tasks over 100 slices (2.4 MB) are read up to there; without text capture (512-character cap) the blob
# cannot be rebuilt, so Warp then gives prompts, models and times but no replies, tools or tokens.

_WARP_SLICE, _WARP_SLICES = 24000, 100
_WARP_QUERY_Q = f"""SELECT q.id AS rid, q.exchange_id, q.conversation_id, {_ms_sql('q.start_ts')} AS at_ms,
  CASE WHEN json_valid(q.input) THEN json_extract(q.input, '$[0].Query.text') END AS prompt,
  q.working_directory AS cwd, q.model_id, q.output_status
FROM ai_queries q"""
_WARP_TASK_Q = f"""SELECT t.id AS rid, t.conversation_id, n.i AS part, length(t.task) AS size,
  substr(t.task, n.i * {_WARP_SLICE} + 1, {_WARP_SLICE}) AS chunk,
  {_ms_sql('t.last_modified_at')} * 100000 + (t.id % 1000) * 100 + n.i AS cur
FROM agent_tasks t JOIN (WITH RECURSIVE s(i) AS (SELECT 0 UNION ALL SELECT i + 1 FROM s WHERE i < {_WARP_SLICES - 1})
                         SELECT i FROM s) n ON n.i * {_WARP_SLICE} < length(t.task)"""

# ToolCall oneof field number -> tool name (task.proto)
_WARP_TOOLS = {2: "run_shell_command", 3: "search_codebase", 4: "server", 5: "read_files", 6: "apply_file_diffs",
               7: "suggest_plan", 8: "suggest_create_plan", 9: "grep", 10: "file_glob", 11: "read_mcp_resource",
               12: "call_mcp_tool", 13: "write_to_long_running_shell_command", 14: "suggest_new_conversation",
               15: "file_glob_v2", 16: "suggest_prompt", 17: "open_code_review", 18: "init_project", 19: "subagent",
               20: "read_documents", 21: "edit_documents", 22: "create_documents", 23: "read_shell_command_output",
               24: "use_computer", 25: "insert_review_comments", 26: "read_skill", 27: "request_computer_use",
               28: "fetch_conversation", 30: "send_message_to_agent", 31: "transfer_shell_command_control_to_user",
               32: "ask_user_question", 34: "upload_file_artifact", 35: "run_agents", 36: "wait_for_events",
               37: "start_recording", 38: "stop_recording"}


def _varint(b: bytes, i: int) -> Tuple[Optional[int], int]:
    v = shift = 0
    while i < len(b) and shift < 70:
        c = b[i]
        i += 1
        v |= (c & 0x7F) << shift
        if not c & 0x80:
            return v, i
        shift += 7
    return None, i


def _pb(b: Any) -> Dict[int, List[Any]]:
    """One protobuf message's fields: number -> values (int, or bytes when length-delimited). Stops at the first cut
    or malformed field, so a cut blob yields every field before the cut."""
    out: Dict[int, List[Any]] = {}
    if not isinstance(b, (bytes, bytearray)):
        return out
    i, n = 0, len(b)
    while i < n:
        key, i = _varint(b, i)
        if key is None or key >> 3 == 0:
            break
        wt = key & 7
        if wt == 0:
            v, i = _varint(b, i)
            if v is None:
                break
        elif wt == 2:
            ln, i = _varint(b, i)
            if ln is None or i + ln > n:
                break
            v, i = bytes(b[i:i + ln]), i + ln
        elif wt in (1, 5):
            w = 8 if wt == 1 else 4
            if i + w > n:
                break
            v, i = int.from_bytes(b[i:i + w], "little"), i + w
        else:
            break
        out.setdefault(key >> 3, []).append(v)
    return out


def _one(m: Dict[int, List[Any]], f: int) -> Any:
    return m[f][-1] if m.get(f) else None


def _sub(m: Dict[int, List[Any]], *path: int) -> Dict[int, List[Any]]:
    for f in path:
        m = _pb(_one(m, f))
    return m


def _str(m: Dict[int, List[Any]], f: int) -> Optional[str]:
    v = _one(m, f)
    return v.decode("utf-8", "replace") or None if isinstance(v, bytes) else None


def _pb_time(m: Dict[int, List[Any]]) -> Optional[datetime]:
    """google.protobuf.Timestamp {1 seconds, 2 nanos} as naive UTC."""
    s = _one(m, 1)
    if not isinstance(s, int) or s <= 0:
        return None
    return _EPOCH + timedelta(seconds=s, microseconds=(_one(m, 2) or 0) // 1000)


def _warp_blob(rows: List[Dict[str, Any]]) -> bytes:
    """The task's bytes from its slices: the whole-slice prefix (a slice cut by the string cap or missing ends it)."""
    parts = {r.get("part"): r for r in rows if isinstance(r.get("part"), int)}
    out = b""
    for i in range(_WARP_SLICES):
        r = parts.get(i)
        raw = r.get("chunk") if r else None
        if not isinstance(raw, str) or not raw.startswith("base64:"):
            break
        try:
            b = base64.b64decode(raw[7:], validate=True)
        except ValueError:
            break
        out += b
        if len(b) < _WARP_SLICE:
            break
    return out


def _warp_args(f: int, t: Dict[int, List[Any]]) -> Tuple[str, Any]:
    name = _WARP_TOOLS.get(f, "tool")
    if f == 2:
        return name, {"command": _str(t, 1)}
    if f == 5:
        files = [_str(_pb(x), 1) for x in t.get(1, [])]
        return name, {"file_path": files[0] if files else None, "files": files}
    if f == 6:
        files = [_str(_pb(x), 1) for k in (2, 3, 4, 5) for x in t.get(k, [])]
        return name, {"file_path": files[0] if files else None, "files": files, "summary": _str(t, 1)}
    if f == 9:
        return name, {"queries": [x.decode("utf-8", "replace") for x in t.get(1, [])], "path": _str(t, 2)}
    if f == 12:
        return f"mcp__{_str(t, 3) or 'mcp'}__{_str(t, 1) or 'tool'}", None
    if f == 3:
        return name, {"query": _str(t, 1), "path": _str(t, 3)}
    if f == 15:
        return name, {"patterns": [x.decode("utf-8", "replace") for x in t.get(1, [])], "path": _str(t, 2)}
    if f == 19:                                     # Subagent {task_id, payload}: the sub-agent's own task
        return name, {"task_id": _str(t, 1), "prompt": _str(t, 2)}
    if f == 35:                                     # RunAgents {summary, base_prompt, agent_run_configs {name, prompt}}
        runs = [_pb(x) for x in t.get(8, [])]
        return name, {"summary": _str(t, 1), "prompt": _str(t, 2),
                      "agents": [{"name": _str(a, 1), "prompt": _str(a, 2)} for a in runs] or None}
    return name, None


def _warp_strs(m: Dict[int, List[Any]], f: int) -> List[str]:
    return [x.decode("utf-8", "replace") for x in m.get(f, []) if isinstance(x, bytes)]


def _warp_output(res: Dict[int, List[Any]]) -> Tuple[Optional[str], bool]:
    """A non-shell tool result's text (task.proto ToolCallResult) and whether it failed: the sub-agent's answer,
    the files grep / glob matched, or the error message of a result that failed."""
    if res.get(23):                                 # SubagentResult {payload}
        return _str(_sub(res, 23), 1), False
    f = next((k for k in (3, 5, 6, 9, 10, 16) if res.get(k)), None)   # results with {success = 1, error = 2}
    if f is None:
        return None, False
    r = _sub(res, f)
    if r.get(2):
        return _str(_sub(r, 2), 1), True
    ok = _sub(r, 1)
    if f == 9:                                      # GrepResult: matched_files {file_path, matched_lines}
        return "\n".join(p for p in (_str(_pb(x), 1) for x in ok.get(1, [])) if p) or None, False
    if f == 10:                                     # FileGlobResult: matched_files
        return "\n".join(_warp_strs(ok, 1)) or None, False
    return None, False


def _warp_charges(md: Dict[int, List[Any]]) -> Dict[str, int]:
    """RequestCharges: map<category, ChargedUsage>; ChargedUsage: map<model, InferenceUsage> per billing route."""
    tot = defaultdict(int)
    for cat in _sub(md, 2).get(1, []):
        usage = _sub(_pb(cat), 2)
        for route in (1, 2, 3, 7):
            for e in usage.get(route, []):
                tc = _sub(_pb(e), 2, 1)
                for k, f in (("tokens_in", 1), ("tokens_out", 2), ("cache_read", 3), ("cache_write", 4)):
                    tot[k] += _one(tc, f) or 0
    return dict(tot)


def _warp_request(r: _Recs, sk: str, req: Dict[str, Any]) -> None:
    md = req.get("meta") or {}
    span_ts = _sub(md, 1, 1)
    start, end = _pb_time(_sub(span_ts, 1)), _pb_time(_sub(span_ts, 2))
    end = end or req["last"]
    r.chat(sk, end, None, req["span"], start=start or req["first"], model=req.get("model"),
           error=_one(md, 4) == 3, **_warp_charges(md))


def _warp_tool_result(r: _Recs, sk: str, ts: datetime, res: Dict[int, List[Any]], subs: Dict[str, str]) -> None:
    cid = _str(res, 1)
    if not cid:
        return
    shell = _sub(res, 2)
    fin = _sub(shell, 5)
    if fin:
        end = _pb_time(_sub(fin, 5)) or ts
        r.tool_end(sk, end, None, _k(sk, "t", cid), bool(_one(fin, 2)), _str(fin, 1))   # exit code != 0
    elif res.get(43):                               # denied by a hook
        r.tool_end(sk, ts, None, _k(sk, "t", cid), True)
    elif any(f in res for f in range(3, 43) if f != 11):
        text, failed = _warp_output(res)
        r.tool_end(sk, ts, None, _k(sk, "t", cid), failed, text)
        if cid in subs and r and r[-1].kind == "text":   # the sub-agent's answer: its own lines nest under this step
            r[-1].data["agent"] = f"@{subs[cid]}"


def _warp_message(r: _Recs, sk: str, m: Dict[int, List[Any]], ts: datetime, mid: str, req: Dict[str, Any],
                  subs: Dict[str, str], sub_task: bool) -> None:
    if m.get(2) and sub_task:                       # UserQuery {query}: the task a sub-agent was given (the root
        q = _str(_sub(m, 2), 1)                     # task's prompts are the ai_queries rows)
        if q and q.strip():
            r.append(Rec("text", sk, ts, None, {"line": _k(sk, "q", mid), "role": "prompt", "text": q}))
    elif m.get(3):
        r.reply(sk, ts, None, _k(sk, "o", mid), _str(_sub(m, 3), 1), req["span"])
    elif m.get(4):
        tc = _sub(m, 4)
        f = next((k for k in sorted(tc) if k != 1), None)
        if _str(tc, 1) and f is not None:
            name, args = _warp_args(f, _sub(tc, f))
            if f == 19 and args.get("task_id"):
                subs[_str(tc, 1)] = args["task_id"]
            r.tool(sk, ts, None, _k(sk, "t", _str(tc, 1)), name, {k: v for k, v in (args or {}).items() if v},
                   parent=req["span"])
    elif m.get(5):
        _warp_tool_result(r, sk, ts, _sub(m, 5), subs)
    elif m.get(25):
        req["model"] = _str(_sub(m, 25), 1)
    elif m.get(30):
        req["meta"] = _sub(m, 30)


def _warp_task(r: _Recs, sk: str, blob: bytes) -> None:
    reqs: Dict[str, Dict[str, Any]] = {}
    subs: Dict[str, str] = {}                       # tool call id -> the sub-agent task it started
    task, first = _pb(blob), len(r)
    sub_task = bool(_str(_sub(task, 3), 1))         # it has a parent: a sub-agent's task
    if not sub_task:                                # the root task: its description names the chat
        r.title(sk, _str(task, 2))
    for raw in task.get(5, []):
        m = _pb(raw)
        ts, mid, rid = _pb_time(_sub(m, 14)), _str(m, 1), _str(m, 13) or ""
        if ts is None or not mid:
            continue
        req = reqs.setdefault(rid, {"span": _k(sk, "r", rid or mid), "first": ts, "last": ts})
        req["first"], req["last"] = min(req["first"], ts), max(req["last"], ts)
        _warp_message(r, sk, m, ts, mid, req, subs, sub_task)
    for req in reqs.values():
        if req.get("model") or req.get("meta"):
            _warp_request(r, sk, req)
    if sub_task and _str(task, 1):
        _warp_tag(r[first:], _str(task, 1)[:36])


def _warp_tag(recs: List[Rec], agent: str) -> None:
    """A sub-agent's own lines: shown inside the step that started it, never as the person's."""
    for x in recs:
        if x.kind == "text":
            x.data.setdefault("agent", agent)
        elif x.kind == "span" and x.data.get("kind"):
            x.data["agent_name"] = "sub-agent"


def parse_warp(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    r = _Recs("Warp")
    tasks: Dict[Tuple[Any, Any], List[Dict[str, Any]]] = defaultdict(list)
    for o in lines:
        sk = _s(o.get("conversation_id"))
        if not sk:
            continue
        if "chunk" in o:
            if isinstance(o.get("cur"), int):
                tasks[(sk, o["cur"] // 100)].append(o)
            continue
        ts = _when(o.get("at_ms"))
        if ts is None or not _s(o.get("exchange_id")):
            continue
        r.meta(sk, ts, cwd=o.get("cwd"))
        r.turn(sk, ts, _k(sk, o["exchange_id"]), o.get("prompt"), _s(o.get("model_id")))
    for (sk, _), rows in tasks.items():
        _warp_task(r, sk, _warp_blob(rows))
    return r.out()


# ─── registration ────────────────────────────────────────────────────────────

_OI_DIRS = ("~/AppData/Local/open-interpreter/open-interpreter", "~/AppData/Local/Open Interpreter/Open Interpreter",
            "~/Library/Application Support/open-interpreter", "~/Library/Application Support/Open Interpreter",
            "~/.config/open-interpreter", "~/.config/Open Interpreter")
_WARP_DIRS = ("~/Library/Group Containers/2BBY89MBSN.dev.warp/Library/Application Support/dev.warp.Warp-*",
              "~/Library/Application Support/dev.warp.Warp-*",      # builds without the app group
              "~/.local/state/warp-terminal*", "~/AppData/Local/warp/*/data")

SOURCES: Dict[str, Dict[str, Any]] = {
    "open-interpreter": {"name": "Open Interpreter", "format": "open-interpreter", "kind": "json", "header": True,
                         "globs": [f"{d}/conversations/*.json" for d in _OI_DIRS]},
    "msty": {"name": "Msty", "format": "msty", "kind": "sqlite",
             # shortcut: workspaces moved to a custom folder (workspace-locations.json) are not found
             "globs": ["{appdata}/Msty/msty.db", "{appdata}/MstyStudio/msty.db",
                       "{appdata}/MstyStudio/data/workspaces/*/msty.cloud.db",
                       "{appdata}/MstyStudio/File System/000/t/00/00000000"],
             "queries": _MSTY_QUERIES},
    "cherry-studio": {"name": "Cherry Studio", "format": "cherry-studio", "kind": "sqlite",
                      # shortcut: a data folder moved in the app's settings is not found
                      "globs": ["{appdata}/CherryStudio/Data/cherrystudio.sqlite"], "queries": _CS_QUERIES},
    "warp": {"name": "Warp", "format": "warp", "kind": "sqlite",
             "globs": [f"{d}/{t}" for d in _WARP_DIRS for t in ("warp.sqlite", "tui/warp.sqlite")],
             "queries": [{"query": _WARP_QUERY_Q, "cursor": "rid"}, {"query": _WARP_TASK_Q, "cursor": "cur"}]},
}

PARSERS = {"open-interpreter": parse_open_interpreter, "msty": parse_msty, "cherry-studio": parse_cherry_studio,
           "warp": parse_warp}

register(SOURCES, PARSERS)
