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
    again = []
    monkeypatch.setattr(rc, "_queue_rematch", lambda db, tid, ids: again.append((tid, sorted(ids))))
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
    assert again == [(1, [286])]       # Chrome still looked up, never seen by this matcher: matched again; not the Linux box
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
    monkeypatch.setattr(rc, "_queue_rematch", lambda *a: None)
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


def test_only_programs_not_seen_by_this_matcher_are_matched_again():
    from datetime import timedelta
    assets = {286: ("windows", [CHROME, CRD]), 123: ("linux", [DEB])}
    old, new = rc._STARTED - timedelta(hours=15), rc._STARTED + timedelta(minutes=1)
    rows = [(1, "AIPT-REPO-286-grype-0001", "Google Chrome@120.0.6099.71", new),      # seen by this matcher
            (2, "AIPT-REPO-123-grype-0002", "firefox@120.0+build1-0ubuntu1", old)]    # distro list: never
    assert rc._judge(rows, assets) == ([], set())
    rows.append((3, "AIPT-REPO-286-grype-0003", "Google Chrome@120.0.6099.71", old))
    rows.append((4, "AIPT-REPO-286-grype-0004", "Chrome Remote Desktop@1.0", old))
    assert rc._judge(rows, assets) == ([4], {286})


def test_matching_again_uses_the_scan_matcher_one_asset_at_a_time(monkeypatch):
    from grc.modules.pentest import service
    monkeypatch.setattr(rc, "_REMATCHED", set())
    engine = create_engine("sqlite://")
    ITAsset.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    db.add_all([ITAsset(id=286, tenant_id=1, name="pc", asset_type="workstation", host_name="pc1"),
                ITAsset(id=287, tenant_id=1, name="pc2", asset_type="workstation", ip_address="10.0.0.7")])
    db.commit()
    calls = []

    def match(db_, tid, aid, target, write=True):
        calls.append((tid, aid, target, write))
        if aid == 286:
            raise RuntimeError("grype down")      # one failure does not stop the next asset
        return 0
    monkeypatch.setattr(service, "_software_cve_findings", match)
    rc._rematch(engine, [(1, 286), (1, 287), (2, 287), (1, 999)])   # wrong tenant / gone: skipped
    assert calls == [(1, 286, "pc1", False), (1, 287, "10.0.0.7", False)]   # close-only: write=False


def test_a_cve_naming_no_affected_version_is_not_proof():
    """grype's own answer (offline DB, Firefox 162.0.1 / Node.js 24.19.0): CVE-2007-2176 names every Firefox
    ("none (unknown)"), so it is dropped; a CVE with a version range is kept."""
    from grc.modules.pentest import sw_match

    def hit(cve, art, rng, cpe):
        return {"vulnerability": {"id": cve}, "artifact": {"name": art},
                "matchDetails": [{"type": "cpe-match", "found": {"versionConstraint": rng, "cpes": [cpe]}}]}
    doc = {"matches": [hit("CVE-2007-2176", "Mozilla Firefox", "none (unknown)", "cpe:2.3:a:mozilla:firefox:*:*:*:*:*:*:*:*"),
                       hit("CVE-2026-111497", "Node.js", ">= 23.0.0, < 24.22.1 (unknown)",
                           "cpe:2.3:a:nodejs:node.js:*:*:*:*:*:*:*:*")]}
    assert [m["vulnerability"]["id"] for m in sw_match.proven(doc, "windows")["matches"]] == ["CVE-2026-111497"]


def test_close_only_closes_the_dropped_cve_keeps_the_proven_and_inserts_nothing():
    """write=False re-judge: the asset's open software findings NOT in the current proven set close; the proven
    one stays open; no new row is written."""
    from grc.modules.pentest import service, sw_match
    engine = create_engine("sqlite://")
    for m in (ITAsset, Vulnerability):
        m.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    db.add(ITAsset(id=286, tenant_id=1, name="pc", asset_type="workstation", os_family="windows",
                   host_name="pc1", detected_software_json=[{"name": "Mozilla Firefox", "version": "162.0.1",
                                                             "publisher": "Mozilla"}]))
    db.add_all([_v(1, 286, "Mozilla Firefox@162.0.1"),    # still proven -> kept
                _v(2, 286, "Mozilla Firefox@162.0.1"),    # unbounded CVE, no longer proven -> closed
                _v(3, 286, "Mozilla Firefox@162.0.1", status="accepted")])  # a decision -> untouched
    db.commit()
    keep = db.get(Vulnerability, 1).vuln_id

    # grype+proven now proves only finding 1's vuln_id
    import types
    def fake_run(lane, argv, **kw):
        return {"stdout": '{"matches": []}', "rc": 0}
    monkey = {}
    orig_run = service._lane_container_run
    orig_parse_mod = __import__("grc.modules.pentest.repo_scan_tools", fromlist=["_parse_grype"])
    service._lane_container_run = fake_run
    orig_parse = orig_parse_mod._parse_grype
    orig_parse_mod._parse_grype = lambda *a, **k: [{"vid": keep}]
    orig_proven = sw_match.proven
    sw_match.proven = lambda doc, fam=None: {"matches": [{"x": 1}]}   # non-empty so we reach the parse
    try:
        before = db.query(Vulnerability).count()
        n = service._software_cve_findings(db, 1, 286, "pc1", write=False)
    finally:
        service._lane_container_run = orig_run
        orig_parse_mod._parse_grype = orig_parse
        sw_match.proven = orig_proven

    assert n == 1 and db.query(Vulnerability).count() == before      # inserted nothing
    assert db.get(Vulnerability, 1).status == "open"
    assert db.get(Vulnerability, 2).status == "auto_closed_fixed"
    assert db.get(Vulnerability, 2).closed_by == "MATCHER_RECHECK"
    assert db.get(Vulnerability, 3).status == "accepted"
