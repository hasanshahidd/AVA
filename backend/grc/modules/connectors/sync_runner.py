"""Synchronous sync execution (shared by the Celery task and the
inline-fallback path in the router).

The dispatcher decides which adapter method to call based on
`connection.category`:

  * ticketing  → push queued vulns/exceptions + pull statuses on known external_ids
  * siem       → fetch_events since last_sync_at → enrich vulns
  * pentest    → fetch_exploits since last_sync_at → boost vuln priority
  * collab     → light health probe (active sends are on-demand)
  * transcribe → fetch_transcripts → committee meeting + draft minutes
  * directory  → fetch_users → upsert GRCUser rows (same rules as the LDAP import)

This module owns the dispatch + result persistence; the actual data
fan-out (vuln/exception lookup, exploitation enrichment, meeting minute
creation) is delegated to small helpers below so each category stays
testable in isolation.
"""
from __future__ import annotations

from grc.services.asset_change_log import change_source
import logging
import re
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from ...models import IntegrationConnection, SyncHistory
from ...services.connector_credentials import (
    decrypt_credentials,
    encrypt_credentials,
)
from .base import (
    CollabAdapter,
    PenTestAdapter,
    SYNC_LIMITS,
    SiemAdapter,
    SyncResult,
    TicketingAdapter,
    TranscribeAdapter,
    note_truncated,
)
from .api_sources import discover_apis
from .registry import build_adapter, get_provider_meta

logger = logging.getLogger(__name__)


def _noted(result: SyncResult, kind: str, items):
    """`items`, after flagging on `result` a read that stopped at its SYNC_LIMITS cap."""
    note_truncated(result, kind, len(items))
    return items


def run_inline_sync(conn: IntegrationConnection, db: Session, actor_user_id: Optional[int] = None,
                    sync_type: str = "manual") -> Dict[str, Any]:
    """Entry point shared with the Celery task. Returns a serialisable dict. `actor_user_id` is the
    person who pressed Sync (None for the scheduler): a directory sync never deactivates them.
    `sync_type` is what the sync history row records: "manual" (Sync button) or "scheduled" (timer)."""
    started = datetime.utcnow()
    history = SyncHistory(
        tenant_id=conn.tenant_id,
        connection_id=conn.id,
        sync_type=sync_type,
        started_at=started,
        status="running",
    )
    db.add(history)
    db.commit()
    db.refresh(history)

    try:
        creds = decrypt_credentials(conn.encrypted_credentials) or {}
        tokens = decrypt_credentials(conn.oauth_tokens) or {}
        adapter = build_adapter(
            provider=conn.integration_type,
            console_url=conn.console_url,
            credentials=creds,
            config=conn.provider_config or {},
            oauth_tokens=tokens,
        )
        adapter.cursors = last_cursors(db, conn.id, history.id)

        result = _dispatch_sync(adapter, conn, db, actor_user_id)
        discover_apis(adapter, conn, db, result)  # the connector's "API discovery" switch (api_sources.py)
        # where this sync's per-item reads stopped: the next sync continues from there (providers/_device_reports.Rotation)
        result.details["cursors"] = dict(adapter.cursors or {})
        partly = _note_skipped_reads(adapter, result)

        # Adapter may have refreshed OAuth tokens during the sync — persist.
        if adapter.oauth_tokens and adapter.oauth_tokens != tokens:
            conn.oauth_tokens = encrypt_credentials(adapter.oauth_tokens)

        conn.last_sync_at = datetime.utcnow()
        conn.last_sync_status = ("partial" if partly else "success") if result.success else (
            "partial" if (result.items_pulled + result.items_pushed + result.items_updated) else "failed"
        )
        conn.last_sync_stats = {
            "pushed": result.items_pushed,
            "pulled": result.items_pulled,
            "updated": result.items_updated,
            "closed": result.items_closed,
            "errors": result.errors[:10],
        }
        conn.consecutive_failures = 0 if result.success else (conn.consecutive_failures or 0) + 1
        conn.status = "connected" if result.success else "error"

        completed = datetime.utcnow()
        history.completed_at = completed
        history.duration_ms = int((completed - started).total_seconds() * 1000)
        history.status = conn.last_sync_status
        history.errors_count = len(result.errors)
        history.error_details = {"errors": result.errors[:25]} if result.errors else None
        history.sync_metadata = result.details
        db.commit()

        return {
            "success": result.success,
            "stats": conn.last_sync_stats,
            "errors": result.errors[:10],
        }
    except Exception as exc:
        logger.exception("Connector sync failed for %s", conn.id)
        conn.last_sync_status = "failed"
        conn.consecutive_failures = (conn.consecutive_failures or 0) + 1
        conn.status = "error"
        history.completed_at = datetime.utcnow()
        history.status = "failed"
        history.errors_count = 1
        history.error_details = {"errors": [str(exc)]}
        db.commit()
        return {"success": False, "errors": [str(exc)]}


def last_cursors(db: Session, connection_id: int, skip_id: Optional[int] = None) -> Dict[str, Any]:
    """Where the connection's last sync stopped its per-item reads (details["cursors"] on its newest history row
    that has them), so this sync continues there; {} when none."""
    q = db.query(SyncHistory.sync_metadata["cursors"]).filter(SyncHistory.connection_id == connection_id)
    if skip_id is not None:
        q = q.filter(SyncHistory.id != skip_id)
    # only the cursors element is fetched; a failed sync's row has none, so look a few rows back
    return next((dict(c) for (c,) in q.order_by(SyncHistory.id.desc()).limit(20) if isinstance(c, dict)), {})


def _escalate_scoped(db, conn, cfg, candidate_asset_ids) -> Dict[str, int]:
    """CORE escalation, shared by the scan-completion and promote entrypoints. Among
    `candidate_asset_ids`, ticket findings on MANAGED assets only — skips transient
    ad-hoc / external pentest targets (status 'adhoc' + source 'pentest-adhoc', e.g.
    ms2); a promoted target (status flipped to 'managed') passes and escalates.
    Honors the policy's severity + internet-facing filter; idempotent + capped."""
    from sqlalchemy import or_ as _or
    from ...models import Vulnerability, VulnerabilityAssetLink, ITAsset, VulnTicketLink
    from ...services import itsm_service
    res = {"considered": 0, "created": 0}
    if not candidate_asset_ids:
        return res
    afilt = [ITAsset.id.in_(candidate_asset_ids),
             _or(ITAsset.status != "adhoc", ITAsset.last_seen_source != "pentest-adhoc")]
    if cfg.get("require_internet_facing"):
        afilt.append(_or(ITAsset.internet_facing.is_(True), ITAsset.is_internet_facing.is_(True)))
    asset_ids = [row[0] for row in db.query(ITAsset.id).filter(*afilt).all()]
    if not asset_ids:
        return res
    already = {l.vulnerability_id for l in db.query(VulnTicketLink.vulnerability_id).filter(
        VulnTicketLink.connection_id == conn.id, VulnTicketLink.resolved_at.is_(None)).all()}
    OPEN_STATES = ("open", "in_progress", "reopened")
    cand = (db.query(Vulnerability)
            .join(VulnerabilityAssetLink, VulnerabilityAssetLink.vulnerability_id == Vulnerability.id)
            .filter(VulnerabilityAssetLink.asset_id.in_(asset_ids),
                    Vulnerability.tenant_id == conn.tenant_id,
                    Vulnerability.severity.in_(cfg["severities"]))
            .distinct().all())
    todo = [v for v in cand if v.id not in already and (v.status or "open") in OPEN_STATES][:cfg["limit"]]
    res["considered"] = len(todo)
    for v in todo:
        try:
            r = itsm_service.push_finding(db, v, conn, user_id=None)
            db.commit()
            if r.get("created"):
                res["created"] += 1
        except Exception:
            db.rollback()
            logger.exception("_escalate_scoped: push failed for vuln %s", v.id)
    return res


def _run_escalation(slug: str, label: Dict[str, Any], asset_ids_fn) -> Dict[str, Any]:
    """Shared session + ticketing-connection + policy boilerplate for the escalation
    entrypoints. `asset_ids_fn(db)` returns the candidate asset ids. BEST-EFFORT:
    never raises (a ticketing hiccup must never fail a scan or a promote)."""
    out: Dict[str, Any] = {"tenant": slug, **label, "considered": 0, "created": 0}
    try:
        from ...db import open_tenant_session
        from ...models import IntegrationConnection
    except Exception:
        logger.exception("escalation: imports failed")
        return {**out, "error": "import"}
    try:
        db = open_tenant_session(slug)
    except Exception:
        logger.exception("escalation: session open failed for %s", slug)
        return {**out, "error": "session"}
    try:
        conn = db.query(IntegrationConnection).filter(
            IntegrationConnection.is_active.is_(True),
            IntegrationConnection.category == "ticketing",
        ).order_by(IntegrationConnection.id.asc()).first()
        if not conn:
            return {**out, "note": "no ticketing connection"}
        cfg = _auto_cfg(conn)
        if not cfg["enabled"]:
            return {**out, "note": "auto-ticket off"}
        out.update(_escalate_scoped(db, conn, cfg, asset_ids_fn(db) or []))
        return out
    except Exception:
        logger.exception("escalation failed for %s (%s)", slug, label)
        return {**out, "error": "run"}
    finally:
        try:
            db.close()
        except Exception:
            pass


