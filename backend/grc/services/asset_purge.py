"""Deleting an asset takes everything ABOUT it out of every module (owner rule, Dec 2026): AI usage and AI
items, findings that are only on it, network / config / pentest history, so a re-added PC starts clean instead
of inheriting a deleted PC's results.

PURGE  rows that are about this asset alone: deleted, with whatever points at them through a foreign key.
DETACH shared records: kept, their pointer to the asset cleared (a suggested AI host, a pentest audit line);
       JSON id lists on shared records (policy exceptions, BIA, scopes ...) lose the asset's id.
       Help Desk tickets on the asset's CMDB CI get an internal note; a ticket auto-raised from a finding that
       goes with the asset is cancelled. The CI and its own software CIs (code AVA-SW-<asset id>-...) are deleted
       (owner rule): tickets stay as history, unlinked from them (grc_hd_ticket.ci_id is nullable).

The link / evidence rows that the asset FK needs gone (CIS runs, discovery, control links ...) stay in
assets_router._purge_asset_references. Call purge_asset_data FIRST: it reads the vulnerability links to find
the asset's own findings. Postgres only (ANY(:array), information_schema). Caller commits.
"""
from __future__ import annotations

import hashlib
import html
from typing import Dict, List, Set, Tuple

from sqlalchemy import text
from sqlalchemy.orm import Session

# AI usage sources of the host: trusted link, or the local-usage sources whose fingerprint is
# sha256("local|{host_id}|{key}") (ai_observability.local_usage.source_for).
_SRC = "SELECT id FROM grc_ai_obs_sources WHERE tenant_id = :tid AND (host_asset_id = :aid OR fingerprint = ANY(:fps))"

# (impact key, table, WHERE) in delete order: children before parents. Rows that FK onto a deleted row go
# with it (required FK) or are unlinked (nullable FK) by _delete.
_PURGE: Tuple[Tuple[str, str, str], ...] = (
    ("ai_rule_hits", "grc_ai_obs_rule_hits", f"tenant_id = :tid AND (host_asset_id = :aid OR source_id IN ({_SRC}))"),
    ("ai_eval_jobs", "grc_ai_obs_eval_jobs", f"tenant_id = :tid AND source_id IN ({_SRC})"),
    ("ai_turns", "grc_ai_obs_turns", f"tenant_id = :tid AND source_id IN ({_SRC})"),
    ("ai_sessions", "grc_ai_obs_sessions", f"tenant_id = :tid AND source_id IN ({_SRC})"),
    ("ai_sources", "grc_ai_obs_sources", f"id IN ({_SRC})"),
    ("ai_net_usage", "grc_ai_obs_net_usage", "tenant_id = :tid AND host_asset_id = :aid"),
    ("ai_net_usage", "grc_ai_browser_visits", "tenant_id = :tid AND host_asset_id = :aid"),   # browser_history.py
    ("ai_items", "grc_ai_criticality_items", "tenant_id = :tid AND host_asset_id = :aid"),
    ("ai_items", "grc_ai_approvals", "tenant_id = :tid AND asset_id = :aid"),
    ("ai_items", "grc_ai_repo_webhooks", "tenant_id = :tid AND asset_id = :aid"),
    ("ai_items", "grc_ai_recommendations", "tenant_id = :tid AND entity_type = 'it_asset' AND entity_id = :aid_s"),
    ("ai_keys", "grc_ai_key_sightings", "tenant_id = :tid AND host_asset_id = :aid"),
    # the PC's gateway calls (payloads go with them); key budgets live in grc_ai_gateway_key_usage, untouched
    ("ai_gateway", "grc_ai_gateway_requests", "tenant_id = :tid AND host_asset_id = :aid"),
    ("ai_gateway", "grc_ai_gateway_refusals", "tenant_id = :tid AND host_asset_id = :aid"),
    ("ai_gateway", "grc_ai_gateway_mcp_calls", "tenant_id = :tid AND host_asset_id = :aid"),
    ("findings", "grc_vulnerabilities", "tenant_id = :tid AND id = ANY(:vids)"),
    ("findings", "grc_reachability_snapshots", "tenant_id = :tid AND asset_id = :aid"),
    ("risk_history", "grc_asset_risk_snapshots", "tenant_id = :tid AND asset_id = :aid"),
    # CIS results: kept detached they would still count in the fleet CIS scores (scoring.per_asset_latest)
    ("cis_results", "grc_compliance_plugin_runs", "tenant_id = :tid AND asset_id = :aid"),
    ("pentest_results", "grc_pentest_exploit_results", "tenant_id = :tid AND asset_id = :aid"),
    ("pentest_results", "grc_pentest_run_findings", "tenant_id = :tid AND asset_id = :aid"),
    ("pentest_results", "grc_pentest_run_assets", "tenant_id = :tid AND asset_id = :aid"),
    ("pentest_results", "grc_pentest_scan_jobs", "tenant_id = :tid AND asset_id = :aid"),
    ("pentest_results", "grc_pentest_exploit_plan", "tenant_id = :tid AND asset_id = :aid"),
    ("network_data", "grc_net_alarms", "tenant_id = :tid AND asset_id = :aid"),
    ("network_data", "grc_net_events", "tenant_id = :tid AND asset_id = :aid"),
    ("network_data", "grc_net_device_state", "tenant_id = :tid AND asset_id = :aid"),
    ("network_data", "grc_net_if_samples", "tenant_id = :tid AND asset_id = :aid"),
    ("network_data", "grc_net_if_rollups", "tenant_id = :tid AND asset_id = :aid"),
    ("network_data", "grc_net_cfg_versions", "tenant_id = :tid AND asset_id = :aid"),
    ("network_data", "grc_net_cfg_devices", "tenant_id = :tid AND asset_id = :aid"),
    ("network_data", "grc_db_health_runs", "tenant_id = :tid AND asset_id = :aid"),
    ("network_data", "grc_net_flow_seen", "tenant_id = :tid AND asset_id = :aid"),
    ("network_data", "grc_net_flow_buckets", "tenant_id = :tid AND exporter_asset_id = :aid"),
    ("network_data", "grc_net_flow_rollups", "tenant_id = :tid AND exporter_asset_id = :aid"),
    ("software_inventory", "grc_sbp_asset_inventory", "tenant_id = :tid AND asset_id = :aid"),
    ("contract_links", "grc_contract_assets", "tenant_id = :tid AND asset_id = :aid"),
    ("notes", "grc_entity_notes", "tenant_id = :tid AND entity_type = 'asset' AND entity_id = :aid"),
    # after _close_tickets has noted the tickets on it; ticket links + relationship edges go with the CI
    ("helpdesk_ci", "grc_hd_ci", "tenant_id = :tid AND (ava_asset_id = :aid OR code LIKE :swcode)"),
    # deleted by _purge_asset_references; listed here for the impact count only
    ("agents", "grc_compliance_agents", "tenant_id = :tid AND asset_id = :aid"),
)
_COUNT_ONLY = {"grc_compliance_agents"}

