"""Script reports (RFP row 34): saved read-only SQL over the Help Desk reporting views.

An admin (``helpdesk:reports:script``) writes a SELECT over the ``rpt_hd_*`` views, runs it, saves it,
exports it and schedules it (report_scheduler, dataset ``hd_script:<id>``). A report viewer
(``helpdesk:reports:view``) can run, export and schedule a saved one, never edit it.

Walls, outermost first:
1. ``script_sql.check``: one SELECT/WITH, no comments / write keywords / pg_ / lo_ / dblink / set_config /
   current_setting, functions on an allowlist, every FROM/JOIN an allowed view or the query's own CTE.
2. A CTE may not borrow the name of a real table (it would read that table outside the WITH's scope).
3. The run is on its own connection, in a READ ONLY transaction with ``statement_timeout = 15s``,
   ``search_path = public`` and standard strings, and is always rolled back.
4. When the ``ava_hd_report`` role could be set up at boot, the run does ``SET LOCAL ROLE ava_hd_report``:
   that role can SELECT the views and nothing else.
5. At most MAX_ROWS rows come back (the query is wrapped in ``SELECT * FROM (...) LIMIT MAX_ROWS + 1``).

The views hold safe columns only (script_sql.VIEWS) and carry the tenant filter in their own SQL. They are
(re)created on boot (itsm_seed.run_boot_heal) and on first use. Every create, edit, delete, run and export
is audited with ids, view names and a hash of the query, never its text.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from ...models import GRCUser, HDScriptReport, UserRole, get_db
from ...routers.auth_router import require_auth
from . import script_sql
from .audit import hd_audit
from .common import iso, tenant_id

logger = logging.getLogger(__name__)

PERM_VIEW = "helpdesk:reports:view"
PERM_SCRIPT = "helpdesk:reports:script"
ROLE = "ava_hd_report"
TIMEOUT = "15s"
MAX_ROWS = 10000
PREVIEW_ROWS = 500          # rows the screen shows; exports carry up to MAX_ROWS
SCHEDULE_PREFIX = "hd_script:"

# per engine url: {"views": [names that exist], "role": bool}
_STATE: dict[str, dict] = {}


# --- permissions ---------------------------------------------------------------------------------------------
def _can(db: Session, user: Any, perm: str) -> bool:
    """Same grammar and Administrator / primary-contact bypass as the Report Builder."""
    from ...routers.reporting_router import _user_can  # lazy: no load-time coupling
    return _user_can(user, db, [perm])


def access(db: Session, user: Any) -> tuple[bool, bool]:
    """(may run saved reports, may write and run any query)."""
    write = _can(db, user, PERM_SCRIPT)
    return write or _can(db, user, PERM_VIEW), write


def _need(db: Session, user: Any, write: bool) -> None:
    can_view, can_write = access(db, user)
    if not (can_write if write else can_view):
        raise HTTPException(status_code=403, detail=(
            "Only a Help Desk administrator can write or change script reports." if write
            else "You need access to Help Desk reports to use script reports."))


# --- who sees a saved report (r18: builder reports are private or shared with one role) ---------------------
def _role_ids(db: Session, user: Any) -> set:
    return {r for (r,) in db.query(UserRole.role_id).filter(UserRole.user_id == getattr(user, "id", None))}


def _mine(row: HDScriptReport, user: Any) -> bool:
    return bool(row.created_by) and row.created_by.lower() == (getattr(user, "email", None) or "").lower()


def visible(db: Session, user: Any, row: HDScriptReport) -> bool:
    """A SQL script report: every report viewer. A builder report: its owner, or anyone holding the role
    it is shared with."""
    if not row.spec:
        return True
    return _mine(row, user) or (row.visibility == "role" and row.shared_role_id in _role_ids(db, user))


def can_edit(db: Session, user: Any, row: HDScriptReport) -> bool:
    """SQL: report admins. Builder: its owner, or a report admin who can see it."""
    admin = access(db, user)[1]
    return admin if not row.spec else visible(db, user, row) and (_mine(row, user) or admin)


def prepared(db: Session, row: HDScriptReport) -> tuple:
    """(checked query, bind parameters or None) for a saved report. A builder report is compiled again on
    every run, so a "last 30 days" filter rolls. ScriptSqlError if it cannot run."""
    if row.spec:
        from .report_builder import BuildError, BuilderSpec, compile_spec  # lazy: report_builder imports this
        try:
            checked, params, _ = compile_spec(BuilderSpec.model_validate(json.loads(row.spec)))
        except (BuildError, ValueError) as exc:
            raise script_sql.ScriptSqlError(str(exc)) from exc
        return checked, params
    return script_sql.check(row.sql, {v["name"] for v in catalog(db)}), None


# --- the views and the role ---------------------------------------------------------------------------------
def _engine(db: Session):
    bind = db.get_bind()
    return getattr(bind, "engine", bind)


def _is_pg(engine) -> bool:
    return engine.dialect.name == "postgresql"


def ensure_views(db: Session, force: bool = False) -> dict:
    """Create (or refresh) the rpt_hd_* views in this tenant DB and grant them to the read-only role.
    Each step is isolated: a view whose base table is missing is skipped, a role the DB user may not create
    leaves the run on the other walls. Never raises."""
    engine = _engine(db)
    key = str(engine.url)
    if key in _STATE and not force:
        return _STATE[key]
    state = {"views": [], "role": False}
    if not _is_pg(engine):
        return state
    try:
        tid = tenant_id(db)
    except Exception:  # noqa: BLE001 — an aborted boot session: skip, the first request retries
        db.rollback()
        return state
    if tid is None:
        return state
    for name in script_sql.VIEWS:
        try:
            with engine.begin() as conn:
                if force:  # boot: rebuild, so a changed column list applies; elsewhere never drop a live view
                    conn.exec_driver_sql(f"DROP VIEW IF EXISTS {name}")
                conn.exec_driver_sql(f"CREATE OR REPLACE VIEW {name} AS {script_sql.view_sql(name, tid)}")
            state["views"].append(name)
        except Exception:  # noqa: BLE001 — e.g. grc_contracts not created on this DB yet
            logger.warning("script_reports: view %s could not be created", name, exc_info=True)
    state["role"] = _ensure_role(engine, state["views"])
    _STATE[key] = state
    logger.info("script_reports: views=%s read_only_role=%s", state["views"], state["role"])
    return state


def _ensure_role(engine, views: list[str]) -> bool:
    steps = [f"DO 'BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = ''{ROLE}'') "
             f"THEN CREATE ROLE {ROLE} NOLOGIN; END IF; END'",
             f"GRANT {ROLE} TO CURRENT_USER"]
    steps += [f"GRANT SELECT ON {v} TO {ROLE}" for v in views]
    for i, sql in enumerate(steps):
        try:
            with engine.begin() as conn:
                conn.exec_driver_sql(sql)
        except Exception as exc:  # noqa: BLE001 — no CREATEROLE: fine, the other walls still hold
            # r17: one line, no traceback; without the role (steps 0-1) the grants cannot work either, so stop
            logger.warning("script_reports: read-only role %s step skipped (%s): %s", ROLE, sql.split(" ")[0],
                           str(exc).splitlines()[0][:200])
            if i < 2:
                break
    try:
        with engine.connect() as conn:
            return bool(conn.exec_driver_sql(
                f"SELECT pg_has_role(current_user, '{ROLE}', 'MEMBER')").scalar())
    except Exception:  # noqa: BLE001 — the role does not exist
        return False


def catalog(db: Session) -> list[dict]:
    """The views a query may read, with their columns, as the editor lists them."""
    state = ensure_views(db)
    names = state["views"] if _is_pg(_engine(db)) else list(script_sql.VIEWS)
    return [{"name": n, "label": script_sql.VIEWS[n][0],
             "columns": [{"name": c, "description": d} for c, d in script_sql.VIEWS[n][1]]} for n in names]


# --- running ------------------------------------------------------------------------------------------------
def _cell(v: Any) -> Any:
    if isinstance(v, datetime):
        return iso(v)
    if isinstance(v, (date, time)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "(binary)"
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    return str(v)


def run_statements(checked: script_sql.Checked, use_role: bool) -> list[str]:
    """Exactly what runs, in order, inside one transaction that is always rolled back."""
    out = ["SET TRANSACTION READ ONLY",
           f"SET LOCAL statement_timeout = '{TIMEOUT}'",
           "SET LOCAL standard_conforming_strings = on",
           "SET LOCAL search_path = public"]
    if use_role:
        out.append(f"SET LOCAL ROLE {ROLE}")
    out.append(f"SELECT * FROM ({checked.sql}\n) AS hd_script_q LIMIT {MAX_ROWS + 1}")
    return out


_SETTINGS = 4  # the SET statements before the role and the query

_PG_SHOWN = {"42601", "42703", "42883", "42P01", "42803", "42804", "42P10", "42702", "42725"}


def _friendly(exc: Exception) -> str:
    orig = getattr(exc, "orig", exc)
    code = getattr(orig, "pgcode", None) or ""
    if code == "57014":
        return (f"The query ran longer than {TIMEOUT[:-1]} seconds and was stopped. "
                "Narrow it with a WHERE clause, or group the rows.")
    if code in ("42501", "25006"):
        return "This query tries to read or change something outside the report views. Only the views listed can be read."
    diag = getattr(orig, "diag", None)
    primary = getattr(diag, "message_primary", None)
    if (code in _PG_SHOWN or code.startswith("22")) and primary:
        return f"The query has an error: {primary}."
    return "The query could not run. Check it against the views and columns listed, then try again."


def execute(db: Session, checked: script_sql.Checked, conn=None, params: Optional[dict] = None) -> dict:
    """Run a checked query. ``conn``: for tests (a fake connection that records the statements).
    ``params``: bind values for a builder report's :p0 ... :lim (never part of the SQL text)."""
    state = ensure_views(db)
    own = conn is None
    if own:
        engine = _engine(db)
        if not _is_pg(engine):
            raise HTTPException(status_code=400, detail="Script reports need the PostgreSQL database.")
        conn = engine.connect()
    try:
        trans = conn.begin()
        try:
            stmts = run_statements(checked, state["role"])
            for stmt in stmts[:_SETTINGS]:  # READ ONLY must come before any query
                conn.exec_driver_sql(stmt)
            if checked.ctes:
                clash = conn.execute(text(
                    "SELECT table_name FROM information_schema.tables WHERE lower(table_name) = ANY(:n)"),
                    {"n": [c.lower() for c in checked.ctes]}).first()
                if clash:
                    raise script_sql.ScriptSqlError(
                        f"'{clash[0]}' is the name of a database table. Give the WITH part another name.")
            for stmt in stmts[_SETTINGS:-1]:  # the role
                conn.exec_driver_sql(stmt)
            res = conn.execute(text(stmts[-1]), params) if params else conn.exec_driver_sql(stmts[-1])
            columns = list(res.keys())
            rows = [[_cell(v) for v in r] for r in res.fetchall()]
        finally:
            trans.rollback()
    except script_sql.ScriptSqlError:
        raise
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 — the database refused or stopped the query
        logger.info("script_reports: query failed: %s", type(exc).__name__)
        raise script_sql.ScriptSqlError(_friendly(exc)) from exc
    finally:
        if own:
            conn.close()
    truncated = len(rows) > MAX_ROWS
    return {"columns": columns, "rows": rows[:MAX_ROWS], "truncated": truncated,
            "row_count": min(len(rows), MAX_ROWS), "read_only_role": bool(state["role"])}


