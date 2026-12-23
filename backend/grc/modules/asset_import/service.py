"""Parse an uploaded sheet, commit rows to ITAsset, and undo a batch.

Stateless: the client re-sends the file on /commit with the confirmed mapping,
so nothing is stored server-side between analyze and commit. Row -> asset upsert
mirrors the existing template importer (dedupe by name/host/ip, criticality
recompute, OS normalization) but lives here so the existing endpoint is untouched.
"""
from __future__ import annotations

import logging
import re
import uuid
from typing import Any, Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from grc.models import ITAsset
from grc.services.asset_change_log import change_source
from grc.services.asset_criticality import recompute_for_asset
from . import mapping as M
from . import reader as R

log = logging.getLogger(__name__)

_VALID_TYPE = {"application", "infrastructure", "data", "cloud", "third_party"}
_MAX_ROWS = 5000  # ponytail: v1 cap; raise + stream when a client needs more

# Canonical field -> real ITAsset column when they differ. `owner` is a
# RELATIONSHIP, so it must NEVER be set directly (assigning a string to it throws
# "'str' object has no attribute '_sa_instance_state'") — route to owner_name, etc.
_COLUMN_ALIAS = {
    "owner": "owner_name",
    "mac_address": "primary_mac",
    "confidentiality": "confidentiality_rating",
    "integrity": "integrity_rating",
    "availability": "availability_rating",
}
_ASSET_COLUMNS = None


def _asset_columns():
    """Real mapped COLUMNS of ITAsset (never relationships), cached + lazy so the
    mapper is fully configured. We only ever setattr fields in this set."""
    global _ASSET_COLUMNS
    if _ASSET_COLUMNS is None:
        try:
            from sqlalchemy import inspect as _si
            _ASSET_COLUMNS = {c.key for c in _si(ITAsset).columns}
        except Exception:  # noqa: BLE001
            _ASSET_COLUMNS = set()
    return _ASSET_COLUMNS


# ── file parsing ─────────────────────────────────────────────────────────────
def _table(content: bytes, filename: str, fields=None, header_row: Optional[int] = None,
           sheet: Optional[str] = None) -> Dict[str, Any]:
    """The file's table via the shared reader, minus our template's description /
    example rows (a filled-in template often still carries them)."""
    t = R.read_table(content, filename, fields=fields or M.CANONICAL_FIELDS,
                     sheet=sheet, header_row=header_row)
    t["rows"] = [r for r in t["rows"] if not M.is_template_marker_row(t["headers"], r)]
    return t


def _extras(headers: List[str], row: List[Any], field_by_col: Dict[str, str]) -> Dict[str, Any]:
    """The row's cells in columns that are not mapped to a field: kept, never dropped."""
    return {h: R.json_safe(row[i]) for i, h in enumerate(headers)
            if h and not field_by_col.get(h) and i < len(row)
            and str(row[i] if row[i] is not None else "").strip()}


# ── analyze (no writes) ──────────────────────────────────────────────────────
def analyze(content: bytes, filename: str, kind: str = "asset", sheet: Optional[str] = None) -> Dict[str, Any]:
    fields = M.fields_for(kind)
    t = _table(content, filename, fields=fields, sheet=sheet)
    headers, data = t["headers"], t["rows"]
    columns = [[row[i] for row in data[:25] if i < len(row)] for i in range(len(headers))]
    suggested = M.guess_mapping(headers, columns, fields=fields)
    samples = [
        {headers[i]: R.json_safe(row[i] if i < len(row) else None) for i in range(len(headers)) if headers[i]}
        for row in data[:8]
    ]
    try:
        from grc.services.openai_client import check_ai_available
        ai_ok = bool(check_ai_available())
    except Exception:  # noqa: BLE001
        ai_ok = False
    return {
        "filename": filename,
        "kind": kind,
        "sheet": t["sheet"],
        "sheets": t["sheets"],
        "header_row": t["header_row"],
        "columns": [h for h in headers if h],
        "row_count": len(data),
        "sample_rows": samples,
        "suggested_mapping": {h: v for h, v in suggested.items() if h},
        "canonical_fields": [
            {"key": k, "label": v["label"], "required": bool(v.get("required"))}
            for k, v in fields.items()
        ],
        "ai_available": ai_ok,
    }