# (table, column, WHERE): shared rows that stay, unlinked from the asset.
_DETACH = (
    ("grc_ai_obs_sources", "suggested_host_id", "tenant_id = :tid AND suggested_host_id = :aid"),
    ("grc_ai_obs_rule_hits", "judged_host_id", "tenant_id = :tid AND judged_host_id = :aid"),
    ("grc_pentest_event_log", "asset_id", "tenant_id = :tid AND asset_id = :aid"),   # API audit trail
    ("grc_ai_gateway_blocked_hosts", "host_asset_id", "tenant_id = :tid AND host_asset_id = :aid"),  # block is by IP
    ("grc_ai_model_connections", "ai_item_ref", "tenant_id = :tid AND ai_item_ref LIKE :aref"),  # "{host}:{key}"
)

# JSON lists of asset ids on shared records: the id is taken out, the record stays.
# LINKS: an empty list means "no assets". SCOPES: an empty list means "every asset", so the last id stays
# there (it matches nothing now) instead of widening the scope.
_JSON_LINKS = (
    ("grc_policy_exceptions", "linked_asset_ids"), ("grc_compliance_assessment_documents", "linked_asset_ids"),
    ("grc_compliance_assessment_documents", "asset_levels"), ("grc_compliance_assessment_document_items", "asset_status"),
    ("grc_nca_risk_entries", "linked_asset_ids"), ("grc_nca_vuln_entries", "linked_asset_ids"),
    ("grc_bcm_bia_records", "linked_asset_ids"), ("grc_net_sites", "asset_ids"), ("grc_net_services", "asset_ids"),
)
_JSON_SCOPES = (
    ("grc_plugin_asset_scopes", "asset_ids"), ("grc_vulnerability_reports", "asset_scope_ids"),
    ("grc_advisory_match_sessions", "scope_asset_ids"), ("grc_net_maintenance", "asset_ids"),
    ("grc_scheduled_reports", "scope.asset_ids"),
)

# Findings on this asset ONLY: one on several assets stays and just loses this asset's link.
_OWN_VULNS = (
    "SELECT l.vulnerability_id FROM grc_vulnerability_asset_links l "
    "JOIN grc_vulnerabilities v ON v.id = l.vulnerability_id "
    "WHERE l.asset_id = :aid AND v.tenant_id = :tid AND NOT EXISTS ("
    "  SELECT 1 FROM grc_vulnerability_asset_links o WHERE o.vulnerability_id = l.vulnerability_id AND o.asset_id <> :aid)")

