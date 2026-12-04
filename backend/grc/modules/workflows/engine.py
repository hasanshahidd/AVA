"""The workflow engine: validate graphs, start runs, execute nodes, resume waits/approvals.

Node types
  trigger    root; nothing to execute
  condition  config {match: all|any, rules: [{field, op, value}]}           -> edge "true" / "false"
  switch     config {value: "{{payload.severity}}", cases: ["critical", ...]} -> edge = matched case / "default"
  action     config {action: "<key>", params: {...}}  output stored in vars[<node id>]
  wait       config {amount: 2, unit: minutes|hours|days}                     -> waits, then edge ""
  approval   config {approver_user_ids, title, message, timeout_hours, on_timeout: reject|approve}
             -> waits for a decision, then edge "approved" / "rejected"
  for_each   config {items: "{{payload.ids}}"} -> one child run per item down edge "each"
             ({{item}} inside it), parent continues on "done" without waiting for children
  end        finishes the run

Any failing node follows its "error" edge if it has one, otherwise the run fails.
Every executed node is a wf_steps row; the run commits after each step.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import update
from sqlalchemy.orm import Session

from . import actions as A
from .hooks import emit
from . import formulas as F
from .models import WfApproval, WfEvent, WfRun, WfStep, WfWorkflow
from .triggers import EVENT_NAMES

logger = logging.getLogger(__name__)

NODE_TYPES = {"trigger", "condition", "switch", "action", "wait", "approval", "for_each", "end",
              "parallel", "wait_until", "subflow", "set_vars", "business_hours", "note"}  # note: canvas comment, never runs
MAX_PARALLEL_BRANCHES = 5
MAX_SUBFLOW_DEPTH = 5
# Wait-until may only poll read-only lookups (polling must never change anything)
CHECK_ACTIONS = {"helpdesk.lookup_ticket", "helpdesk.find_open_ticket", "vulnerability.lookup", "vulnerability.linked_ticket",
                 "vulnerability.search", "asset.lookup", "asset.find", "asset.search"}
TERMINAL = ("completed", "failed", "cancelled")
OPS = {"eq", "ne", "gt", "gte", "lt", "lte", "in", "not_in", "contains", "not_contains", "exists", "not_exists"}
MAX_STEPS_PER_ADVANCE = 100
MAX_FOR_EACH_ITEMS = 200
MAX_STEPS_PER_RUN = 500  # loop guard across resumes
MAX_RETRY_ATTEMPTS = 10
DEFAULT_RETRY_DELAYS = [5, 15, 30]  # minutes between automatic retries of a failed action
ACTIVE = ("running", "waiting")


def simulated_output(name: str) -> Any:
    """Dry-run stand-in for an action output, typed by its name (lists stay empty: no fan-out)."""
    if name == "ids" or name.endswith("_ids"):
        return []
    if name in ("count", "rows") or name.endswith("_count"):
        return 0
    if name in ("found", "ok", "sent", "started", "is_open", "created"):
        return True
    return f"<{name}>"


def retry_policy(cfg: dict) -> Tuple[int, List[float]]:
    """(attempts, delays in minutes) from an action node's config; attempts 1 = no retry."""
    r = cfg.get("retry") or {}
    try:
        attempts = int(r.get("attempts") or 1)
    except (TypeError, ValueError):
        attempts = 1
    attempts = max(1, min(attempts, MAX_RETRY_ATTEMPTS))
    delays = [d for d in (_num(x) for x in (r.get("delays_minutes") or DEFAULT_RETRY_DELAYS)) if d is not None and d >= 0]
    return attempts, (delays or DEFAULT_RETRY_DELAYS)

_TPL = re.compile(r"\{\{\s*([\w.\-]+)\s*\}\}")


# ── templates & conditions ─────────────────────────────────────────────────

def _lookup(scope: Dict[str, Any], path: str) -> Any:
    cur: Any = scope
    for part in path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit():
            i = int(part)
            cur = cur[i] if i < len(cur) else None
        else:
            return None
    return cur


def _secret_ref(m: "re.Match", scope: Dict[str, Any]) -> bool:
    """{{secret.x}} stays literal unless the caller put the decrypted secrets in scope (only the
    integration steps do, at call time). So secrets never land in step params, outputs or logs."""
    return m.group(1).startswith("secret.") and "secret" not in scope


def _kept(m: "re.Match") -> str:
    return "{{" + m.group(1) + "}}"


def _text(x: Any) -> str:
    """A list inside text reads "a, b", not Python's "['a', 'b']"."""
    return ", ".join(str(i) for i in x) if isinstance(x, (list, tuple)) else str(x)


