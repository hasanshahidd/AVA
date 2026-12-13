"""EASM per-name reads at scale: each source reads a time-bounded share of its names per run and the next run
continues from a cursor kept on the source's sync history; names not read this run keep their card and their CVEs
are not closed; the vendor reads run with no DB transaction open."""
import os

os.environ.setdefault("SESSION_SECRET", "test-connector-scale-easm")

from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import DiscoveryObservation, IntegrationConnection, ITAsset, SyncHistory
from grc.modules.asset_discovery.services import easm_sync, executor, resolver
from grc.modules.asset_discovery.services import external_collect as ec
from grc.services import connector_asset


def _st_fake(monkeypatch, calls):
    def call(vendor, method, url, **kw):
        path = url.split("/v1", 1)[-1]
        calls.append(path)
        if path == "/domain/bank.com/subdomains":
            return {"subdomains": ["a", "b"]}
        if path.endswith(("/tags", "/ssl")):
            return {}
        return {"current_dns": {"a": {"values": [{"ip": "203.0.113.1"}]}}}
    monkeypatch.setattr(ec, "_vendor_call", call)


def test_per_name_reads_stop_at_the_budget_note_it_and_continue_next_run(monkeypatch):
    calls, cursor, notes = [], {}, []
    _st_fake(monkeypatch, calls)
    monkeypatch.setattr(ec, "_NAME_SECONDS", 0)          # the budget: one name a run
    recs = ec.fetch_securitytrails("bank.com", "k", notes=notes, cursor=cursor)
    assert [c for c in calls if c.startswith("/domain/") and c.count("/") == 2] == ["/domain/a.bank.com"]
    assert notes == ["partial: bank.com name details: read 1 of 3 this run; the rest follow next run"]
    assert cursor == {"bank.com name details": "a.bank.com"}
    assert sorted(r["name"] for r in recs if r.get("partial")) == ["b.bank.com", "bank.com"]
    calls.clear()
    ec.fetch_securitytrails("bank.com", "k", notes=[], cursor=cursor)
    assert [c for c in calls if c.startswith("/domain/") and c.count("/") == 2] == ["/domain/b.bank.com"]


def test_collect_domain_hands_each_source_its_cursor(monkeypatch):
    _st_fake(monkeypatch, [])
    monkeypatch.setattr(ec, "fetch_crtsh", lambda domain, **kw: [])
    monkeypatch.setattr(ec, "_NAME_SECONDS", 0)
    cursors, notes = {"securitytrails": {"bank.com name details": "a.bank.com"}}, {}
    ec.collect_domain("bank.com", resolve=False, sources={"securitytrails": {"api_key": "k"}}, notes=notes,
                      cursors=cursors)
    assert cursors == {"securitytrails": {"bank.com name details": "b.bank.com"}}
    assert notes["securitytrails"][0].startswith("partial: bank.com name details: read 1 of 3")


def test_a_name_not_fully_read_is_marked_partial_on_its_card():
    merged = ec._merge_names("bank.com", [("shodan", [{"name": "www.bank.com", "vendor": {"ports": [443]}},
                                                      {"name": "www.bank.com", "partial": True}])])
    b = merged["www.bank.com"]
    sec = ec._connector_sections("www.bank.com", b["vendor"], b["vendor_raw"], b["cve_rows"], b["partial"])
    assert sec["shodan"]["partial"] is True
    asset = SimpleNamespace(platform_properties={"connector_shodan": {"data": {"ports": [22], "isp": "X"},
                                                                       "all_fields": {"isp": "X"}}})
    resolver._apply_connectors(asset, {"connectors": sec})
    card = asset.platform_properties["connector_shodan"]
    assert card["data"]["isp"] == "X" and card["data"]["ports"] == [443]     # earlier field kept, new one written


@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[
        ITAsset.__table__, DiscoveryObservation.__table__, IntegrationConnection.__table__, SyncHistory.__table__])
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    yield s
    s.close()


def test_partial_names_add_cves_but_close_none_and_cursors_reach_the_history(db, monkeypatch):
    full, part = (ITAsset(tenant_id=1, name=n, asset_type="infrastructure") for n in ("www", "mail"))
    db.add_all([full, part, IntegrationConnection(tenant_id=1, integration_type="shodan", category="easm_source",
                                                  connection_name="Shodan", console_url="https://api.shodan.io",
                                                  is_active=True)])
    db.flush()
    for asset, partial in ((full, False), (part, True)):
        db.add(DiscoveryObservation(tenant_id=1, run_id=9, job_id=1, source="external", fqdn=asset.name,
                                    resolution="merged", resolved_asset_id=asset.id, raw={"connectors": {"shodan": {
                                        "record_id": asset.name, "data": {}, "cves": [{"cve": "CVE-2024-0001"}],
                                        **({"partial": True} if partial else {})}}}))
    db.commit()
    calls = []
    monkeypatch.setattr(connector_asset, "write_connector_vulns",
                        lambda db, *, batches, complete, **kw: calls.append(([b[0].id for b in batches], complete)) or 1)
    stats = easm_sync.record_easm_run(db, 9, 1, {"shodan": ["partial: ..."]}, {"shodan": {"bank.com host records": "1.2.3.4"}})
    assert sorted(calls) == [([full.id], True), ([part.id], False)]
    assert stats["shodan"]["vulnerabilities"] == 2
    from grc.modules.connectors.sync_runner import last_cursors
    conn_id = db.query(IntegrationConnection.id).scalar()
    assert last_cursors(db, conn_id) == {"bank.com host records": "1.2.3.4"}
    assert executor.load_easm_cursors(db, 1) == {"shodan": {"bank.com host records": "1.2.3.4"}}


