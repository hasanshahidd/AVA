"""No-code report builder (Halo gap #3, row 62): a report picked from menus, compiled to one SELECT.

A person picks a dataset (one ``rpt_hd_*`` view), columns, typed filters, a group-by, one aggregate
(count / sum / avg / min / max / median), a sort and a chart. ``compile_spec`` turns that into SQL:

* every identifier (view, column, alias) comes from the view catalogue (script_sql.VIEWS) and is
  written double-quoted; anything else is refused before any SQL is made;
* every user value is a bind parameter (``:p0``, ``:p1`` ... and ``:lim``), never part of the text;
* the result must pass script_sql.check, the same read-only checker script reports use, and runs
  through script_reports.execute (READ ONLY, 15 s timeout, the ava_hd_report role, the row cap).

Saving, running, exporting and scheduling reuse the script-report store and endpoints
(grc_hd_script_report with ``spec`` set; schedule dataset ``hd_script:<id>``). A builder report
is private to its owner, or shared with one role by a Help Desk report admin.
"""
from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, Field

from . import script_sql

OPS: Dict[str, Tuple[str, ...]] = {
    "text": ("eq", "neq", "contains", "not_contains", "starts_with", "in", "is_empty", "not_empty"),
    "number": ("eq", "neq", "gt", "gte", "lt", "lte", "between", "is_empty", "not_empty"),
    "date": ("on", "before", "after", "between", "last_days", "is_empty", "not_empty"),
    "bool": ("is_true", "is_false", "is_empty"),
}
NO_VALUE = {"is_empty", "not_empty", "is_true", "is_false"}
AGGS = ("count", "sum", "avg", "min", "max", "median")
CHARTS = ("table", "bar", "line", "pie")
MAX_IN = 50
MAX_TEXT = 200
MAX_DAYS = 3650
_CMP = {"eq": "=", "neq": "<>", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}


class BuildError(ValueError):
    """A spec the builder refuses; the message is written for the person who built it."""


# ─── the catalogue: view -> {column: type} ────────────────────────────────────
_DATE_SUFFIX = ("_at", "_due", "_date", "_start", "_end")
_NUM_SUFFIX = ("_seconds", "_id", "_ids_count", "_tickets", "_days", "_total", "_value", "_rating")


def col_type(name: str, description: str) -> str:
    """text | number | date | bool, from the column's name and the view catalogue's description."""
    if "(true/false" in description:
        return "bool"
    if name.endswith(_DATE_SUFFIX):
        return "date"
    if name.endswith(_NUM_SUFFIX):
        return "number"
    return "text"


def catalog() -> Dict[str, Dict[str, str]]:
    return {v: {c: col_type(c, d) for c, d in cols} for v, (_, cols, _) in script_sql.VIEWS.items()}


# ─── the spec (validated at the API boundary) ─────────────────────────────────
class FilterSpec(BaseModel):
    column: str = Field(..., max_length=64)
    op: str = Field(..., max_length=20)
    value: Any = None


class AggregateSpec(BaseModel):
    fn: Literal["count", "sum", "avg", "min", "max", "median"] = "count"
    column: Optional[str] = Field(None, max_length=64)


class SortSpec(BaseModel):
    column: str = Field(..., max_length=64)
    dir: Literal["asc", "desc"] = "asc"


class BuilderSpec(BaseModel):
    dataset: str = Field(..., max_length=64)
    columns: List[str] = Field(default_factory=list, max_length=40)
    filters: List[FilterSpec] = Field(default_factory=list, max_length=20)
    group_by: List[str] = Field(default_factory=list, max_length=3)
    aggregate: Optional[AggregateSpec] = None
    sort: Optional[SortSpec] = None
    chart: Literal["table", "bar", "line", "pie"] = "table"
    limit: int = Field(1000, ge=1, le=10000)


# ─── compiling ─────────────────────────────────────────────────────────────────
def _q(name: str) -> str:
    return '"' + name + '"'  # only ever a catalogue name (letters, digits, _), never user text


def _day(v: Any, label: str) -> date:
    try:
        return date.fromisoformat(str(v)[:10])
    except (TypeError, ValueError):
        raise BuildError(f"The {label} filter needs a date like 2026-11-30.") from None


