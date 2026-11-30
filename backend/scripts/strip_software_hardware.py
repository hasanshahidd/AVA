"""Software assets (Track as asset), two fixes for records made by earlier releases. Idempotent: a second run
changes nothing.

1. Remove the host's hardware / network / security telemetry that earlier releases copied onto tracked software
   assets. A software asset is not hardware: that data stays on the host, reached through the "runs on" link. Only
   values equal to the host's own are removed, so anything set on the software itself stays. Ownership and
   business fields are kept.
2. Bind each software login to the software asset it was created for (credentials_extra_json["asset_id"]).
   Earlier releases linked a database login to its software only through the HOST's name, so the CIS connection
   matcher could serve, say, PostgreSQL's login to Chrome on the same host. The owner is found from the software
   agent's asset, the asset whose setup recorded the connection, or the only software of that engine on that host
   (services/software_track.login_owner). A login whose owner cannot be told is left unbound and listed: the
   matcher still never serves an unbound database login to a software asset.

Usage (from backend/):  python -m scripts.strip_software_hardware [--dry-run] [--tenant <slug>]
"""
import sys

from dotenv import load_dotenv
load_dotenv()

from grc.db import open_tenant_session
from grc.models import ComplianceAgent, IntegrationConnection, ITAsset, SessionLocal, Tenant
from grc.modules.compliance_plugins.services.connection_matcher import OS_LOGIN_TYPES, bound_asset_id
from grc.services.software_track import bind_login, login_owner, strip_host_hardware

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
        children = db.query(ITAsset).filter(ITAsset.parent_asset_id.isnot(None), ITAsset.asset_type == "application").all()
        stripped = 0
        for child in children:
            gone = strip_host_hardware(child, db.get(ITAsset, child.parent_asset_id))
            if gone:
                stripped += 1
                print(f"  {slug} #{child.id} {child.name}: removed {', '.join(gone)}")
        bound, unsure = 0, 0
        hosts = {(c.host_name or "").strip().lower() for c in children} | {(c.ip_address or "").strip().lower() for c in children}
        hosts.discard("")
        for conn in db.query(IntegrationConnection).filter(IntegrationConnection.tenant_id.isnot(None)).all():
            if conn.integration_type in OS_LOGIN_TYPES or bound_asset_id(conn) is not None:
                continue
            agent_asset = None
            if conn.assigned_collector_agent_id:
                agent = db.get(ComplianceAgent, conn.assigned_collector_agent_id)
                agent_asset = agent.asset_id if agent is not None else None
            elif (conn.console_url or "").strip().lower() not in hosts:
                continue                        # not on a host with tracked software: not a software login
            owner = login_owner(conn, children, agent_asset)
            if owner is None:
                if agent_asset is not None or (conn.console_url or "").strip().lower() in hosts:
                    unsure += 1
                    print(f"  {slug} connection #{conn.id} '{conn.connection_name}' ({conn.integration_type}) on "
                          f"{conn.console_url}: owner not certain, left unbound (never served to other software)")
                continue
            if bind_login(conn, owner):
                bound += 1
                print(f"  {slug} connection #{conn.id} '{conn.connection_name}' -> software asset #{owner.id} {owner.name}")
        if dry:
            db.rollback()
        else:
            db.commit()
        verb = "would change" if dry else "updated"
        print(f"{slug}: {stripped} software asset(s) {verb}; {bound} login(s) bound{'' if not dry else ' (dry run)'}; {unsure} left unbound")
    finally:
        db.close()