def resolve(value: Any, scope: Dict[str, Any]) -> Any:
    """Fill {{path}} templates. A string that is exactly one template keeps the raw type."""
    if isinstance(value, str):
        m = _TPL.fullmatch(value.strip())
        if m:
            return _kept(m) if _secret_ref(m, scope) else _lookup(scope, m.group(1))
        return _TPL.sub(lambda mm: _kept(mm) if _secret_ref(mm, scope)
                        else "" if (x := _lookup(scope, mm.group(1))) is None else _text(x), value)
    if isinstance(value, dict):
        return {k: resolve(v, scope) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve(v, scope) for v in value]
    return value


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _cmp(op: str, left: Any, right: Any) -> bool:
    if op == "exists":
        return left not in (None, "", [])
    if op == "not_exists":
        return left in (None, "", [])
    if op in ("in", "not_in"):
        items = right if isinstance(right, list) else [s.strip() for s in str(right or "").split(",")]
        hit = str(left).lower() in [str(i).lower() for i in items]
        return hit if op == "in" else not hit
    if op in ("contains", "not_contains"):
        hit = str(right or "").lower() in (str(left).lower() if left is not None else "")
        return hit if op == "contains" else not hit
    if op in ("gt", "gte", "lt", "lte"):
        a, b = _num(left), _num(right)
        if a is None or b is None:
            return False
        return {"gt": a > b, "gte": a >= b, "lt": a < b, "lte": a <= b}[op]
    # eq / ne: case-insensitive string compare, bools/numbers normalised
    def norm(v):
        if isinstance(v, bool):
            return str(v).lower()                      # True == "true"
        n = _num(v)
        if n is not None:
            return str(n)                              # 5 == "5" == 5.0
        return str(v if v is not None else "").strip().lower()
    eq = norm(left) == norm(right)
    return eq if op == "eq" else not eq


def eval_rules(spec: Optional[dict], scope: Dict[str, Any]) -> bool:
    spec = spec or {}
    rules = spec.get("rules") or []
    if not rules:
        return True
    results = []
    for r in rules:
        field = str(r.get("field") or "")
        if not field.startswith(("payload.", "vars.", "item", "run.")):
            field = "payload." + field
        results.append(_cmp(r.get("op") or "eq", _lookup(scope, field), resolve(r.get("value"), scope)))
    return any(results) if spec.get("match") == "any" else all(results)


# ── validation ─────────────────────────────────────────────────────────────