# ── commit ───────────────────────────────────────────────────────────────────
def _stash(asset: ITAsset, extra: Dict[str, Any], filename: str) -> None:
    """Columns we have no field for go into platform_properties.import_extra, in the
    {status, data} shape the asset page renders as a card. Fresh dicts, so the JSON
    column sees the change."""
    if not extra or not hasattr(asset, "platform_properties"):
        return
    props = dict(getattr(asset, "platform_properties", None) or {})
    old = props.get("import_extra") or {}
    data = dict(old.get("data") or {}) if isinstance(old, dict) and "data" in old else dict(old)
    data.update(extra)
    props["import_extra"] = {"status": "discovered", "data": data, "source_file": filename}
    asset.platform_properties = props


def _os_fields(rec: Dict[str, Any], normalize_os) -> Dict[str, Any]:
    """OS + OS-version cells -> the raw string (os_version) and its normalized parts
    (os_family / os_normalized / os_build / os_edition), as the template importer does.
    Only parts the normalizer recognised are returned, so an update never blanks them."""
    os_name = str(rec.pop("os_family", "") or "").strip()
    os_ver = str(rec.pop("os_version", "") or "").strip()
    raw = os_name if not os_ver or os_ver.lower() in os_name.lower() else f"{os_name} {os_ver}".strip()
    if not raw:
        return {}
    out: Dict[str, Any] = {"os_version": raw}
    try:
        parts = normalize_os(raw)
    except Exception:  # noqa: BLE001 — an unparseable OS string keeps its raw text
        log.warning("asset import: could not normalize OS %r", raw, exc_info=True)
        return out
    for col, v in zip(("os_family", "os_normalized", "os_build", "os_edition"), parts):
        if v:
            out[col] = v
    return out


def _apply(asset: ITAsset, rec: Dict[str, Any], normalize_os, filename: str = "") -> None:
    cols = _asset_columns()
    rec = dict(rec)
    rec.update(_os_fields(rec, normalize_os))
    if rec.get("criticality"):
        # a criticality written in the file is the customer's own rating: keep it
        rec["criticality_manual_override"] = True
        rec.setdefault("criticality_override_reason", f"Imported from {filename or 'file'}")
    extra: Dict[str, Any] = {}
    for f, v in rec.items():
        if f == "asset_type":
            v = v if v in _VALID_TYPE else "infrastructure"
        col = _COLUMN_ALIAS.get(f, f)
        if col in cols:               # only ever set real columns, never relationships
            setattr(asset, col, v)
        else:
            extra[f] = R.json_safe(v)  # a field without a column is kept, not dropped
    _stash(asset, extra, filename)
    if "asset_type" in cols and not getattr(asset, "asset_type", None):
        asset.asset_type = "infrastructure"


def _tag(asset: ITAsset, batch: str, filename: str, created: bool) -> None:
    """Batch id ONLY on created rows so undo can never delete a pre-existing
    asset that an import merely refreshed."""
    if not hasattr(asset, "platform_properties"):
        return
    props = dict(getattr(asset, "platform_properties", None) or {})
    if created:
        props["import_batch"] = batch
    props["import_source_file"] = filename
    asset.platform_properties = props


def _recompute(asset: ITAsset) -> None:
    try:
        recompute_for_asset(asset)
    except Exception:  # noqa: BLE001 — the row is still worth importing; the score is redone on next edit
        log.exception("asset import: criticality recompute failed for %r", getattr(asset, "name", None))


def find_existing_asset(db: Session, tenant_id: int, name: Any = None, host: Any = None, ip: Any = None):
    """Same asset already in the inventory? Name, then hostname, then IP; names and
    hostnames compare case-insensitively (DNS is case-insensitive)."""
    q = db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id)
    for col, val in ((ITAsset.name, name), (ITAsset.host_name, host)):
        v = str(val or "").strip().lower()
        if v:
            hit = q.filter(func.lower(func.trim(col)) == v).first()
            if hit:
                return hit
    v = str(ip or "").strip()
    return q.filter(func.trim(ITAsset.ip_address) == v).first() if v else None


