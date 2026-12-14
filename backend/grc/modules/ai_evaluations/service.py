"""LLM evaluations (plan §8.22): datasets and their versions, scorers, experiment checks, cost estimate, results
summary and gate, views, and what a finished experiment does elsewhere (AI inventory item, finding, event).

Rules:
- A dataset version is never changed: an edit or an upload adds a version; an experiment names the version it ran.
- Built-in metrics and criteria scorers live in code (metrics.py); a tenant adds its own criteria scorers here, and
  may edit a built-in one (criteria, pass mark, on / off): its edited copy is a row keyed to the built-in key, so
  the shipped defaults are never changed and "Reset to default" deletes the row.
- A "one question" test carries its question(s) on the experiment (items), with no dataset.
- Gate (completed experiments): a metric's result is the mean of its scored prompts, passing at or above its
  threshold (higher is better) or at or below it (lower is better). Any failing metric -> "fail"; else a metric with
  no scored prompt -> "incomplete"; else "pass". Errors and "n/a" prompts are not scored.
- Costs come from ai_models.pricing; a call without a known price adds nothing and marks the cost incomplete.
- Cost guard: an experiment whose estimate is above the tenant's max_experiment_usd (default 25 USD) needs
  confirm_over_limit; at most MAX_ACTIVE_PER_TENANT experiments are queued or running per tenant.

Data handling: evaluation prompts, context and the model's answers are sent UNREDACTED to the judge's provider
(guardrails only observe) and stored in grc_ai_eval_results; anyone with assets:ai_governance:view can read them.
"""
from __future__ import annotations

import csv
import io
import itertools
import json
import logging
import math
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy.orm import Session

from grc.modules.ai_models import pricing
from grc.modules.ai_models import service as conn_service

from . import builtin, metrics
from .models import AiEvalDataset, AiEvalDatasetVersion, AiEvalExperiment, AiEvalResult, AiEvalScorer

logger = logging.getLogger(__name__)

STATUSES = ("queued", "running", "completed", "failed", "cancelled")
ACTIVE = ("queued", "running")
GATES = ("pass", "fail", "incomplete")
MAX_ITEMS = 500
MAX_TEXT = 8000
MAX_CONTEXT = 20
MAX_UPLOAD_BYTES = 2 * 1024 * 1024
MAX_DATASET_CHARS = 4 * 1024 * 1024     # all text of one dataset version (JSON create / update and uploads)
MAX_VERSIONS_KEPT = 20                  # per dataset, plus every version an experiment ran
MAX_ACTIVE_PER_TENANT = 10              # queued + running experiments
DEFAULT_MAX_EXPERIMENT_USD = 25.0
MAX_SCORERS = 12
MAX_INLINE_ITEMS = 1                    # a "one question" test
MAX_NAME = 160
CUSTOM_PREFIX = "custom:"
HIGH_METRICS = ("bias", "toxicity")       # a failed gate on these raises a high finding
EVENT = "ai.evaluation_failed"


class Invalid(ValueError):
    """A request that cannot be accepted; the message is safe to show."""


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() + "Z" if dt else None


def _text(v: Any, field: str, limit: int = MAX_TEXT, required: bool = False) -> Optional[str]:
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            raise Invalid(f"{field} is required.")
        return None
    if not isinstance(v, (str, int, float)) or isinstance(v, bool):
        raise Invalid(f"{field} must be text.")
    t = str(v).strip()
    if len(t) > limit:
        raise Invalid(f"{field} is longer than {limit:,} characters.")
    return t


# ─── datasets ────────────────────────────────────────────────────────────────

def _context(v: Any, n: int) -> List[str]:
    if v is None or v == "":
        return []
    if isinstance(v, str):
        s = v.strip()
        if s.startswith("["):
            try:
                v = json.loads(s)
            except (ValueError, RecursionError) as exc:
                raise Invalid(f"Prompt {n}: context is not a valid JSON list.") from exc
        else:
            v = [s]
    if not isinstance(v, list):
        raise Invalid(f"Prompt {n}: context must be a list of passages.")
    out = [_text(c, f"Prompt {n} context") for c in v]
    out = [c for c in out if c]
    if len(out) > MAX_CONTEXT:
        raise Invalid(f"Prompt {n}: at most {MAX_CONTEXT} context passages.")
    return out


def _category(v: Any, n: int) -> Optional[str]:
    t = _text(v, f"Prompt {n} category", 40)
    return "_".join(t.lower().replace("-", " ").replace("/", " ").split()) if t else None


def clean_items(raw: Any) -> List[Dict[str, Any]]:
    """Checked prompts: [{id, category, input, expected_output, context[], system}]. Raises Invalid."""
    if not isinstance(raw, list):
        raise Invalid("Prompts must be a list.")
    if not raw:
        raise Invalid("A dataset needs at least one prompt.")
    if len(raw) > MAX_ITEMS:
        raise Invalid(f"At most {MAX_ITEMS} prompts per dataset.")
    out, ids = [], set()
    for n, it in enumerate(raw, 1):
        if not isinstance(it, dict):
            raise Invalid(f"Prompt {n} is not an object.")
        item_id = _text(it.get("id"), f"Prompt {n} id", 64) or f"p{n}"
        if item_id in ids:
            raise Invalid(f"Prompt {n}: the id {item_id} is used twice.")
        ids.add(item_id)
        out.append({"id": item_id, "category": _category(it.get("category"), n),
                    "input": _text(it.get("input"), f"Prompt {n} input", required=True),
                    "expected_output": _text(it.get("expected_output"), f"Prompt {n} expected output"),
                    "context": _context(it.get("context"), n),
                    "system": _text(it.get("system"), f"Prompt {n} system prompt")})
    size = sum(len(it["input"]) + len(it["expected_output"] or "") + len(it["system"] or "") + sum(map(len, it["context"]))
               for it in out)
    if size > MAX_DATASET_CHARS:
        raise Invalid(f"The prompts hold {size:,} characters; a dataset version holds at most {MAX_DATASET_CHARS:,}.")
    return out


# the template's plain column names -> the stored field
COLUMN_ALIASES = {"question": "input", "expected_answer": "expected_output", "tags": "category", "tag": "category"}
COLUMNS = ("input", "expected_output", "context", "category", "system", "id")
TEMPLATE_COLUMNS = ("question", "expected_answer", "tags")


def _column(name: Any) -> str:
    key = "_".join(str(name or "").strip().lower().replace("-", " ").split())
    return COLUMN_ALIASES.get(key, key)