def check(db: Session, sql: str) -> script_sql.Checked:
    allowed = {v["name"] for v in catalog(db)}
    if not allowed:
        raise HTTPException(status_code=503, detail=(
            "The report views are not set up on this workspace yet. They are created when the service starts; "
            "ask an administrator to restart it."))
    try:
        return script_sql.check(sql, allowed)
    except script_sql.ScriptSqlError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _run(db: Session, checked: script_sql.Checked, params: Optional[dict] = None) -> dict:
    try:
        return execute(db, checked, params=params) if params else execute(db, checked)
    except script_sql.ScriptSqlError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _stem(name: str) -> str:
    """A file name safe for a Content-Disposition header."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.")[:60] or "script-report"


def _headers(out: dict) -> list:
    from .tat import _safe  # a column alias can't start a spreadsheet formula either
    return [_safe(c) for c in out["columns"]] or ["(no columns)"]


def _file_rows(db: Session, out: dict) -> tuple[list, str]:
    """(result rows for a file, 'generated' stamp): dates in the house format, workspace time zone."""
    from ..report_scheduler import house_dates, tenant_tz
    from .tat import _safe
    name = tenant_tz.tenant_tz_name(db, tenant_id(db))
    tz = tenant_tz.zone(name)
    rows = [[_safe(house_dates.cell(c, tz)) for c in r] for r in out["rows"]]
    return rows, f"{house_dates.fmt_datetime(datetime.utcnow(), tz)} ({name})"


def _sha(sql: str) -> str:
    return hashlib.sha256(sql.encode("utf-8")).hexdigest()[:16]


def _audit(db: Session, tid, user, action: str, rid, after: dict) -> None:
    hd_audit(db, tenant_id=tid, actor_email=getattr(user, "email", None), action=action,
             entity="script_report", entity_id=rid, after=after)
    db.commit()


def file_for(db: Session, owner: Any, script_id: int, fmt: str, stem: str) -> tuple[Any, int, bool]:
    """(Starlette response with the file, rows, truncated) for a saved script report, as ``owner`` may see it.
    Raises ValueError with a message for the schedule's last-error line."""
    from ...routers.search_router import _report_export  # lazy: no load-time coupling
    tid = tenant_id(db)
    if not access(db, owner)[0]:
        raise ValueError("The schedule's owner no longer has access to Help Desk reports.")
    row = db.query(HDScriptReport).filter(HDScriptReport.tenant_id == tid, HDScriptReport.id == script_id).first()
    if row is None:
        raise ValueError("The script report this schedule uses was deleted. Pick another report.")
    if not visible(db, owner, row):
        raise ValueError("The schedule's owner can no longer see this report (it is private or no longer shared).")
    try:
        checked, params = prepared(db, row)
        out = execute(db, checked, params=params) if params else execute(db, checked)
    except script_sql.ScriptSqlError as exc:
        raise ValueError(f"The script report '{row.name}' could not run: {exc}") from exc
    rows, generated = _file_rows(db, out)
    info = [("Report", row.name), ("Rows", out["row_count"]), ("Generated", generated)]
    if out["truncated"]:
        info.append(("Note", f"Only the first {MAX_ROWS:,} rows are included."))
    resp = _report_export(_stem(stem), _headers(out), rows, fmt, title=row.name[:31], info=info)
    return resp, out["row_count"], out["truncated"]