def test_vendor_reads_run_with_no_transaction_open(db, monkeypatch):
    db.query(IntegrationConnection).all()                 # a transaction is open, as in execute_run
    assert db.in_transaction()
    seen = {}

    def collect(domain, **kw):
        seen.update(domain=domain, open=db.in_transaction(), cursors=kw.get("cursors"))
        return []
    monkeypatch.setattr(ec, "collect_domain", collect)
    run, job = SimpleNamespace(tenant_id=1, id=7), SimpleNamespace(status=None, started_at=None, attempts=0)
    executor._collect_external(db, run, job, SimpleNamespace(value="bank.com"), {}, {"shodan": {}})
    assert seen == {"domain": "bank.com", "open": False, "cursors": {"shodan": {}}}
    assert job.status == "running" and job.attempts == 1


NAMES = [f"h{i:04d}.bank.com" for i in range(4500)]
WINDOW_NOTE = "cut short: bank.com: read 2000 of 4500 names this run; the rest follow next run"


def _big_domain(monkeypatch):
    monkeypatch.setattr(ec, "fetch_crtsh", lambda domain, **kw: [{"name_value": "\n".join(NAMES)}])
    monkeypatch.setitem(ec.KEYED_SOURCES, "shodan", lambda d, c, t, n=None, cur=None: [])


def _run(cursors, seen=None):
    notes = {}
    obs = ec.collect_domain("bank.com", resolve=False, sources={"shodan": {}}, notes=notes, cursors=cursors,
                            seen=seen)
    return [o["fqdn"] for o in obs], notes


def test_names_over_the_limit_rotate_so_three_runs_cover_4500_names_and_each_run_says_so(monkeypatch):
    _big_domain(monkeypatch)
    cursors, covered = {"shodan": {}}, []
    for _ in range(3):
        got, notes = _run(cursors)
        assert len(got) == 2000
        assert notes["shodan"] == [WINDOW_NOTE]
        covered.append(set(got))
    assert set().union(*covered) == set(NAMES)
    assert covered[0].isdisjoint(covered[1])
    assert cursors["shodan"]["bank.com names"] == NAMES[1499]   # run 3: last 500, wrapped round to 1,500 more


def test_names_no_earlier_run_wrote_go_first(monkeypatch):
    _big_domain(monkeypatch)
    got, _ = _run({"shodan": {}}, seen=set(NAMES[:4000]))
    assert set(NAMES[4000:]) <= set(got) and set(got) - set(NAMES[4000:]) == set(NAMES[:1500])


def test_names_outside_the_window_keep_their_asset_and_findings(db, monkeypatch):
    _big_domain(monkeypatch)
    cursors = {"shodan": {}}
    got, notes = _run(cursors)
    inside, outside = (ITAsset(tenant_id=1, name=n, asset_type="infrastructure",
                               platform_properties={"connector_shodan": {"data": {"ports": [443]}}})
                       for n in (got[0], NAMES[-1]))
    assert NAMES[-1] not in got
    db.add_all([inside, outside, IntegrationConnection(tenant_id=1, integration_type="shodan", category="easm_source",
                                                       connection_name="Shodan", console_url="https://api.shodan.io",
                                                       is_active=True)])
    db.flush()
    db.add(DiscoveryObservation(tenant_id=1, run_id=9, job_id=1, source="external", fqdn=inside.name,
                                resolution="merged", resolved_asset_id=inside.id, raw={"connectors": {"shodan": {
                                    "record_id": inside.name, "data": {}, "cves": [{"cve": "CVE-2024-0001"}]}}}))
    db.commit()
    calls = []
    monkeypatch.setattr(connector_asset, "write_connector_vulns",
                        lambda db, *, batches, complete, **kw: calls.append(([b[0].id for b in batches], complete)) or 1)
    easm_sync.record_easm_run(db, 9, 1, notes, cursors)
    assert calls == [([inside.id], False)]          # the outside asset is never handed to the closer; none closed
    kept = db.get(ITAsset, outside.id)
    assert kept.platform_properties == {"connector_shodan": {"data": {"ports": [443]}}}
    row = db.query(SyncHistory).one()
    assert row.sync_metadata["extra_reads"] == [WINDOW_NOTE]
    assert executor.load_easm_cursors(db, 1) == {"shodan": {"bank.com names": NAMES[1999]}}


def test_seen_names_are_this_domains_earlier_external_names(db):
    db.add_all([DiscoveryObservation(tenant_id=1, run_id=1, source=s, fqdn=f, resolution="merged")
                for s, f in (("external", "a.bank.com"), ("external", "bank.com"), ("external", "x.other.com"),
                             ("cidr", "b.bank.com"), ("external", "evilbank.com"))])
    db.commit()
    assert executor._seen_names(db, 1, "bank.com") == {"a.bank.com", "bank.com"}
