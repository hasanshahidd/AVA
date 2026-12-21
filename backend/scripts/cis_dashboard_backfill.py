"""Build the CIS dashboard tables (scan sessions, latest results, posture) from a tenant's existing run history.

    python scripts/cis_dashboard_backfill.py --slug <tenant-slug> [--asset 123]

Safe to re-run: every asset's derived rows are deleted and rebuilt from the immutable runs, one asset per commit.
Run rows are only read, never changed (history keeps scan_session_id NULL and is grouped by a 5-minute gap).
Opening the tenant DB runs the same additive schema step as the app (new tables, the run column, the index).
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--slug", required=True, help="tenant slug (its DB is grc_<slug>)")
    ap.add_argument("--asset", type=int, help="only this asset id")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    from sqlalchemy import text

    from grc.db import open_tenant_session
    from grc.modules.cis_dashboard.refresh import refresh_all, refresh_asset
    db = open_tenant_session(args.slug)
    t0 = time.monotonic()
    try:
        if args.asset:
            tid = db.execute(text("SELECT tenant_id FROM grc_it_assets WHERE id = :a"),
                             {"a": args.asset}).scalar()
            if tid is None:
                print(f"asset {args.asset} not found")
                return 1
            refresh_asset(db, tid, args.asset)
            db.commit()
            n = 1
        else:
            n = refresh_all(db)
    finally:
        db.close()
    print(f"CIS dashboard rows rebuilt for {n} asset(s) in {time.monotonic() - t0:.1f} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