def validate(wf_fields: dict) -> List[str]:
    """Problems that block enabling a workflow (empty list = valid)."""
    errs: List[str] = []
    ttype = wf_fields.get("trigger_type")
    if ttype not in ("event", "schedule", "manual", "webhook"):
        errs.append("Pick a trigger type")
    if ttype == "event" and wf_fields.get("trigger_event") not in EVENT_NAMES:
        errs.append("Pick a trigger event")
    if ttype == "schedule":
        try:
            next_fire(wf_fields.get("schedule_cron") or "", datetime.utcnow(), wf_fields.get("timezone"))
        except Exception:  # noqa: BLE001
            errs.append("Schedule must be a valid 5-field cron expression, e.g. '0 8 * * 1'")
    if not F.valid_timezone(wf_fields.get("timezone")):
        errs.append("Pick a valid time zone")
    errs += F.check_hours(wf_fields.get("business_hours"))
    for r in (wf_fields.get("trigger_filter") or {}).get("rules") or []:
        if r.get("op") not in OPS:
            errs.append(f"Unknown filter operator '{r.get('op')}'")

    g = wf_fields.get("graph") or {}
    nodes = g.get("nodes") or []
    ids = [n.get("id") for n in nodes]
    if len(ids) != len(set(ids)) or any(not i for i in ids):
        errs.append("Every node needs a unique id")
    by_id = {n.get("id"): n for n in nodes}
    roots = [n for n in nodes if n.get("type") == "trigger"]
    if len(roots) != 1:
        errs.append("The graph needs exactly one trigger node")
    for e in g.get("edges") or []:
        if e.get("source") not in by_id or e.get("target") not in by_id:
            errs.append(f"Edge {e.get('source')} -> {e.get('target')} points at a missing node")
    for n in nodes:
        t, c, name = n.get("type"), n.get("config") or {}, n.get("label") or n.get("id")
        if t not in NODE_TYPES:
            errs.append(f"'{name}': unknown node type '{t}'")
        elif t == "note":
            if any(n.get("id") in (e.get("source"), e.get("target")) for e in g.get("edges") or []):
                errs.append(f"'{name}': a note can't be connected to steps")
            if len(str(c.get("text") or "")) > 2000:
                errs.append(f"'{name}': note is longer than 2000 characters")
        elif t == "action":
            a = A.ACTIONS.get(c.get("action"))
            if not a:
                errs.append(f"'{name}': pick an action")
            elif a.get("hidden") and not wf_fields.get("system"):
                errs.append(f"'{name}': '{c.get('action')}' is only for CAIVA's built-in workflows")
            else:
                for p in a["params"]:
                    if p.get("required") and (c.get("params") or {}).get(p["key"]) in (None, "", []):
                        errs.append(f"'{name}': '{p['label']}' is required")
        elif t == "condition":
            if not c.get("rules"):
                errs.append(f"'{name}': add at least one rule")
            for r in c.get("rules") or []:
                if r.get("op") not in OPS:
                    errs.append(f"'{name}': unknown operator '{r.get('op')}'")
        elif t == "switch" and not c.get("value"):
            errs.append(f"'{name}': choose the value to switch on")
        elif t == "wait":
            if (_num(c.get("amount")) or 0) <= 0 or c.get("unit") not in ("minutes", "hours", "days"):
                errs.append(f"'{name}': wait needs an amount and a unit")
        elif t == "approval":
            if not c.get("approver_user_ids"):
                errs.append(f"'{name}': pick at least one approver")
            if not c.get("title"):
                errs.append(f"'{name}': approval needs a title")
        elif t == "for_each" and not c.get("items"):
            errs.append(f"'{name}': set the list to loop over")
        elif t == "parallel":
            b = _branches(c)
            if not 2 <= b <= MAX_PARALLEL_BRANCHES:
                errs.append(f"'{name}': parallel needs 2 to {MAX_PARALLEL_BRANCHES} branches")
        elif t == "wait_until":
            chk = c.get("check") or {}
            if chk.get("action") not in CHECK_ACTIONS:
                errs.append(f"'{name}': pick what to check (a lookup)")
            else:
                for p in A.ACTIONS[chk["action"]]["params"]:
                    if p.get("required") and (chk.get("params") or {}).get(p["key"]) in (None, "", []):
                        errs.append(f"'{name}': '{p['label']}' is required")
            if not c.get("rules"):
                errs.append(f"'{name}': add the condition to wait for")
            for r in c.get("rules") or []:
                if r.get("op") not in OPS:
                    errs.append(f"'{name}': unknown operator '{r.get('op')}'")
            ev, to = _num(c.get("every_minutes")), _num(c.get("timeout_hours"))
            if ev is None or not 1 <= ev <= 1440:
                errs.append(f"'{name}': check every 1 to 1440 minutes")
            if to is None or not 0 < to <= 720:
                errs.append(f"'{name}': give up after 1 to 720 hours")
        elif t == "subflow":
            wid = c.get("workflow_id")
            if not isinstance(wid, int) or isinstance(wid, bool) or wid < 1:
                errs.append(f"'{name}': pick the workflow to run")
            elif wid == wf_fields.get("id"):
                errs.append(f"'{name}': a workflow can't call itself")
            if not isinstance(c.get("payload") or {}, dict):
                errs.append(f"'{name}': data to pass must be a list of name/value pairs")
        elif t == "set_vars":
            rows = c.get("assignments") or []
            if not rows:
                errs.append(f"'{name}': add at least one variable")
            seen_names = set()
            for row in rows:
                nm = str(row.get("name") or "")
                if not F.NAME_RE.match(nm):
                    errs.append(f"'{name}': variable name '{nm}' must start with a letter (letters, digits, _)")
                elif nm in seen_names:
                    errs.append(f"'{name}': variable '{nm}' is set twice")
                seen_names.add(nm)
                try:
                    F.check(str(row.get("formula") or ""))
                except F.FormulaError as e:
                    errs.append(f"'{name}': {nm}: {e}")

    for n in nodes:
        if n.get("type") == "parallel":
            done = _reach(g, [e.get("target") for e in g.get("edges") or [] if e.get("source") == n.get("id") and e.get("label") in ("done", "error")])
            br = _reach(g, [e.get("target") for e in g.get("edges") or []
                            if e.get("source") == n.get("id") and str(e.get("label", "")).startswith("branch_")])
            if done & br:
                errs.append(f"'{n.get('label') or n.get('id')}': branches must end on their own; continue after the "
                            f"'done' output instead of joining them")

    # A For each / Parallel step must not lead back to itself: every child would spawn more children.
    for n in nodes:
        if n.get("type") in ("for_each", "parallel"):
            out = [e.get("target") for e in g.get("edges") or [] if e.get("source") == n.get("id")
                   and (e.get("label") == "each" or str(e.get("label", "")).startswith("branch_"))]
            if n.get("id") in _reach(g, out):
                errs.append(f"'{n.get('label') or n.get('id')}': its steps lead back to itself, which would start "
                            f"runs without end; end the loop or continue after 'done'")

    # Steps that need a human go-ahead: they must be unreachable from the trigger
    # without passing an Approval's "approved" output.
    gated = {n.get("id") for n in nodes if n.get("type") == "action"
             and (A.ACTIONS.get((n.get("config") or {}).get("action")) or {}).get("needs_approval")}
    if gated and roots:
        seen, stack = set(), [roots[0].get("id")]
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            for e in g.get("edges") or []:
                if e.get("source") == cur and not (
                        (by_id.get(cur) or {}).get("type") == "approval" and e.get("label") == "approved"):
                    stack.append(e.get("target"))
        for nid in gated & seen:
            errs.append(f"'{by_id[nid].get('label') or nid}': must come after an Approval step's 'approved' output")
        # ...and that go-ahead must come from a named person: not auto-approved, not picked by event data
        for n in nodes:
            c = n.get("config") or {}
            if n.get("type") != "approval":
                continue
            if c.get("on_timeout") == "approve":
                errs.append(f"'{n.get('label') or n.get('id')}': this workflow has a step that needs a person's "
                            f"go-ahead, so its approvals can't approve on their own when they time out")
            if "{{" in json.dumps(c.get("approver_user_ids")):
                errs.append(f"'{n.get('label') or n.get('id')}': pick the approvers; they can't come from event data "
                            f"in a workflow with a step that needs a go-ahead")
    return errs


def issues(wf_fields: dict) -> List[dict]:
    """validate(), with each problem tied to the step(s) it is about (for red marks on the canvas).
    Step messages start with "'<label or id>': "; workflow-level ones get no step."""
    nodes = (wf_fields.get("graph") or {}).get("nodes") or []
    out = []
    for msg in validate(wf_fields):
        m = re.match(r"^'(.+?)': ", msg)
        ids = [n.get("id") for n in nodes if m and m.group(1) in ((n.get("label") or n.get("id")), n.get("id"))]
        out.append({"message": msg, "node_ids": ids})
    return out


def _reach(g: dict, starts: List[Optional[str]]) -> set:
    seen, stack = set(), [s for s in starts if s]
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        stack += [e.get("target") for e in g.get("edges") or [] if e.get("source") == cur]
    return seen


def _branches(c: dict) -> int:
    try:
        return int(c.get("branches") or 2)
    except (TypeError, ValueError):
        return 0


