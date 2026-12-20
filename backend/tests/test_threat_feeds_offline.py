"""KEV and EPSS on a server without internet: the bundle's copy, the newer of two copies, and "unknown"."""
import gzip
import json
from datetime import datetime
from types import SimpleNamespace

import pytest
import requests
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.modules.advisories import sources
from grc.modules.pentest import service
from grc.modules.vuln_management.enrichment import enrichment_service as es, epss_client, kev_cache, threat_feeds as tf

HIT, OTHER = "CVE-2021-0001", "CVE-2021-0002"


def _kev(day, *cves):
    return json.dumps({"dateReleased": f"{day}T10:00:00Z", "vulnerabilities": [
        {"cveID": c, "dateAdded": "2021-11-03", "requiredAction": "Patch."} for c in cves]}).encode()


def _epss(day, **scores):
    rows = "".join(f"{c.replace('_', '-')},{s},0.9\n" for c, s in scores.items())
    return gzip.compress(f"#model_version:v1,score_date:{day}T12:00:00Z\ncve,epss,percentile\n{rows}".encode())


@pytest.fixture
def net(tmp_path, monkeypatch):
    """No internet, no copies, fresh caches. `net.bundle(name, bytes)` adds a file; `net.live` answers a download."""
    files, asked = {}, []
    state = SimpleNamespace(live=None, asked=asked, redis={})

    def bundle(name, data):
        (tmp_path / name).write_bytes(data)
        files[name] = tmp_path / name
    state.bundle = bundle

    def get(url, **kw):
        asked.append(url)
        if state.live is None:
            raise requests.ConnectionError("no internet")
        return state.live(url, **kw)
    monkeypatch.setattr(requests, "get", get)
    monkeypatch.setattr(tf, "_bundled", files.get)
    monkeypatch.setattr(tf, "KEV_LAST_DOWNLOAD", str(tmp_path / "last.json"))
    monkeypatch.setattr(tf, "_epss", {})
    for name, value in (("_kev_data", {}), ("_kev_last_loaded", None), ("_kev_checked_at", None), ("_kev_copy_date", None)):
        monkeypatch.setattr(kev_cache, name, value)
    monkeypatch.setattr(epss_client, "_live_again_at", 0.0)
    monkeypatch.setattr(epss_client, "_last_day", "")
    monkeypatch.setattr(epss_client, "_redis_client", lambda: SimpleNamespace(
        get=lambda k: state.redis.get(k), set=lambda k, v: state.redis.__setitem__(k, v.encode())))
    monkeypatch.setattr(es, "fetch_nvd", lambda c: None)
    monkeypatch.setattr(es, "fetch_github_poc", lambda c: None)
    return state


def _answer(body):
    r = requests.Response()
    r.status_code, r._content = 200, body
    return lambda url, **kw: r


def _new_db():
    from grc.models import Vulnerability
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Vulnerability.metadata.create_all(eng)
    return sessionmaker(bind=eng, expire_on_commit=False)()


def _enrich(db=None, **cols):
    from grc.models import Vulnerability
    db = db or _new_db()
    v = Vulnerability(tenant_id=1, vuln_id="V", title="V", severity="high", source="x", cve_id=HIT, **cols)
    db.add(v)
    db.commit()
    return v, es.enrich_vulnerability(v, db)


def test_every_kev_place_uses_the_bundle_without_internet(net):
    net.bundle("kev.json", _kev("2026-12-18", HIT))
    assert kev_cache.is_kev(HIT) and not kev_cache.is_kev(OTHER)
    assert kev_cache.kev_cache_status()["copy_date"] == "2026-12-18"
    assert service._load_kev() == {HIT}
    assert [d.cves[0]["cve_id"] for d in sources.fetch_cisa_kev()] == [HIT]


def test_online_the_download_is_used_and_kept(net):
    net.bundle("kev.json", _kev("2026-12-18", OTHER))
    net.live = _answer(_kev("2026-12-19", HIT))
    assert kev_cache.is_kev(HIT) and not kev_cache.is_kev(OTHER) and not kev_cache.kev_cache_status()["copy_date"]
    net.live = None                                        # later offline: the download is newer than the bundle
    assert tf.kev_catalogue() == (json.loads(_kev("2026-12-19", HIT)), False)
    net.bundle("kev.json", _kev("2026-12-20", OTHER))      # a newer bundle wins
    assert tf.kev_date(tf.kev_catalogue()[0]) == "2026-12-20"


@pytest.mark.parametrize("damaged", [None, b"", b"{", b"[]", b'{"vulnerabilities": []}', b"<html>login</html>"])
def test_kev_unknown_is_never_not_exploited(net, damaged):
    if damaged is not None:
        net.bundle("kev.json", damaged)
    v, summary = _enrich(kev_flag=True, kev_date_added=datetime(2021, 11, 3), nvd_last_synced_at=datetime(2026, 12, 1))
    assert v.kev_flag is True and v.kev_date_added and "kev_unavailable" in summary["errors"]
    v, _ = _enrich()                                       # never checked before
    assert v.kev_flag is None
    with pytest.raises(RuntimeError):
        sources.fetch_cisa_kev()