def escalate_after_scan(slug: str, run_id: int) -> Dict[str, Any]:
    """On scan/pentest-run completion, escalate that run's findings to Help Desk
    tickets — the "scan done → critical+internet-facing findings become tickets"
    trigger. RUN-SCOPED (only this run's assets, never the whole backlog) and
    MANAGED-ONLY (skips transient ad-hoc/lab targets like ms2; promoted externals +
    real inventory escalate). Best-effort; no-op when auto-ticket is off."""
    def _ids(db):
        from ...models import PentestRunAsset
        return [r[0] for r in db.query(PentestRunAsset.asset_id)
                .filter(PentestRunAsset.run_id == run_id,
                        PentestRunAsset.asset_id.isnot(None)).all()]
    return _run_escalation(slug, {"run_id": run_id}, _ids)


def escalate_assets(slug: str, asset_ids) -> Dict[str, Any]:
    """Escalate a SPECIFIC set of assets' findings now. Called when an external target
    is PROMOTED ad-hoc→managed, so its existing critical+internet-facing findings
    ticket immediately instead of waiting for the next scan. Same policy + idempotent
    push as the scan trigger; the managed-only filter means a still-ad-hoc id is a
    no-op (safe to call before the status flip is committed)."""
    ids = [int(a) for a in (asset_ids or [])]
    return _run_escalation(slug, {"asset_ids": ids}, lambda _db: ids)


@change_source("connector")
def _dispatch_sync(adapter, conn: IntegrationConnection, db: Session,
                   actor_user_id: Optional[int] = None) -> SyncResult:
    """Route to the right adapter call based on category."""
    cat = (conn.category or "").lower()

    if cat == "ticketing":
        result = _sync_ticketing(adapter, conn, db)
        _write_ticket_assets(adapter, conn, db, result)
        return result
    if cat in ("siem", "edr", "identity"):  # all SiemAdapter event feeds
        result = adapter.run_sync(since=conn.last_sync_at)
        _write_devices(getattr(adapter, "devices", None) or [], conn, db, result)
        _note_extra_reads(adapter, result)
        if cat == "identity":
            _count_unmatched_event_hosts(db, conn, result)
        return result
    if cat == "pentest":
        result = adapter.run_sync(since=conn.last_sync_at)
        _write_exploits(getattr(adapter, "exploits", None) or [], conn, db, result,
                        scope=getattr(adapter, "open_scope", None))
        if getattr(adapter, "read_notes", None):  # which optional reads were refused or cut short
            result.details["extra_reads"] = adapter.read_notes
        return result
    if cat == "collab":
        result = adapter.run_sync()
        meta = get_provider_meta(conn.integration_type)
        # room / desk devices, where the vendor lists them; none read while the provider keeps no asset fields
        if hasattr(adapter, "fetch_devices") and meta and meta.asset_fields:
            try:
                devices = adapter.fetch_devices(limit=SYNC_LIMITS["devices"])
                note_truncated(result, "devices", len(devices))
            except Exception as exc:  # noqa: BLE001 - a missing device scope must never fail the collab probe
                logger.warning("%s device list skipped: %s", conn.integration_type, exc)
                result.details["devices_error"] = str(exc)[:500]
            else:  # _write_devices counts a device with nothing to match it by
                _write_devices(devices, conn, db, result)
        _collab_extras(adapter, conn, db, result)
        return result
    if cat == "transcribe":
        return _sync_transcribe(adapter, conn, db)
    if cat == "cmdb":
        return _sync_cmdb(adapter, conn, db)
    if cat == "directory":
        return _sync_directory(adapter, conn, db, actor_user_id)
    # Unknown category — run the health probe equivalent.
    return adapter.run_sync() if hasattr(adapter, "run_sync") else SyncResult(success=False, errors=[f"Unknown category {cat}"])


# ─── Ticketing fan-out ──────────────────────────────────────────────

def _auto_cfg(conn: IntegrationConnection) -> Dict[str, Any]:
    """Auto-ticket settings. Platform env wins (the Help Desk engine is operator-
    managed, never customer-configured); per-connection config is the override."""
    cfg = conn.provider_config or {}
    env_on = (os.getenv("HELPDESK_AUTO_TICKET") or "").strip().lower()
    enabled = (env_on in ("1", "true", "yes")) if env_on else bool(cfg.get("auto_ticket", False))
    sevs_env = (os.getenv("HELPDESK_AUTO_SEVERITIES") or "").strip()
    sevs = ([s.strip().lower() for s in sevs_env.split(",") if s.strip()] if sevs_env
            else [str(s).lower() for s in (cfg.get("auto_severities") or ["critical"])])
    try:
        limit = int(os.getenv("HELPDESK_AUTO_LIMIT") or cfg.get("auto_limit", 25))
    except (TypeError, ValueError):
        limit = 25
    inet_env = (os.getenv("HELPDESK_AUTO_INTERNET_FACING") or "").strip().lower()
    require_internet = (inet_env in ("1", "true", "yes")) if inet_env else bool(cfg.get("auto_internet_facing", False))
    return {"enabled": enabled, "severities": sevs, "limit": max(1, limit),
            "require_internet_facing": require_internet}


def _ticketing_status_sync(conn: IntegrationConnection, db: Session) -> SyncResult:
    """Pull ticket statuses back and advance remediation plans (resolved-only)."""
    from ...services import itsm_service
    result = SyncResult(success=True)
    try:
        counts = itsm_service.sync_ticket_statuses(db, conn)
        db.commit()
        if isinstance(counts, dict):
            result.items_updated = int(counts.get("synced") or 0)
            result.details.update(counts)
    except Exception as exc:  # noqa: BLE001 — a status pull must never fail the run
        db.rollback()
        logger.exception("helpdesk status sync failed")
        result.errors.append(f"status sync: {exc}")
        result.success = False
    return result


def _sync_ticketing(adapter: TicketingAdapter, conn: IntegrationConnection, db: Session) -> SyncResult:
    """Auto-create tickets for qualifying findings, then pull statuses back.

    Routes every creation through `itsm_service.push_finding()` — the SAME path
    the manual "Create Help Desk ticket" button uses — so auto-created tickets
    land in `VulnTicketLink` (what the Help Desk actually reads), get a
    remediation plan, and are idempotent per (finding, connection).

    This replaces an earlier implementation that was broken in three ways: it
    wrote ticket ids into `Vulnerability.template_fields` (a store the Help Desk
    never reads, so auto-created tickets were invisible), it created no
    remediation plan, and its PolicyException branch raised AttributeError
    (`metadata_info` does not exist on that model) which failed the whole run.
    The exception branch is dropped — it never worked, and a policy exception is
    not a remediation task.

    Selection is SEVERITY-based, not CVSS-based: AI-pentest findings frequently
    carry a NULL cvss_score, so a CVSS threshold silently skipped most of them.
    Opt-in by design (`enabled` defaults False) so enabling it is a deliberate act.
    """
    from ...models import Vulnerability, VulnTicketLink
    from ...services import itsm_service

    cfg = _auto_cfg(conn)
    if not cfg["enabled"]:
        return _ticketing_status_sync(conn, db)

    OPEN_STATES = ("open", "in_progress", "reopened")
    linked = {
        l.vulnerability_id
        for l in db.query(VulnTicketLink).filter(
            VulnTicketLink.connection_id == conn.id,
            VulnTicketLink.resolved_at.is_(None),
        ).all()
    }
    candidates = (
        db.query(Vulnerability)
        .filter(
            Vulnerability.tenant_id == conn.tenant_id,
            Vulnerability.severity.in_(cfg["severities"]),
        )
        .order_by(Vulnerability.id.desc())
        .all()
    )
    # Policy filter: internet-facing only. A finding is internet-facing when any of
    # its linked assets is exposed — same definition the register KPI uses
    # (ITAsset.internet_facing OR is_internet_facing). Computed as one set query.
    if cfg.get("require_internet_facing") and candidates:
        from sqlalchemy import or_ as _or
        from ...models import VulnerabilityAssetLink, ITAsset
        cand_ids = [v.id for v in candidates]
        exposed_ids = {
            row[0] for row in db.query(VulnerabilityAssetLink.vulnerability_id)
            .join(ITAsset, ITAsset.id == VulnerabilityAssetLink.asset_id)
            .filter(
                VulnerabilityAssetLink.vulnerability_id.in_(cand_ids),
                _or(ITAsset.internet_facing.is_(True), ITAsset.is_internet_facing.is_(True)),
            ).all()
        }
        candidates = [v for v in candidates if v.id in exposed_ids]

    todo = [v for v in candidates
            if v.id not in linked and (v.status or "open") in OPEN_STATES][:cfg["limit"]]

    result = SyncResult(success=True)
    for v in todo:
        try:
            r = itsm_service.push_finding(db, v, conn, user_id=None)
            db.commit()
            if r.get("error"):
                result.errors.append(f"{v.vuln_id}: {r['error']}")
            else:
                result.items_pushed += 1
        except Exception as exc:  # noqa: BLE001 — one bad finding must not kill the run
            db.rollback()
            logger.exception("auto-ticket failed for vuln_id=%s", v.id)
            result.errors.append(f"{v.vuln_id}: {exc}")

    status = _ticketing_status_sync(conn, db)
    result.items_updated = status.items_updated
    result.details.update(status.details)
    result.errors.extend(status.errors)
    result.details["auto"] = {"severities": cfg["severities"], "limit": cfg["limit"],
                              "internet_facing_only": cfg.get("require_internet_facing", False),
                              "considered": len(todo)}
    result.success = not result.errors
    return result