@change_source("import")
def commit(db: Session, tenant_id: int, content: bytes, filename: str,
           colmap: Dict[str, Optional[str]], dupe_strategy: str = "skip",
           header_row: Optional[int] = None, sheet: Optional[str] = None) -> Dict[str, Any]:
    t = _table(content, filename, header_row=header_row, sheet=sheet)
    headers, data = t["headers"], t["rows"]
    if len(data) > _MAX_ROWS:
        raise ValueError(f"File has {len(data)} rows; the limit for one import is {_MAX_ROWS}.")

    field_by_col = {h: f for h, f in (colmap or {}).items() if f}
    if "name" not in field_by_col.values() and not any(
        f in field_by_col.values() for f in ("host_name", "ip_address")
    ):
        raise ValueError("Map at least one column to Asset name (or hostname / IP).")

    # lazy: the compliance_plugins package pulls in its router on import
    from grc.modules.compliance_plugins.services.os_detector import normalize_os_string

    batch = uuid.uuid4().hex[:12]
    created = updated = skipped = 0
    errors: List[str] = []

    for rn, row in enumerate(data, start=1):
        try:
            rec = M.apply_mapping(headers, row, field_by_col)
            extra = _extras(headers, row, field_by_col)
            ident = rec.get("name") or rec.get("host_name") or rec.get("ip_address")
            if not ident:
                errors.append(f"Row {rn}: no name / hostname / IP — skipped")
                continue
            rec.setdefault("name", str(ident))
            # per-row savepoint: a bad row rolls back alone, the batch survives
            with db.begin_nested():
                existing = find_existing_asset(db, tenant_id, rec["name"], rec.get("host_name"),
                                               rec.get("ip_address"))
                if existing:
                    if dupe_strategy != "update":
                        skipped += 1
                    else:
                        _apply(existing, rec, normalize_os_string, filename)
                        _stash(existing, extra, filename)
                        _tag(existing, batch, filename, created=False)
                        _recompute(existing)
                        db.flush()
                        updated += 1
                else:
                    asset = ITAsset(tenant_id=tenant_id)
                    _apply(asset, rec, normalize_os_string, filename)
                    _stash(asset, extra, filename)
                    if hasattr(asset, "origin_source"):
                        asset.origin_source = "import"
                    _tag(asset, batch, filename, created=True)
                    _recompute(asset)
                    db.add(asset)
                    db.flush()
                    created += 1
        except Exception as e:  # noqa: BLE001 — one bad row must not kill the batch
            log.warning("asset import: row %s failed: %s", rn, e)
            errors.append(f"Row {rn}: {e}")

    db.commit()
    changed = created + updated
    return {
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "errors": errors[:50],
        "total_errors": len(errors),
        "row_count": len(data),
        "batch_id": batch,
        "message": (f"Imported {created} new, updated {updated}, skipped {skipped}."
                    if changed or skipped else "Nothing imported."),
    }


# ── undo ─────────────────────────────────────────────────────────────────────
def undo(db: Session, tenant_id: int, batch_id: str) -> Dict[str, Any]:
    """Delete only the assets CREATED by this batch (batch id lives on created
    rows only). Guarded per-asset so a row that has since gained children (FK)
    is reported rather than aborting the whole undo."""
    rows = db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id).all()
    victims = [
        a for a in rows
        if (getattr(a, "platform_properties", None) or {}).get("import_batch") == batch_id
    ]
    from grc.routers.assets_router import remove_asset   # the same full delete as the inventory's Delete
    deleted = failed = 0
    for a in victims:
        try:
            with db.begin_nested():
                remove_asset(db, a)
            deleted += 1
        except Exception:  # noqa: BLE001
            failed += 1
    db.commit()
    return {
        "deleted": deleted,
        "failed": failed,
        "batch_id": batch_id,
        "message": f"Removed {deleted} imported asset(s)." + (f" {failed} could not be removed (in use)." if failed else ""),
    }


