"""Advisory automation: version ranges, bulk re-check (affected vs possibly affected),
and the scheduler cycle (what is due, what runs, what the run log says), on sqlite."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import ITAsset, Vulnerability, VulnerabilityAssetLink
from grc.modules.advisories import automation
from grc.modules.advisories.applicability import in_range, parse_range, recheck_all
from grc.modules.advisories.models import (
    Advisory, AdvisoryAssetApplicability, AdvisoryAutomation, AdvisoryCve, AdvisoryEvent, AdvisoryRun,
    AdvisorySource,
)
from grc.modules.advisories.sources import SOURCE_REGISTRY, AdvisoryDraft

T = 1


@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    tables = [m.__table__ for m in (ITAsset, Vulnerability, VulnerabilityAssetLink, AdvisorySource, Advisory,
                                    AdvisoryCve, AdvisoryAssetApplicability, AdvisoryEvent, AdvisoryAutomation,
                                    AdvisoryRun)]
    ITAsset.__table__.metadata.create_all(eng, tables=tables)
    s = sessionmaker(bind=eng, autoflush=False)()
    yield s
    s.close()


# ── version ranges ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("text,installed,expected", [
    ("< 4.17.21", "4.17.20", True),
    ("< 4.17.21", "4.17.21", False),
    (">= 2.0, < 2.3.1", "2.3.0", True),
    (">= 2.0, < 2.3.1", "1.9", False),
    ("versions prior to 8.2.35", "8.2.4", True),
    ("7.0 and earlier", "7.0", True),
    ("7.0 and earlier", "7.0.1", False),
    ("< 121.0", "120.0.6099.130", True),
    (None, "1.0", None),          # nothing stated -> can't tell
    ("< 2.0", "", None),          # version unknown -> can't tell
])
def test_version_range(text, installed, expected):
    assert in_range(installed, parse_range(text)) is expected


# ── bulk re-check ──────────────────────────────────────────────────────────

def _asset(db, name, software=None):
    a = ITAsset(tenant_id=T, name=name, asset_type="server", detected_software_json=software or [])
    db.add(a)
    db.flush()
    return a


def _finding(db, asset, cve, status="open"):
    v = Vulnerability(tenant_id=T, vuln_id=f"V-{cve}-{asset.id}", title=cve, severity="high", cve_id=cve,
                      status=status)
    db.add(v)
    db.flush()
    db.add(VulnerabilityAssetLink(vulnerability_id=v.id, asset_id=asset.id, link_source="scan"))
    db.flush()


def _advisory(db, cve, product=None, versions=None, status="open", published=None):
    a = Advisory(tenant_id=T, title=f"adv {cve}", status=status, published_at=published)
    db.add(a)
    db.flush()
    db.add(AdvisoryCve(tenant_id=T, advisory_id=a.id, cve_id=cve, affected_product=product,
                       affected_versions=versions))
    db.flush()
    return a


def test_recheck_all_affected_possible_pending_and_idempotent(db):
    web = _asset(db, "web01")
    pc = _asset(db, "pc01", [{"name": "Google Chrome", "version": "120.0.1", "publisher": "Google LLC"}])
    old = _asset(db, "pc02", [{"name": "Google Chrome", "version": "131.0", "publisher": "Google LLC"}])
    _finding(db, web, "CVE-2026-0001")
    _finding(db, web, "CVE-2026-0009", status="closed")  # closed finding: no longer affects
    a1 = _advisory(db, "CVE-2026-0001")
    a2 = _advisory(db, "CVE-2026-0002", product="Chrome", versions="< 121.0")
    a3 = _advisory(db, "CVE-2026-0003", status="pending")
    a4 = _advisory(db, "CVE-2026-0009")
    a5 = _advisory(db, "CVE-2026-0005", product="Chrome", published=datetime(2020, 1, 1))  # old, no range
    db.commit()

    r = recheck_all(db, T)
    db.commit()
    assert (a1.asset_affected_count, a1.status) == (1, "open")
    assert (a2.asset_affected_count, a2.asset_possible_count, a2.status) == (0, 1, "open")
    rows = db.query(AdvisoryAssetApplicability).filter_by(verdict="possible").all()
    assert [x.asset_id for x in rows] == [pc.id] and old.id not in [x.asset_id for x in rows]
    assert "inside the affected range" in rows[0].evidence["reason"]
    assert a3.status == "pending" and a3.asset_total_count in (0, None)  # waits for a person
    assert (a4.asset_affected_count, a4.status) == (0, "not_applicable")
    assert a5.asset_possible_count == 0
    assert r["newly_affected"] == [a1.id] and r["affected"] == 1

    again = recheck_all(db, T)
    assert again["changed"] == [] and again["newly_affected"] == []


# ── scheduler cycle ────────────────────────────────────────────────────────

class FakeFetch:
    def __init__(self, drafts=None, fail=()):
        self.drafts, self.fail, self.calls = drafts or {}, set(fail), []

    def __call__(self, key, limit):
        self.calls.append(key)
        if key in self.fail:
            raise RuntimeError("boom")
        return self.drafts.get(key, [])


def test_cycle_fetches_due_sources_then_matches_new_items(db):
    web = _asset(db, "web01")
    _finding(db, web, "CVE-2026-1111")
    db.commit()
    now = datetime(2026, 11, 30, 12, 0)
    fetch = FakeFetch({"cisa_kev": [AdvisoryDraft(external_id="CVE-2026-1111", title="kev",
                                                  cves=[{"cve_id": "CVE-2026-1111"}])]},
                      fail={"github"})
    out = automation.run_cycle(db, T, fetch=fetch, now=now)

    assert set(fetch.calls) == set(SOURCE_REGISTRY)  # nothing ran before -> every source due
    assert out["new_items"] == 1 and out["recheck"] == "new_items"
    adv = db.query(Advisory).one()
    assert adv.asset_affected_count == 1 and out["newly_affected"] == [adv.id]
    gh = db.query(AdvisoryRun).filter_by(source_key="github").one()
    assert gh.ok is False and gh.error == "boom" and gh.finished_at is not None
    kev = db.query(AdvisoryRun).filter_by(source_key="cisa_kev").one()
    assert kev.ok and kev.created == 1 and kev.advisory_ids == [adv.id]

    # One minute later: nothing due, nothing changed -> no fetch, no re-check.
    fetch.calls.clear()
    out = automation.run_cycle(db, T, fetch=fetch, now=now + timedelta(minutes=1))
    assert fetch.calls == [] and out["recheck"] is None


def test_cycle_intervals_disabled_sources_and_fetch_now(db):
    cfg = automation.get_settings(db, T)
    cfg.disabled_sources = ["nvd_recent"]
    cfg.source_minutes = {"cisa_kev": 15}
    db.commit()
    fetch = FakeFetch()
    t0 = datetime.utcnow()
    automation.run_cycle(db, T, fetch=fetch, now=t0)
    assert "nvd_recent" not in fetch.calls  # switched off in Administration

    fetch.calls.clear()
    automation.run_cycle(db, T, fetch=fetch, now=t0 + timedelta(minutes=11))
    assert "cisa_all" in fetch.calls and "cisa_kev" not in fetch.calls  # RSS 10 min, KEV set to 15

    fetch.calls.clear()
    cfg = automation.get_settings(db, T)
    cfg.run_requested_at, cfg.run_sources = datetime.utcnow(), ["github"]
    db.commit()
    out = automation.run_cycle(db, T, fetch=fetch, now=t0 + timedelta(minutes=12))
    assert fetch.calls == ["github"] and out["recheck"] == "manual"
    assert automation.get_settings(db, T).run_requested_at is None


def test_cycle_off_does_nothing(db):
    automation.get_settings(db, T).enabled = False
    db.commit()
    fetch = FakeFetch()
    assert automation.run_cycle(db, T, fetch=fetch) == {"enabled": False}
    assert fetch.calls == [] and db.query(AdvisoryRun).count() == 0


def test_cycle_past_deadline_starts_no_feed_and_keeps_fetch_now(db):
    cfg = automation.get_settings(db, T)
    cfg.run_requested_at = datetime.utcnow()
    db.commit()
    fetch = FakeFetch()
    out = automation.run_cycle(db, T, fetch=fetch, deadline=datetime.utcnow() - timedelta(seconds=1))
    assert fetch.calls == [] and out["recheck"] == "manual"   # matching still runs
    assert automation.get_settings(db, T).run_requested_at is not None  # next tick fetches

    # next tick: every feed runs once, the request is cleared; the one after fetches nothing again
    automation.run_cycle(db, T, fetch=fetch, now=datetime.utcnow() + timedelta(seconds=5))
    assert sorted(fetch.calls) == sorted(SOURCE_REGISTRY)
    assert automation.get_settings(db, T).run_requested_at is None
    fetch.calls.clear()
    automation.run_cycle(db, T, fetch=fetch, now=datetime.utcnow() + timedelta(seconds=65))
    assert fetch.calls == []


# ── scheduled PDF scrape ───────────────────────────────────────────────────

@pytest.fixture()
def fake_pkcert(monkeypatch):
    from grc.modules.advisories import ingest
    from grc.modules.advisories.scrapers import PDF_SOURCE_REGISTRY, PdfTarget

    calls = {"list": 0, "download": 0, "extract": 0}
    targets = [PdfTarget(url=f"https://pkcert.gov.pk/advisory/26/{n}.pdf", title=f"Advisory No {n}",
                         external_id=f"pkcert/26/{n}", source_name="pk", region="Pakistan", source_hint="pk")
               for n in (5, 4, 3, 2, 1)]

    def scrape(limit):
        calls["list"] += 1
        return targets[:limit]

    def download(url):
        calls["download"] += 1
        return b"%PDF " + url.encode()

    def extract(content, filename="", source_hint=""):
        calls["extract"] += 1
        return {"title": filename, "severity": "high", "cves": [{"cve_id": "CVE-2026-0001"}],
                "extraction": {"method": "text", "confidence": 0.9}}

    monkeypatch.setitem(PDF_SOURCE_REGISTRY["pkcert"], "scrape", scrape)
    monkeypatch.setattr(ingest, "download_pdf", download)
    monkeypatch.setattr(ingest, "extract_from_pdf", extract)
    monkeypatch.setattr(ingest, "store_pdf", lambda content: "/tmp/x.pdf")
    return calls


def test_pdf_scrape_extracts_once_and_files_pending_for_each_tenant(db, fake_pkcert):
    from grc.modules.advisories.ingest import SharedPdfReader

    reader = SharedPdfReader()
    now = datetime.utcnow()
    for tid in (1, 2):
        out = automation.run_pdf_scrapes(db, tid, reader=reader, now=now)
        assert out == {"enabled": True, "scraped": ["pkcert"], "new_items": automation.PDF_MAX_NEW}

    # one listing and one download + extraction per PDF, shared by both tenants; capped per run
    assert fake_pkcert == {"list": 1, "download": 3, "extract": 3}
    for tid in (1, 2):
        run = db.query(AdvisoryRun).filter_by(tenant_id=tid, kind="scrape").one()
        assert (run.ok, run.fetched, run.created, run.source_name) == (True, 3, 3, "Pakistan NCERT (pkcert)")
        advs = db.query(Advisory).filter_by(tenant_id=tid).all()
        assert sorted(run.advisory_ids) == sorted(a.id for a in advs)
        assert {a.status for a in advs} == {"pending"}  # a person still confirms them
        assert {a.external_id for a in advs} == {"pkcert/26/5", "pkcert/26/4", "pkcert/26/3"}
        assert db.query(AdvisoryEvent).filter_by(tenant_id=tid, event="ingested").count() == 3

    # not due again within the hour; due after it, and then picks up the older PDFs
    assert automation.run_pdf_scrapes(db, 1, reader=reader, now=now + timedelta(minutes=30))["scraped"] == []
    later = automation.run_pdf_scrapes(db, 1, now=now + timedelta(minutes=61))
    assert later["new_items"] == 2


def test_pdf_scrape_skips_disabled_tenant_and_source(db, fake_pkcert):
    off = automation.get_settings(db, 1)
    off.enabled = False
    src_off = automation.get_settings(db, 2)
    src_off.disabled_sources = ["pkcert"]
    db.commit()

    assert automation.run_pdf_scrapes(db, 1) == {"enabled": False}
    assert automation.run_pdf_scrapes(db, 2)["scraped"] == []
    assert fake_pkcert == {"list": 0, "download": 0, "extract": 0}
    assert db.query(AdvisoryRun).count() == 0 and db.query(Advisory).count() == 0
