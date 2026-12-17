"""Agentless at scale: one shared, size-limited set of workers per job kind (no PC-count cap), a PC never queued twice,
and the in-depth program read follows the agent's 6 h rule."""
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

from grc.services import agentless_jobs as jobs


def test_jobs_run_at_most_n_at_once_and_never_twice_per_pc(monkeypatch):
    monkeypatch.setenv("AGENTLESS_TESTKIND_WORKERS", "3")
    lock, now, peak, done = threading.Lock(), [0], [0], []

    def work(i):
        with lock:
            now[0] += 1
            peak[0] = max(peak[0], now[0])
        time.sleep(0.05)
        with lock:
            now[0] -= 1
            done.append(i)

    assert all(jobs.submit("testkind", i, work, i) for i in range(20))   # no cap on how many are queued
    assert jobs.submit("testkind", 5, work, 5) is False                  # PC 5 already queued
    for _ in range(200):
        if len(done) == 20:
            break
        time.sleep(0.05)
    assert sorted(done) == list(range(20)) and peak[0] <= 3
    assert jobs.busy("testkind", 5) is None and jobs.submit("testkind", 5, lambda: None)  # free again once done


def test_a_failing_job_frees_its_pc():
    jobs.submit("testkind2", 1, lambda: 1 / 0)
    for _ in range(100):
        if jobs.busy("testkind2", 1) is None:
            break
        time.sleep(0.02)
    assert jobs.busy("testkind2", 1) is None


def test_details_follow_the_agents_six_hours():
    from grc.modules.asset_discovery.services import deep_collect as dc
    fresh = (datetime.utcnow() - timedelta(hours=1)).isoformat() + "Z"
    old = (datetime.utcnow() - timedelta(hours=7)).isoformat() + "Z"
    assert dc._details_due(NS(software_details_json=None), False)                      # never read
    assert not dc._details_due(NS(software_details_json={"read_at": fresh}), False)    # read 1 h ago, nothing changed
    assert dc._details_due(NS(software_details_json={"read_at": fresh}), True)         # a program changed
    assert dc._details_due(NS(software_details_json={"read_at": old}), False)          # older than 6 h
    a = [{"name": "Git", "version": "2.1"}]
    assert dc._software_fingerprint(a) == dc._software_fingerprint([dict(a[0])])
    assert dc._software_fingerprint(a) != dc._software_fingerprint([{"name": "Git", "version": "2.2"}])


def test_a_known_pc_is_reread_with_its_own_login(monkeypatch):
    """The login that last read the PC wins over a broader one covering its address; an inactive or wrong-kind link
    falls back to the address rule (a wrong account first would fail and could lock a domain account)."""
    from types import SimpleNamespace as NS
    from grc.modules.asset_discovery.services import deep_collect as dc

    own = NS(id=38, tenant_id=1, kind="winrm", is_active=True)
    broad = NS(id=15, tenant_id=1, kind="winrm", is_active=True)
    db = NS(get=lambda _m, i: {38: own}.get(i))
    monkeypatch.setattr(dc, "select_credential", lambda *_a: broad)
    pc = NS(tenant_id=1, ip_address="192.168.1.3", credential_profile_id=38)

    assert dc.credential_for_asset(db, pc, "windows") is own
    assert dc.credential_for_asset(db, pc, "linux") is broad            # linked login is WinRM, PC read over SSH
    own.is_active = False
    assert dc.credential_for_asset(db, pc, "windows") is broad
    assert dc.credential_for_asset(db, NS(tenant_id=1, ip_address="10.0.0.1", credential_profile_id=None), "windows") is broad
    own.is_active, own.tenant_id = True, 2
    assert dc.credential_for_asset(db, pc, "windows") is broad          # never another tenant's login


def test_part2_keeps_what_others_saved_while_it_read(monkeypatch):
    """Part 2 holds no row lock during its remote reads, so a section another writer saved meanwhile must survive;
    the sections this read produced go on top."""
    from types import SimpleNamespace as NS
    from grc.modules.asset_discovery.services import deep_collect as dc

    saved = {"platform_properties": {"os": {"v": 1}, "tracked": {"by": "user"}}}

    class DB:
        def commit(self): pass
        def add(self, _o): pass
        def flush(self): pass
        def refresh(self, obj, attrs):
            obj.platform_properties = dict(saved["platform_properties"])

    asset = NS(ip_address="10.0.0.9", tenant_id=1, os_family="windows", detected_software_json=[],
               software_details_json={"read_at": "2999-01-01T00:00:00"}, platform_properties={"os": {"v": 1}})

    def apps(a, *_x):
        a.platform_properties = {**a.platform_properties, "software_facts": {"n": 3}}
        saved["platform_properties"]["tracked"] = {"by": "user", "at": "now"}   # someone else writes meanwhile
        return False

    monkeypatch.setattr(dc, "_ai_on", lambda *_a: False)
    monkeypatch.setattr(dc, "_read_apps", apps)
    monkeypatch.setattr(dc, "_read_deep", lambda *_a: {"os": {"v": 2}})
    monkeypatch.setattr(dc, "_fill_columns_from_deep", lambda *_a: None)
    for name in ("_start_ai_usage", "_start_ai_net", "_start_ai_keys"):
        monkeypatch.setattr(dc, name, lambda *_a: None)
    import grc.modules.compliance_plugins.services.security_classifier as sc
    monkeypatch.setattr(sc, "apply_posture", lambda *_a: None)

    dc.collect_host_rest(DB(), asset, "windows", {"creds": {}, "software_changed": False}, release=True)

    pp = asset.platform_properties
    assert pp["tracked"] == {"by": "user", "at": "now"}      # the other writer's section kept
    assert pp["software_facts"] == {"n": 3} and pp["os"] == {"v": 2}


def test_tracked_software_takes_its_publisher_as_vendor():
    """The host read's publisher becomes the tracked asset's vendor (agent and agentless both land here); a vendor
    someone already set is never replaced."""
    from types import SimpleNamespace as NS
    from grc.services.software_track import copy_facts_to_child

    facts = {"version": "2.56", "properties": {"summary": {"data": {"publisher": "The Git Development Community"}}}}
    child = NS(platform_properties={}, vendor=None)
    copy_facts_to_child(child, facts, "the credentialed scan")
    assert child.vendor == "The Git Development Community"
    assert child.platform_properties["summary"]["data"]["publisher"] == "The Git Development Community"

    kept = NS(platform_properties={}, vendor="postgresql")
    copy_facts_to_child(kept, facts, "the credentialed scan")
    assert kept.vendor == "postgresql"

    by_edition = NS(platform_properties={}, vendor=None)
    copy_facts_to_child(by_edition, {"edition": "Mozilla", "properties": {}}, "host_agent")
    assert by_edition.vendor == "Mozilla"