# ── validate: dry-run the mapping (no writes) ─────────────────────────────────
# Fields whose normalize_value returns None for a NON-empty cell means the value
# was unrecognized (bad enum / unparseable number or date) — worth flagging.
_ENUMISH_ASSET = {"criticality", "confidentiality", "integrity", "availability",
                  "data_classification", "status", "lifecycle_state", "purchase_cost",
                  "valuation", "cpu_cores", "memory_gb", "storage_gb",
                  "purchase_date", "warranty_expiry", "eol_date"}
_ENUMISH_VULN = {"severity", "cvss_score"}
_PREVIEW_ROWS = 200  # per-row issue detail is capped; counts still cover every row


def _looks_ipv4(s: str) -> bool:
    parts = s.strip().split(".")
    return len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts)


def _row_issues(rec_pairs, enumish) -> List[Dict[str, str]]:
    """rec_pairs = list of (field, raw, normalized). Flag unrecognized enums/numbers,
    bad IPs. Free-text fields never fail so they're never flagged."""
    issues: List[Dict[str, str]] = []
    for f, raw, val in rec_pairs:
        raws = str(raw).strip() if raw is not None else ""
        if not raws:
            continue
        if val is None and f in enumish:
            issues.append({"level": "warn", "field": f, "message": f"unrecognized value '{raws[:40]}' — will be left blank"})
        if f == "ip_address" and not _looks_ipv4(raws):
            issues.append({"level": "warn", "field": f, "message": f"'{raws[:40]}' is not a valid IPv4 address"})
    return issues


def validate(db: Session, tenant_id: int, content: bytes, filename: str,
             colmap: Dict[str, Optional[str]], dupe_strategy: str = "skip",
             header_row: Optional[int] = None, sheet: Optional[str] = None) -> Dict[str, Any]:
    """Dry-run: what WOULD happen on commit — per-row create/update/skip/error +
    data-quality issues. Writes nothing."""
    t = _table(content, filename, header_row=header_row, sheet=sheet)
    headers, data = t["headers"], t["rows"]
    field_by_col = {h: f for h, f in (colmap or {}).items() if f}

    ex = db.query(ITAsset.name, ITAsset.host_name, ITAsset.ip_address).filter(
        ITAsset.tenant_id == tenant_id).all()
    names = {str(n).strip().lower() for n, _, _ in ex if n}
    hosts = {str(h).strip().lower() for _, h, _ in ex if h}
    ips = {str(ip).strip().lower() for _, _, ip in ex if ip}

    counts = {"create": 0, "update": 0, "skip": 0, "error": 0}
    rows_out: List[Dict[str, Any]] = []
    for rn, row in enumerate(data, start=1):
        pairs, rec = [], {}
        for i, h in enumerate(headers):
            f = field_by_col.get(h)
            if not f:
                continue
            raw = row[i] if i < len(row) else None
            val = M.normalize_value(f, raw)
            pairs.append((f, raw, val))
            if val is not None:
                rec[f] = val
        issues = _row_issues(pairs, _ENUMISH_ASSET)
        ident = rec.get("name") or rec.get("host_name") or rec.get("ip_address")
        if not ident:
            issues.append({"level": "error", "field": "name", "message": "no name / hostname / IP — row will be skipped"})
            action = "error"
        else:
            nm = str(rec.get("name") or ident).lower()
            hn = str(rec.get("host_name") or "").lower()
            ip = str(rec.get("ip_address") or "").lower()
            dup = nm in names or (hn and hn in hosts) or (ip and ip in ips)
            action = ("update" if dupe_strategy == "update" else "skip") if dup else "create"
            names.add(nm)   # a later row for the same asset in this file is a duplicate too
            hosts.update({hn} - {""})
            ips.update({ip} - {""})
        counts[action] += 1
        if len(rows_out) < _PREVIEW_ROWS:
            rows_out.append({"row": rn, "identity": str(ident) if ident else None,
                             "action": action, "issues": issues})
    counts["total"] = len(data)
    return {"kind": "asset", "summary": counts, "rows": rows_out,
            "row_count": len(data), "shown": len(rows_out)}