def test_the_api_passes_on_that_nobody_looked(net):
    from grc.modules.vuln_management.routers.vulnerabilities import _build_vulnerability_response as response
    db = _new_db()
    v, _ = _enrich(db)
    new = type(v)(tenant_id=1, vuln_id="N", title="N", severity="high", source="x")
    db.add(new)
    db.commit()
    assert new.kev_flag is None                            # not enriched yet
    v.created_at = v.updated_at = datetime.utcnow()
    assert response(v).kev_flag is None


def test_a_copy_sets_the_kev_flag_but_never_clears_it(net):
    net.bundle("kev.json", _kev("2026-12-18", HIT))
    assert _enrich()[0].kev_flag is True
    net.bundle("kev.json", _kev("2026-12-18", OTHER))
    kev_cache.refresh_kev_cache()
    assert _enrich(kev_flag=True)[0].kev_flag is True
    assert _enrich()[0].kev_flag is False                  # looked up, not on the list
    net.live = _answer(_kev("2026-12-19", OTHER))          # only CISA itself takes one off
    kev_cache.refresh_kev_cache()
    assert _enrich(kev_flag=True)[0].kev_flag is False


def test_an_old_copy_keeps_the_ransomware_mark(net):
    net.bundle("kev.json", _kev("2026-12-18", HIT))
    assert _enrich(kev_flag=True, kev_ransomware_flag=True)[0].kev_ransomware_flag is True
    net.live = _answer(_kev("2026-12-19", HIT))
    kev_cache.refresh_kev_cache()
    assert _enrich(kev_flag=True, kev_ransomware_flag=True)[0].kev_ransomware_flag is False


def test_a_running_process_notices_a_new_bundle(net, monkeypatch):
    assert not kev_cache.is_kev(HIT) and not kev_cache.is_kev(HIT) and len(net.asked) == 1
    net.bundle("kev.json", _kev("2026-12-18", HIT))
    monkeypatch.setattr(kev_cache, "_kev_checked_at", kev_cache._kev_checked_at - 3601)
    assert kev_cache.is_kev(HIT)


def test_epss_from_the_bundle_asks_the_internet_once(net):
    net.bundle("epss_scores.csv.gz", _epss("2026-12-20", **{"CVE-2021-0001": 0.5, "CVE-2021-00011": 0.1}))
    r = epss_client.fetch_epss(HIT)
    assert (r.score, r.percentile, r.copy_date) == (0.5, 0.9, "2026-12-20")
    assert epss_client.fetch_epss(OTHER) is None and len(net.asked) == 1


def test_no_second_wait_when_the_bundle_lacks_the_cve(net):
    net.bundle("epss_scores.csv.gz", _epss("2026-12-20", **{HIT: 0.5}))
    assert epss_client.fetch_epss(OTHER) is None and epss_client.fetch_epss(OTHER) is None and len(net.asked) == 1


@pytest.mark.parametrize("damaged", [None, b"not gzip", gzip.compress(b"<html>"), _epss("2026-12-20", **{HIT: 0.5})[:30]])
def test_epss_unknown_keeps_the_stored_score_and_is_never_zero(net, damaged):
    if damaged is not None:
        net.bundle("epss_scores.csv.gz", damaged)
    v, summary = _enrich()
    assert v.epss_score is None and "epss_unavailable" in summary["errors"]
    assert _enrich(epss_score=0.7)[0].epss_score == 0.7


def test_an_old_epss_copy_does_not_replace_a_fresher_live_score(net):
    net.bundle("epss_scores.csv.gz", _epss("2026-12-01", **{HIT: 0.2}))
    net.redis[epss_client._LAST_DAY_KEY] = b"2026-12-10"                  # live, or from a newer copy
    synced = datetime(2026, 12, 10)
    assert _enrich(epss_score=0.7, nvd_last_synced_at=synced)[0].epss_score == 0.7
    assert _enrich()[0].epss_score == 0.2                  # nothing stored yet: the copy is better than nothing
    net.bundle("epss_scores.csv.gz", _epss("2026-12-11", **{HIT: 0.35}))
    assert _enrich(epss_score=0.7, nvd_last_synced_at=datetime(2026, 12, 12))[0].epss_score == 0.35
    net.bundle("epss_scores.csv.gz", _epss("2026-12-01", **{HIT: 0.222}))                     # went back a version
    assert _enrich(epss_score=0.35, nvd_last_synced_at=datetime(2026, 12, 12))[0].epss_score == 0.35


def test_a_live_epss_answer_is_remembered(net):
    net.live = _answer(json.dumps({"data": [{"cve": HIT, "epss": "0.3", "percentile": "0.8"}]}).encode())
    assert epss_client.fetch_epss(HIT).copy_date is None
    assert epss_client.last_epss_day() == datetime.utcnow().strftime("%Y-%m-%d") and net.redis