def schedule_target(db: Session, user: Any, dataset: str) -> HDScriptReport:
    """The saved report a schedule's ``hd_script:<id>`` points at, if ``user`` may run it. ValueError if not."""
    if not access(db, user)[0]:
        raise ValueError("You need access to Help Desk reports to schedule a script report.")
    raw = dataset[len(SCHEDULE_PREFIX):]
    row = None
    if raw.isdigit():
        row = (db.query(HDScriptReport)
               .filter(HDScriptReport.tenant_id == tenant_id(db), HDScriptReport.id == int(raw)).first())
    if row is None or not visible(db, user, row):
        raise ValueError("That script report was not found. Save it first, then schedule it.")
    return row


def schedule_label(db: Session, dataset: str) -> str:
    try:
        raw = dataset[len(SCHEDULE_PREFIX):]
        row = db.query(HDScriptReport).filter(HDScriptReport.id == int(raw)).first() if raw.isdigit() else None
    except Exception:  # noqa: BLE001
        row = None
    return f"Script report: {row.name}" if row else "Script report (deleted)"


# --- API ------------------------------------------------------------------------------------------------------
router = APIRouter(prefix="/helpdesk/script-reports", tags=["Help Desk script reports"])


class SqlBody(BaseModel):
    sql: str = Field(..., min_length=1, max_length=script_sql.MAX_SQL)


