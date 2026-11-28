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
import os
from datetime import datetime, timezone
from typing import Any, Dict, List

from sqlalchemy.orm import Session

from ...models import IntegrationConnection, SyncHistory
from ...services.connector_credentials import (
    decrypt_credentials,
    encrypt_credentials,
)
from .base import (
    CollabAdapter,
    PenTestAdapter,
    SiemAdapter,
    SyncResult,
    TicketingAdapter,
    TranscribeAdapter,
)
from .registry import build_adapter

logger = logging.getLogger(__name__)


def run_inline_sync(conn: IntegrationConnection, db: Session) -> Dict[str, Any]:
    """Entry point shared with the Celery task. Returns a serialisable dict."""
    started = datetime.utcnow()
    history = SyncHistory(
        tenant_id=conn.tenant_id,
        connection_id=conn.id,
        sync_type="manual",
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

        result = _dispatch_sync(adapter, conn, db)

        # Adapter may have refreshed OAuth tokens during the sync — persist.
        if adapter.oauth_tokens and adapter.oauth_tokens != tokens:
            conn.oauth_tokens = encrypt_credentials(adapter.oauth_tokens)

        conn.last_sync_at = datetime.utcnow()
        conn.last_sync_status = "success" if result.success else (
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
def _dispatch_sync(adapter, conn: IntegrationConnection, db: Session) -> SyncResult:
    """Route to the right adapter call based on category."""
    cat = (conn.category or "").lower()

    if cat == "ticketing":
        return _sync_ticketing(adapter, conn, db)
    if cat in ("siem", "edr", "identity"):  # all SiemAdapter event feeds
        return adapter.run_sync(since=conn.last_sync_at)
    if cat == "pentest":
        return adapter.run_sync(since=conn.last_sync_at)
    if cat == "collab":
        return adapter.run_sync()
    if cat == "transcribe":
        return _sync_transcribe(adapter, conn, db)
    if cat == "cmdb":
        return _sync_cmdb(adapter, conn, db)
    if cat == "directory":
        return _sync_directory(adapter, conn, db)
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


# ─── Transcript fan-out ─────────────────────────────────────────────

def _sync_transcribe(adapter: TranscribeAdapter, conn: IntegrationConnection, db: Session) -> SyncResult:
    """Pull transcripts since the last sync and file each one as a completed
    committee meeting with draft minutes (see `_persist_transcripts`)."""
    try:
        transcripts = adapter.fetch_transcripts(since=conn.last_sync_at)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Transcribe fetch_transcripts failed")
        return SyncResult(success=False, errors=[str(exc)])
    result = SyncResult(success=True, items_pulled=len(transcripts))
    result.details["transcripts"] = [
        {"id": t.source_id, "title": t.title,
         "started_at": t.started_at.isoformat() if t.started_at else None,
         "duration": t.duration_minutes}
        for t in transcripts
    ]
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
        cis = adapter.fetch_cis(since=conn.last_sync_at)
    except Exception as exc:  # noqa: BLE001
        logger.exception("cmdb fetch_cis failed")
        return SyncResult(success=False, errors=[str(exc)])

    try:
        from ...services.asset_criticality import recompute_for_asset
    except Exception:  # noqa: BLE001
        recompute_for_asset = None

    source = f"cmdb:{conn.integration_type}"
    created = updated = 0
    for ci in cis:
        try:
            with db.begin_nested():
                asset = _match_ci_asset(db, conn.tenant_id, ci)
                is_new = asset is None
                if is_new:
                    asset = ITAsset(tenant_id=conn.tenant_id,
                                    name=ci.name or ci.host_name or ci.ip_address or ci.source_id or "CI")
                    db.add(asset)
                _apply_ci(asset, ci, conn.integration_type, source)
                db.flush()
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
    result.details["cmdb"] = {"fetched": len(cis), "created": created, "updated": updated}

    if _cfg_truthy((conn.provider_config or {}).get("push_assets")):
        try:
            result.details["push"] = _push_assets_as_cis(adapter, conn, db)
        except Exception as exc:  # noqa: BLE001
            logger.exception("cmdb push_assets failed")
            result.errors.append(f"push: {exc}")

    result.success = not result.errors
    return result


def _match_ci_asset(db: Session, tenant_id: int, ci):
    """Find the existing ITAsset a CI refers to. Strongest key first: serial,
    then MAC, FQDN, hostname, IP, finally case-insensitive name."""
    from sqlalchemy import func
    from ...models import ITAsset
    q = db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id)
    if ci.serial_number:
        a = q.filter(ITAsset.serial_number == ci.serial_number).first()
        if a:
            return a
    if ci.mac_address:
        a = q.filter(func.lower(ITAsset.primary_mac) == ci.mac_address.lower()).first()
        if a:
            return a
    if ci.fqdn:
        a = q.filter(func.lower(ITAsset.fqdn) == ci.fqdn.lower()).first()
        if a:
            return a
    if ci.host_name:
        a = q.filter(func.lower(ITAsset.host_name) == ci.host_name.lower()).first()
        if a:
            return a
    if ci.ip_address:
        a = q.filter(ITAsset.ip_address == ci.ip_address).first()
        if a:
            return a
    if ci.name:
        a = q.filter(func.lower(ITAsset.name) == ci.name.lower()).first()
        if a:
            return a
    return None


def _apply_ci(asset, ci, integration_type: str, source: str) -> None:
    """Copy CI fields onto the asset. Only sets a column when the CI actually
    provides a value (never blanks an existing field). Sets required asset_type
    on create and stamps provenance + the remote CI id."""
    def put(col, val):
        if val not in (None, "") and hasattr(asset, col):
            setattr(asset, col, val)

    put("host_name", ci.host_name)
    put("ip_address", ci.ip_address)
    put("fqdn", ci.fqdn)
    put("primary_mac", ci.mac_address)
    put("serial_number", ci.serial_number)
    put("manufacturer", ci.manufacturer)
    put("model", ci.model)
    put("location", ci.location)
    put("os_version", ci.os_name)
    if not getattr(asset, "asset_type", None):
        asset.asset_type = "infrastructure"
    put("source_system", integration_type)
    put("last_seen_source", source)
    if hasattr(asset, "last_seen_at"):
        asset.last_seen_at = datetime.utcnow()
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

def _sync_directory(adapter, conn: IntegrationConnection, db: Session) -> SyncResult:
    """Upsert the directory's people into this tenant's users, with the same rules
    as the on-prem LDAP import (sso_router.sync_ldap_users): match on
    (external_provider, external_id) or email; fill the link + display name on a
    match; create new people with an unloginable password; never delete or
    deactivate. Disabled/suspended people are not created. Each insert runs in a
    savepoint so one username/email clash skips that person, not the run."""
    import secrets

    import bcrypt
    from sqlalchemy import or_
    from sqlalchemy.exc import IntegrityError
    from ...models import GRCUser

    result = SyncResult(success=True)
    try:
        people = adapter.fetch_users()
    except Exception as exc:
        logger.exception("Directory fetch_users failed for connection %s", conn.id)
        result.success = False
        result.errors.append(str(exc))
        return result

    provider = getattr(adapter, "external_provider", "") or conn.integration_type
    result.items_pulled = len(people)
    created = updated = skipped = 0
    for person in people:
        email = (person.email or "").strip().lower()
        if "@" not in email or not person.external_id:
            skipped += 1
            continue
        existing = db.query(GRCUser).filter(or_(
            (GRCUser.external_provider == provider) & (GRCUser.external_id == person.external_id),
            GRCUser.email == email,
        )).first()
        if existing:
            if not existing.external_id:
                existing.external_provider, existing.external_id = provider, person.external_id
            if person.display_name:
                existing.display_name = person.display_name
            updated += 1
            continue
        if not person.active:
            skipped += 1
            continue
        try:
            with db.begin_nested():
                # Hash of a random secret nobody holds = unloginable. Low bcrypt cost on
                # purpose: there is no password to protect, and 10k imports at cost 12
                # would take most of an hour.
                unloginable = bcrypt.hashpw(secrets.token_urlsafe(32).encode(), bcrypt.gensalt(rounds=4)).decode()
                db.add(GRCUser(username=email[:100], email=email, password_hash=unloginable,
                               display_name=person.display_name or email, is_active=True,
                               external_provider=provider, external_id=person.external_id[:128]))
            created += 1
        except IntegrityError:
            skipped += 1
    db.commit()
    result.items_updated = created + updated
    result.details["directory"] = {"created": created, "updated": updated, "skipped": skipped}
    return result