# Help Desk tickets auto-raised from those findings (native Help Desk push), and on no other finding.
_AUTO_TICKETS = (
    "SELECT DISTINCT t.id FROM grc_hd_ticket t "
    "JOIN grc_vuln_ticket_links l ON l.external_ticket_id = CAST(t.id AS VARCHAR) "
    "JOIN grc_integration_connections c ON c.id = l.connection_id AND c.integration_type = 'native_helpdesk' "
    "WHERE t.tenant_id = :tid AND l.tenant_id = :tid AND l.vulnerability_id = ANY(:vids) AND NOT EXISTS ("
    "  SELECT 1 FROM grc_vuln_ticket_links o WHERE o.connection_id = l.connection_id "
    "  AND o.external_ticket_id = l.external_ticket_id AND NOT (o.vulnerability_id = ANY(:vids)))")

_CI = "SELECT id FROM grc_hd_ci WHERE tenant_id = :tid AND ava_asset_id = :aid"
_CI_TICKETS = (
    f"SELECT id FROM grc_hd_ticket WHERE tenant_id = :tid AND (ci_id IN ({_CI}) OR id IN ("
    f"  SELECT ticket_id FROM grc_hd_ticket_ci WHERE tenant_id = :tid AND ci_id IN ({_CI})))")


def _columns(db: Session) -> Set[Tuple[str, str]]:
    """(table, column) of this tenant DB: a table or column the model has but the DB lacks is skipped."""
    rows = db.execute(text("SELECT table_name, column_name FROM information_schema.columns "
                           "WHERE table_schema = current_schema()")).all()
    return {(t, c) for t, c in rows}


def _tables(cols: Set[Tuple[str, str]]) -> Set[str]:
    return {t for t, _ in cols}


def _params(db: Session, asset, cols) -> Dict:
    from grc.modules.ai_observability.local_usage import USAGE_SOURCES
    p = {"aid": asset.id, "tid": asset.tenant_id, "aid_s": str(asset.id), "aref": f"{asset.id}:%",
         "swcode": f"AVA-SW-{asset.id}-%",   # the host's software CIs (cmdb_sync)
         "fps": [hashlib.sha256(f"local|{asset.id}|{k}".encode()).hexdigest() for k in USAGE_SOURCES]}
    have = _tables(cols)
    p["vids"] = ([v for (v,) in db.execute(text(_OWN_VULNS), p).all()]
                 if {"grc_vulnerability_asset_links", "grc_vulnerabilities"} <= have else [])
    return p


def _ids(db: Session, sql: str, p: Dict, need: Set[str], have: Set[str]) -> List[int]:
    return [i for (i,) in db.execute(text(sql), p).all()] if need <= have else []


def _tickets(db: Session, p: Dict, have: Set[str]) -> Tuple[List[int], List[int]]:
    """(auto tickets to cancel, every ticket that gets the note)."""
    auto = _ids(db, _AUTO_TICKETS, p, {"grc_hd_ticket", "grc_vuln_ticket_links", "grc_integration_connections"},
                have) if p["vids"] else []
    on_ci = _ids(db, _CI_TICKETS, p, {"grc_hd_ticket", "grc_hd_ci", "grc_hd_ticket_ci"}, have)
    return auto, sorted(set(auto) | set(on_ci))


def delete_impact(db: Session, asset) -> Dict[str, int]:
    """What deleting this asset removes, per module (only non-zero keys). Read-only."""
    cols = _columns(db)
    have = _tables(cols)
    p = _params(db, asset, cols)
    out: Dict[str, int] = {}
    for key, table, where in _PURGE:
        if table not in have:
            continue
        n = len(p["vids"]) if table == "grc_vulnerabilities" else \
            db.execute(text(f"SELECT count(*) FROM {table} WHERE {where}"), p).scalar() or 0
        out[key] = out.get(key, 0) + n
    auto, noted = _tickets(db, p, have)
    out["tickets_cancelled"] = len(auto)
    out["tickets_noted"] = len(noted)
    return {k: v for k, v in out.items() if v}