class ReportBody(SqlBody):
    name: str = Field(..., min_length=1, max_length=200)
    description: Optional[str] = Field(None, max_length=500)


class ExportBody(SqlBody):
    format: str = Field("xlsx", pattern="^(csv|xlsx)$")


def _out(r: HDScriptReport) -> dict:
    return {"id": r.id, "name": r.name, "description": r.description, "sql": r.sql,
            "created_by": r.created_by, "updated_by": r.updated_by, "created_at": iso(r.created_at),
            "updated_at": iso(r.updated_at), "last_run_at": iso(r.last_run_at), "last_run_by": r.last_run_by,
            "last_row_count": r.last_row_count, "builder": bool(r.spec),
            "spec": json.loads(r.spec) if r.spec else None, "visibility": r.visibility or "workspace",
            "shared_role_id": r.shared_role_id}


def _get(db: Session, tid, rid: int, user: Any) -> HDScriptReport:
    row = db.query(HDScriptReport).filter(HDScriptReport.tenant_id == tid, HDScriptReport.id == rid).first()
    if row is None or not visible(db, user, row):
        raise HTTPException(status_code=404, detail="That script report no longer exists.")
    return row


def _clean_name(db: Session, tid, name: str, rid: Optional[int] = None) -> str:
    name = " ".join(name.split())
    if not name:
        raise HTTPException(status_code=400, detail="Give the report a name.")
    q = db.query(HDScriptReport).filter(HDScriptReport.tenant_id == tid, HDScriptReport.name == name)
    if rid is not None:
        q = q.filter(HDScriptReport.id != rid)
    if q.first():
        raise HTTPException(status_code=409, detail="A script report with this name already exists.")
    return name


def _preview(out: dict) -> dict:
    return {**out, "rows": out["rows"][:PREVIEW_ROWS], "shown": min(len(out["rows"]), PREVIEW_ROWS),
            "max_rows": MAX_ROWS}