# ─── Ticketing tool → assets (its asset module + the open tickets naming each asset) ─────────

_TICKETS_LISTED = 20       # open tickets listed per asset, newest first
_SUMMARY_KEYS = ("open_incidents", "open_changes", "highest_priority", "oldest_open_days", "last_ticket", "tickets",
                 "open_critical", "open_high", "overdue_tickets")
_SEVERITIES = ("critical", "high", "medium", "low")
# A ticket's whole record is kept per listed ticket, minus free text and the people on it (owner rule: no
# personal data on assets): a key path segment containing one of these, or equal to one of _TICKET_TEXT_KEYS.
_TICKET_PEOPLE_TEXT = ("description", "comment", "work_note", "worknote", "close_note", "worklog", "attachment",
                       "creator", "watch", "vote", "caller", "requester", "requested_for", "reportedby", "responder",
                       "assignee", "assigned", "technician", "operator", "user", "person", "resolution_note", "email", "phone",
                       "displayname", "accountid", "avatar", "customer", "agent", "login", "contact")
_TICKET_TEXT_KEYS = {"request", "action", "details", "text", "body", "notes", "environment", "html", "resolution"}


def _write_ticket_assets(adapter, conn: IntegrationConnection, db: Session, result: SyncResult) -> None:
    """The tool's own asset module lands like CMDB CIs (matched, else created); then each asset its open
    tickets name gets their summary (matched only: a ticket never creates an asset). Never fails the
    ticket sync: a failure is reported in result.errors."""
    meta = get_provider_meta(conn.integration_type)
    if not meta or not meta.asset_fields:
        return
    tickets = None
    try:
        tickets = adapter.fetch_asset_tickets(limit=SYNC_LIMITS["tickets"])
        note_truncated(result, "tickets", len(tickets or []))
    except Exception as exc:  # noqa: BLE001
        logger.warning("%s: open tickets per asset not read", conn.integration_type, exc_info=True)
        result.errors.append(f"asset tickets: {exc}")
    if getattr(adapter, "read_notes", None):  # which optional reports were read, cut short or refused
        result.details["extra_reads"] = adapter.read_notes
    before = _summarised_assets(db, conn, meta) if tickets is not None else {}  # read before the asset module rewrites them
    steps = [("assets", lambda: _write_tool_assets(_noted(result, "assets", adapter.fetch_assets(limit=SYNC_LIMITS["assets"])), conn, db, meta, result))]
    if tickets is not None:
        steps.append(("ticket summary", lambda: _write_ticket_summaries(adapter, tickets, before, conn, db, meta, result)))
    for what, step in steps:
        try:
            step()
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            logger.warning("%s: %s not written", conn.integration_type, what, exc_info=True)
            result.errors.append(f"{what}: {exc}")


def _write_tool_assets(items, conn: IntegrationConnection, db: Session, meta, result: SyncResult) -> None:
    if not items:
        return
    from ...services.connector_asset import upsert_reported_asset
    created = updated = 0
    for ci in items:
        try:
            with db.begin_nested():
                asset, is_new = upsert_reported_asset(
                    db, tenant_id=conn.tenant_id, meta=meta, connection_id=conn.id, record_id=ci.source_id,
                    identity={"serial_number": ci.serial_number, "mac_address": ci.mac_address, "fqdn": ci.fqdn,
                              "host_name": ci.host_name, "ip_address": ci.ip_address, "name": ci.name},
                    columns={"host_name": ci.host_name, "ip_address": ci.ip_address, "fqdn": ci.fqdn,
                             "primary_mac": ci.mac_address, "serial_number": ci.serial_number,
                             "manufacturer": ci.manufacturer, "model": ci.model, "os_version": ci.os_name},
                    raw=ci.raw or {}, partial=getattr(ci, "partial", False))
            if asset is not None:
                created += 1 if is_new else 0
                updated += 0 if is_new else 1
        except Exception as exc:  # noqa: BLE001 - one bad record must not lose the rest
            result.errors.append(f"asset {ci.source_id}: {exc}")
    db.commit()
    result.details["assets"] = {"fetched": len(items), "created": created, "updated": updated}


def _summarised_assets(db: Session, conn: IntegrationConnection, meta) -> Dict[int, Dict[str, Any]]:
    """{asset id: section data} of the assets already carrying this tool's ticket summary."""
    from ...models import ITAsset
    from ...services.connector_asset import section_key, section_present
    out: Dict[int, Dict[str, Any]] = {}
    for a in db.query(ITAsset).filter(ITAsset.tenant_id == conn.tenant_id, section_present(meta.provider)).all():
        data = ((a.platform_properties or {}).get(section_key(meta.provider)) or {}).get("data") or {}
        if "open_incidents" in data:
            out[a.id] = dict(data)
    return out


def _write_ticket_summaries(adapter, tickets, before, conn: IntegrationConnection, db: Session, meta,
                            result: SyncResult) -> None:
    """Group the open tickets by the CI they name, match each CI to an existing asset, write the summary.
    An asset that had one and now has nothing open is set to zero open (its last ticket date is kept)."""
    from types import SimpleNamespace
    from ...models import ITAsset
    groups: Dict[tuple, list] = {}
    for t in tickets:
        key = (t.serial_number or None, t.mac_address or None, (t.host_name or "").lower() or None,
               t.ip_address or None, (t.name or "").strip().lower() or None)
        if any(key):
            groups.setdefault(key, []).append(t)
    assets: Dict[int, Any] = {}
    per_asset: Dict[int, list] = {}
    missed = set()  # open tickets naming a CI that matches no asset: counted, never dropped silently
    for (serial, mac, host, ip, name), rows in groups.items():
        a = _match_ci_asset(db, conn.tenant_id, SimpleNamespace(
            serial_number=serial, mac_address=mac, fqdn=host if host and "." in host else None,
            host_name=host, ip_address=ip, name=name))
        if a is not None:
            assets[a.id] = a
            per_asset.setdefault(a.id, []).extend(rows)
        else:
            missed.update((t.kind, t.ticket_id) for t in rows)
    still_open = getattr(adapter, "open_ticket_ids", None)
    if still_open is not None:  # this sync viewed only part of the open tickets: the rest keep their listing
        fresh = {(t.kind, t.ticket_id) for t in tickets}
        for aid, old in before.items():
            # shortcut: only the _TICKETS_LISTED tickets an asset lists carry over, so its counts can run low until every ticket is viewed again
            kept = [_listed_ticket(x) for x in old.get("tickets") or [] if isinstance(x, dict)
                    and str(x.get("number")) in still_open and (x.get("kind") or "incident", str(x.get("number"))) not in fresh]
            if kept:
                assets[aid] = assets.get(aid) or db.get(ITAsset, aid)
                per_asset.setdefault(aid, []).extend(kept)
    for aid in before:
        if aid not in per_asset:
            assets[aid], per_asset[aid] = db.get(ITAsset, aid), []
    for aid, rows in per_asset.items():
        try:
            with db.begin_nested():
                _apply_ticket_summary(assets[aid], adapter, conn, meta, rows, before.get(aid) or {})
        except Exception as exc:  # noqa: BLE001 - one asset must not lose the rest
            result.errors.append(f"ticket summary for asset {aid}: {exc}")
    db.commit()
    result.details["asset_tickets"] = {"tickets": len(tickets), "matched": sum(1 for r in per_asset.values() if r)}
    if missed:
        result.details.setdefault("unmatched", {})["tickets"] = len(missed)


def _listed_ticket(x: Dict[str, Any]):
    """A ticket the asset's summary lists, back as an AssetTicket (its kept fields as the record)."""
    from .base import AssetTicket
    from ...services.connector_asset import _utc_naive as _naive
    return AssetTicket(ticket_id=str(x.get("number")), kind=x.get("kind") or "incident", priority=x.get("priority"),
                       state=x.get("state"), category=x.get("category"), title=x.get("title"),
                       opened_at=_naive(x.get("opened_at")), overdue=x.get("overdue"), raw=x.get("fields") or {})


