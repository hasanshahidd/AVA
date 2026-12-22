"""Old software matches the current matcher no longer makes are closed in the register-load pass; real matches,
programs no longer listed, other sources, other tenants and decided findings are left alone."""
import os

os.environ.setdefault("SESSION_SECRET", "test-sw-reconcile")

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import ITAsset, Vulnerability
from grc.modules.pentest import sw_reconcile as rc

CRD = {"name": "Chrome Remote Desktop", "version": "1.0", "publisher": "Google LLC"}
CHROME = {"name": "Google Chrome", "version": "120.0.6099.71", "publisher": "Google LLC"}
DEB = {"name": "firefox", "version": "120.0+build1-0ubuntu1", "publisher": "Ubuntu Developers", "source": "dpkg"}


def _v(id_, asset, comp, tenant=1, source="software:cpe", status="open", prefix="AIPT-REPO"):
    return Vulnerability(id=id_, tenant_id=tenant, vuln_id=f"{prefix}-{asset}-grype-{id_:04d}", title=f"t{id_}",
                         severity="high", source=source, status=status, affected_component=comp)


def test_only_matches_the_current_matcher_rejects_are_closed(monkeypatch):
    monkeypatch.setattr(rc, "_DONE", {})
    engine = create_engine("sqlite://")
    for m in (ITAsset, Vulnerability):
        m.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    db.add_all([
        ITAsset(id=286, tenant_id=1, name="pc", asset_type="workstation", os_family="windows",
                detected_software_json=[CRD, CHROME]),
        ITAsset(id=123, tenant_id=1, name="box", asset_type="server", os_family="linux", detected_software_json=[DEB]),
        ITAsset(id=9, tenant_id=2, name="other", asset_type="workstation", os_family="windows",
                detected_software_json=[CRD]),
        _v(1, 286, "Chrome Remote Desktop@1.0"),                      # wrong match: closed
        _v(2, 286, "Google Chrome@120.0.6099.71"),                    # still matched: kept
        _v(3, 286, "WinRAR 6.11@6.11"),                               # program gone: left to the next scan
        _v(4, 123, "firefox@120.0+build1-0ubuntu1"),                  # distro package: left to the next scan
        _v(5, 286, "Chrome Remote Desktop@1.0", status="accepted"),   # a decision: kept
        _v(6, 286, "Chrome Remote Desktop@1.0", source="agent:recon"),
        _v(7, 286, "Chrome Remote Desktop@1.0", prefix="AIPT-WIN"),
        _v(8, 9, "Chrome Remote Desktop@1.0", tenant=2),              # tenant not asked for
    ])
    db.commit()

    assert rc.close_stale_software_matches(db, [1], budget=2) == 1       # bounded: ids 1-2 looked at
    assert rc.close_stale_software_matches(db, [1], budget=2) == 0       # continues: 3-4
    assert rc.close_stale_software_matches(db, [1], budget=2) == 0 and rc._DONE[1] is None
    status = {v.id: v.status for v in db.query(Vulnerability).all()}
    assert status == {1: "auto_closed_fixed", 2: "open", 3: "open", 4: "open", 5: "accepted",
                      6: "open", 7: "open", 8: "open"}
    v = db.get(Vulnerability, 1)
    assert v.closed_by == "MATCHER_RECHECK" and v.closure_evidence["basis"] == "software_not_matched_any_more"
    assert v.closure_evidence["asset_id"] == 286 and v.closed_at is not None


def test_linux_package_lists_are_recognised():
    from grc.modules.pentest import sw_match
    assert sw_match.from_distro_list(DEB, "linux")
    assert sw_match.from_distro_list({"name": "nginx", "version": "1.26.3-3", "source": "agentless"}, "linux")
    assert not sw_match.from_distro_list(CHROME, "windows")


def test_one_load_goes_through_every_batch(monkeypatch):
    """The first 500 rows can all be kept (a Linux host's packages): the load must still reach the rows after them."""
    monkeypatch.setattr(rc, "_DONE", {})
    monkeypatch.setattr(rc, "BATCH", 2)
    engine = create_engine("sqlite://")
    for m in (ITAsset, Vulnerability):
        m.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    db.add_all([ITAsset(id=123, tenant_id=1, name="box", asset_type="server", os_family="linux",
                        detected_software_json=[DEB]),
                ITAsset(id=286, tenant_id=1, name="pc", asset_type="workstation", os_family="windows",
                        detected_software_json=[CRD])]
               + [_v(i, 123, "firefox@120.0+build1-0ubuntu1") for i in range(1, 6)]
               + [_v(i, 286, "Chrome Remote Desktop@1.0") for i in range(6, 9)])
    db.commit()

    assert rc.close_stale_software_matches(db, [1]) == 3 and rc._DONE[1] is None
    assert rc.close_stale_software_matches(db, [1]) == 0