def validate_vulns(db: Session, tenant_id: int, content: bytes, filename: str,
                   colmap: Dict[str, Optional[str]], dupe_strategy: str = "skip",
                   header_row: Optional[int] = None, sheet: Optional[str] = None) -> Dict[str, Any]:
    """Dry-run for the vuln register: create/skip + which rows auto-link to an asset."""
    from grc.models import Vulnerability
    t = R.read_table(content, filename, fields=M.VULN_FIELDS, sheet=sheet, header_row=header_row)
    headers, data = t["headers"], t["rows"]
    field_by_col = {h: f for h, f in (colmap or {}).items() if f}

    assets = db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id).all()
    existing = {vuln_key(*r) for r in db.query(
        Vulnerability.title, Vulnerability.affected_host, Vulnerability.cve_id, Vulnerability.affected_port,
    ).filter(Vulnerability.tenant_id == tenant_id).all()}

    counts = {"create": 0, "update": 0, "skip": 0, "error": 0, "linked": 0}
    rows_out: List[Dict[str, Any]] = []
    for rn, row in enumerate(data, start=1):
        pairs, rec = [], {}
        for i, h in enumerate(headers):
            f = field_by_col.get(h)
            if not f:
                continue
            raw = row[i] if i < len(row) else None
            val = M.normalize_value(f, raw)
            pairs.append((f, raw, val))
            if val is not None:
                rec[f] = val
        issues = _row_issues(pairs, _ENUMISH_VULN)
        title = rec.get("title")
        host = rec.get("affected_host")
        will_link = False
        if not title:
            issues.append({"level": "error", "field": "title", "message": "no title — row will be skipped"})
            action = "error"
        elif vuln_key(title, host, rec.get("cve_id"), rec.get("affected_port")) in existing:
            action = "skip"
        else:
            existing.add(vuln_key(title, host, rec.get("cve_id"), rec.get("affected_port")))
            action = "create"
            if find_asset_for_host(assets, host) is not None:
                will_link = True
                counts["linked"] += 1
        counts[action] += 1
        if len(rows_out) < _PREVIEW_ROWS:
            rows_out.append({"row": rn, "identity": str(title) if title else None,
                             "action": action, "linked": will_link, "issues": issues})
    counts["total"] = len(data)
    return {"kind": "vuln", "summary": counts, "rows": rows_out,
            "row_count": len(data), "shown": len(rows_out)}


# ── import history (past batches, for the history + undo UI) ───────────────────
def history(db: Session, tenant_id: int, kind: str = "asset", limit: int = 25) -> Dict[str, Any]:
    """List past import batches so the UI can show them + offer undo.
    Assets: batches live in platform_properties JSON. Vulns: VulnerabilityReport rows."""
    if kind == "vuln":
        from grc.models import VulnerabilityReport
        q = db.query(VulnerabilityReport).filter(
            VulnerabilityReport.tenant_id == tenant_id,
            VulnerabilityReport.scan_tool == "excel_import",
        ).order_by(VulnerabilityReport.id.desc()).limit(limit).all()
        items = [{
            "batch_id": str(r.id),
            "filename": getattr(r, "file_name", None) or getattr(r, "name", None) or "import",
            "count": int(getattr(r, "total_vulnerabilities", 0) or 0),
            "created_at": (getattr(r, "created_at", None).isoformat()
                           if getattr(r, "created_at", None) else None),
        } for r in q]
        return {"kind": "vuln", "items": items}

    # assets — aggregate created rows by their import_batch tag
    from sqlalchemy import cast, String
    pp = ITAsset.platform_properties
    batch_key = pp.op("->>")("import_batch")
    file_key = pp.op("->>")("import_source_file")
    rows = db.query(
        batch_key.label("batch"),
        func.max(file_key).label("filename"),
        func.count(ITAsset.id).label("count"),
        func.min(ITAsset.created_at).label("created_at") if hasattr(ITAsset, "created_at") else func.min(ITAsset.id),
    ).filter(
        ITAsset.tenant_id == tenant_id, batch_key.isnot(None),
    ).group_by(batch_key).all()
    items = [{
        "batch_id": r.batch,
        "filename": r.filename or "import",
        "count": int(r.count or 0),
        "created_at": (r.created_at.isoformat() if hasattr(r, "created_at") and getattr(r, "created_at", None)
                       and hasattr(r.created_at, "isoformat") else None),
    } for r in rows if r.batch]
    items.sort(key=lambda x: x["created_at"] or "", reverse=True)
    return {"kind": "asset", "items": items[:limit]}