def _delete(db: Session, cols, table: str, where: str, p: Dict, path: Tuple[str, ...] = ()) -> int:
    """DELETE the rows of `table` matching `where`. First, for every model foreign key onto them: a nullable
    one is set NULL (that row stays), a required one has its rows deleted the same way (recursively)."""
    from grc.models import Base
    if table not in _tables(cols):
        return 0
    here = path + (table,)
    for child in Base.metadata.tables.values():
        for fk in child.foreign_keys:
            col = fk.parent
            if fk.column.table.name != table or (child.name, col.name) not in cols:
                continue
            ids = f"SELECT {fk.column.name} FROM {table} WHERE {where}"
            if col.nullable:
                db.execute(text(f"UPDATE {child.name} SET {col.name} = NULL WHERE {col.name} IN ({ids})"), p)
            elif child.name not in here:
                _delete(db, cols, child.name, f"{col.name} IN ({ids})", p, here)
    return db.execute(text(f"DELETE FROM {table} WHERE {where}"), p).rowcount


def _without(value, aid: int, keep_last: bool):
    """value (list of ids, or dict keyed by id) without aid; None when aid is not in it or keep_last stops it."""
    if isinstance(value, dict):
        out = {k: v for k, v in value.items() if str(k) != str(aid)}
    elif isinstance(value, list):
        out = [v for v in value if str(v) != str(aid)]
    else:
        return None
    if len(out) == len(value) or (keep_last and not out):
        return None
    return out


def _strip_json_ids(db: Session, cols, p: Dict) -> int:
    """Take the asset's id out of the JSON id lists on shared records (_JSON_LINKS / _JSON_SCOPES)."""
    import json
    changed = 0
    for keep_last, pairs in ((False, _JSON_LINKS), (True, _JSON_SCOPES)):
        for table, path in pairs:
            col, _, sub = path.partition(".")
            if (table, col) not in cols:
                continue
            tenant = " AND tenant_id = :tid" if (table, "tenant_id") in cols else ""
            rows = db.execute(text(f"SELECT id, {col} FROM {table} WHERE CAST({col} AS TEXT) LIKE :like{tenant}"),
                              {**p, "like": f"%{p['aid']}%"}).all()
            for rid, raw in rows:
                doc = json.loads(raw) if isinstance(raw, str) else raw
                inner = doc.get(sub) if sub and isinstance(doc, dict) else doc
                new = _without(inner, p["aid"], keep_last)
                if new is None:
                    continue
                doc = {**doc, sub: new} if sub else new
                db.execute(text(f"UPDATE {table} SET {col} = CAST(:v AS {_json_type(db, table, col)}) WHERE id = :id"),
                           {"v": json.dumps(doc), "id": rid})
                changed += 1
    return changed


def _json_type(db: Session, table: str, col: str) -> str:
    t = db.execute(text("SELECT data_type FROM information_schema.columns WHERE table_schema = current_schema() "
                        "AND table_name = :t AND column_name = :c"), {"t": table, "c": col}).scalar()
    return {"jsonb": "JSONB", "json": "JSON"}.get(t, "TEXT")


def _close_tickets(db: Session, asset, auto: List[int], noted: List[int]) -> None:
    from grc.models import HDTicket, HDTicketComment
    from grc.modules.helpdesk_native import tickets as hd
    tid = asset.tenant_id
    name = html.escape(asset.name or f"#{asset.id}")
    if auto:
        cancelled = hd.cancelled_end.cancelled_status(db, tid)
        for t in db.query(HDTicket).filter(HDTicket.tenant_id == tid, HDTicket.id.in_(auto)).all():
            if cancelled is not None and t.status_category != hd.RESOLVED:
                hd._apply_status_change(db, tid, t, cancelled)
    for tid_ in noted:
        why = (" The finding this ticket was raised for was deleted with it, so the ticket was cancelled."
               if tid_ in auto else "")
        db.add(HDTicketComment(tenant_id=tid, reference_ticket_id=tid_, commented_by="CAIVA",
                               content=f"<p>Asset <strong>{name}</strong> was deleted from the IT asset inventory.{why}</p>"))


def purge_asset_data(db: Session, asset) -> Dict[str, int]:
    """PURGE + DETACH (module docstring). One transaction with the caller's asset delete; returns rows deleted
    per impact key."""
    cols = _columns(db)
    have = _tables(cols)
    p = _params(db, asset, cols)
    auto, noted = _tickets(db, p, have)
    if noted:                                   # before the findings go: the auto-ticket links go with them
        _close_tickets(db, asset, auto, noted)
        db.flush()
    for table, col, where in _DETACH:
        if (table, col) in cols:
            db.execute(text(f"UPDATE {table} SET {col} = NULL WHERE {where}"), p)
    _strip_json_ids(db, cols, p)
    out: Dict[str, int] = {}
    db.info["basis_stale"] = True               # raw SQL skips the ORM hooks: the finding-basis cache clears on commit
    for key, table, where in _PURGE:
        if table not in _COUNT_ONLY and (table != "grc_vulnerabilities" or p["vids"]):
            out[key] = out.get(key, 0) + _delete(db, cols, table, where, p)
    return out
