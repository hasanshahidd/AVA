"""AI usage read off the ChatGPT and Microsoft Copilot desktop apps - only what they keep in a format the collectors
already read.

ChatGPT desktop app (the 2026 app built on the Codex app, Windows and macOS): it keeps a catalog of the account's
ChatGPT conversations in SQLite next to Codex's own files, ~/.codex/sqlite/codex.db (older builds: codex-dev.db),
table local_thread_catalog, rows with source_kind = 'chatgpt': conversation id, created / last updated time
(epoch seconds), folder (cwd), ChatGPT project id and the conversation's name (display_title, kept only with text
capture on, like every chat name). The messages themselves stay on OpenAI's servers, so this gives when ChatGPT was
used, never what was asked. Local Codex threads in the same table (source_kind 'vscode', ...)
are left to the "codex" reader, which reads their full transcripts.

Not read here (no plain file to read): ChatGPT Classic for Windows (Electron: the chatgpt.com page's IndexedDB /
Local Storage LevelDB cache), ChatGPT Classic for macOS (conversations-v2-* files encrypted with a Keychain key since
mid-2024) and Microsoft Copilot (history kept in the Microsoft account; the Windows app is an Edge-based shell whose
local copy, if any, is the page's Chromium IndexedDB)."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from .ingest import IDLE_GAP
from .local_usage import Rec, _sid, register

_EPOCH = datetime(1970, 1, 1)


def _at(v: Any) -> Optional[datetime]:
    """Epoch seconds (or milliseconds) as naive UTC."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
        return None
    try:
        return _EPOCH + timedelta(seconds=v / 1000 if v > 1e11 else v)
    except OverflowError:
        return None


# display_title: the conversation's name in the app's list (a NOT NULL column of every catalog build seen)
_CATALOG_COLS = "thread_id, source_created_at AS created_at, source_updated_at AS updated_at, cwd, display_title AS title"
# builds before ChatGPT projects reached the catalog have no project_id column: the second query covers them,
# and only one of the two ever returns rows
_CHATGPT_DESKTOP_Q = f"""
SELECT {_CATALOG_COLS}, project_id FROM local_thread_catalog WHERE source_kind = 'chatgpt'"""
_CHATGPT_DESKTOP_OLD_Q = f"""
SELECT {_CATALOG_COLS}, NULL AS project_id FROM local_thread_catalog WHERE source_kind = 'chatgpt'
AND NOT EXISTS (SELECT 1 FROM pragma_table_info('local_thread_catalog') WHERE name = 'project_id')"""


def parse_chatgpt_desktop(lines: List[Dict[str, Any]], path: str) -> List[Rec]:
    """One session per ChatGPT conversation. Its start is a turn; a later update within IDLE_GAP is the same sitting
    (the turn lasts until then), a later one is a turn of its own keyed by that update time. A row sent again gives
    the same keys, so nothing is counted twice; the catalog keeps only the latest update, so turns are the sittings
    the collectors saw, not every message."""
    out: List[Rec] = []
    for o in lines:
        sk, start = o.get("thread_id"), _at(o.get("created_at"))
        if not isinstance(sk, str) or not sk or start is None:
            continue
        end = max(_at(o.get("updated_at")) or start, start)
        out.append(Rec("turn", sk, start, sk, {"name": "ChatGPT"}))
        if end - start > IDLE_GAP:
            out.append(Rec("turn", sk, end, _sid(f"{sk}:{o['updated_at']}"), {"name": "ChatGPT"}))
        elif end > start:
            out.append(Rec("end", sk, end, sk, {"duration_ms": int((end - start).total_seconds() * 1000)}))
        if isinstance(o.get("title"), str) and o["title"].strip() not in ("", "New chat"):   # "New chat": unnamed
            out.append(Rec("session", sk, None, data={"title": o["title"].strip()}))
        folder = o.get("cwd") or o.get("project_id")
        if isinstance(folder, str) and folder:
            out.append(Rec("session", sk, start, data={"cwd": folder}))
    return out


SOURCES: Dict[str, Dict[str, Any]] = {
    "chatgpt-desktop": {
        # shortcut: the default CODEX_HOME only; a user who moved CODEX_HOME is not found - add the path if asked
        "name": "ChatGPT (desktop app)", "format": "chatgpt-desktop", "kind": "sqlite",
        "globs": ["~/.codex/sqlite/codex.db", "~/.codex/sqlite/codex-dev.db"],
        "queries": [{"query": _CHATGPT_DESKTOP_Q, "cursor": "updated_at"},
                    {"query": _CHATGPT_DESKTOP_OLD_Q, "cursor": "updated_at"}]},
}

PARSERS = {"chatgpt-desktop": parse_chatgpt_desktop}

register(SOURCES, PARSERS)