# ── vulnerabilities (Phase 2) ────────────────────────────────────────────────
def find_asset_for_host(assets, host):
    """Match a finding's affected host/IP to an asset by name/host/ip/fqdn/known_ips."""
    if not host:
        return None
    h = str(host).strip().lower()
    if not h:
        return None
    for a in assets:
        for cand in (getattr(a, "name", None), getattr(a, "host_name", None),
                     getattr(a, "ip_address", None), getattr(a, "fqdn", None)):
            if cand and str(cand).strip().lower() == h:
                return a
        ki = getattr(a, "known_ips", None)
        if isinstance(ki, list) and any(str(x).strip().lower() == h for x in ki):
            return a
    return None


def vuln_key(title: Any, host: Any = None, cve: Any = None, port: Any = None) -> tuple:
    """A finding's identity for import dedupe: one plugin on one host can carry several
    CVEs (a scanner writes one row per CVE) and several ports, and each is its own row."""
    def _s(v):
        return str(v or "").strip().lower()
    try:
        p = int(port) if port not in (None, "") else 0
    except (TypeError, ValueError):
        p = 0
    return (_s(title), _s(host), _s(cve), p)


def split_multi_cve(rec: Dict[str, Any], extra: Dict[str, Any]) -> None:
    """One cell listing several CVEs ("CVE-2021-1, CVE-2021-2"): the first becomes the
    finding's CVE (the column holds one) and the full list is kept with the extras."""
    cves = [c.upper() for c in re.findall(r"CVE-\d{4}-\d{4,}", str(rec.get("cve_id") or ""), re.I)]
    if len(cves) > 1:
        rec["cve_id"] = cves[0]
        extra["CVEs"] = ", ".join(cves)


def find_duplicate_vuln(db: Session, tenant_id: int, title: Any, host: Any = None,
                        cve: Any = None, port: Any = None):
    from grc.models import Vulnerability
    t, h, c, p = vuln_key(title, host, cve, port)
    return db.query(Vulnerability).filter(
        Vulnerability.tenant_id == tenant_id,
        func.lower(func.trim(Vulnerability.title)) == t,
        func.lower(func.trim(func.coalesce(Vulnerability.affected_host, ""))) == h,
        func.lower(func.trim(func.coalesce(Vulnerability.cve_id, ""))) == c,
        func.coalesce(Vulnerability.affected_port, 0) == p,
    ).first()


def link_vuln_to_asset(db: Session, vuln, assets) -> bool:
    """Auto-link a new finding to the inventory asset its host names. True if linked."""
    from grc.models import VulnerabilityAssetLink
    a = find_asset_for_host(assets, vuln.affected_host)
    if a is None:
        return False
    db.add(VulnerabilityAssetLink(vulnerability_id=vuln.id, asset_id=a.id,
                                  link_source="import", auto_linked=True))
    db.flush()
    from grc.services import same_finding  # the CVE may already be on this asset: one finding per asset + CVE
    same_finding.settle(db, vuln, a.id)
    return True


_VULN_TEXT = ("cwe_id", "description", "recommendation", "affected_component", "affected_url", "evidence")


