"""Run the installed-software CVE matcher (CPE + grype) once for every tracked software asset of a tenant that has no
agent of its own: assets tracked without a login before 9.1 never got it (e.g. WinRAR on prod). Same matcher, same
writes as the agent and scan paths; findings are deduplicated by the matcher.

usage: python scripts/software_cve_backfill.py --tenant <slug> [--dry-run]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(BACKEND / ".env")   # the grc package needs its settings at import time


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tenant", required=True, help="tenant slug (TENANT_DB_URL_TEMPLATE {slug})")
    ap.add_argument("--dry-run", action="store_true", help="list the assets; run nothing")
    args = ap.parse_args()
    from grc.db import open_tenant_session
    from grc.models import ITAsset
    from grc.modules.pentest import service as pt
    db = open_tenant_session(args.tenant)
    try:
        kids = (db.query(ITAsset).filter(ITAsset.parent_asset_id.isnot(None), ITAsset.asset_type == "application")
                .order_by(ITAsset.id).all())
        for a in kids:
            pp = a.platform_properties if isinstance(a.platform_properties, dict) else {}
            if pp.get("software_agent"):
                continue                     # agent-backed: its agent's report runs the matcher
            if args.dry_run:
                print(f"#{a.id} {a.name}")
                continue
            n = pt._software_cve_findings(db, a.tenant_id, a.id, a.host_name or a.ip_address or "")
            db.commit()
            print(f"#{a.id} {a.name}: {n} finding(s)")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