def _num(v: Any, label: str) -> float:
    try:
        n = float(v)
    except (TypeError, ValueError):
        raise BuildError(f"The {label} filter needs a number.") from None
    if not math.isfinite(n):
        raise BuildError(f"The {label} filter needs a number.")
    return n


def _txt(v: Any, label: str) -> str:
    if not isinstance(v, (str, int, float)) or isinstance(v, bool):
        raise BuildError(f"The {label} filter needs a text value.")
    s = str(v)
    if not s.strip() or len(s) > MAX_TEXT or "\x00" in s:
        raise BuildError(f"The {label} filter needs a text value of at most {MAX_TEXT} characters.")
    return s


def _pair(v: Any, label: str) -> tuple:
    if not isinstance(v, (list, tuple)) or len(v) != 2:
        raise BuildError(f"The {label} filter needs a from and a to value.")
    return v[0], v[1]


def _like(s: str) -> str:
    return s.replace("!", "!!").replace("%", "!%").replace("_", "!_")


def _where(f: FilterSpec, kind: str, params: dict, now: datetime) -> str:
    col, op, label = _q(f.column), f.op, f.column.replace("_", " ")

    def bind(v) -> str:
        name = f"p{len(params)}"
        params[name] = v
        return ":" + name

    if op == "is_empty":
        return f"COALESCE({col}, '') = ''" if kind == "text" else f"{col} IS NULL"
    if op == "not_empty":
        return f"COALESCE({col}, '') <> ''" if kind == "text" else f"{col} IS NOT NULL"
    if op == "is_true":
        return f"{col} IS TRUE"
    if op == "is_false":
        return f"{col} IS FALSE"
    if f.value is None or f.value == "" or f.value == []:
        raise BuildError(f"The {label} filter has no value.")
    if kind == "text":
        if op == "in":
            vals = f.value if isinstance(f.value, list) else [f.value]
            if not 1 <= len(vals) <= MAX_IN:
                raise BuildError(f"The {label} filter takes 1 to {MAX_IN} values.")
            return f"{col} IN ({', '.join(bind(_txt(v, label)) for v in vals)})"
        s = _txt(f.value, label)
        if op in ("eq", "neq"):
            return f"{col} {_CMP[op]} {bind(s)}"
        pattern = {"contains": f"%{_like(s)}%", "not_contains": f"%{_like(s)}%", "starts_with": f"{_like(s)}%"}[op]
        return f"{col} {'NOT ILIKE' if op == 'not_contains' else 'ILIKE'} {bind(pattern)} ESCAPE '!'"
    if kind == "number":
        if op == "between":
            a, b = _pair(f.value, label)
            return f"{col} BETWEEN {bind(_num(a, label))} AND {bind(_num(b, label))}"
        return f"{col} {_CMP[op]} {bind(_num(f.value, label))}"
    # date: whole days, UTC (the views hold naive UTC)
    if op == "last_days":
        n = _num(f.value, label)
        if n != int(n) or not 1 <= n <= MAX_DAYS:
            raise BuildError(f"The {label} filter takes a whole number of days from 1 to {MAX_DAYS}.")
        return f"{col} >= {bind(datetime.combine(now.date() - timedelta(days=int(n)), time.min))}"
    if op == "between":
        a, b = (_day(x, label) for x in _pair(f.value, label))
        if a > b:
            raise BuildError(f"The {label} filter's start must be on or before its end.")
        lo, hi = datetime.combine(a, time.min), datetime.combine(b + timedelta(days=1), time.min)
    else:
        d = datetime.combine(_day(f.value, label), time.min)
        lo, hi = {"on": (d, d + timedelta(days=1)), "before": (None, d), "after": (d + timedelta(days=1), None)}[op]
    parts = ([f"{col} >= {bind(lo)}"] if lo else []) + ([f"{col} < {bind(hi)}"] if hi else [])
    return " AND ".join(parts)


def _agg(a: AggregateSpec, types: Dict[str, str]) -> Tuple[str, str]:
    """(SQL expression, output column name)."""
    if a.column is None:
        if a.fn != "count":
            raise BuildError(f"Pick the column to {a.fn}.")
        return "count(*)", "count"
    kind = types.get(a.column)
    if kind is None:
        raise BuildError(f"'{a.column}' is not a column of this dataset.")
    ok = {"count": ("text", "number", "date", "bool"), "sum": ("number",), "avg": ("number",),
          "median": ("number",), "min": ("number", "date"), "max": ("number", "date")}[a.fn]
    if kind not in ok:
        raise BuildError(f"You cannot take the {a.fn} of '{a.column}' ({kind} column).")
    col, alias = _q(a.column), f"{a.fn}_{a.column}"
    if a.fn == "median":
        return f"percentile_cont(0.5) WITHIN GROUP (ORDER BY {col})", alias
    return f"{a.fn}({col})", alias


