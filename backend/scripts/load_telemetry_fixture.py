"""LOCAL FIXTURE ONLY: connector telemetry for checking the Risk Posture telemetry dimension.

Calls no external service. Mock adapters subclass the real connector base classes, so each payload is
exactly what `SiemAdapter.run_sync()` / `PenTestAdapter.run_sync()` produce, and it is written through
the same models the real sync writes (IntegrationConnection + SyncHistory.sync_metadata).

Everything it writes is tagged and removable:
  * connections: name starts with "FIXTURE-H ", provider_config = {"fixture": "idash-h"}, is_active = False
    (inactive, so the hourly connector sync never picks them up)
  * sync runs:   sync_type = "fixture"
It never edits an asset.

    python scripts/load_telemetry_fixture.py --tenant ava            # load (replaces an earlier load)
    python scripts/load_telemetry_fixture.py --tenant ava --cmdb     # also a synced CMDB connection
    python scripts/load_telemetry_fixture.py --tenant ava --remove   # remove every fixture row
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))

from grc.db import open_tenant_session  # noqa: E402
from grc.models import IntegrationConnection, ITAsset, SyncHistory  # noqa: E402
from grc.modules.connectors.base import ExploitConfirmation, PenTestAdapter, SecurityEvent, SiemAdapter  # noqa: E402

TAG = "idash-h"
PREFIX = "FIXTURE-H "
NOW = datetime.utcnow()


class _Events(SiemAdapter):
    def __init__(self, events):
        super().__init__(console_url="", credentials={})
        self._events = events

    def test_connection(self):
        raise NotImplementedError("fixture adapter: never connects")

    def fetch_events(self, *, since=None, limit=500):
        return self._events


class _Exploits(PenTestAdapter):
    def __init__(self, exploits):
        super().__init__(console_url="", credentials={})
        self._exploits = exploits

    def test_connection(self):
        raise NotImplementedError("fixture adapter: never connects")

    def fetch_exploits(self, *, since=None, limit=500):
        return self._exploits


def _ev(i, sev, rule, host):
    return SecurityEvent(source_event_id=f"FX-{i}", timestamp=NOW, severity=sev, rule_name=rule, affected_host=host)


def fixture(win: str, web: str, ext: str, mail: str):
    """(category, provider, label, days since the sync, adapter). Hosts are real local assets."""
    return [
        ("edr", "crowdstrike", "CrowdStrike Falcon", 0, _Events([
            _ev("edr-1", "critical", "Credential dumping (LSASS access)", win),
            _ev("edr-2", "high", "Suspicious PowerShell download cradle", win),
        ])),
        ("siem", "splunk", "Splunk", 0, _Events([
            _ev("siem-1", "high", "SQL injection attempts against login", web),
            _ev("siem-2", "high", "Web shell upload attempt", web),
            _ev("siem-3", "medium", "Repeated 500 errors from one source", web),
            _ev("siem-4", "low", "Failed logons above baseline", win),
            _ev("siem-5", "medium", "Beaconing to a rare domain", "legacy-fs01"),   # no such asset: stays unmatched
        ])),
        # Okta / Entra do not store a host today (RISK-TELEMETRY.md gap 2); these two exist to show the STALE state.
        ("identity", "entra", "Microsoft Entra ID", 40, _Events([      # 40 days old: beyond the 14-day window = stale
            _ev("idp-1", "medium", "Risky sign-in: unfamiliar location", win),
            _ev("idp-2", "medium", "Risky sign-in: impossible travel", mail),
        ])),
        ("pentest", "metasploit", "Metasploit", 0, _Exploits([
            ExploitConfirmation(source_id="FX-pt-1", timestamp=NOW, cve_ids=[], target_host=ext, exploit_name="Confirmed: outdated TLS endpoint exploit"),
        ])),
    ]


def remove(db, tenant_id: int) -> int:
    conns = [c for c in db.query(IntegrationConnection).filter(
        IntegrationConnection.tenant_id == tenant_id, IntegrationConnection.connection_name.like(PREFIX + "%")).all()
        if (c.provider_config or {}).get("fixture") == TAG]
    for c in conns:
        db.query(SyncHistory).filter(SyncHistory.connection_id == c.id).delete(synchronize_session=False)
        db.delete(c)
    db.commit()
    return len(conns)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tenant", default="ava")
    ap.add_argument("--remove", action="store_true")
    ap.add_argument("--cmdb", action="store_true", help="also add a synced CMDB connection (every internal hardware asset then reads 'not in the CMDB')")
    ap.add_argument("--win", default="DESKTOP-CE3EFJB")
    ap.add_argument("--web", default="demo.testfire.net")
    ap.add_argument("--ext", default="www.liztek.ca")
    ap.add_argument("--mail", default="mail.liztek.ca")
    args = ap.parse_args()

    db = open_tenant_session(args.tenant)
    try:
        tenant_id = db.query(ITAsset.tenant_id).first()[0]
        print(f"removed {remove(db, tenant_id)} earlier fixture connection(s)")
        if args.remove:
            return
        for host in (args.win, args.web, args.ext, args.mail):
            hit = db.query(ITAsset.id, ITAsset.status).filter(ITAsset.tenant_id == tenant_id, ITAsset.host_name == host).all()
            print(f"  target {host}: asset(s) {[tuple(h) for h in hit] or 'NOT FOUND'}")
        plan = fixture(args.win, args.web, args.ext, args.mail)
        if args.cmdb:
            plan.append(("cmdb", "broadcom_cmdb", "Broadcom CMDB", 0, None))
        for category, provider, label, days, adapter in plan:
            when = NOW - timedelta(days=days)
            conn = IntegrationConnection(
                tenant_id=tenant_id, integration_type=provider, category=category, connection_name=f"{PREFIX}{label}",
                console_url="https://fixture.invalid", auth_method="api_key", provider_config={"fixture": TAG},
                is_active=False, status="connected", last_sync_at=when, last_sync_status="success",
            )
            db.add(conn)
            db.flush()
            if adapter is not None:
                result = adapter.run_sync()
                conn.last_sync_stats = {"pushed": 0, "pulled": result.items_pulled, "updated": 0, "closed": 0, "errors": []}
                db.add(SyncHistory(tenant_id=tenant_id, connection_id=conn.id, sync_type="fixture", started_at=when, completed_at=when,
                                   duration_ms=0, status="success", errors_count=0, sync_metadata=result.details))
                rows = next(iter(result.details.values()))
                print(f"loaded {category:9s} {provider:14s} conn #{conn.id} synced {when:%Y-%m-%d}: " + "; ".join(
                    f"{r.get('severity') or 'exploit'} '{r.get('rule') or r.get('exploit')}' on {r.get('host')}" for r in rows))
            else:
                print(f"loaded {category:9s} {provider:14s} conn #{conn.id} synced {when:%Y-%m-%d}: no records (connection only)")
        db.commit()
        print(f"\nremove with: python scripts/load_telemetry_fixture.py --tenant {args.tenant} --remove")
    finally:
        db.close()


if __name__ == "__main__":
    main()
