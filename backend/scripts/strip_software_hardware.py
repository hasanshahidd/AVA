"""Remove the host's hardware / network / security telemetry that earlier releases copied onto tracked software
assets (Track as asset). A software asset is not hardware: that data stays on the host, reached through the
"runs on" link. Only values equal to the host's own are removed, so anything set on the software itself stays.
Ownership and business fields are kept. Idempotent: a second run changes nothing.

Usage (from backend/):  python -m scripts.strip_software_hardware [--dry-run] [--tenant <slug>]
"""
import sys

from dotenv import load_dotenv
load_dotenv()

from grc.db import open_tenant_session
from grc.models import ITAsset, SessionLocal, Tenant
from grc.services.software_track import strip_host_hardware

dry = "--dry-run" in sys.argv
only = sys.argv[sys.argv.index("--tenant") + 1] if "--tenant" in sys.argv else None

master = SessionLocal()
try:
    slugs = [t.slug for t in master.query(Tenant).all() if getattr(t, "slug", None) and (only is None or t.slug == only)]
finally:
    master.close()

for slug in slugs:
    db = open_tenant_session(slug)
    try:
        changed = 0
        children = db.query(ITAsset).filter(ITAsset.parent_asset_id.isnot(None), ITAsset.asset_type == "application").all()
        for child in children:
            host = db.get(ITAsset, child.parent_asset_id)
            gone = strip_host_hardware(child, host)
            if gone:
                changed += 1
                print(f"  {slug} #{child.id} {child.name}: removed {', '.join(gone)}")
        if dry:
            db.rollback()
        else:
            db.commit()
        print(f"{slug}: {changed} software asset(s) {'would change' if dry else 'updated'}")
    finally:
        db.close()