def compile_spec(spec: BuilderSpec, now: Optional[datetime] = None) -> Tuple[script_sql.Checked, dict, List[str]]:
    """(the checked query, its bind parameters, the output column names). BuildError if refused."""
    now = now or datetime.utcnow()
    views = catalog()
    if spec.dataset not in views:
        raise BuildError(f"'{spec.dataset}' is not a report dataset. Use one of: {', '.join(sorted(views))}.")
    types = views[spec.dataset]
    for name in [*spec.columns, *spec.group_by, *(f.column for f in spec.filters)]:
        if name not in types:
            raise BuildError(f"'{name}' is not a column of this dataset.")
    params: dict = {}
    where = []
    for f in spec.filters:
        if f.op not in OPS[types[f.column]]:
            raise BuildError(f"'{f.op}' is not a valid condition for '{f.column}' ({types[f.column]} column).")
        where.append(_where(f, types[f.column], params, now))

    if spec.group_by or spec.aggregate:
        expr, alias = _agg(spec.aggregate or AggregateSpec(), types)
        out = [*dict.fromkeys(spec.group_by), alias]
        select = [_q(c) for c in dict.fromkeys(spec.group_by)] + [f"{expr} AS {_q(alias)}"]
    else:
        out = list(dict.fromkeys(spec.columns))
        if not out:
            raise BuildError("Pick at least one column, or group the rows.")
        select = [_q(c) for c in out]
    sql = f"SELECT {', '.join(select)} FROM {spec.dataset}"
    if where:
        sql += " WHERE " + " AND ".join(f"({w})" for w in where)
    if spec.group_by:
        sql += " GROUP BY " + ", ".join(_q(c) for c in dict.fromkeys(spec.group_by))
    if spec.sort:
        if spec.sort.column not in out:
            raise BuildError(f"Sort by one of the report's columns: {', '.join(out)}.")
        sql += f" ORDER BY {_q(spec.sort.column)} {spec.sort.dir.upper()} NULLS LAST"
    elif spec.group_by:
        sql += f" ORDER BY {_q(out[-1])} DESC NULLS LAST"
    sql += " LIMIT :lim"
    params["lim"] = spec.limit
    try:
        checked = script_sql.check(sql, set(views))
    except script_sql.ScriptSqlError as exc:  # never expected: the builder only writes what the check allows
        raise BuildError(f"This report could not be built: {exc}") from exc
    return checked, params, out


# ─── API (the Reports page > Help Desk custom reports) ─────────────────────────
from fastapi import APIRouter, Depends, HTTPException  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from ...models import GRCUser, HDScriptReport, Role, get_db  # noqa: E402
from ...routers.auth_router import require_auth  # noqa: E402
from . import script_reports as SR  # noqa: E402
from .common import tenant_id  # noqa: E402

router = APIRouter(prefix="/helpdesk/report-builder", tags=["Help Desk report builder"])


class SpecBody(BaseModel):
    spec: BuilderSpec


class BuilderExportBody(SpecBody):
    format: Literal["csv", "xlsx"] = "xlsx"


class SaveBody(SpecBody):
    name: str = Field(..., min_length=1, max_length=200)
    description: Optional[str] = Field(None, max_length=500)
    visibility: Literal["private", "role"] = "private"
    shared_role_id: Optional[int] = None


def _compiled(spec: BuilderSpec) -> Tuple[script_sql.Checked, dict, List[str]]:
    try:
        return compile_spec(spec)
    except BuildError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _roles(db: Session, tid: int) -> List[Role]:
    return db.query(Role).filter((Role.tenant_id == tid) | (Role.tenant_id.is_(None))).order_by(Role.name).all()