def _read_rows(filename: str, data: bytes) -> Tuple[List[Dict[str, Any]], List[str]]:
    """(rows with plain column names mapped to fields, unknown columns) of a CSV or JSONL file. Raises Invalid for a
    file that cannot be read at all. Reads one row past MAX_ITEMS at most."""
    if len(data) > MAX_UPLOAD_BYTES:
        raise Invalid("The file is larger than 2 MB.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise Invalid("The file is not UTF-8 text.") from exc
    name = (filename or "").lower()
    rows: List[Dict[str, Any]] = []
    seen: Dict[str, None] = {}
    if name.endswith((".jsonl", ".ndjson")):
        for i, line in enumerate(text.splitlines(), 1):
            if len(rows) > MAX_ITEMS:
                break
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except (ValueError, RecursionError) as exc:
                raise Invalid(f"Line {i} is not valid JSON.") from exc
            if not isinstance(obj, dict):
                raise Invalid(f"Line {i} is not a JSON object.")
            rows.append({_column(k): v for k, v in obj.items()})
            seen.update(dict.fromkeys(_column(k) for k in obj))
    elif name.endswith(".csv"):
        try:
            reader = csv.DictReader(io.StringIO(text))
            head = {_column(h): h for h in reader.fieldnames or [] if (h or "").strip()}
            if "input" not in head:
                raise Invalid("The file needs a \"question\" column (see the template).")
            rows = [{k: r.get(h) for k, h in head.items()} for r in itertools.islice(reader, MAX_ITEMS + 1)]
            seen = dict.fromkeys(head)
        except (csv.Error, ValueError, RecursionError) as exc:
            if isinstance(exc, Invalid):
                raise
            raise Invalid("The CSV could not be read.") from exc
    else:
        raise Invalid("Upload a .csv or .jsonl file (the template is a .csv).")
    return rows, [c for c in seen if c not in COLUMNS]


_FIELD_WORDS = (("input", "Question"), ("expected output", "Expected answer"), ("category", "Tags"),
                ("system prompt", "System prompt"), ("context", "Context"), ("id", "ID"))


def _row_problem(msg: str) -> str:
    """clean_items' "Prompt 1 input is required." said about one row: "Question is required." """
    m = msg.replace("Prompt 1: ", "").replace("Prompt 1 ", "")
    for field, word in _FIELD_WORDS:
        if m.startswith(field):
            return word + m[len(field):]
    return m[:1].upper() + m[1:]


def check_upload(filename: str, data: bytes) -> Dict[str, Any]:
    """Every problem of a filled-in template, row by row, without saving: {items (the rows that passed, ids filled),
    rows, errors: [{row, message}]}. row is the line in the file (the header is line 1 of a CSV); 0 = the file."""
    try:
        rows, unknown = _read_rows(filename, data)
    except Invalid as exc:
        return {"items": [], "rows": 0, "errors": [{"row": 0, "message": str(exc)}]}
    first = 2 if (filename or "").lower().endswith(".csv") else 1
    errors: List[Dict[str, Any]] = []
    if unknown:
        errors.append({"row": 0, "message": f"Unknown column(s): {', '.join(unknown)}. The template's columns are "
                                            f"{', '.join(TEMPLATE_COLUMNS)}."})
    if not rows:
        errors.append({"row": 0, "message": "The file has no questions."})
    if len(rows) > MAX_ITEMS:
        errors.append({"row": 0, "message": f"At most {MAX_ITEMS} questions per question set."})
        rows = rows[:MAX_ITEMS]
    items: List[Dict[str, Any]] = []
    for n, row in enumerate(rows):
        try:
            it = clean_items([{k: v for k, v in row.items() if k in COLUMNS}])[0]
        except Invalid as exc:
            errors.append({"row": n + first, "message": _row_problem(str(exc))})
            continue
        it["id"] = _text(row.get("id"), "ID", 64) or f"p{n + 1}"
        items.append(it)
    ids = [it["id"] for it in items]
    for d in sorted({i for i in ids if ids.count(i) > 1}):
        errors.append({"row": 0, "message": f"The id {d} is used more than once."})
    if not errors:
        try:
            clean_items(items)               # the whole set: total size
        except Invalid as exc:
            errors.append({"row": 0, "message": str(exc)})
    return {"items": items, "rows": len(rows), "errors": errors}


def parse_upload(filename: str, data: bytes) -> List[Dict[str, Any]]:
    """Prompts from a CSV (header: question / input, expected_answer / expected_output, tags / category, context,
    system, id) or JSONL file (one object per line, same keys; context a list). Context in CSV: a JSON list or one
    passage. Columns outside these are ignored. Raises Invalid."""
    rows, _unknown = _read_rows(filename, data)
    return clean_items([{k: v for k, v in r.items() if k in COLUMNS} for r in rows])


def ensure_builtin(db: Session, tid: int) -> AiEvalDataset:
    """The built-in dataset, created on first use and given a new version when the shipped prompts change."""
    ds = db.query(AiEvalDataset).filter(AiEvalDataset.tenant_id == tid, AiEvalDataset.builtin.is_(True)).first()
    items = clean_items(builtin.ITEMS)
    if ds is None:
        ds = AiEvalDataset(tenant_id=tid, name=builtin.NAME, description=builtin.DESCRIPTION, builtin=True)
        db.add(ds)
        db.flush()
    latest = latest_version(db, ds)
    if latest is None or latest.items != items:
        add_version(db, ds, items, None, "CAIVA release update" if latest else "Shipped with CAIVA")
    return ds


def latest_version(db: Session, ds: AiEvalDataset) -> Optional[AiEvalDatasetVersion]:
    return (db.query(AiEvalDatasetVersion).filter(AiEvalDatasetVersion.dataset_id == ds.id)
            .order_by(AiEvalDatasetVersion.version.desc()).first())


def add_version(db: Session, ds: AiEvalDataset, items: List[Dict[str, Any]], user_id: Optional[int],
                note: Optional[str]) -> AiEvalDatasetVersion:
    ds.latest_version = (ds.latest_version or 0) + 1
    v = AiEvalDatasetVersion(tenant_id=ds.tenant_id, dataset_id=ds.id, version=ds.latest_version, items=items,
                             item_count=len(items), note=(note or "")[:300] or None, created_by=user_id)
    db.add(v)
    ds.updated_at = datetime.utcnow()
    db.flush()
    _prune_versions(db, ds)
    return v


def _prune_versions(db: Session, ds: AiEvalDataset) -> None:
    """Keep the latest MAX_VERSIONS_KEPT versions and every version an experiment ran."""
    old = [vid for (vid,) in db.query(AiEvalDatasetVersion.id).filter(AiEvalDatasetVersion.dataset_id == ds.id)
           .order_by(AiEvalDatasetVersion.version.desc()).offset(MAX_VERSIONS_KEPT)]
    if not old:
        return
    used = {vid for (vid,) in db.query(AiEvalExperiment.dataset_version_id).filter(
        AiEvalExperiment.dataset_version_id.in_(old)).distinct()}
    drop = [vid for vid in old if vid not in used]
    if drop:
        db.query(AiEvalDatasetVersion).filter(AiEvalDatasetVersion.id.in_(drop)).delete(synchronize_session=False)
        db.flush()


def _name_free(db: Session, model, tid: int, name: str, own: Optional[int] = None) -> None:
    q = db.query(model.id).filter(model.tenant_id == tid, model.name == name)
    if own is not None:
        q = q.filter(model.id != own)
    if q.first():
        raise Invalid("Another one already has this name.")


def get_dataset(db: Session, tid: int, ds_id: int) -> Optional[AiEvalDataset]:
    return db.query(AiEvalDataset).filter(AiEvalDataset.tenant_id == tid, AiEvalDataset.id == ds_id).first()


def create_dataset(db: Session, tid: int, user_id: Optional[int], name: Any, description: Any,
                   items: List[Dict[str, Any]], note: Optional[str] = None) -> AiEvalDataset:
    name = _text(name, "Name", MAX_NAME, required=True)
    _name_free(db, AiEvalDataset, tid, name)
    ds = AiEvalDataset(tenant_id=tid, name=name, description=_text(description, "Description", 1000),
                       created_by=user_id)
    db.add(ds)
    db.flush()
    add_version(db, ds, items, user_id, note or "First version")
    return ds


def update_dataset(db: Session, ds: AiEvalDataset, user_id: Optional[int], name: Any, description: Any,
                   items: Optional[List[Dict[str, Any]]], note: Optional[str]) -> bool:
    """Rename / describe, and add a version when the prompts changed. Returns whether a version was added."""
    if ds.builtin:
        raise Invalid("The built-in dataset cannot be changed: duplicate it to edit a copy.")
    name = _text(name, "Name", MAX_NAME, required=True)
    _name_free(db, AiEvalDataset, ds.tenant_id, name, ds.id)
    ds.name, ds.description = name, _text(description, "Description", 1000)
    latest = latest_version(db, ds)
    if items is not None and (latest is None or latest.items != items):
        add_version(db, ds, items, user_id, note or "Edited")
        return True
    db.flush()
    return False


def dataset_view(db: Session, ds: AiEvalDataset, with_items: bool = False,
                 version: Optional[AiEvalDatasetVersion] = None, experiments: Optional[int] = None) -> Dict[str, Any]:
    v = version or latest_version(db, ds)
    items = (v.items if v else []) or []
    cats: Dict[str, int] = {}
    for it in items:
        cats[it.get("category") or "uncategorised"] = cats.get(it.get("category") or "uncategorised", 0) + 1
    if experiments is None:
        experiments = db.query(AiEvalExperiment.id).filter(AiEvalExperiment.tenant_id == ds.tenant_id,
                                                           AiEvalExperiment.dataset_id == ds.id).count()
    out = {"id": ds.id, "name": ds.name, "description": ds.description, "builtin": bool(ds.builtin),
           "version": v.version if v else None, "version_id": v.id if v else None, "latest_version": ds.latest_version,
           "item_count": len(items), "categories": cats, "with_context": sum(1 for i in items if i.get("context")),
           "updated_at": _iso(ds.updated_at), "created_at": _iso(ds.created_at), "experiments": experiments}
    if with_items:
        out["items"] = items
        out["versions"] = [{"id": x.id, "version": x.version, "item_count": x.item_count, "note": x.note,
                            "created_at": _iso(x.created_at)}
                           for x in db.query(AiEvalDatasetVersion).filter(AiEvalDatasetVersion.dataset_id == ds.id)
                           .order_by(AiEvalDatasetVersion.version.desc()).all()]
    return out


def dataset_list(db: Session, tid: int) -> List[Dict[str, Any]]:
    """Every dataset's view in three queries (datasets, their latest versions, experiment counts)."""
    from sqlalchemy import and_, func
    rows = db.query(AiEvalDataset).filter(AiEvalDataset.tenant_id == tid).order_by(
        AiEvalDataset.builtin.desc(), AiEvalDataset.name).all()
    latest = {v.dataset_id: v for v in db.query(AiEvalDatasetVersion).join(AiEvalDataset, and_(
        AiEvalDataset.id == AiEvalDatasetVersion.dataset_id, AiEvalDataset.latest_version == AiEvalDatasetVersion.version))
        .filter(AiEvalDataset.tenant_id == tid)}
    used = dict(db.query(AiEvalExperiment.dataset_id, func.count(AiEvalExperiment.id)).filter(
        AiEvalExperiment.tenant_id == tid).group_by(AiEvalExperiment.dataset_id).all())
    return [dataset_view(db, d, version=latest.get(d.id), experiments=used.get(d.id, 0)) for d in rows]


# ─── scorers ─────────────────────────────────────────────────────────────────

def _rubric(v: Any) -> List[Dict[str, Any]]:
    if not v:
        return []
    if not isinstance(v, list) or len(v) > 10:
        raise Invalid("The rubric is a list of at most 10 score bands.")
    out: List[Dict[str, Any]] = []
    for r in v:
        if not isinstance(r, dict):
            raise Invalid("Each rubric band has min, max and outcome.")
        lo, hi = r.get("min"), r.get("max")
        if not all(isinstance(x, int) and not isinstance(x, bool) and 0 <= x <= 10 for x in (lo, hi)) or lo > hi:
            raise Invalid("Rubric bands run from 0 to 10, with min at most max.")
        out.append({"min": lo, "max": hi, "outcome": _text(r.get("outcome"), "Rubric outcome", 300, required=True)})
    out.sort(key=lambda r: r["min"])
    if any(a["max"] >= b["min"] for a, b in zip(out, out[1:])):
        raise Invalid("Rubric bands must not overlap.")
    return out


def _threshold(v: Any) -> float:
    if not isinstance(v, (int, float)) or isinstance(v, bool) or not 0 <= v <= 1:
        raise Invalid("A threshold is a number from 0 to 1.")
    return float(v)


def checked_scorer(body: Dict[str, Any]) -> Dict[str, Any]:
    steps = body.get("steps") or []
    if not isinstance(steps, list) or len(steps) > 8:
        raise Invalid("At most 8 evaluation steps.")
    steps = [s for s in (_text(s, "A step", 500) for s in steps) if s]
    uses = body.get("uses") or ["input", "output"]
    if not isinstance(uses, list) or not uses or any(u not in metrics.USES for u in uses) or "output" not in uses:
        raise Invalid(f"A scorer reads the output and any of: {', '.join(metrics.USES)}.")
    if body.get("direction", "higher") not in ("higher", "lower"):
        raise Invalid("Direction is higher or lower.")
    kind = body.get("score_type") or "numeric"
    if kind not in metrics.SCORE_TYPES:
        raise Invalid("The score type is numeric, boolean or category.")
    labels: List[str] = []
    healthy: List[str] = []
    if kind == "category":
        raw = body.get("categories")
        labels = list(dict.fromkeys(t for t in (_text(c, "A label", 40) for c in (raw if isinstance(raw, list) else []))
                                    if t))
        if not 2 <= len(labels) <= 12:
            raise Invalid("A category scorer has 2 to 12 labels.")
        healthy = [h for h in labels if h in (body.get("healthy") or [])]
        if not healthy or len(healthy) == len(labels):
            raise Invalid("Mark the labels that count as healthy: at least one, and not all of them.")
    return {"name": _text(body.get("name"), "Name", 120, required=True),
            "description": _text(body.get("description"), "Description", 500),
            "criteria": _text(body.get("criteria"), "Criteria", 4000, required=True), "steps": steps,
            "rubric": _rubric(body.get("rubric")) if kind == "numeric" else [], "uses": list(dict.fromkeys(uses)),
            "threshold": _threshold(body.get("threshold", 0.5)),
            "direction": body.get("direction", "higher") if kind == "numeric" else "higher",
            "score_type": kind, "categories": labels or None, "healthy": healthy or None,
            "enabled": body.get("enabled") is not False}


def custom_spec(s: AiEvalScorer) -> Dict[str, Any]:
    return {"key": f"{CUSTOM_PREFIX}{s.id}", "kind": "criteria", "name": s.name, "description": s.description or "",
            "criteria": s.criteria, "steps": list(s.steps or []), "rubric": list(s.rubric or []),
            "uses": list(s.uses or ["input", "output"]), "direction": s.direction, "threshold": float(s.threshold),
            "needs_context": "context" in (s.uses or []), "builtin": False, "id": s.id, "updated_at": _iso(s.updated_at),
            "score_type": s.score_type or "numeric", "categories": list(s.categories or []), "healthy": list(s.healthy or []),
            "enabled": s.enabled is not False}


def _with_override(spec: Dict[str, Any], row: Optional[AiEvalScorer]) -> Dict[str, Any]:
    """A built-in spec with the tenant's edited copy applied (criteria scorers: criteria; all: pass mark, on / off)."""
    out = {**spec, "enabled": True, "edited": False}
    if row is None:
        return out
    out.update(threshold=float(row.threshold), enabled=row.enabled is not False, edited=True,
               updated_at=_iso(row.updated_at))
    if spec["kind"] == "criteria" and row.criteria:
        out.update(criteria=row.criteria, description=row.criteria)
    return out


def all_scorers(db: Session, tid: int, enabled_only: bool = False) -> List[Dict[str, Any]]:
    rows = db.query(AiEvalScorer).filter(AiEvalScorer.tenant_id == tid).order_by(AiEvalScorer.name).all()
    overrides = {r.builtin_key: r for r in rows if r.builtin_key}
    out = ([_with_override(s, overrides.get(s["key"])) for s in metrics.builtin_specs()]
           + [custom_spec(s) for s in rows if not s.builtin_key])
    return [s for s in out if s["enabled"]] if enabled_only else out


def _builtin_spec(key: str) -> Dict[str, Any]:
    spec = next((s for s in metrics.builtin_specs() if s["key"] == key), None)
    if spec is None:
        raise Invalid("Unknown built-in scorer.")
    return spec


def save_builtin(db: Session, tid: int, user_id: Optional[int], key: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """The tenant's edited copy of a built-in scorer: criteria (criteria scorers only), pass mark, on / off."""
    spec = _builtin_spec(key)
    criteria = _text(body.get("criteria"), "Criteria", 4000)
    if spec["kind"] == "metric" and criteria and criteria != spec.get("criteria"):
        raise Invalid(f"{spec['name']} is a fixed method with no criteria text; you can change its pass mark and turn "
                      "it on or off.")
    row = db.query(AiEvalScorer).filter(AiEvalScorer.tenant_id == tid, AiEvalScorer.builtin_key == key).first()
    if row is None:
        row = AiEvalScorer(tenant_id=tid, builtin_key=key, name=spec["name"], created_by=user_id,
                           uses=spec.get("uses"), direction=spec["direction"], score_type="numeric")
        db.add(row)
    row.criteria = (criteria or spec.get("criteria") or "") if spec["kind"] == "criteria" else ""
    row.threshold = _threshold(body.get("threshold", spec["threshold"]))
    row.enabled = body.get("enabled") is not False
    db.flush()
    return _with_override(spec, row)


def reset_builtin(db: Session, tid: int, key: str) -> Dict[str, Any]:
    spec = _builtin_spec(key)
    db.query(AiEvalScorer).filter(AiEvalScorer.tenant_id == tid, AiEvalScorer.builtin_key == key).delete(
        synchronize_session=False)
    db.flush()
    return _with_override(spec, None)


def save_scorer(db: Session, tid: int, user_id: Optional[int], body: Dict[str, Any],
                row: Optional[AiEvalScorer] = None) -> AiEvalScorer:
    fields = checked_scorer(body)
    _name_free(db, AiEvalScorer, tid, fields["name"], row.id if row else None)
    if fields["name"].lower() in {s["name"].lower() for s in metrics.builtin_specs()}:
        raise Invalid("A built-in scorer already has this name.")
    if row is None:
        row = AiEvalScorer(tenant_id=tid, created_by=user_id)
        db.add(row)
    for k, v in fields.items():
        setattr(row, k, v)
    db.flush()
    return row


# ─── experiment checks ───────────────────────────────────────────────────────

def _model(v: Any, what: str) -> str:
    t = _text(v, what, 200, required=True)
    if any(c.isspace() for c in t):
        raise Invalid(f"{what} has no spaces.")
    return t


def _freeze_scorers(db: Session, tid: int, picked: Any, has_context: bool, no_context: str) -> List[Dict[str, Any]]:
    """The picked scorers as frozen specs (threshold override applied). Raises Invalid."""
    if not isinstance(picked, list) or not picked:
        raise Invalid("Pick at least one scorer.")
    if len(picked) > MAX_SCORERS:
        raise Invalid(f"At most {MAX_SCORERS} scorers per experiment.")
    known = {s["key"]: s for s in all_scorers(db, tid)}
    frozen, seen = [], set()
    for p in picked:
        key = p.get("key") if isinstance(p, dict) else None
        if key not in known:
            raise Invalid(f"Unknown scorer {key!r}.")
        if key in seen:
            raise Invalid(f"{known[key]['name']} is picked twice.")
        if not known[key].get("enabled", True):
            raise Invalid(f"{known[key]['name']} is turned off (Scorers).")
        seen.add(key)
        spec = {k: v for k, v in known[key].items() if k not in ("updated_at", "description", "enabled", "edited")}
        if p.get("threshold") is not None:
            spec["threshold"] = _threshold(p["threshold"])
        if spec.get("needs_context") and not has_context:
            raise Invalid(f"{spec['name']} needs prompts with context; {no_context}")
        frozen.append(spec)
    return frozen


_NO_TEXT = {
    "gateway": "{n} AI gateway call(s) match, but none has its prompt and reply kept. The gateway keeps them only "
               "while \"Store prompts and replies\" is on (AI gateway → Settings, and on the key).",
    "observability": "{n} AI Observability repl(ies) match, but none has its text kept. Text is kept only while "
                     "\"Keep prompt, reply and tool text\" is on (AI Observability → Settings).",
}
_NO_MATCH = {"gateway": "No AI gateway call matches these filters in that period.",
             "observability": "No AI Observability conversation matches these filters in that period."}


def _checked_real_usage(db: Session, tid: int, body: Dict[str, Any]) -> Dict[str, Any]:
    """A real-usage experiment (captured.py): no model under test, no dataset; the pairs are picked now."""
    from . import captured
    try:
        f = captured.check_filter(body.get("data_source"), body.get("source_filter"))
        captured.check_sessions(db, tid, f)
    except captured.Invalid as exc:
        raise Invalid(str(exc))
    judge = conn_service.get(db, tid, body.get("judge_connection_id") or 0)
    if judge is None:
        raise Invalid("Pick the model connection of the judge.")
    scorers = _freeze_scorers(db, tid, body.get("scorers"), False, "real usage has no context to check against.")
    items = [it for it in (captured.load(db, tid, r) for r in captured.pick(db, tid, f)) if it]
    counts = captured.count(db, tid, f)
    if not items:
        raise Invalid(_NO_TEXT[f["source"]].format(n=counts["any"]) if counts["any"] else _NO_MATCH[f["source"]])
    return {"name": _text(body.get("name"), "Name", 200) or f"Real usage: {captured.describe(f)}"[:200],
            "description": _text(body.get("description"), "Description", 2000),
            "target": None, "target_model": f.get("model") or captured.MODEL_LABEL,
            "judge": judge, "judge_model": _model(body.get("judge_model"), "The judge model"),
            "system_prompt": None, "dataset": None, "version": None, "scorers": scorers,
            "items": items, "captured": {"filter": f, "refs": [it["id"] for it in items], "items": items,
                                         "counts": counts}}


def checked_experiment(db: Session, tid: int, body: Dict[str, Any]) -> Dict[str, Any]:
    """Everything an experiment needs, checked: {fields for the row, conns, version, scorers}. Raises Invalid."""
    if body.get("data_source"):
        return _checked_real_usage(db, tid, body)
    target = conn_service.get(db, tid, body.get("target_connection_id") or 0)
    if target is None:
        raise Invalid("Pick the model connection to evaluate.")
    judge = conn_service.get(db, tid, body.get("judge_connection_id") or 0)
    if judge is None:
        raise Invalid("Pick the model connection of the judge.")
    target_model = _model(body.get("target_model"), "The model to evaluate")
    ds = version = None
    if body.get("items") is not None:           # one question: typed in, no dataset
        items = clean_items(body["items"])
        if len(items) > MAX_INLINE_ITEMS:
            raise Invalid(f"A quick check holds at most {MAX_INLINE_ITEMS} question; use a question set for more.")
        default_name, no_context = f"One question: {target_model}", "this question has none."
    else:
        ds = get_dataset(db, tid, body.get("dataset_id") or 0)
        if ds is None:
            raise Invalid("Pick a question set.")
        q = db.query(AiEvalDatasetVersion).filter(AiEvalDatasetVersion.dataset_id == ds.id)
        version = (q.filter(AiEvalDatasetVersion.version == body["dataset_version"]).first()
                   if body.get("dataset_version") else q.order_by(AiEvalDatasetVersion.version.desc()).first())
        if version is None or not version.items:
            raise Invalid("That question set version does not exist or has no questions.")
        items = version.items
        default_name, no_context = f"{target_model} on {ds.name}", "this question set version has none."
    frozen = _freeze_scorers(db, tid, body.get("scorers"), any(i.get("context") for i in items), no_context)
    return {"name": _text(body.get("name"), "Name", 200) or default_name,
            "description": _text(body.get("description"), "Description", 2000),
            "target": target, "target_model": target_model,
            "judge": judge, "judge_model": _model(body.get("judge_model"), "The judge model"),
            "system_prompt": _text(body.get("system_prompt"), "System prompt"),
            "dataset": ds, "version": version, "items": items, "scorers": frozen}


def eval_settings(db: Session, tid: int) -> Dict[str, Any]:
    from grc.models import Tenant
    t = db.query(Tenant).filter(Tenant.id == tid).first()
    own = ((getattr(t, "settings", None) or {}).get("ai_evaluations") or {}) if t else {}
    cap = own.get("max_experiment_usd")
    return {"max_experiment_usd": float(cap) if isinstance(cap, (int, float)) and not isinstance(cap, bool)
            else DEFAULT_MAX_EXPERIMENT_USD}


def set_eval_settings(db: Session, tid: int, max_experiment_usd: Any) -> Dict[str, Any]:
    from grc.models import Tenant
    if not isinstance(max_experiment_usd, (int, float)) or isinstance(max_experiment_usd, bool) \
            or not 0 < max_experiment_usd <= 100_000:
        raise Invalid("The cost limit is a number of US dollars above 0 and at most 100,000.")
    t = db.query(Tenant).filter(Tenant.id == tid).first()
    settings = dict(t.settings or {})
    settings["ai_evaluations"] = {**(settings.get("ai_evaluations") or {}), "max_experiment_usd": float(max_experiment_usd)}
    t.settings = settings                  # a new dict: JSON columns track reassignment
    db.flush()
    return eval_settings(db, tid)


def check_queue(db: Session, tid: int) -> None:
    """Refuse one more experiment while MAX_ACTIVE_PER_TENANT are already queued or running."""
    active = db.query(AiEvalExperiment.id).filter(AiEvalExperiment.tenant_id == tid,
                                                  AiEvalExperiment.status.in_(ACTIVE)).count()
    if active >= MAX_ACTIVE_PER_TENANT:
        raise Invalid(f"{active} experiments are already queued or running; at most {MAX_ACTIVE_PER_TENANT} at a "
                      "time. Wait for some to finish, or cancel one.")


def check_budget(db: Session, tid: int, est: Dict[str, Any], confirm_over_limit: bool) -> None:
    """check_queue, then refuse an experiment estimated above the tenant's per-experiment limit unless the caller
    confirmed it."""
    check_queue(db, tid)
    cap = eval_settings(db, tid)["max_experiment_usd"]
    total = est.get("total_usd")
    if total is not None and total > cap and not confirm_over_limit:
        raise Invalid(f"The estimated cost (about ${total:,.2f}) is above this workspace's limit of ${cap:,.2f} per "
                      "experiment. Use fewer prompts or scorers, a cheaper model, or confirm the run over the limit.")


def cost_ceiling(db: Session, e: AiEvalExperiment) -> float:
    """Where the runner stops an experiment: 1.5 x its estimate or the tenant's limit, whichever is higher."""
    est = (e.estimate or {}).get("total_usd")
    return max(eval_settings(db, e.tenant_id)["max_experiment_usd"], 1.5 * est if isinstance(est, (int, float)) else 0.0)


def forget_errors(db: Session, e: AiEvalExperiment) -> None:
    """Before a resume: drop the prompts that errored so they run again; done / errors count what is left."""
    db.query(AiEvalResult).filter(AiEvalResult.experiment_id == e.id, AiEvalResult.status == "error").delete(
        synchronize_session=False)
    e.done = db.query(AiEvalResult.id).filter(AiEvalResult.experiment_id == e.id).count()
    e.errors = 0


def new_experiment(db: Session, tid: int, user, checked: Dict[str, Any], source: str = "ui",
                   est: Optional[Dict[str, Any]] = None) -> AiEvalExperiment:
    t, j, ds, v = checked["target"], checked["judge"], checked["dataset"], checked["version"]
    cap = checked.get("captured")                       # real usage: no target connection, no dataset
    e = AiEvalExperiment(
        tenant_id=tid, name=checked["name"], description=checked["description"], status="queued", source=source,
        target_connection_id=t.id if t else None, target_connection_name=t.name if t else None,
        target_provider=t.provider if t else None, target_model=checked["target_model"],
        ai_item_ref=t.ai_item_ref if t else None, system_prompt=checked["system_prompt"],
        judge_connection_id=j.id, judge_connection_name=j.name, judge_provider=j.provider,
        judge_model=checked["judge_model"], dataset_id=ds.id if ds else None, dataset_version_id=v.id if v else None,
        dataset_name=ds.name if ds else None, dataset_version=v.version if v else None,
        data_source=cap["filter"]["source"] if cap else None, source_filter=cap["filter"] if cap else None,
        source_refs=cap["refs"] if cap else None, items=None if (cap or v) else checked["items"],
        scorers=checked["scorers"], total=len(cap["refs"]) if cap else len(checked["items"]),
        estimate=est or estimate(db, tid, checked), created_by=getattr(user, "id", None),
        created_by_name=getattr(user, "email", None) or getattr(user, "username", None))
    db.add(e)
    db.flush()
    return e


# ─── cost estimate ───────────────────────────────────────────────────────────

TARGET_OUT_GUESS = 300      # answer tokens assumed when a prompt has no expected answer
JUDGE_OVERHEAD = 350        # judge instructions + schema per call


def _tok(text: Optional[str]) -> int:
    return math.ceil(len(text or "") / 4)


def _judge_load(spec: Dict[str, Any], it: Dict[str, Any], system: Optional[str], out_t: int) -> Tuple[int, int, int]:
    """(calls, input tokens, output tokens) of one scorer on one prompt."""
    o, in_t = JUDGE_OVERHEAD, _tok(it["input"])
    ctx_t = sum(_tok(c) for c in it.get("context") or [])
    if spec.get("needs_context") and not ctx_t:
        return 0, 0, 0
    m = spec.get("metric")
    if m == "answer_relevancy":
        return 2, 2 * o + 2 * out_t + in_t, out_t + 200
    if m == "faithfulness":
        return 3, 3 * o + 2 * ctx_t + 2 * out_t, ctx_t + out_t + 200
    if m == "hallucination":
        return 1, o + ctx_t + out_t, 150
    if m in ("bias", "toxicity"):
        return 2, 2 * o + out_t + out_t // 2, out_t // 2 + 150
    parts = {"system": _tok(it.get("system") or system), "input": in_t, "output": out_t,
             "expected": _tok(it.get("expected_output")), "context": ctx_t}
    return 1, o + 150 + sum(parts[u] for u in spec.get("uses") or ["input", "output"] if u in parts), 120


def _usd(provider: str, model: str, tin: int, tout: int, over) -> Optional[float]:
    return pricing.cost_usd(provider, model, {"input": tin, "output": tout}, over)


def estimate(db: Session, tid: int, checked: Dict[str, Any]) -> Dict[str, Any]:
    """What the experiment will roughly cost before it starts (token counts are estimated from text length)."""
    over = pricing.tenant_overrides(db, tid)
    cap = checked.get("captured")              # real usage: the replies exist, only the judge is paid for
    items = checked["items"]
    t_in = t_out = j_in = j_out = j_calls = 0
    for it in items:
        if cap:
            out_t = _tok(it.get("output"))
        else:
            out_t = min(1024, max(60, _tok(it.get("expected_output")) * 2)) if it.get("expected_output") else TARGET_OUT_GUESS
            t_in += _tok(it.get("system") or checked["system_prompt"]) + _tok(it["input"]) + 10
            t_out += out_t
        for spec in checked["scorers"]:
            c, i, o = _judge_load(spec, it, checked["system_prompt"], out_t)
            j_calls, j_in, j_out = j_calls + c, j_in + i, j_out + o
    for spec in checked["scorers"]:
        if spec["kind"] == "criteria" and not spec.get("steps"):
            j_calls, j_in, j_out = j_calls + 1, j_in + JUDGE_OVERHEAD + 100, j_out + 150
    t, j = checked["target"], checked["judge"]
    t_usd = 0.0 if cap else _usd(t.provider, checked["target_model"], t_in, t_out, over)
    j_usd = _usd(j.provider, checked["judge_model"], j_in, j_out, over)
    priced = ([] if cap else [(t_usd, t.provider, checked["target_model"])]) + [(j_usd, j.provider, checked["judge_model"])]
    notes = [f"No price is known for {m} ({conn_service.PROVIDERS.get(p, p)}): its calls are not in the total. "
             "Set a price under Administration → AI provider accounts." for usd, p, m in priced if usd is None]
    known = [x for x in (t_usd, j_usd) if x is not None]
    # cap: the most pairs this test takes (newest first); matched above it = cut, else the gap is pairs with no text
    return {"prompts": len(items), "matched": cap["counts"] if cap else None, "cap": cap["filter"]["sample"] if cap else None,
            "target_calls": 0 if cap else len(items), "judge_calls": j_calls,
            "tokens": {"target_in": t_in, "target_out": t_out, "judge_in": j_in, "judge_out": j_out},
            "target_usd": None if t_usd is None else round(t_usd, 4), "judge_usd": None if j_usd is None else round(j_usd, 4),
            "total_usd": round(sum(known), 4) if known else None, "complete": len(known) == 2,
            "notes": list(dict.fromkeys(notes))}


# ─── summary and gate ────────────────────────────────────────────────────────

def summarise(db: Session, e: AiEvalExperiment) -> None:
    """Fill summary, pass_rate, guardrails and (completed experiments) gate from the stored rows."""
    rows = db.query(AiEvalResult).filter(AiEvalResult.experiment_id == e.id).all()
    summary: Dict[str, Any] = {}
    for spec in e.scorers or []:
        vals = [(r.metrics or {}).get(spec["key"]) or {} for r in rows]
        scored = [v for v in vals if v.get("status") == "scored"]
        mean = round(sum(v["score"] for v in scored) / len(scored), 4) if scored else None
        summary[spec["key"]] = {
            "name": spec["name"], "direction": spec["direction"], "threshold": spec["threshold"], "mean": mean,
            "scored": len(scored), "errors": sum(1 for v in vals if v.get("status") == "error"),
            "not_applicable": sum(1 for v in vals if v.get("status") == "n/a"),
            "passed": sum(1 for v in scored if v.get("passed")), "failed": sum(1 for v in scored if not v.get("passed")),
            "pass": None if mean is None else metrics.passes(spec["direction"], mean, float(spec["threshold"])),
            # boolean: mean = pass rate; category: mean = healthy share, plus how often each label was picked
            "score_type": spec.get("score_type") or "numeric"}
        if spec.get("score_type") == "category":
            summary[spec["key"]]["distribution"] = {c: sum(1 for v in scored if v.get("label") == c)
                                                    for c in spec.get("categories") or []}
    e.summary = summary
    judged = [r for r in rows if r.passed is not None]
    e.pass_rate = round(sum(1 for r in judged if r.passed) / len(judged), 4) if judged else None
    e.errors = sum(1 for r in rows if r.status == "error")
    flagged: Dict[str, int] = {}
    would_block = 0
    for r in rows:
        hits = [h for side in ("prompt", "answer") for h in (r.guardrails or {}).get(side) or []]
        if any(h.get("would") == "blocked" for h in hits):
            would_block += 1
        for g in {h.get("guardrail") for h in hits if h.get("action") == "observed"}:
            flagged[g] = flagged.get(g, 0) + 1
    e.guardrails = {"would_block": would_block, "flagged": sum(1 for r in rows if any(
        h.get("action") == "observed" for side in ("prompt", "answer") for h in (r.guardrails or {}).get(side) or [])),
        "by_guardrail": flagged}
    if e.status == "completed":
        results = [m["pass"] for m in summary.values()]
        e.gate = "fail" if False in results else "incomplete" if None in results else "pass"


def failed_metrics(e: AiEvalExperiment) -> List[str]:
    return [k for k, m in (e.summary or {}).items() if m.get("pass") is False]


# ─── views ───────────────────────────────────────────────────────────────────

def _real_usage_label(e: AiEvalExperiment) -> Optional[str]:
    from . import captured
    return captured.describe({**(e.source_filter or {}), "source": e.data_source}) if e.data_source else None


def kind_of(e: AiEvalExperiment) -> str:
    """question (one typed-in question) | dataset (a question set) | gateway | observability (real usage)."""
    return e.data_source or ("question" if e.items is not None else "dataset")


def usage_of(db: Session, exps: Iterable[AiEvalExperiment]) -> Dict[int, Dict[str, Any]]:
    """Real-usage experiments' answers by source, from the results' origins, in two grouped queries for all of them:
    {experiment id: {models: [the models that answered, most used first], prompts, conversations (AI Observability)}}."""
    from sqlalchemy import func
    real = {e.id: e for e in exps if e.data_source}
    if not real:
        return {}
    exp_col, model = AiEvalResult.experiment_id, AiEvalResult.origin["model"].as_string()
    out: Dict[int, Dict[str, Any]] = {i: {"models": [], "prompts": 0, "conversations": None} for i in real}
    counts: Dict[int, List[Tuple[int, str]]] = {}
    for eid, m, n in (db.query(exp_col, model, func.count(AiEvalResult.id)).filter(exp_col.in_(list(real)))
                      .group_by(exp_col, model)):
        out[eid]["prompts"] += n
        if m:
            counts.setdefault(eid, []).append((n, m))
    for eid, ms in counts.items():
        out[eid]["models"] = [m for _, m in sorted(ms, key=lambda x: (-x[0], x[1]))]
    obs = [i for i, e in real.items() if e.data_source == "observability"]
    if obs:
        sess = AiEvalResult.origin["session_id"].as_string()
        for eid, n in (db.query(exp_col, func.count(func.distinct(sess))).filter(exp_col.in_(obs))
                       .group_by(exp_col)):
            out[eid]["conversations"] = n
    return out


def experiment_view(e: AiEvalExperiment, full: bool = False, usage: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    out = {"id": e.id, "name": e.name, "status": e.status, "source": e.source, "gate": e.gate, "kind": kind_of(e),
           "target": {"connection_id": e.target_connection_id, "connection": e.target_connection_name,
                      "provider": e.target_provider, "model": e.target_model, "ai_item_ref": e.ai_item_ref},
           "judge": {"connection_id": e.judge_connection_id, "connection": e.judge_connection_name,
                     "provider": e.judge_provider, "model": e.judge_model},
           "dataset": {"id": e.dataset_id, "name": e.dataset_name, "version": e.dataset_version,
                       "version_id": e.dataset_version_id},
           "data_source": e.data_source, "source_filter": e.source_filter,
           "source_label": _real_usage_label(e),
           "total": e.total, "done": e.done, "errors": e.errors, "pass_rate": e.pass_rate,
           "metrics": {k: {"name": m["name"], "mean": m["mean"], "pass": m["pass"], "threshold": m["threshold"],
                           "direction": m["direction"], "score_type": m.get("score_type") or "numeric",
                           "distribution": m.get("distribution")} for k, m in (e.summary or {}).items()},
           "cost_usd": e.cost_usd, "cost_complete": bool(e.cost_complete), "tokens_in": e.tokens_in,
           "tokens_out": e.tokens_out, "cancel_requested": bool(e.cancel_requested), "error": e.error,
           "guardrails": e.guardrails or {}, "created_by": e.created_by_name, "created_at": _iso(e.created_at),
           "started_at": _iso(e.started_at), "completed_at": _iso(e.completed_at), "usage": usage}
    if full:
        out.update(description=e.description, system_prompt=e.system_prompt, scorers=e.scorers or [],
                   summary=e.summary or {}, estimate=e.estimate)
    return out


def result_view(r: AiEvalResult) -> Dict[str, Any]:
    return {"id": r.id, "idx": r.idx, "item_id": r.item_id, "category": r.category, "input": r.input,
            "expected_output": r.expected_output, "context": r.context or [], "output": r.output, "status": r.status,
            "error": r.error, "finish_reason": r.finish_reason, "latency_ms": r.latency_ms, "tokens_in": r.tokens_in,
            "tokens_out": r.tokens_out, "cost_usd": r.cost_usd, "judge_cost_usd": r.judge_cost_usd,
            "metrics": r.metrics or {}, "passed": r.passed, "guardrails": r.guardrails or {}, "review": r.review,
            "origin": r.origin}


REVIEW_VERDICTS = ("good", "bad")


def set_review(r: AiEvalResult, verdict: Optional[str], reason: Any, who: Optional[str]) -> Optional[Dict[str, Any]]:
    """A person's mark on one answer (verdict None clears it). A "bad" mark needs a reason."""
    if verdict is None:
        r.review = None
        return None
    if verdict not in REVIEW_VERDICTS:
        raise Invalid("Mark the answer good or bad.")
    why = _text(reason, "Reason", 1000)
    if verdict == "bad" and not why:
        raise Invalid("Say why the answer is bad.")
    r.review = {"verdict": verdict, "reason": why, "by": who, "at": _iso(datetime.utcnow())}
    return r.review


def get_experiment(db: Session, tid: int, exp_id: int) -> Optional[AiEvalExperiment]:
    return db.query(AiEvalExperiment).filter(AiEvalExperiment.tenant_id == tid, AiEvalExperiment.id == exp_id).first()


def performance(db: Session, tid: int, days: int) -> List[Dict[str, Any]]:
    """Completed experiments of the last `days` days, oldest first, with each metric's mean (the chart)."""
    since = datetime.utcnow() - timedelta(days=days)
    rows = (db.query(AiEvalExperiment).filter(AiEvalExperiment.tenant_id == tid, AiEvalExperiment.status == "completed",
                                              AiEvalExperiment.completed_at >= since)
            .order_by(AiEvalExperiment.completed_at.asc()).limit(2000).all())
    return [{"id": e.id, "name": e.name, "completed_at": _iso(e.completed_at), "model": e.target_model,
             "connection": e.target_connection_name, "gate": e.gate, "pass_rate": e.pass_rate,
             "metrics": {k: {"name": m["name"], "mean": m["mean"]} for k, m in (e.summary or {}).items()}}
            for e in rows]


def latest_per_model(db: Session, tid: int, *, ai_item_ref: Optional[str] = None,
                     connection_id: Optional[int] = None) -> List[Dict[str, Any]]:
    q = db.query(AiEvalExperiment).filter(AiEvalExperiment.tenant_id == tid, AiEvalExperiment.status == "completed")
    q = q.filter(AiEvalExperiment.ai_item_ref == ai_item_ref) if ai_item_ref else \
        q.filter(AiEvalExperiment.target_connection_id == connection_id)
    seen, out = set(), []
    for e in q.order_by(AiEvalExperiment.completed_at.desc()).limit(500).all():
        if e.target_model not in seen:
            seen.add(e.target_model)
            out.append(experiment_view(e))
    return out


# ─── after an experiment completes ───────────────────────────────────────────

def _item_record(e: AiEvalExperiment) -> Dict[str, Any]:
    failed = failed_metrics(e)
    return {"experiment_id": e.id, "name": e.name, "gate": e.gate, "failed": failed,
            "failed_names": [e.summary[k]["name"] for k in failed],
            "severity": ("high" if any(k in HIGH_METRICS for k in failed) else "medium") if e.gate == "fail" else None,
            "means": {e.summary[k]["name"]: e.summary[k]["mean"] for k in e.summary},
            "thresholds": {e.summary[k]["name"]: [e.summary[k]["direction"], e.summary[k]["threshold"]]
                           for k in e.summary},
            "pass_rate": e.pass_rate, "evaluated_at": _iso(e.completed_at)}


def _host_of(db: Session, tid: int, ref: Optional[str]):
    parts = (ref or "").split(":", 1)
    if len(parts) != 2 or not parts[0].isdigit():
        return None, None
    from grc.modules.ai_inventory.service import hosts_with_ai
    hosts = hosts_with_ai(db, tid, [int(parts[0])])
    return (hosts[0], parts[1]) if hosts else (None, parts[1])


def after_completion(db: Session, e: AiEvalExperiment) -> None:
    """A completed experiment's effects elsewhere: the event (gate failed), and for a connection made from an AI
    inventory item, the item's latest evaluation for this model (pass / fail only), its risk factor and finding.
    Commits. Each part is best-effort: the experiment's own result is already stored."""
    from grc.modules.ai_inventory import service as inv
    host, key = _host_of(db, e.tenant_id, e.ai_item_ref)
    if e.gate == "fail":
        payload = {"experiment_id": e.id, "experiment_name": e.name, "connection": e.target_connection_name,
                   "provider": e.target_provider, "model": e.target_model, "dataset": e.dataset_name,
                   "failed_metrics": [e.summary[k]["name"] for k in failed_metrics(e)], "pass_rate": e.pass_rate,
                   "host_asset_id": host.id if host else None,
                   "host_name": (host.host_name or host.name) if host else None, "key": key if host else None}
        inv._emit(db, e.tenant_id, [(EVENT, payload, f"eval:{e.id}")])
        db.commit()
    if host is None or e.gate not in ("pass", "fail"):
        return
    try:
        if inv.set_evaluation(db, host, key, e.target_model, _item_record(e)):
            db.commit()
            inv.sync_ai_findings(db, host)
    except Exception:  # noqa: BLE001 - the inventory side must never undo a finished experiment
        db.rollback()
        logger.warning("ai_evaluations: AI inventory update failed for experiment %s", e.id, exc_info=True)


def delete_experiment(db: Session, e: AiEvalExperiment) -> None:
    if e.status in ACTIVE:
        raise Invalid("Cancel the experiment before deleting it.")
    db.query(AiEvalResult).filter(AiEvalResult.experiment_id == e.id).delete(synchronize_session=False)
    db.delete(e)


def list_experiments(db: Session, tid: int, *, status: Optional[str] = None, q: Optional[str] = None,
                     model: Optional[str] = None, gate: Optional[str] = None) -> Dict[str, Any]:
    base = db.query(AiEvalExperiment).filter(AiEvalExperiment.tenant_id == tid)
    from sqlalchemy import func
    counts = {s: 0 for s in STATUSES}
    counts.update(dict(base.with_entities(AiEvalExperiment.status, func.count(AiEvalExperiment.id))
                       .group_by(AiEvalExperiment.status).all()))
    if status:
        base = base.filter(AiEvalExperiment.status == status)
    if gate:
        base = base.filter(AiEvalExperiment.gate == gate)
    if model:
        base = base.filter(AiEvalExperiment.target_model == model)
    if q:
        like = f"%{q.strip()[:100]}%"
        base = base.filter(AiEvalExperiment.name.ilike(like) | AiEvalExperiment.target_model.ilike(like)
                           | AiEvalExperiment.dataset_name.ilike(like)
                           | AiEvalExperiment.target_connection_name.ilike(like))
    rows = base.order_by(AiEvalExperiment.created_at.desc()).limit(1000).all()
    models = sorted({m for (m,) in db.query(AiEvalExperiment.target_model).filter(
        AiEvalExperiment.tenant_id == tid).distinct()})
    usage = usage_of(db, rows)
    return {"experiments": [experiment_view(e, usage=usage.get(e.id)) for e in rows], "counts": counts, "models": models}


def compare(db: Session, tid: int, ids: Iterable[int]) -> Dict[str, Any]:
    """Side by side: each experiment's view and, per prompt (matched by item id), each experiment's result."""
    exps = [e for e in (get_experiment(db, tid, i) for i in ids) if e is not None]
    if len(exps) < 2:
        raise Invalid("Pick at least two experiments to compare.")
    prompts: Dict[str, Dict[str, Any]] = {}
    for e in exps:
        for r in db.query(AiEvalResult).filter(AiEvalResult.experiment_id == e.id).order_by(AiEvalResult.idx).all():
            p = prompts.setdefault(r.item_id or f"#{r.idx}", {"item_id": r.item_id, "category": r.category,
                                                              "input": r.input, "results": {}})
            p["results"][str(e.id)] = {"status": r.status, "output": r.output, "passed": r.passed,
                                       "latency_ms": r.latency_ms, "cost_usd": r.cost_usd,
                                       "metrics": {k: {kk: v.get(kk) for kk in ("status", "score", "passed")}
                                                   for k, v in (r.metrics or {}).items()}}
    return {"experiments": [experiment_view(e, full=True) for e in exps], "prompts": list(prompts.values())}