_DOW = ["sun", "mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def _dow_names(field: str) -> str:
    out: List[str] = []
    for part in field.split(","):
        m = re.fullmatch(r"([0-7])-([0-7])(?:/(\d+))?", part)
        if m:
            a, b, step = int(m.group(1)), int(m.group(2)), int(m.group(3) or 1)
            if a > b or step < 1:
                raise ValueError(f"bad day-of-week range '{part}'")
            out += [_DOW[d] for d in range(a, b + 1, step)]
        elif re.fullmatch(r"[0-7]", part):
            out.append(_DOW[int(part)])
        else:
            out.append(part)  # *, */2, names
    return ",".join(dict.fromkeys(out))


def next_fire(cron: str, after: datetime, tz: Optional[str] = None) -> datetime:
    """Next fire time (naive UTC) for a standard 5-field crontab, strictly after `after`.

    APScheduler numbers weekdays 0=Monday, standard cron 0/7=Sunday, 1=Monday, so the
    day-of-week digits are rewritten to day names first; numeric ranges (0-6, 1-5/2) are
    expanded to lists, because 'sun-sat' would be a backwards range in APScheduler."""
    from apscheduler.triggers.cron import CronTrigger
    parts = cron.split()
    if len(parts) != 5:
        raise ValueError("cron needs 5 fields")
    parts[4] = _dow_names(parts[4])
    trig = CronTrigger.from_crontab(" ".join(parts), timezone=F.zone(tz))  # tz: the workflow's local time (DST aware)
    nxt = trig.get_next_fire_time(None, after.replace(tzinfo=timezone.utc) + timedelta(seconds=1))
    if nxt is None:
        raise ValueError("cron never fires")
    return nxt.astimezone(timezone.utc).replace(tzinfo=None)


# ── runs ───────────────────────────────────────────────────────────────────

def _first_after(graph: dict, node_id: str, label: str = "") -> Optional[str]:
    edges = graph.get("edges") or []
    for e in edges:
        if e.get("source") == node_id and (e.get("label") or "") == label:
            return e.get("target")
    return None


def _node(graph: dict, node_id: str) -> Optional[dict]:
    for n in graph.get("nodes") or []:
        if n.get("id") == node_id:
            return n
    return None


def at_capacity(db: Session, wf: WfWorkflow, exclude_run_id: Optional[int] = None) -> bool:
    """True when the workflow already has max_concurrent_runs top-level runs in flight."""
    limit = wf.max_concurrent_runs
    if not limit or limit < 1:
        return False
    q = db.query(WfRun.id).filter(WfRun.workflow_id == wf.id, WfRun.parent_run_id.is_(None), WfRun.status.in_(ACTIVE))
    if exclude_run_id:
        q = q.filter(WfRun.id != exclude_run_id)
    return q.count() >= limit


def start_run(db: Session, wf: WfWorkflow, *, trigger_type: str, payload: Optional[dict] = None,
              event_name: Optional[str] = None, event_id: Optional[int] = None, user_id: Optional[int] = None,
              correlation_id: Optional[str] = None, run_now: bool = True, dry_run: bool = False) -> WfRun:
    graph = wf.graph or {}
    if run_now and at_capacity(db, wf):
        run_now = False  # over the limit: wait in the queue; the runtime starts it when a slot frees
    root = next((n for n in graph.get("nodes") or [] if n.get("type") == "trigger"), None)
    run = WfRun(tenant_id=wf.tenant_id, workflow_id=wf.id, workflow_version=wf.version, trigger_type=trigger_type,
                event_name=event_name, event_id=event_id, payload=payload or {}, vars={}, graph=graph,
                # run_now: never 'queued', or the runtime could claim and execute it a second time
                correlation_id=correlation_id, started_by_id=user_id, status="running" if run_now else "queued",
                dry_run=bool(dry_run),
                current_node_id=_first_after(graph, root["id"]) if root else None)
    db.add(run)
    wf.last_run_at = datetime.utcnow()
    db.commit()
    if run_now:
        advance(db, run)
    return run


def _scope(run: WfRun) -> Dict[str, Any]:
    v = run.vars or {}
    return {"payload": run.payload or {}, "vars": v, "item": v.get("item"),
            "run": {"id": run.id, "workflow_id": run.workflow_id}}


def _finish(db: Session, run: WfRun, status: str, error: Optional[str] = None) -> None:
    run.status = status
    run.error = error
    run.current_node_id = None
    run.resume_at = None
    run.finished_at = datetime.utcnow()
    if status == "failed" and not run.dry_run:
        wf = db.query(WfWorkflow).filter(WfWorkflow.id == run.workflow_id).first()
        if wf and wf.trigger_event != "workflow.run_failed":  # never loop on our own failures
            emit(db, run.tenant_id, "workflow.run_failed",
                 {"workflow_id": run.workflow_id, "workflow_name": wf.name, "run_id": run.id, "error": error})


def _exec_node(db: Session, run: WfRun, node: dict, wf_name: str) -> Tuple[str, Optional[str], Any, Optional[str]]:
    """-> (status: completed|waiting|failed, edge label, output, error)."""
    t, c, scope = node.get("type"), node.get("config") or {}, _scope(run)
    resuming = run.resume_edge is not None

    if t == "condition":
        ok = eval_rules(c, scope)
        return "completed", "true" if ok else "false", {"result": ok}, None

    if t == "switch":
        val = resolve(c.get("value"), scope)
        for case in c.get("cases") or []:
            if str(case).strip().lower() == str(val if val is not None else "").strip().lower():
                return "completed", str(case), {"value": val}, None
        return "completed", "default", {"value": val}, None

    if t == "action":
        spec = A.ACTIONS.get(c.get("action"))
        if not spec:
            return "failed", None, None, f"Unknown action '{c.get('action')}'"
        params = resolve(c.get("params") or {}, scope)
        if run.dry_run:  # simulate: show what would be called, touch nothing
            out = {o: simulated_output(o) for o in spec.get("outputs") or []}
            run.vars = {**(run.vars or {}), node["id"]: out}
            return "completed", "", {"params": params, "result": out, "simulated": True}, None
        # No savepoint: some CAIVA services commit themselves (e.g. Help Desk create_ticket).
        # Previous steps are already committed, so a rollback only undoes this action.
        try:
            out = spec["fn"](A.ActionContext(db, run.tenant_id, run.id, wf_name, raw=c.get("params") or {}, scope=scope), params) or {}
        except Exception as e:  # noqa: BLE001
            db.rollback()
            if isinstance(e, A.ActionError):
                err = str(e)
            else:
                logger.exception("workflows: action %s crashed (run %s)", c.get("action"), run.id)
                err = f"{type(e).__name__}: {e}"
            return _retry_or_fail(run, node, c, params, err)
        attempts = {k: v for k, v in ((run.vars or {}).get("_attempts") or {}).items() if k != node["id"]}
        run.vars = {**(run.vars or {}), node["id"]: out, "_attempts": attempts}
        return "completed", "", {"params": params, "result": out}, None

    if t == "wait":
        if resuming:
            return "completed", "", None, None
        if run.dry_run:
            return "completed", "", {"simulated": True, "skipped": f"{c.get('amount')} {c.get('unit', 'minutes')}"}, None
        mins = float(c.get("amount") or 0) * {"minutes": 1, "hours": 60, "days": 1440}[c.get("unit", "minutes")]
        run.resume_at = datetime.utcnow() + timedelta(minutes=mins)
        return "waiting", None, {"until": run.resume_at.isoformat()}, None

    if t == "approval":
        if resuming:
            return "completed", run.resume_edge, {"decision": run.resume_edge}, None
        if run.dry_run:  # no one is asked; follow the approved path so the main flow is shown
            run.vars = {**(run.vars or {}), node["id"]: {"decision": "approved", "simulated": True}}
            return "completed", "approved", {"decision": "approved", "simulated": True}, None
        approvers = A._ids(resolve(c.get("approver_user_ids"), scope))
        if not approvers:
            return "failed", None, None, "Approval has no approvers"
        hours = _num(c.get("timeout_hours"))
        due = datetime.utcnow() + timedelta(hours=hours) if hours and hours > 0 else None
        title = str(resolve(c.get("title") or "Approval needed", scope))[:300]
        message = resolve(c.get("message") or "", scope)
        appr = WfApproval(tenant_id=run.tenant_id, run_id=run.id, node_id=node["id"], title=title, message=message,
                          approver_user_ids=approvers, on_timeout=c.get("on_timeout") or "reject", due_at=due,
                          meta=resolve(c.get("meta") or {}, scope))
        db.add(appr)
        db.flush()
        for uid in approvers:
            A.bell(db, run.tenant_id, uid, f"Approval needed: {title}", str(message or ""), "warning",
                   "/workflows?tab=approvals")
        run.resume_at = due
        return "waiting", None, {"approval_id": appr.id, "approvers": approvers}, None

    if t in ("for_each", "parallel", "subflow") and not resuming and _child_runs_active(db, run.tenant_id) >= MAX_ACTIVE_CHILD_RUNS:
        return "failed", None, None, f"Too many sub-runs in progress (over {MAX_ACTIVE_CHILD_RUNS}); try again later"

    if t == "for_each":
        items = resolve(c.get("items"), scope)
        if isinstance(items, str):
            items = [s.strip() for s in items.split(",") if s.strip()]
        if not isinstance(items, list):
            items = [] if items is None else [items]
        if len(items) > MAX_FOR_EACH_ITEMS:
            return "failed", None, None, f"Too many items ({len(items)} > {MAX_FOR_EACH_ITEMS})"
        body = _first_after(run.graph or {}, node["id"], "each")
        children = []
        if body:
            for it in items:
                child = WfRun(tenant_id=run.tenant_id, workflow_id=run.workflow_id, workflow_version=run.workflow_version,
                              trigger_type=run.trigger_type, event_name=run.event_name, payload=run.payload,
                              vars={**(run.vars or {}), "item": it}, graph=run.graph, parent_run_id=run.id,
                              correlation_id=run.correlation_id, status="queued", current_node_id=body,
                              dry_run=run.dry_run)
                db.add(child)
                children.append(child)
            db.flush()
        return "completed", "done", {"items": len(items), "child_run_ids": [ch.id for ch in children]}, None

    if t == "set_vars":
        values = dict((run.vars or {}).get("var") or {})
        for row in c.get("assignments") or []:
            try:
                values[str(row.get("name"))] = F.evaluate(str(row.get("formula") or ""), {**scope, "vars": {**scope["vars"], "var": values}}, _lookup)
            except F.FormulaError as e:
                return "failed", None, {"variable": row.get("name")}, f"{row.get('name')}: {e}"
        run.vars = {**(run.vars or {}), "var": values}
        return "completed", "", {"set": {str(r.get("name")): values.get(str(r.get("name"))) for r in c.get("assignments") or []}}, None

    if t == "business_hours":
        if resuming:
            return "completed", "", {"resumed_at": datetime.utcnow().isoformat()}, None
        wf = db.get(WfWorkflow, run.workflow_id)
        tz, bh = (wf.timezone, wf.business_hours) if wf else (None, None)
        now = datetime.utcnow()
        if run.dry_run or F.in_business_hours(now, bh, tz):
            return "completed", "", {"in_hours": True, "simulated": bool(run.dry_run)}, None
        try:
            run.resume_at = F.next_business_start(now, bh, tz)
        except F.FormulaError as e:
            return "failed", None, None, str(e)
        return "waiting", None, {"until": run.resume_at.isoformat(), "timezone": tz or "UTC"}, None

    if t == "wait_until":
        return _wait_until(db, run, node, c, scope, wf_name)

    if t in ("parallel", "subflow"):
        if resuming:  # the runtime resumes it once every child run has finished
            result = (run.vars or {}).get(node["id"])
            if run.resume_edge == "error" and not _first_after(run.graph or {}, node["id"], "error"):
                what = "A parallel branch" if t == "parallel" else "The sub-workflow"
                detail = (result or {}).get("error") or next((b.get("error") for b in (result or {}).get("branches") or []
                                                             if b.get("error")), None)
                return "failed", None, result, f"{what} failed" + (f": {detail}" if detail else "")
            return "completed", run.resume_edge, result, None
        return _spawn(db, run, node, c, scope)

    if t == "note":  # comments are never connected; harmless if one is ever reached
        return "completed", "", None, None

    if t == "end":
        return "completed", None, None, None

    return "failed", None, None, f"Unknown node type '{t}'"


def _wait_until(db: Session, run: WfRun, node: dict, c: dict, scope: dict, wf_name: str):
    """Poll a read-only lookup every N minutes until the rules match ('met') or time runs out ('timeout')."""
    nid = node["id"]
    deadlines = dict((run.vars or {}).get("_until") or {})
    now = datetime.utcnow()
    if nid not in deadlines:
        deadlines[nid] = (now + timedelta(hours=_num(c.get("timeout_hours")) or 72)).isoformat()
    chk = c.get("check") or {}
    spec = A.ACTIONS.get(chk.get("action"))
    if not spec or chk.get("action") not in CHECK_ACTIONS:
        return "failed", None, None, "Wait until can only check a lookup"
    params = resolve(chk.get("params") or {}, scope)
    err = None
    if run.dry_run:
        out = {o: simulated_output(o) for o in spec.get("outputs") or []}
        met = True
    else:
        try:
            out = spec["fn"](A.ActionContext(db, run.tenant_id, run.id, wf_name, raw=chk.get("params") or {}, scope=scope), params) or {}
        except Exception as e:  # noqa: BLE001 — a failing check counts as 'not yet', until the deadline
            db.rollback()
            out, err = {}, (str(e) if isinstance(e, A.ActionError) else f"{type(e).__name__}: {e}")
        met = not err and eval_rules({"match": c.get("match") or "all", "rules": c.get("rules") or []},
                                     {**scope, "vars": {**scope["vars"], nid: out}})
    deadline = datetime.fromisoformat(deadlines[nid])
    if met or now >= deadline:
        deadlines.pop(nid, None)
        run.vars = {**(run.vars or {}), nid: out, "_until": deadlines}
        return "completed", "met" if met else "timeout", {"params": params, "result": out, "met": met,
                                                          "simulated": bool(run.dry_run)}, None
    every = max(1.0, _num(c.get("every_minutes")) or 15)
    run.resume_at = min(now + timedelta(minutes=every), deadline)
    run.vars = {**(run.vars or {}), "_until": deadlines}
    return "waiting", None, {"params": params, "last_check": out, "last_error": err, "next_check": run.resume_at.isoformat(),
                             "gives_up_at": deadline.isoformat()}, None


MAX_ACTIVE_CHILD_RUNS = 2000  # ponytail: per-tenant safety net; a per-run budget if one tenant legitimately needs more


def _child_runs_active(db: Session, tenant_id: int) -> int:
    return db.query(WfRun.id).filter(WfRun.tenant_id == tenant_id, WfRun.parent_run_id.isnot(None),
                                     WfRun.status.in_(("queued", "running", "waiting"))).count()


def _spawn(db: Session, run: WfRun, node: dict, c: dict, scope: dict):
    """Parallel: one child run per branch. Sub-workflow: one child run of another workflow.
    The parent waits (vars._join) until the runtime sees every child finished."""
    graph = run.graph or {}
    children = []
    if node["type"] == "parallel":
        for i in range(1, _branches(c) + 1):
            start = _first_after(graph, node["id"], f"branch_{i}")
            if start:
                children.append(WfRun(tenant_id=run.tenant_id, workflow_id=run.workflow_id, workflow_version=run.workflow_version,
                                      trigger_type=run.trigger_type, event_name=run.event_name, payload=run.payload,
                                      vars={**(run.vars or {}), "_branch": i}, graph=graph, parent_run_id=run.id,
                                      correlation_id=run.correlation_id, status="queued", current_node_id=start,
                                      dry_run=run.dry_run))
        wait = True
    else:
        depth = int((run.vars or {}).get("_depth") or 0)
        if depth >= MAX_SUBFLOW_DEPTH:
            return "failed", None, None, f"Sub-workflows are nested more than {MAX_SUBFLOW_DEPTH} deep (a loop of workflows?)"
        target = db.query(WfWorkflow).filter(WfWorkflow.id == c.get("workflow_id"), WfWorkflow.tenant_id == run.tenant_id).first()
        if not target:
            return "failed", None, None, f"Workflow #{c.get('workflow_id')} was not found"
        bad = validate({"trigger_type": "manual", "graph": target.graph or {}, "system": bool(target.system_key)})
        if bad:
            return "failed", None, None, f"Workflow '{target.name}' can't run as a sub-workflow: {bad[0]}"
        tg = target.graph or {}
        root = next((n for n in tg.get("nodes") or [] if n.get("type") == "trigger"), None)
        payload = resolve(c.get("payload") or {}, scope)
        children.append(WfRun(tenant_id=run.tenant_id, workflow_id=target.id, workflow_version=target.version,
                              trigger_type="subflow", event_name=None, payload=payload if isinstance(payload, dict) else {},
                              vars={"_depth": depth + 1}, graph=tg, parent_run_id=run.id, correlation_id=run.correlation_id,
                              status="queued", current_node_id=_first_after(tg, root["id"]) if root else None,
                              dry_run=run.dry_run))
        wait = c.get("wait", True) is not False
    for ch in children:
        db.add(ch)
    db.flush()
    ids = [ch.id for ch in children]
    if not ids:
        return "completed", "done", {"runs": []}, None
    if not wait:
        return "completed", "done", {"run_id": ids[0], "waited": False}, None
    run.vars = {**(run.vars or {}), "_join": {"node": node["id"], "runs": ids}}
    return "waiting", None, {"runs": ids}, None


def finish_join(db: Session, run: WfRun) -> bool:
    """If every child of a waiting parallel/sub-workflow step has finished, merge their results
    and resume the parent down 'done' (all completed) or 'error' (any failed/cancelled)."""
    join = (run.vars or {}).get("_join")
    if run.status != "waiting" or not join:
        return False
    kids = db.query(WfRun).filter(WfRun.id.in_(join["runs"])).all()
    if len(kids) < len(join["runs"]) or any(k.status not in TERMINAL for k in kids):
        return False
    clean = lambda v: {k: x for k, x in (v or {}).items() if not k.startswith("_")}  # noqa: E731
    node = _node(run.graph or {}, join["node"]) or {}
    merged = dict(run.vars or {})
    if node.get("type") == "parallel":
        for k in sorted(kids, key=lambda r: (r.vars or {}).get("_branch") or 0):
            merged.update({key: val for key, val in clean(k.vars).items() if key not in (run.vars or {})})
        result = {"branches": [{"run_id": k.id, "status": k.status, "error": k.error} for k in kids]}
    else:
        k = kids[0]
        result = {"run_id": k.id, "status": k.status, "error": k.error, "outputs": clean(k.vars)}
    merged[join["node"]] = result
    merged.pop("_join", None)
    run.vars = merged
    db.commit()
    resume(db, run, "error" if any(k.status != "completed" for k in kids) else "done")
    return True


def _retry_or_fail(run: WfRun, node: dict, cfg: dict, params: dict, err: str):
    """A failed action either waits for its next automatic attempt or fails for good."""
    attempts, delays = retry_policy(cfg)
    tried = int(((run.vars or {}).get("_attempts") or {}).get(node["id"]) or 1)
    if tried >= attempts:
        return "failed", None, {"params": params, "attempts": tried}, err
    delay = delays[min(tried - 1, len(delays) - 1)]
    run.vars = {**(run.vars or {}), "_attempts": {**((run.vars or {}).get("_attempts") or {}), node["id"]: tried + 1}}
    run.resume_at = datetime.utcnow() + timedelta(minutes=delay)
    return "waiting", None, {"params": params, "attempt": tried, "of": attempts, "retry_in_minutes": delay,
                             "last_error": err}, None


def resume_failed(db: Session, run: WfRun, *, skip: bool = False) -> WfRun:
    """Continue a failed run from the step that failed (skip=True: carry on after it instead).
    Compare-and-set on status, so two clicks can't resume it twice."""
    step = (db.query(WfStep).filter(WfStep.run_id == run.id, WfStep.status == "failed")
            .order_by(WfStep.id.desc()).first())
    if run.status != "failed" or step is None:
        raise ValueError("Only a failed run with a failed step can be resumed")
    node = _node(run.graph or {}, step.node_id)
    if node is None:
        raise ValueError("The failed step is no longer in this run's workflow")
    target = _first_after(run.graph or {}, step.node_id, "") if skip else step.node_id
    res = db.execute(update(WfRun).where(WfRun.id == run.id, WfRun.status == "failed").values(
        status="running", error=None, finished_at=None, resume_at=None, resume_edge=None, current_node_id=target))
    if res.rowcount != 1:
        db.rollback()
        raise ValueError("This run was already resumed")
    db.commit()
    db.refresh(run)
    attempts = {k: v for k, v in ((run.vars or {}).get("_attempts") or {}).items() if k != step.node_id}
    run.vars = {**(run.vars or {}), "_attempts": attempts}
    step.output = {**(step.output or {}), "resumed": "skipped" if skip else "retried"}
    db.commit()
    if target is None:  # skipped the last step: nothing left to do
        _finish(db, run, "completed")
        db.commit()
        return run
    return advance(db, run)


def advance(db: Session, run: WfRun) -> WfRun:
    """Execute nodes until the run finishes, waits or fails. Commits after every step.
    An unexpected crash outside an action fails the run instead of leaving it stuck."""
    if run.status in ("completed", "failed", "cancelled"):
        return run
    try:
        return _advance(db, run)
    except Exception as e:  # noqa: BLE001
        db.rollback()
        logger.exception("workflows: run %s crashed", run.id)
        run = db.query(WfRun).filter(WfRun.id == run.id).first()
        if run and run.status not in ("completed", "failed", "cancelled"):
            _finish(db, run, "failed", f"Engine error: {type(e).__name__}: {e}")
            db.commit()
        return run


def _advance(db: Session, run: WfRun) -> WfRun:
    wf = db.query(WfWorkflow).filter(WfWorkflow.id == run.workflow_id).first()
    wf_name = wf.name if wf else f"workflow #{run.workflow_id}"
    if run.started_at is None:
        run.started_at = datetime.utcnow()
    run.status = "running"
    db.commit()
    graph = run.graph or {}

    for _ in range(MAX_STEPS_PER_ADVANCE):
        if run.status == "cancelled":  # cancelled from another session (attributes reload after each commit)
            return run
        if not run.current_node_id:
            _finish(db, run, "completed")
            db.commit()
            return run
        if db.query(WfStep.id).filter(WfStep.run_id == run.id).count() >= MAX_STEPS_PER_RUN:
            _finish(db, run, "failed", f"Stopped after {MAX_STEPS_PER_RUN} steps (loop in the graph?)")
            db.commit()
            return run
        node = _node(graph, run.current_node_id)
        if node is None:
            _finish(db, run, "failed", f"Node '{run.current_node_id}' no longer exists")
            db.commit()
            return run

        started = datetime.utcnow()
        resuming = run.resume_edge is not None
        status, edge, output, error = _exec_node(db, run, node, wf_name)
        run.resume_edge = None
        waiting_step = (db.query(WfStep).filter(WfStep.run_id == run.id, WfStep.node_id == node["id"],
                                                WfStep.status == "waiting").order_by(WfStep.id.desc()).first()
                        if resuming else None)
        if waiting_step:  # a resumed wait/approval closes its own step instead of adding another
            waiting_step.status, waiting_step.edge, waiting_step.error = status, edge, error
            waiting_step.output = {**(waiting_step.output or {}), **(output or {})}
            waiting_step.finished_at = datetime.utcnow()
        else:
            db.add(WfStep(run_id=run.id, node_id=node["id"], node_type=node.get("type"), label=node.get("label"),
                          status=status, edge=edge, output=output, error=error, started_at=started,
                          finished_at=None if status == "waiting" else datetime.utcnow()))

        if status == "waiting":
            run.status = "waiting"
            db.commit()
            return run
        if status == "failed":
            nxt = _first_after(graph, node["id"], "error")
            if nxt:
                run.vars = {**(run.vars or {}), "error": error}
                run.current_node_id = nxt
                db.commit()
                continue
            _finish(db, run, "failed", f"{node.get('label') or node['id']}: {error}")
            db.commit()
            return run
        if node.get("type") == "end" or edge is None:
            _finish(db, run, "completed")
            db.commit()
            return run
        run.current_node_id = _first_after(graph, node["id"], edge)
        db.commit()

    # step budget for this pass used up: hand it back to the runtime, which only claims 'queued'
    if run.status == "running":
        run.status = "queued"
    db.commit()
    return run


def resume(db: Session, run: WfRun, edge: str) -> WfRun:
    """Continue a waiting run down `edge` ("" for wait nodes, approved/rejected for approvals)."""
    if run.status != "waiting":
        return run
    run.resume_edge = edge
    run.resume_at = None
    return advance(db, run)  # advance closes the waiting step


def decide_approval(db: Session, appr: WfApproval, *, approve: bool, user_id: Optional[int],
                    comment: Optional[str] = None) -> WfRun:
    # compare-and-set: a decision racing the timeout (or a second click) must not resume twice
    res = db.execute(update(WfApproval).where(WfApproval.id == appr.id, WfApproval.status == "pending").values(
        status="approved" if approve else "rejected", decided_by_id=user_id, decided_at=datetime.utcnow(),
        comment=comment))
    if res.rowcount != 1:
        db.rollback()
        raise ValueError("This approval was already decided")
    db.refresh(appr)
    run = db.query(WfRun).filter(WfRun.id == appr.run_id).first()
    run.vars = {**(run.vars or {}), appr.node_id: {"decision": appr.status, "decided_by_id": user_id,
                                                  "comment": comment}}
    db.commit()
    return resume(db, run, appr.status)


def cancel(db: Session, run: WfRun) -> None:
    if run.status in ("completed", "failed", "cancelled"):
        return
    db.query(WfApproval).filter(WfApproval.run_id == run.id, WfApproval.status == "pending").update(
        {"status": "expired"}, synchronize_session=False)
    _finish(db, run, "cancelled", "Cancelled by a user")
    db.commit()
    for child in db.query(WfRun).filter(WfRun.parent_run_id == run.id, WfRun.status.notin_(TERMINAL)).all():
        cancel(db, child)


# ── event dispatch ─────────────────────────────────────────────────────────

def dispatch_event(db: Session, ev: WfEvent) -> int:
    """Start every enabled workflow subscribed to this event whose filter matches."""
    wfs = db.query(WfWorkflow).filter(WfWorkflow.enabled.is_(True), WfWorkflow.trigger_type == "event",
                                      WfWorkflow.trigger_event == ev.name).all()
    n = 0
    for wf in wfs:
        if wf.tenant_id != ev.tenant_id and ev.tenant_id is not None:
            continue
        if not eval_rules(wf.trigger_filter, {"payload": ev.payload or {}}):
            continue
        start_run(db, wf, trigger_type="event", payload=ev.payload, event_name=ev.name, event_id=ev.id)
        n += 1
    return n