def _check_share(db: Session, user: Any, tid: int, body: SaveBody, row: Optional[HDScriptReport]) -> Optional[int]:
    """The role id to store. Sharing with a role, or changing which role, needs a Help Desk report admin."""
    if body.visibility == "private":
        return None
    if body.shared_role_id is None:
        raise HTTPException(status_code=400, detail="Pick the role to share this report with.")
    unchanged = row is not None and row.visibility == "role" and row.shared_role_id == body.shared_role_id
    if not unchanged and not SR.access(db, user)[1]:
        raise HTTPException(status_code=403, detail="Only a Help Desk administrator can share a report with a role.")
    if body.shared_role_id not in {r.id for r in _roles(db, tid)}:
        raise HTTPException(status_code=400, detail="That role does not exist.")
    return body.shared_role_id


def _audit(db: Session, tid, user, action: str, rid, spec: BuilderSpec, checked, **extra) -> None:
    SR._audit(db, tid, user, action, rid, {"dataset": spec.dataset, "query_sha": SR._sha(checked.sql), **extra})


@router.get("/catalog")
def builder_catalog(db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    """The datasets (report views) with each column's type, the conditions per type, and the share roles."""
    SR._need(db, user, write=False)
    tid = tenant_id(db)
    types = catalog()
    admin = SR.access(db, user)[1]
    return {
        "datasets": [{"name": v["name"], "label": v["label"],
                      "columns": [{**c, "type": types[v["name"]][c["name"]]} for c in v["columns"]]}
                     for v in SR.catalog(db)],
        "ops": OPS, "aggregates": AGGS, "charts": CHARTS, "can_share": admin,
        "roles": [{"id": r.id, "name": r.name} for r in _roles(db, tid)] if admin else [],
    }


@router.post("/preview")
def preview(body: SpecBody, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    SR._need(db, user, write=False)
    tid = tenant_id(db)
    checked, params, cols = _compiled(body.spec)
    out = SR._run(db, checked, params)
    _audit(db, tid, user, "report_builder.run", None, body.spec, checked, rows=out["row_count"])
    return SR._preview(out)


@router.post("/export")
def export(body: BuilderExportBody, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    from ...routers.search_router import _report_export
    SR._need(db, user, write=False)
    tid = tenant_id(db)
    checked, params, _ = _compiled(body.spec)
    out = SR._run(db, checked, params)
    _audit(db, tid, user, "report_builder.export", None, body.spec, checked, rows=out["row_count"], format=body.format)
    return _report_export(f"hd-report-{datetime.utcnow():%Y-%m-%d}", SR._headers(out),
                          SR._file_rows(db, out)[0], body.format, title="Help Desk report")


@router.post("")
def save(body: SaveBody, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    SR._need(db, user, write=False)
    tid = tenant_id(db)
    name = SR._clean_name(db, tid, body.name)
    role_id = _check_share(db, user, tid, body, None)
    checked, _, _ = _compiled(body.spec)
    row = HDScriptReport(tenant_id=tid, name=name, description=(body.description or "").strip() or None,
                         sql=checked.sql, spec=body.spec.model_dump_json(), visibility=body.visibility,
                         shared_role_id=role_id, created_by=user.email, updated_by=user.email)
    db.add(row)
    db.flush()
    _audit(db, tid, user, "report_builder.create", row.id, body.spec, checked, visibility=body.visibility,
           shared_role_id=role_id)
    return {**SR._out(row), "can_edit": True}


@router.put("/{rid}")
def update(rid: int, body: SaveBody, db: Session = Depends(get_db), user: GRCUser = Depends(require_auth)):
    SR._need(db, user, write=False)
    tid = tenant_id(db)
    row = SR._get(db, tid, rid, user)
    if not row.spec:
        raise HTTPException(status_code=409, detail="This is a SQL script report. Change it in the SQL editor.")
    if not SR.can_edit(db, user, row):
        raise HTTPException(status_code=403, detail="Only the report's owner or a Help Desk administrator can change it.")
    name = SR._clean_name(db, tid, body.name, rid)
    role_id = _check_share(db, user, tid, body, row)
    checked, _, _ = _compiled(body.spec)
    row.name, row.sql, row.spec, row.updated_by = name, checked.sql, body.spec.model_dump_json(), user.email
    row.description = (body.description or "").strip() or None
    row.visibility, row.shared_role_id = body.visibility, role_id
    _audit(db, tid, user, "report_builder.update", rid, body.spec, checked, visibility=body.visibility,
           shared_role_id=role_id)
    return {**SR._out(row), "can_edit": True}
