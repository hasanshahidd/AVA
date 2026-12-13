"""After an external (EASM) discovery run: each keyed source's CVEs -> the vulnerability register, and a
sync-history row on each source's connector saying what it read, what it could not and what did not match.

The resolver has already written every source's card on the asset each name resolved to (matched by the
name / IP identity tiers, created when nothing matched). Here the CVEs a source names on a resolved name's
services go to the register through the connectors' shared writer (source `connector:<provider>`, linked to
that asset; a CVE another source already holds open on the asset is skipped, so our own external scan and a
second EASM source never count it twice). A name left for review (ambiguous match) or ignored has no asset:
it is counted under `unmatched`, never dropped silently.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from grc.models import DiscoveryObservation, IntegrationConnection, ITAsset, SyncHistory

logger = logging.getLogger(__name__)


def record_easm_run(db: Session, run_id: int, tenant_id: int,
                    notes: Optional[Dict[str, List[str]]] = None,
                    cursors: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Dict[str, Any]]:
    """Per provider: {names, matched, unmatched, vulnerabilities, extra_reads}. `cursors` (per provider: where its
    per-name reads stopped) go on each source's history row so the next run continues there. Commits."""
    from grc.modules.connectors.registry import get_provider_meta
    from grc.services.connector_asset import write_connector_vulns
    notes = notes or {}
    stats: Dict[str, Dict[str, Any]] = {p: {"names": 0, "matched": 0, "unmatched": 0} for p in notes}
    batches: Dict[str, list] = {}
    partial: Dict[str, set] = {}  # per provider: assets a name of which this run did not fully read
    obs_rows = (db.query(DiscoveryObservation)
                .filter(DiscoveryObservation.run_id == run_id, DiscoveryObservation.source == "external").all())
    for obs in obs_rows:
        for provider, sec in ((obs.raw or {}).get("connectors") or {}).items():
            st = stats.setdefault(provider, {"names": 0, "matched": 0, "unmatched": 0})
            st["names"] += 1
            asset = db.get(ITAsset, obs.resolved_asset_id) if obs.resolved_asset_id else None
            if asset is None:
                st["unmatched"] += 1
                if sec.get("cves"):
                    st["unmatched_cves"] = st.get("unmatched_cves", 0) + len(sec["cves"])
                continue
            st["matched"] += 1
            if "cves" in sec:  # the source measured this name's services: its CVE list is the current truth
                batches.setdefault(provider, []).append((asset, obs.fqdn or obs.host_name, sec["cves"] or []))
            if sec.get("partial"):
                partial.setdefault(provider, set()).add(asset.id)
    for provider, rows in batches.items():
        meta = get_provider_meta(provider)
        if not meta:
            continue
        cut = any(n.startswith(("cut short", "failed", "not read", "truncated", "empty")) for n in notes.get(provider) or [])
        held = partial.get(provider) or set()
        try:  # an asset one of whose names waits for a later run: its CVEs are added, none is closed
            stats[provider]["vulnerabilities"] = sum(write_connector_vulns(
                db, tenant_id=tenant_id, provider=provider, label=meta.label, batches=part, complete=done)
                for part, done in (([r for r in rows if r[0].id not in held], not cut),
                                   ([r for r in rows if r[0].id in held], False)) if part)
        except Exception as exc:  # noqa: BLE001 - the asset cards stand
            db.rollback()
            logger.exception("easm: %s CVEs not written to the register", provider)
            stats[provider]["vulnerabilities_error"] = str(exc)[:300]
    _history(db, run_id, tenant_id, stats, notes, cursors)
    return stats


def _history(db: Session, run_id: int, tenant_id: int, stats: Dict[str, Dict[str, Any]],
             notes: Dict[str, List[str]], cursors: Optional[Dict[str, Dict[str, Any]]] = None) -> None:
    """One sync-history row per source connector for this run, so its reads are visible where its syncs are."""
    conns = dict(db.query(IntegrationConnection.integration_type, IntegrationConnection.id).filter(
        IntegrationConnection.tenant_id == tenant_id, IntegrationConnection.category == "easm_source",
        IntegrationConnection.is_active.is_(True)).all())
    now = datetime.utcnow()
    for provider, st in stats.items():
        if provider not in conns:
            continue
        failed = any(n.startswith("failed") for n in notes.get(provider) or [])
        details: Dict[str, Any] = {
            "discovery_run_id": run_id,
            "assets": {"names": st["names"], "matched": st["matched"], "unmatched": st["unmatched"]},
            "unmatched": {"names": st["unmatched"], **({"cves": st["unmatched_cves"]} if st.get("unmatched_cves") else {})},
        }
        if "vulnerabilities" in st:
            details["assets"]["vulnerabilities"] = st["vulnerabilities"]
        if notes.get(provider):
            details["extra_reads"] = notes[provider]
        if cursors is not None:  # where this source's per-name reads continue next run (sync_runner.last_cursors)
            details["cursors"] = dict(cursors.get(provider) or {})
        db.add(SyncHistory(tenant_id=tenant_id, connection_id=conns[provider], sync_type="discovery",
                           started_at=now, completed_at=now, duration_ms=0,
                           status="failed" if failed and not st["names"] else "completed",
                           assets_new=0, assets_updated=st["matched"], errors_count=int(failed),
                           error_details={"errors": [n for n in notes[provider] if n.startswith("failed")]}
                           if failed else None,
                           sync_metadata=details))
    db.commit()