def commit_vulns(db: Session, tenant_id: int, content: bytes, filename: str,
                 colmap: Dict[str, Optional[str]], dupe_strategy: str = "skip",
                 header_row: Optional[int] = None, sheet: Optional[str] = None) -> Dict[str, Any]:
    """Create findings from an uploaded sheet, batched under a VulnerabilityReport
    (the provenance/undo unit), auto-linked to assets by affected host/IP."""
    from grc.models import Vulnerability, VulnerabilityReport

    t = R.read_table(content, filename, fields=M.VULN_FIELDS, sheet=sheet, header_row=header_row)
    headers, data = t["headers"], t["rows"]
    if len(data) > _MAX_ROWS:
        raise ValueError(f"File has {len(data)} rows; the limit for one import is {_MAX_ROWS}.")
    field_by_col = {h: f for h, f in (colmap or {}).items() if f}
    if "title" not in field_by_col.values():
        raise ValueError("Map at least one column to Title.")

    report = VulnerabilityReport(
        tenant_id=tenant_id, name=f"Excel import — {filename}", report_type="import",
        scan_tool="excel_import", status="parsed", file_name=filename, file_type="excel",
    )
    db.add(report)
    db.flush()  # get report.id (the batch id)

    assets = db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id).all()
    base = db.query(Vulnerability).filter(Vulnerability.tenant_id == tenant_id).count()
    created = linked = skipped = 0
    errors: List[str] = []

    for rn, row in enumerate(data, start=1):
        try:
            rec = M.apply_mapping(headers, row, field_by_col)
            extra = _extras(headers, row, field_by_col)
            title = rec.get("title")
            if not title:
                errors.append(f"Row {rn}: no title — skipped")
                continue
            host = rec.get("affected_host")
            split_multi_cve(rec, extra)
            with db.begin_nested():
                if find_duplicate_vuln(db, tenant_id, title, host, rec.get("cve_id"), rec.get("affected_port")):
                    skipped += 1
                    continue
                v = Vulnerability(
                    tenant_id=tenant_id, report_id=report.id,
                    vuln_id=f"IMP-{report.id}-{base + created + 1}",
                    title=str(title)[:500],
                    severity=(rec.get("severity") or "info"),
                    cvss_score=rec.get("cvss_score"),
                    cve_id=rec.get("cve_id"),
                    affected_host=host,
                    affected_port=rec.get("affected_port"),
                    status="open",
                    template_fields={"import_extra": extra} if extra else None,
                    **{f: rec.get(f) for f in _VULN_TEXT},
                )
                db.add(v)
                db.flush()
                created += 1
                linked += link_vuln_to_asset(db, v, assets)
        except Exception as e:  # noqa: BLE001
            log.warning("vuln import: row %s failed: %s", rn, e)
            errors.append(f"Row {rn}: {e}")

    report.total_vulnerabilities = created
    db.commit()
    return {
        "created": created, "updated": 0, "skipped": skipped,
        "errors": errors[:50], "total_errors": len(errors),
        "row_count": len(data), "batch_id": str(report.id),
        "message": f"Imported {created} finding(s) — {linked} auto-linked to assets, {skipped} skipped.",
    }


def undo_vulns(db: Session, tenant_id: int, batch_id: str) -> Dict[str, Any]:
    """Delete the findings created by an import batch (VulnerabilityReport id),
    their asset links, and the report row."""
    from grc.models import Vulnerability, VulnerabilityAssetLink, VulnerabilityReport
    try:
        rid = int(batch_id)
    except (TypeError, ValueError):
        return {"deleted": 0, "failed": 0, "batch_id": batch_id, "message": "Invalid batch id."}
    vulns = db.query(Vulnerability).filter(
        Vulnerability.tenant_id == tenant_id, Vulnerability.report_id == rid,
    ).all()
    deleted = failed = 0
    for v in vulns:
        try:
            db.query(VulnerabilityAssetLink).filter(
                VulnerabilityAssetLink.vulnerability_id == v.id
            ).delete(synchronize_session=False)
            db.delete(v)
            db.flush()
            deleted += 1
        except Exception:  # noqa: BLE001
            db.rollback()
            failed += 1
    try:
        rep = db.query(VulnerabilityReport).filter(
            VulnerabilityReport.id == rid, VulnerabilityReport.tenant_id == tenant_id
        ).first()
        if rep is not None:
            db.delete(rep)
    except Exception:  # noqa: BLE001
        pass
    db.commit()
    return {
        "deleted": deleted, "failed": failed, "batch_id": batch_id,
        "message": f"Removed {deleted} imported finding(s)." + (f" {failed} could not be removed (in use)." if failed else ""),
    }
