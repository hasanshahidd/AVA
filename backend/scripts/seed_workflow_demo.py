"""Local demo data for testing CAIVA Workflows (safe to re-run; only touches 'DEMO' records).

Run from backend/:   .venv/Scripts/python scripts/seed_workflow_demo.py [tenant_slug]
Prints the ids of everything it created as JSON (the testing guide uses them).
"""
import json
import sys
from datetime import datetime, timedelta

from dotenv import load_dotenv

load_dotenv(".env")
sys.path.insert(0, ".")

from grc.db import open_tenant_session  # noqa: E402
from grc.models import (  # noqa: E402
    DiscoveryCampaign, DiscoveryObservation, DiscoveryRun, GRCUser, HDTicket, ITAsset, Tenant, Vulnerability,
)

slug = sys.argv[1] if len(sys.argv) > 1 else "example"
db = open_tenant_session(slug)
tid = db.query(Tenant).first().id
now = datetime.utcnow()
admin = db.query(GRCUser).filter(GRCUser.is_active.is_(True)).order_by(GRCUser.id).first()

second = db.query(GRCUser).filter(GRCUser.email == "requester@example.com").first()
if not second:
    second = GRCUser(username="demo-requester", email="requester@example.com", is_active=True)
    db.add(second)
second.display_name = "Demo Requester"
db.commit()


def asset(name, **kw):
    a = db.query(ITAsset).filter(ITAsset.tenant_id == tid, ITAsset.name == name).first()
    if not a:
        a = ITAsset(tenant_id=tid, name=name, **kw)
        db.add(a)
        db.commit()
    return a


web = asset("DEMO Web Server", asset_type="server", host_name="web-demo-01", ip_address="10.10.10.10",
            criticality="critical", internet_facing=True, owner_id=admin.id, status="active",
            os_normalized="ubuntu-22.04", last_seen_at=now - timedelta(days=45))
laptop = asset("DEMO Laptop (no owner)", asset_type="workstation", host_name="lt-demo-07", ip_address="10.10.20.7",
               criticality="medium", internet_facing=False, status="active", last_seen_at=now)
fw = asset("DEMO Firewall", asset_type="network", host_name="fw-demo-01", ip_address="10.10.0.1",
           criticality="high", internet_facing=True, owner_id=admin.id, status="active", last_seen_at=now)


def vuln(vid, **kw):
    v = db.query(Vulnerability).filter(Vulnerability.tenant_id == tid, Vulnerability.vuln_id == vid).first()
    if not v:
        v = Vulnerability(tenant_id=tid, vuln_id=vid, **kw)
        db.add(v)
        db.commit()
    return v


v1 = vuln("DEMO-V1", title="DEMO Log4Shell remote code execution", severity="critical", cvss_score=10.0,
          cve_id="CVE-2021-44228", affected_host="web-demo-01", status="open", kev_flag=True, epss_score=0.97,
          assigned_to=admin.id, due_date=now - timedelta(days=3))
v2 = vuln("DEMO-V2", title="DEMO Citrix Bleed session hijack", severity="high", cvss_score=9.4,
          cve_id="CVE-2023-4966", affected_host="fw-demo-01", status="open", kev_flag=False, epss_score=0.62,
          due_date=now + timedelta(days=2))
v3 = vuln("DEMO-V3", title="DEMO Outdated OpenSSH", severity="medium", cvss_score=5.3,
          cve_id="CVE-2023-38408", affected_host="lt-demo-07", status="open", epss_score=0.02)

from grc.modules.helpdesk_native import tickets as hd  # noqa: E402


def ticket(subject, **kw):
    t = db.query(HDTicket).filter(HDTicket.tenant_id == tid, HDTicket.subject == subject).first()
    if t:
        return t
    res = hd.create_ticket(db, tid, {"subject": subject, **kw}, raised_by=admin.email)
    return db.get(HDTicket, int(res["name"]))


inc = ticket("DEMO Email server down", description="Users cannot send mail.", process="incident",
             impact="High", urgency="High", assigned_agent=admin.email)
chg = ticket("DEMO Patch web server for Log4Shell", description="Upgrade log4j to 2.17.1.", process="change",
             change_type="normal", change_risk="medium")

camp = db.query(DiscoveryCampaign).filter(DiscoveryCampaign.tenant_id == tid).first()
if not camp:
    camp = DiscoveryCampaign(tenant_id=tid, name="DEMO campaign", is_active=True)
    db.add(camp)
    db.commit()
obs = db.query(DiscoveryObservation).filter(DiscoveryObservation.tenant_id == tid,
                                            DiscoveryObservation.ip_address == "10.10.99.99").first()
if not obs:
    run = DiscoveryRun(tenant_id=tid, campaign_id=camp.id, status="succeeded")
    db.add(run)
    db.commit()
    obs = DiscoveryObservation(tenant_id=tid, run_id=run.id, source="arp", observed_at=now, resolution="pending",
                               ip_address="10.10.99.99", host_name="unknown-printer", mac_address="00:11:22:33:44:55")
    db.add(obs)
    db.commit()

if "--request-exception" in sys.argv:
    # A real exception request by the second user on DEMO-V2 (fires 'Risk exception requested').
    import grc.modules.workflows  # noqa: F401  (installs the event hooks)
    from grc.services.vuln_exception import request_exception
    if (v2.exception_status or "none") in ("none", "denied", "expired", "revoked"):
        request_exception(vuln=v2, actor_id=second.id, justification="DEMO: compensating WAF rule in place",
                          expires_at=now + timedelta(days=90))
        db.commit()
        print("Exception requested on DEMO-V2 by Demo Requester", file=sys.stderr)
    else:
        print(f"DEMO-V2 exception is already '{v2.exception_status}'", file=sys.stderr)

out = {"admin_id": admin.id, "admin_email": admin.email, "requester_id": second.id,
       "asset_web": web.id, "asset_laptop": laptop.id, "asset_fw": fw.id,
       "vuln_kev": v1.id, "vuln_high": v2.id, "vuln_medium": v3.id,
       "ticket_incident": inc.id, "ticket_change": chg.id, "observation": obs.id, "campaign": camp.id}
print(json.dumps(out))
db.close()