@router.get("")
def list_reports(db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    _need(db, user, write=False)
    tid = tenant_id(db)
    rows = (db.query(HDScriptReport).filter(HDScriptReport.tenant_id == tid)
            .order_by(HDScriptReport.name.asc()).all())
    return {"reports": [{**_out(r), "can_edit": can_edit(db, user, r)} for r in rows if visible(db, user, r)],
            "views": catalog(db), "can_write": access(db, user)[1],
            "limits": {"max_rows": MAX_ROWS, "preview_rows": PREVIEW_ROWS, "timeout_seconds": int(TIMEOUT[:-1])}}


@router.post("/run")
def run_adhoc(body: SqlBody, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    _need(db, user, write=True)
    tid = tenant_id(db)
    checked = check(db, body.sql)
    out = _run(db, checked)
    _audit(db, tid, user, "script_report.run", None,
           {"query_sha": _sha(checked.sql), "views": checked.views, "rows": out["row_count"]})
    return _preview(out)


@router.post("/export")
def export_adhoc(body: ExportBody, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    from ...routers.search_router import _report_export
    _need(db, user, write=True)
    tid = tenant_id(db)
    checked = check(db, body.sql)
    out = _run(db, checked)
    _audit(db, tid, user, "script_report.export", None,
           {"query_sha": _sha(checked.sql), "views": checked.views, "rows": out["row_count"], "format": body.format})
    return _report_export(f"script-report-{datetime.utcnow():%Y-%m-%d}", _headers(out),
                          _file_rows(db, out)[0], body.format, title="Script report")


@router.post("")
def create_report(body: ReportBody, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    _need(db, user, write=True)
    tid = tenant_id(db)
    name = _clean_name(db, tid, body.name)
    checked = check(db, body.sql)
    row = HDScriptReport(tenant_id=tid, name=name, description=(body.description or "").strip() or None,
                         sql=checked.sql, created_by=user.email, updated_by=user.email)
    db.add(row)
    db.flush()
    _audit(db, tid, user, "script_report.create", row.id, {"query_sha": _sha(checked.sql), "views": checked.views})
    return _out(row)


@router.put("/{rid}")
def update_report(rid: int, body: ReportBody, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    _need(db, user, write=True)
    tid = tenant_id(db)
    row = _get(db, tid, rid, user)
    if row.spec:
        raise HTTPException(status_code=409, detail="This report was made with the report builder. Change it there.")
    name = _clean_name(db, tid, body.name, rid)
    checked = check(db, body.sql)
    before = {"query_sha": _sha(row.sql)}
    row.name, row.sql, row.updated_by = name, checked.sql, user.email
    row.description = (body.description or "").strip() or None
    hd_audit(db, tenant_id=tid, actor_email=user.email, action="script_report.update", entity="script_report",
             entity_id=rid, before=before, after={"query_sha": _sha(checked.sql), "views": checked.views})
    db.commit()
    return _out(row)


@router.delete("/{rid}")
def delete_report(rid: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    _need(db, user, write=False)
    tid = tenant_id(db)
    row = _get(db, tid, rid, user)
    if not can_edit(db, user, row):
        raise HTTPException(status_code=403, detail=(
            "Only the report's owner or a Help Desk administrator can delete it." if row.spec
            else "Only a Help Desk administrator can write or change script reports."))
    db.delete(row)
    _audit(db, tid, user, "script_report.delete", rid, {"query_sha": _sha(row.sql)})
    return {"ok": True, "id": rid}


@router.post("/{rid}/run")
def run_saved(rid: int, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    _need(db, user, write=False)
    tid = tenant_id(db)
    row = _get(db, tid, rid, user)
    try:
        checked, params = prepared(db, row)
    except script_sql.ScriptSqlError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    out = _run(db, checked, params)
    row.last_run_at, row.last_run_by, row.last_row_count = datetime.utcnow(), user.email, out["row_count"]
    _audit(db, tid, user, "script_report.run", rid, {"views": checked.views, "rows": out["row_count"]})
    return _preview(out)


@router.get("/{rid}/export")
def export_saved(rid: int, format: str = Query("xlsx", pattern="^(csv|xlsx)$"),
                 db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    _need(db, user, write=False)
    tid = tenant_id(db)
    row = _get(db, tid, rid, user)
    try:
        resp, n, _ = file_for(db, user, rid, format, row.name or "script-report")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _audit(db, tid, user, "script_report.export", rid, {"rows": n, "format": format})
    return resp