def _ticket_severity(adapter, raw) -> Optional[str]:
    """The tool's priority value -> critical | high | medium | low, read through the adapter's own
    documented mapping (priority_defaults; the most severe wins a shared value), else the plain word."""
    value = str(raw or "").strip().lower()
    if not value:
        return None
    mapped = {str((adapter.priority_defaults or {}).get(s) or "").strip().lower(): s for s in reversed(_SEVERITIES)}
    mapped.pop("", None)
    return mapped.get(value) or (value if value in _SEVERITIES else None)


def _utc_naive(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def _ticket_fields(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Every field of the tool's ticket record (custom fields, SLA, linked CIs) as {dotted.path: value},
    without personal keys (flatten_record) and without free text or people (_TICKET_PEOPLE_TEXT)."""
    from ...services.connector_asset import flatten_record

    def keep(path: str) -> bool:
        segs = path.lower().split(".")
        return not any(s in _TICKET_TEXT_KEYS or any(w in s for w in _TICKET_PEOPLE_TEXT) for s in segs)
    return {k: v for k, v in flatten_record(raw or {}).items() if keep(k)}


def _ticket_summary(adapter, rows, old: Dict[str, Any]) -> Dict[str, Any]:
    """The per-asset record: counts, highest incident priority, ages and the open tickets themselves
    (each with `fields`, the tool's whole ticket record as _ticket_fields keeps it)."""
    from ...services.connector_asset import _iso
    rows = list({(t.kind, t.ticket_id): t for t in rows}.values())  # a ticket naming two CIs of one asset counts once
    rows.sort(key=lambda t: _utc_naive(t.opened_at) if t.opened_at else datetime.min, reverse=True)
    incidents = [t for t in rows if t.kind != "change"]
    sevs = [s for s in (_ticket_severity(adapter, t.priority) for t in incidents) if s]
    opened = [_utc_naive(t.opened_at) for t in rows if t.opened_at]
    now = datetime.utcnow()
    sla = {(t.kind, t.ticket_id): t.overdue if t.overdue is not None else _utc_naive(t.due_at) < now
           for t in rows if t.overdue is not None or t.due_at}
    out: Dict[str, Any] = {
        "open_incidents": len(incidents),
        "open_critical": sevs.count("critical") if sevs else None,
        "open_high": sevs.count("high") if sevs else None,
        "overdue_tickets": sum(sla.values()) if sla else None,  # None = the tool reports no SLA: not measured
        "highest_priority": min(sevs, key=_SEVERITIES.index) if sevs else None,
        "oldest_open_days": (now - min(opened)).days if opened else None,
        "last_ticket": _iso(max(opened)) if opened else old.get("last_ticket"),
        "tickets": [{k: v for k, v in {"number": t.ticket_id, "kind": t.kind, "priority": t.priority, "state": t.state,
                                       "category": t.category, "opened_at": _iso(t.opened_at), "title": t.title,
                                       "overdue": sla.get((t.kind, t.ticket_id)) or None,
                                       "fields": _ticket_fields(t.raw) if t.raw else None}.items()
                     if v not in (None, "", {})} for t in rows[:_TICKETS_LISTED]],
    }
    if "change" in adapter.asset_ticket_kinds:
        out["open_changes"] = len(rows) - len(incidents)
    return {k: v for k, v in out.items() if v not in (None, [])}


def _apply_ticket_summary(asset, adapter, conn: IntegrationConnection, meta, rows, old: Dict[str, Any]) -> None:
    """Write the summary into the tool's section: beside its asset-module fields when the asset has them."""
    from ...services.connector_asset import flatten_record, pick_fields, section_key, write_section
    summary = _ticket_summary(adapter, rows, old)
    # the card shows the ticket lines; their whole records go to all_fields only (the card cuts dicts to 20 keys)
    data = pick_fields(meta.asset_fields, {**summary, "tickets": [{k: v for k, v in t.items() if k != "fields"}
                                                                  for t in summary.get("tickets") or []]})
    sec = (asset.platform_properties or {}).get(section_key(meta.provider))
    if not isinstance(sec, dict):
        write_section(asset, provider=meta.provider, label=meta.label, category=meta.category, connection_id=conn.id,
                      record_id=next((t.ci_id for t in rows if t.ci_id), None), data=data, raw=summary)
        return

    def rest(d):  # the section minus the previous summary
        return {k: v for k, v in (d or {}).items() if k.split(".", 1)[0] not in _SUMMARY_KEYS}
    props = dict(asset.platform_properties)
    props[section_key(meta.provider)] = {**sec, "synced_at": datetime.now(timezone.utc).isoformat(),
                                         "data": {**rest(sec.get("data")), **data},
                                         "all_fields": {**rest(sec.get("all_fields")), **flatten_record(summary)}}
    asset.platform_properties = props


def skipped_reads(notes: Dict[str, Any]) -> List[str]:
    """One line per optional report the vendor refused or failed (providers/_device_reports.optional_report notes):
    refused ones (401/403) grouped as a missing permission, so the admin knows what to grant."""
    failed = {k: str(v) for k, v in (notes or {}).items() if str(v).startswith("not read")}
    denied = [k for k, v in failed.items() if re.search(r"\b(401|403)\b|forbidden|unauthori[sz]ed", v, re.I)]
    out = [f"Partly read: missing permission for {', '.join(denied)}"] if denied else []
    return out + [f"{k} {v}" for k, v in failed.items() if k not in denied]


def _note_skipped_reads(adapter, result: SyncResult) -> bool:
    """A sync whose optional reads failed is "partial", never "success": the reads and their notes are kept on the result."""
    notes = getattr(adapter, "read_notes", None) or {}
    if notes:
        result.details["reads"] = dict(notes)
    lines = skipped_reads(notes)
    result.errors[:0] = lines   # first, so they survive the 10-error cut in last_sync_stats
    return bool(lines)


def _count_unmatched(result: SyncResult, report: str, n: int) -> None:
    """Records a report could not link to any asset, shown on the sync history (never dropped silently)."""
    if n:
        result.details.setdefault("unmatched", {})[report] = n


def _collab_extras(adapter, conn: IntegrationConnection, db: Session, result: SyncResult) -> None:
    """What a collab vendor documents beside its devices: the workspace / tenant record and admin reports.
    The workspace lands only on an asset that already matches its host name (a vendor cloud tenant is never
    created as an asset); either way it is kept, flattened, on the sync history. Reports (audit / access /
    integration logs) describe the tenant, not one asset: kept on the sync history, the newest EVENTS_KEPT
    rows, all counted."""
    from ...services.connector_asset import flatten_record, upsert_reported_asset
    from .base import EVENTS_KEPT
    if hasattr(adapter, "fetch_workspace"):
        try:
            host, raw = adapter.fetch_workspace()
        except Exception as exc:  # noqa: BLE001 - the probe above stands
            logger.warning("%s workspace read skipped: %s", conn.integration_type, exc)
            result.details["workspace_error"] = str(exc)[:500]
        else:
            result.details["workspace"] = flatten_record(raw)
            meta, asset = get_provider_meta(conn.integration_type), None
            if host and raw and meta and meta.asset_fields:
                try:
                    with db.begin_nested():
                        asset, _ = upsert_reported_asset(db, tenant_id=conn.tenant_id, meta=meta, connection_id=conn.id,
                                                         record_id=host, identity={"fqdn": host, "name": host}, columns={},  # exact name only: never the short-name fallback
                                                         raw=raw, create=False)
                    db.commit()
                except Exception as exc:  # noqa: BLE001 - kept on the history above
                    db.rollback()
                    result.errors.append(f"workspace: {exc}")
            if asset is not None:
                result.details["workspace_asset_id"] = asset.id
            elif meta and meta.asset_fields:  # no fields kept = no link tried, so nothing is "unmatched"
                _count_unmatched(result, "workspace", 1)
    for name, rows in (getattr(adapter, "reports", None) or {}).items():
        result.details.setdefault("reports", {})[name] = {
            "count": len(rows), "rows": [flatten_record(r) for r in rows[:EVENTS_KEPT]]}
    if getattr(adapter, "read_notes", None):  # which optional reads were read, cut short or refused
        result.details["extra_reads"] = adapter.read_notes


# ─── Transcript fan-out ─────────────────────────────────────────────

def _sync_transcribe(adapter: TranscribeAdapter, conn: IntegrationConnection, db: Session) -> SyncResult:
    """Pull transcripts since the last sync and file each one as a completed
    committee meeting with draft minutes (see `_persist_transcripts`)."""
    try:
        transcripts = adapter.fetch_transcripts(since=conn.last_sync_at, limit=SYNC_LIMITS["transcripts"])
    except Exception as exc:  # noqa: BLE001
        logger.exception("Transcribe fetch_transcripts failed")
        return SyncResult(success=False, errors=[str(exc)])
    result = SyncResult(success=True, items_pulled=len(transcripts))
    note_truncated(result, "transcripts", len(transcripts))
    from ...services.connector_asset import flatten_record
    result.details["transcripts"] = [
        {"id": t.source_id, "title": t.title,
         "started_at": t.started_at.isoformat() if t.started_at else None,
         "duration": t.duration_minutes,
         **({"fields": flatten_record(t.raw)} if t.raw else {})}  # the vendor's metadata (no text, no people)
        for t in transcripts
    ]
    if getattr(adapter, "read_notes", None):
        result.details["extra_reads"] = adapter.read_notes
    if not (conn.provider_config or {}).get("committee_id"):  # nowhere to file them: counted, kept as stats only
        _count_unmatched(result, "transcripts", len(transcripts))
    try:
        result.details["minutes_created"] = _persist_transcripts(transcripts, conn, db)
    except Exception as exc:  # noqa: BLE001 — filing minutes must not lose the pull stats
        db.rollback()
        logger.exception("Failed to file transcripts as meeting minutes")
        result.errors.append(f"minutes: {exc}")
        result.success = False
    return result


def _minutes_markdown(t) -> str:
    parts = []
    if t.summary:
        parts.append(f"## Summary\n\n{t.summary}")
    if t.action_items:
        parts.append("## Action items\n\n" + "\n".join(f"- {a}" for a in t.action_items))
    if t.transcript_markdown:
        parts.append(f"## Transcript\n\n{t.transcript_markdown}")
    return "\n\n".join(parts)


def _persist_transcripts(transcripts, conn: IntegrationConnection, db: Session) -> int:
    """File pulled transcripts under the committee chosen in
    `provider_config['committee_id']`: one completed CommitteeMeeting + draft
    MeetingMinutes (summary, action items, transcript, attendees) per
    transcript. Idempotent on the provider's transcript id (hashed into
    `meeting_number`). No committee configured → transcripts stay as sync
    stats only. Returns the number of meetings created."""
    import hashlib
    from ...models import CommitteeMeeting, GovernanceCommittee, MeetingMinutes

    committee_id = (conn.provider_config or {}).get("committee_id")
    try:
        committee_id = int(committee_id)
    except (TypeError, ValueError):
        return 0
    committee = db.query(GovernanceCommittee).filter(
        GovernanceCommittee.id == committee_id,
        GovernanceCommittee.tenant_id == conn.tenant_id,
    ).first()
    if not committee:
        return 0

    created = 0
    for t in transcripts:
        key = "tx-" + hashlib.sha1(f"{conn.integration_type}:{t.source_id}".encode()).hexdigest()[:20]
        if db.query(CommitteeMeeting.id).filter(
            CommitteeMeeting.tenant_id == conn.tenant_id,
            CommitteeMeeting.committee_id == committee.id,
            CommitteeMeeting.meeting_number == key,
        ).first():
            continue
        started = t.started_at or datetime.utcnow()
        if started.tzinfo is not None:  # columns are naive UTC
            started = started.astimezone(timezone.utc).replace(tzinfo=None)
        meeting = CommitteeMeeting(
            tenant_id=conn.tenant_id, committee_id=committee.id, meeting_number=key,
            title=(t.title or "(Imported meeting)")[:500], scheduled_date=started,
            status="completed",
        )
        meeting.minutes = MeetingMinutes(
            tenant_id=conn.tenant_id, content=_minutes_markdown(t),
            attendees=list(t.attendees or []), status="draft",
        )
        db.add(meeting)
        created += 1
    db.commit()
    return created


# ─── CMDB fan-out (external CI import → assets) ──────────────────────

_PUSH_CAP = 500  # shortcut: per-sync push-back cap; raise when a client needs more


def _cfg_truthy(value) -> bool:
    """Config flags arrive as strings from the setup form; treat only
    affirmative values as on (so the string \"false\" is correctly off)."""
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _sync_cmdb(adapter, conn: IntegrationConnection, db: Session) -> SyncResult:
    """Pull configuration items and upsert them onto ITAssets, matching on
    serial / MAC / FQDN / hostname / IP / name. Never blanks an existing field;
    stamps provenance (source_system / last_seen_source). Optionally pushes
    assets back as CIs when provider_config['push_assets'] is set."""
    from ...models import ITAsset
    result = SyncResult(success=True)
    try:
        cis = adapter.cis = adapter.fetch_cis(since=conn.last_sync_at, limit=SYNC_LIMITS["cis"])  # kept for API discovery
        note_truncated(result, "cis", len(cis))
    except Exception as exc:  # noqa: BLE001
        logger.exception("cmdb fetch_cis failed")
        return SyncResult(success=False, errors=[str(exc)])

    try:
        from ...services.asset_criticality import recompute_for_asset
    except Exception:  # noqa: BLE001
        recompute_for_asset = None

    source = f"cmdb:{conn.integration_type}"
    created = updated = programs = 0
    vuln_batches = []
    from ...services.connector_asset import land_software
    for ci in cis:
        try:
            with db.begin_nested():
                asset = _match_ci_asset(db, conn.tenant_id, ci)
                is_new = asset is None
                if is_new:
                    asset = ITAsset(tenant_id=conn.tenant_id,
                                    name=ci.name or ci.host_name or ci.ip_address or ci.source_id or "CI")
                    db.add(asset)
                _apply_ci(asset, ci, conn.integration_type, source, connection_id=conn.id)
                db.flush()
                # the CMDB's installed-software report, only where no agent / other source holds the list
                programs += 1 if land_software(db, asset, getattr(ci, "software", None),
                                               getattr(ci, "software_scope", None), conn.integration_type) else 0
                if getattr(ci, "vulnerabilities", None) is not None:
                    vuln_batches.append((asset, ci.host_name or ci.ip_address or ci.name, ci.vulnerabilities,
                                         ci.vulnerabilities_complete))
                if is_new:
                    from ...services.connector_asset import _journal_created
                    _journal_created(db, asset, getattr(get_provider_meta(conn.integration_type), "label", conn.integration_type))
                if recompute_for_asset:
                    try:
                        recompute_for_asset(db, asset)
                    except Exception:  # noqa: BLE001
                        pass
            created += 1 if is_new else 0
            updated += 0 if is_new else 1
        except Exception as exc:  # noqa: BLE001 — one bad CI must not kill the sync
            result.errors.append(f"{ci.source_id or ci.name}: {exc}")
    db.commit()

    result.items_pulled = created
    result.items_updated = updated
    result.details["cmdb"] = {"fetched": len(cis), "created": created, "updated": updated,
                              **({"software_lists": programs} if programs else {})}
    if getattr(adapter, "read_notes", None):  # which optional reports were read, cut short or refused
        result.details["extra_reads"] = adapter.read_notes
    if getattr(adapter, "unmatched", None):   # report rows naming no CI of this import: counted, never dropped silently
        result.details["unmatched"] = adapter.unmatched
    if vuln_batches:  # after the commit: the register writer commits per host
        meta = get_provider_meta(conn.integration_type)
        try:
            from ...services.connector_asset import write_connector_vulns
            result.details["cmdb"]["vulnerabilities"] = write_connector_vulns(
                db, tenant_id=conn.tenant_id, provider=conn.integration_type,
                label=getattr(meta, "label", conn.integration_type), batches=[b[:3] for b in vuln_batches],
                complete=all(b[3] for b in vuln_batches))
        except Exception as exc:  # noqa: BLE001 - the CIs above stand
            db.rollback()
            logger.exception("%s: CVEs not written to the register", conn.integration_type)
            result.errors.append(f"vulnerabilities: {exc}")

    if _cfg_truthy((conn.provider_config or {}).get("push_assets")):
        try:
            result.details["push"] = _push_assets_as_cis(adapter, conn, db)
        except Exception as exc:  # noqa: BLE001
            logger.exception("cmdb push_assets failed")
            result.errors.append(f"push: {exc}")

    result.success = not result.errors
    return result


def _match_ci_asset(db: Session, tenant_id: int, ci):
    """Find the existing ITAsset a CI / EDR device / telemetry record refers to. Strongest key first:
    serial, MAC, FQDN, host name, IP, finally name. No fuzzy matching.

    * MAC compares without separators, so 00155D010203 = 00:15:5d:01:02:03 = 00-15-5D-01-02-03.
    * A full name also matches its short host name and the reverse (Defender reports
      "ws1.corp.local" for the host the agent stored as "ws1"), but only when exactly one asset
      has that short name, so "ws1" in two domains never picks the wrong one.
    * Several assets on one exact key (duplicate installs): the most recently seen one.
    * An IP shared by several assets (NAT, DHCP reuse, CDN) identifies none of them.
    * MAC, FQDN, host name and IP never pick a software child ("PostgreSQL 18 @ HOST" carries the
      host's name and address): those keys identify the host itself."""
    from sqlalchemy import func, or_
    from ...models import ITAsset
    q = db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id)
    hosts = q.filter(ITAsset.parent_asset_id.is_(None),
                     or_(ITAsset.asset_type.is_(None), ITAsset.asset_type != "application"))

    def newest(qq):
        return qq.order_by(ITAsset.last_seen_at.desc().nulls_last(), ITAsset.id.desc()).first()

    def only(qq):
        rows = qq.limit(2).all()
        return rows[0] if len(rows) == 1 else None

    if ci.serial_number:
        a = newest(q.filter(ITAsset.serial_number == ci.serial_number))
        if a:
            return a
    mac = _mac_key(ci.mac_address)
    if mac:
        col = func.lower(func.replace(func.replace(func.replace(ITAsset.primary_mac, ":", ""), "-", ""), ".", ""))
        a = newest(hosts.filter(col == mac))
        if a:
            return a
    if ci.fqdn:
        a = newest(hosts.filter(func.lower(ITAsset.fqdn) == ci.fqdn.lower()))
        if a:
            return a
    host = (ci.host_name or "").strip().lower()
    if host:
        a = newest(hosts.filter(func.lower(ITAsset.host_name) == host))
        if a:
            return a
        if not _looks_like_ip(host):
            short = host.split(".", 1)[0]
            if short != host:   # full name in, short name stored (duplicates of one name = one host),
                # unless that host already has a full name in another domain
                a = newest(hosts.filter(func.lower(ITAsset.host_name) == short,
                                    or_(ITAsset.fqdn.is_(None), ITAsset.fqdn == "", func.lower(ITAsset.fqdn) == host)))
            else:               # short name in, full name stored: only when every candidate has the same full name
                esc = short.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                cand = hosts.filter(func.lower(ITAsset.host_name).like(esc + ".%", escape="\\"))
                names = {n.lower() for (n,) in cand.with_entities(ITAsset.host_name).distinct().limit(2).all()}
                a = newest(cand) if len(names) == 1 else None
            if a:
                return a
    if ci.ip_address:
        a = only(hosts.filter(ITAsset.ip_address == ci.ip_address))
        if a:
            return a
    if ci.name:
        a = newest(q.filter(func.lower(ITAsset.name) == ci.name.lower()))
        if a:
            return a
    return None


def _mac_key(mac) -> str:
    """A MAC without separators, lower-case; '' when it is not a 12-hex-digit MAC."""
    import re
    m = re.sub(r"[^0-9a-f]", "", str(mac or "").lower())
    return m if len(m) == 12 and m != "000000000000" else ""


def _looks_like_ip(v: str) -> bool:
    import ipaddress
    try:
        ipaddress.ip_address(v)
        return True
    except ValueError:
        return False


def _apply_ci(asset, ci, integration_type: str, source: str, connection_id=None) -> None:
    """Copy CI fields onto the asset, in the shape the agent / agentless paths store them. A host the agent,
    a scan or another source filled keeps its values: the CMDB only fills what is empty, and only updates
    hosts it created itself (owner rule: same fields, same meaning, whichever path read the host).
    A CMDB record is a register entry, not proof the machine is on, so last seen is stamped only on create."""
    from ...services.connector_asset import _fill_os, fill_empty, same_shape
    own = getattr(asset, "id", None) is None or (getattr(asset, "origin_source", None) == "cmdb"
                                                  and getattr(asset, "source_system", None) == integration_type)
    cols = same_shape({"host_name": ci.host_name, "ip_address": ci.ip_address, "fqdn": ci.fqdn,
                       "primary_mac": ci.mac_address, "serial_number": ci.serial_number,
                       "manufacturer": ci.manufacturer, "model": ci.model, "location": ci.location,
                       "os_version": ci.os_name})
    if own:
        if cols.get("os_version") and cols["os_version"] != getattr(asset, "os_version", None):
            for col in ("os_family", "os_normalized", "os_build", "os_edition"):  # re-derived below from the new OS
                setattr(asset, col, None)
        for col, val in cols.items():
            if val not in (None, "") and hasattr(asset, col):
                setattr(asset, col, val)
    else:
        fill_empty(asset, cols)
    _fill_os(asset, {})
    if not getattr(asset, "asset_type", None):
        asset.asset_type = "infrastructure"
    fill_empty(asset, {"source_system": integration_type})
    if hasattr(asset, "last_seen_at") and getattr(asset, "last_seen_at", None) is None:
        asset.last_seen_at = datetime.utcnow()
        asset.last_seen_source = source
    if hasattr(asset, "origin_source") and not getattr(asset, "origin_source", None):
        asset.origin_source = "cmdb"
    # Remote CI id → platform_properties, so push-back + provenance stay idempotent.
    if hasattr(asset, "platform_properties"):
        props = dict(getattr(asset, "platform_properties", None) or {})
        cmdb = dict(props.get("cmdb") or {})
        cmdb[integration_type] = {"ci_id": ci.source_id, "ci_type": ci.ci_type, "status": ci.status,
                                  "owner": ci.owner, "criticality": ci.criticality, "environment": ci.environment}
        props["cmdb"] = cmdb
        asset.platform_properties = props
        # The connector's own card + registered fields (Risk Posture factors), beside the push-back marker above.
        meta = get_provider_meta(integration_type)
        if meta:
            from ...services.connector_asset import pick_fields, write_section
            data = {"ci_type": ci.ci_type, "status": ci.status, "owner": ci.owner, "criticality": ci.criticality,
                    "environment": ci.environment, "location": ci.location}
            data = {k: v for k, v in data.items() if v not in (None, "")}
            data.update(pick_fields(meta.asset_fields, ci.raw or {}))
            write_section(asset, provider=integration_type, label=meta.label, category=meta.category,
                          connection_id=connection_id, record_id=ci.source_id, data=data, raw=ci.raw,
                          partial=getattr(ci, "partial", False))


# ─── EDR / SIEM / identity device inventory → assets ─────────────────

def _write_devices(devices, conn: IntegrationConnection, db: Session, result: SyncResult) -> None:
    """Every device an EDR (or any feed with a device list) reports lands on its asset: matched by
    serial / MAC / FQDN / host name / IP, created when nothing matches. Columns are only filled when
    empty; the vendor's registered fields go to platform_properties.connector_<provider>."""
    if not devices:
        return
    meta = get_provider_meta(conn.integration_type)
    if not meta:
        return
    from ...services.connector_asset import land_host_reads, land_software, upsert_reported_asset, write_connector_vulns
    created = updated = programs = unidentified = 0
    vuln_batches = []
    for d in devices:
        try:
            with db.begin_nested():
                asset, is_new = upsert_reported_asset(
                    db, tenant_id=conn.tenant_id, meta=meta, connection_id=conn.id, record_id=d.device_id,
                    identity={"serial_number": d.serial_number, "mac_address": d.mac_address,
                              "host_name": d.host_name, "ip_address": d.ip_address, "name": d.host_name},
                    columns={"host_name": d.host_name, "ip_address": d.ip_address, "primary_mac": d.mac_address,
                             "serial_number": d.serial_number, "os_version": d.os_name},
                    raw=d.raw or {}, last_seen=d.last_seen,
                    extra={"agent_status": d.agent_status, "isolated": d.isolated}, partial=getattr(d, "partial", False))
                if asset is not None:
                    # a directory twin shares its identity connector's device read, so both are one writer
                    land_host_reads(asset, d.host_reads, conn.integration_type.removesuffix("_directory"))
                    programs += 1 if land_software(db, asset, d.software, getattr(d, "software_scope", None),
                                                   conn.integration_type) else 0
            unidentified += 1 if asset is None else 0
            if asset is not None:
                created += 1 if is_new else 0
                updated += 0 if is_new else 1
                if d.vulnerabilities is not None:
                    vuln_batches.append((asset, d.host_name or d.ip_address, d.vulnerabilities,
                                         d.vulnerabilities_complete))
        except Exception as exc:  # noqa: BLE001 - one bad device must not lose the rest
            result.errors.append(f"device {d.device_id}: {exc}")
    db.commit()
    result.details["assets"] = {"devices": len(devices), "created": created, "updated": updated,
                                **({"software_lists": programs} if programs else {})}
    if unidentified:  # no serial, MAC, host name or IP to match or name an asset by: counted, never dropped silently
        result.details.setdefault("unmatched", {})["devices without an identity"] = unidentified
    if vuln_batches:  # after the commit: the register writer commits per host
        try:
            result.details["assets"]["vulnerabilities"] = write_connector_vulns(
                db, tenant_id=conn.tenant_id, provider=meta.provider, label=meta.label,
                batches=[b[:3] for b in vuln_batches], complete=all(b[3] for b in vuln_batches))
        except Exception as exc:  # noqa: BLE001 - the devices above stand
            db.rollback()
            logger.exception("%s: CVEs not written to the register", conn.integration_type)
            result.errors.append(f"vulnerabilities: {exc}")


# ids remembered per asset so an overlapping re-sync never counts a confirmation twice (the read limit itself)
_EXPLOIT_IDS_KEEP = SYNC_LIMITS["exploits"]


def _write_exploits(confirms, conn: IntegrationConnection, db: Session, result: SyncResult,
                    scope: Optional[str] = None) -> None:
    """Confirmed exploits land on the asset they hit (matched only: a pentest target outside the
    inventory is not created). The severity counts are those of the findings still open (`_open_findings`):
    `scope` "all" = the adapter read every open finding, so one an asset still counts but the read lacks is
    closed; "target" = each target's rows are its whole open set; None = the read holds changes only.
    Each new confirmation is also a finding in the vulnerability register (source connector:<provider>,
    linked to that asset). Targets / findings that match no asset are counted in details["unmatched"]."""
    meta = get_provider_meta(conn.integration_type)
    if not meta or not (confirms or scope == "all"):
        return
    read = {c.source_id for c in confirms} if scope == "all" else None
    groups: Dict[tuple, list] = {}
    no_target = 0
    for c in confirms:
        if c.target_host or c.target_ip:
            groups.setdefault(((c.target_host or "").lower() or None, c.target_ip or None), []).append(c)
        else:
            no_target += 1
    matched = 0
    unmatched = {"targets": 0, "findings": no_target, "no_target": no_target}
    batches: list = []
    for (host, ip), rows in groups.items():
        try:
            with db.begin_nested():
                hit = _apply_exploits(db, conn, meta, host, ip, rows, batches, read=read, fresh=scope == "target")
            matched += hit
            if not hit:
                unmatched["targets"] += 1
                unmatched["findings"] += len(rows)
        except Exception as exc:  # noqa: BLE001 - one target must not lose the rest
            result.errors.append(f"exploit target {host or ip}: {exc}")
    if read is not None:
        _close_unread(db, conn, meta, read)
    db.commit()
    result.details["assets"] = {"targets": len(groups), "matched": matched}
    if unmatched["findings"]:
        result.details["unmatched"] = {"exploits": unmatched}
    if batches:  # after the commit: the register writer commits per host
        try:
            result.details["assets"]["vulnerabilities"] = _write_pentest_findings(db, conn, meta, batches)
        except Exception as exc:  # noqa: BLE001 - the asset sections above stand
            db.rollback()
            logger.exception("%s: findings not written to the register", conn.integration_type)
            result.errors.append(f"vulnerabilities: {exc}")


def _write_pentest_findings(db: Session, conn: IntegrationConnection, meta, batches) -> int:
    """The pentest findings -> the register. Never `complete`: a sync reads only new confirmations, so a
    finding missing from it is not fixed."""
    from ...services.connector_asset import write_connector_vulns
    return write_connector_vulns(db, tenant_id=conn.tenant_id, provider=meta.provider, label=meta.label,
                                 batches=batches, complete=False)


def _finding_rows(meta, confirms) -> List[Dict[str, Any]]:
    """Each confirmation as register rows (write_connector_vulns shape): one per CVE it names, else one keyed by
    the vendor's own finding id; title / description / remediation / CWE / CVSS / evidence from its `finding`.
    The vendor's own severity stands (its CVSS is kept as a column, not re-rated)."""
    out: List[Dict[str, Any]] = []
    for c in confirms:
        f = getattr(c, "finding", None) or {}
        cols = {"description": f.get("description"), "recommendation": f.get("recommendation"),
                "cwe_id": str(f["cwe"]).upper()[:50] if f.get("cwe") else None,
                "cvss_score": f.get("cvss"), "cvss_vector": str(f["cvss_vector"])[:255] if f.get("cvss_vector") else None,
                "affected_url": str(f["url"])[:500] if f.get("url") else None,
                "reproduction_steps": f.get("reproduction"), "kev_flag": True if f.get("kev") else None,
                "epss_score": f.get("epss")}
        title = f.get("title") or c.exploit_name or f"{meta.label} finding {c.source_id}"
        proof = f.get("evidence") or c.payload or ""
        evidence = f"{meta.label} confirmed finding {c.source_id}" + (f": {proof}" if proof else "")
        for cve in (c.cve_ids or [None]):
            out.append({"cve": cve or f"{meta.provider}:{c.source_id}", "title": str(title)[:500],
                        "severity": c.severity or "info", "evidence": evidence[:4000], "fields": cols,
                        "family": f"{meta.label} (pentest)"})
    return out


def _apply_exploits(db: Session, conn: IntegrationConnection, meta, host, ip, rows, batches=None, *,
                    read=None, fresh: bool = False) -> int:
    """Merge one target's confirmations into its asset's section; 1 when the target is an asset.
    `batches` collects (asset, host, register rows) of the new confirmations for the register writer;
    `read` / `fresh` as in _open_findings."""
    from types import SimpleNamespace
    from ...services.connector_asset import section_key, write_section
    asset = _match_ci_asset(db, conn.tenant_id, SimpleNamespace(
        serial_number=None, mac_address=None, fqdn=host if host and "." in host else None,
        host_name=host, ip_address=ip, name=host))
    if asset is None:
        return 0
    old = (asset.platform_properties or {}).get(section_key(meta.provider)) or {}
    seen = list(old.get("exploit_ids") or [])
    new = [c for c in rows if c.source_id not in seen]
    opened = _open_findings(old.get("open_findings"), rows, read, fresh)
    if not new and opened == old.get("open_findings"):
        return 1
    data = _exploit_summary(meta, old.get("data"), new, opened)
    latest = data.get("last_exploited")
    write_section(asset, provider=meta.provider, label=meta.label, category=meta.category,
                  connection_id=conn.id, record_id=new[-1].source_id if new else old.get("record_id"), data=data,
                  last_seen=latest,
                  extra={"exploit_ids": (seen + [c.source_id for c in new])[-_EXPLOIT_IDS_KEEP:],
                         "open_findings": opened})
    if not new:
        return 1
    try:
        with db.begin_nested():  # the finding mark-up must never lose the asset section above
            _mark_proven(db, conn, meta, asset, new)
    except Exception:  # noqa: BLE001
        logger.warning("%s: marking proven findings failed", meta.provider, exc_info=True)
    if batches is not None:
        batches.append((asset, host or ip or "", _finding_rows(meta, new)))
    return 1


_SEVERITIES_HIGH_FIRST = ("critical", "high", "medium", "low", "info")
FINDING_PREFIX = "finding."  # template paths into the newest confirmation's vendor record


def _open_findings(old, rows, read=None, fresh: bool = False) -> Dict[str, str]:
    """{finding id: severity} the tool reports open on the asset now: the earlier ones (minus those a full
    `read` of every open finding lacks; none when `fresh`, the rows being the target's whole open set),
    then this sync's rows."""
    kept = {} if fresh else {k: v for k, v in (old or {}).items() if read is None or k in read}
    out = {**kept, **{c.source_id: c.severity or "" for c in rows}}
    return dict(list(out.items())[-_EXPLOIT_IDS_KEEP:])


def _with_open_counts(data: Dict[str, Any], opened: Dict[str, str]) -> Dict[str, Any]:
    """The section data with the severity counts and highest severity of the findings still open. A tool
    that rates nothing (and never did) stays "not measured": no counts at all."""
    out = {k: v for k, v in (data or {}).items() if k != "highest_severity"}
    rated = [s for s in opened.values() if s in _SEVERITIES_HIGH_FIRST]
    if rated or any(f"{s}_count" in out for s in _SEVERITIES_HIGH_FIRST):
        out.update({f"{s}_count": rated.count(s) for s in _SEVERITIES_HIGH_FIRST})
        highest = next((s for s in _SEVERITIES_HIGH_FIRST if s in rated), None)
        if highest:
            out["highest_severity"] = highest
    return out


def _close_unread(db: Session, conn: IntegrationConnection, meta, read) -> None:
    """After a full read of the tool's open findings: an asset of this connection still counting a finding
    the read lacks (fixed, closed, or no longer reported) is recounted without it."""
    from ...models import ITAsset
    from ...services.connector_asset import section_key, section_present
    key = section_key(meta.provider)
    for asset in db.query(ITAsset).filter(ITAsset.tenant_id == conn.tenant_id, section_present(meta.provider)).all():
        sec = (asset.platform_properties or {}).get(key)
        if not isinstance(sec, dict) or sec.get("connection_id") not in (None, conn.id):
            continue
        opened = _open_findings(sec.get("open_findings"), (), read)
        if opened == sec.get("open_findings"):
            continue
        asset.platform_properties = {**asset.platform_properties, key: {
            **sec, "open_findings": opened, "data": _with_open_counts(sec.get("data"), opened),
            "synced_at": datetime.now(timezone.utc).isoformat()}}


def _exploit_summary(meta, kept: Optional[Dict[str, Any]], new, opened: Dict[str, str]) -> Dict[str, Any]:
    """The asset's pentest card: confirmations summed over every sync (count, CVEs, names), the severity
    counts and highest severity of the findings still open (`opened`), plus the template's `finding.*` fields
    read from the newest confirmation's vendor record."""
    from ...services.connector_asset import _iso, pick_fields
    data = dict(kept or {})
    latest = max([_iso(c.timestamp) for c in new if c.timestamp] + [data.get("last_exploited") or ""]) or None
    data.update({
        "exploit_count": int(data.get("exploit_count") or 0) + len(new),
        "last_exploited": latest,
        "cves": sorted({*(data.get("cves") or []), *(v for c in new for v in c.cve_ids or [])}),
        "exploits": list(dict.fromkeys([*(c.exploit_name for c in new if c.exploit_name),
                                        *(data.get("exploits") or [])])),
    })
    data = _with_open_counts(data, opened)
    vendor = [f for f in meta.asset_fields if f.path.startswith(FINDING_PREFIX)]
    newest = max(new, key=lambda c: _iso(c.timestamp) or "") if new else None
    if newest and (_iso(newest.timestamp) or "") >= ((kept or {}).get("last_exploited") or ""):  # an older one never wins
        for f in vendor:  # the newest finding's fields replace the previous one's
            data.pop(f.key, None)
        data.update(pick_fields(vendor, {FINDING_PREFIX[:-1]: newest.raw or {}}))
    return {k: v for k, v in data.items() if v is not None}


# A finding in one of these states is done with; an old confirmation must not reopen its priority.
_FINDING_CLOSED = ("resolved", "remediated", "verified", "closed", "accepted", "false_positive",
                   "auto_closed_decommissioned", "auto_closed_fixed")


def _mark_proven(db: Session, conn: IntegrationConnection, meta, asset, confirms) -> None:
    """Each CVE the tool confirmed -> the asset's open finding for it gets a confirmed exploit result
    (what the register's red "Exploited" tag reads) and its priority re-scored (proven floor)."""
    from sqlalchemy import func
    from ...models import PentestExploitResult, Vulnerability, VulnerabilityAssetLink
    from ..vuln_management.enrichment.enrichment_service import recompute_composite_priority
    by_cve = {cve.upper(): c for c in confirms for cve in (c.cve_ids or []) if cve}
    if not by_cve:
        return
    vulns = (db.query(Vulnerability)
             .join(VulnerabilityAssetLink, VulnerabilityAssetLink.vulnerability_id == Vulnerability.id)
             .filter(VulnerabilityAssetLink.asset_id == asset.id, Vulnerability.tenant_id == conn.tenant_id,
                     func.upper(Vulnerability.cve_id).in_(list(by_cve)),
                     func.coalesce(Vulnerability.status, "open").notin_(_FINDING_CLOSED))
             .all())
    for v in vulns:
        c = by_cve[v.cve_id.upper()]
        proof = f"{meta.label} confirmation {c.source_id}"
        exists = (db.query(PentestExploitResult.id)
                  .filter(PentestExploitResult.finding_id == str(v.id), PentestExploitResult.proof == proof).first())
        if not exists:
            at = c.timestamp.replace(tzinfo=None) if c.timestamp and c.timestamp.tzinfo else c.timestamp
            db.add(PentestExploitResult(
                tenant_id=conn.tenant_id, asset_id=asset.id, finding_id=str(v.id), cve_id=v.cve_id,
                title=c.exploit_name or v.title, severity=getattr(v, "severity", None), tool=meta.label[:60],
                status="executed", confirmed=True, cve_specific=True, proof=proof,
                outcome=f"Exploit confirmed on this asset by {meta.label} (external pentest).",
                target=(c.target_host or c.target_ip or "")[:255] or None, created_at=at))
            db.flush()
        recompute_composite_priority(v, db, proven=True)


def _push_assets_as_cis(adapter, conn: IntegrationConnection, db: Session) -> Dict[str, Any]:
    """Create CIs in the CMDB for assets not yet linked to one for this
    connection. Idempotent via the stored cmdb.<provider>.ci_id marker; capped."""
    from ...models import ITAsset
    pushed = failed = 0
    errors: List[str] = []
    assets = db.query(ITAsset).filter(ITAsset.tenant_id == conn.tenant_id).all()
    for a in assets:
        if pushed >= _PUSH_CAP:
            break
        marker = ((getattr(a, "platform_properties", None) or {}).get("cmdb") or {}).get(conn.integration_type)
        if marker and marker.get("ci_id"):
            continue  # already in the CMDB
        if not any(getattr(a, c, None) for c in ("host_name", "ip_address", "primary_mac", "serial_number", "fqdn")):
            continue  # no hardware identity (apps, software, cloud services) — not a CMDB hardware CI
        try:
            ci_id = adapter.push_ci(a)
            if not ci_id:
                # No id → no idempotency marker → it would be re-created every sync.
                raise RuntimeError("CMDB accepted the CI but returned no id; not marking as pushed")
            if hasattr(a, "platform_properties"):
                props = dict(getattr(a, "platform_properties", None) or {})
                cmdb = dict(props.get("cmdb") or {})
                cmdb[conn.integration_type] = {"ci_id": ci_id, "pushed": True}
                props["cmdb"] = cmdb
                a.platform_properties = props
                db.commit()
            pushed += 1
        except NotImplementedError:
            break  # pull-only connector
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            failed += 1
            if len(errors) < 5:
                errors.append(f"{a.name}: {exc}")
    return {"pushed": pushed, "failed": failed, "capped": pushed >= _PUSH_CAP, "errors": errors}


# ─── Directory (cloud IdP) user import ──────────────────────────────

def _sync_directory(adapter, conn: IntegrationConnection, db: Session,
                    actor_user_id: Optional[int] = None) -> SyncResult:
    """Apply the directory's people to this tenant's users with the rules every directory sync
    shares (directory_accounts.reconcile): match on (external_provider, external_id) or email,
    create enabled people with an unloginable password, follow email / name changes, deactivate
    linked people who are gone or disabled (never deleted; reactivated when enabled again), with
    the 20% safety stop. A read the adapter cut short never deactivates anyone for being missing."""
    from . import directory_accounts

    result = SyncResult(success=True)
    try:
        people = adapter.fetch_users(limit=SYNC_LIMITS["users"])
        note_truncated(result, "users", len(people))
    except Exception as exc:
        logger.exception("Directory fetch_users failed for connection %s", conn.id)
        result.success = False
        result.errors.append(str(exc))
        return result

    provider = getattr(adapter, "external_provider", "") or conn.integration_type
    result.items_pulled = len(people)
    outcome = directory_accounts.reconcile(
        db, provider,
        [{"external_id": p.external_id, "email": p.email, "display_name": p.display_name,
          "username": p.username, "active": p.active} for p in people],
        complete=not getattr(adapter, "truncated", False), actor_user_id=actor_user_id)
    directory_accounts.audit(db, getattr(conn, "tenant_id", None), actor_user_id,
                             f"Directory sync ({conn.integration_type})", outcome)
    db.commit()
    counts = outcome.counts
    result.items_updated = counts["created"] + counts["updated"]
    result.details["directory"] = counts
    if outcome.warnings:
        result.details["directory_warnings"] = outcome.warnings
    if hasattr(adapter, "fetch_devices"):  # a directory with a device / host inventory: those land on assets too
        try:
            devices = adapter.fetch_devices(limit=SYNC_LIMITS["devices"])
            note_truncated(result, "devices", len(devices))
        except Exception as exc:  # noqa: BLE001 - the people import above stands
            logger.warning("Directory device list failed for connection %s: %s", conn.id, exc)
            if getattr(adapter, "devices_optional", False):
                result.details["devices_error"] = str(exc)[:500]
            else:
                result.errors.append(f"devices: {exc}")
        else:
            _write_devices(devices, conn, db, result)
            _note_extra_reads(adapter, result)
    return result


def _count_unmatched_event_hosts(db: Session, conn: IntegrationConnection, result: SyncResult) -> None:
    """Sign-in events that name a device link to its asset through Risk Posture's matcher (telemetry.match_asset,
    by host name); count the ones whose host is in no asset, after this sync's devices were written."""
    try:
        from ..risk_posture.telemetry import match_asset
        hosts: Dict[str, int] = {}
        for e in result.details.get("events") or []:
            h = str((e or {}).get("host") or "").strip()
            if h:
                hosts[h] = hosts.get(h, 0) + 1
        missing = sum(n for h, n in hosts.items() if match_asset(db, conn.tenant_id, {"host": h}) is None)
    except Exception:  # noqa: BLE001 - a count on the history row never fails the sync
        logger.exception("sign-in host linkage count failed")
        return
    if missing:
        result.details.setdefault("unmatched", {})["sign-in events naming a host not in inventory"] = missing


def _note_extra_reads(adapter, result: SyncResult) -> None:
    """Which optional reports were read, cut short or refused (read_notes), and how many report rows named a
    device the device list did not return (unmatched), on the sync history row so the gap is visible."""
    if getattr(adapter, "read_notes", None):
        result.details["extra_reads"] = adapter.read_notes
    if getattr(adapter, "unmatched", None):
        result.details.setdefault("unmatched", {}).update(adapter.unmatched)
