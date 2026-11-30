"""A tracked software becomes a full asset: inheritance from the host, and the credential-free scan's choices."""
import socket
from types import SimpleNamespace as NS

from grc.services.software_track import cpe_for, inherit_from_host, scan_software, software_ports


def test_cpe_only_for_known_products():
    assert cpe_for("PostgreSQL 18", "18.0-2") == "cpe:2.3:a:postgresql:postgresql:18.0:*:*:*:*:*:*:*"
    assert cpe_for("MariaDB 12.3 (x64)", "12.3.2.0").startswith("cpe:2.3:a:mariadb:mariadb:12.3.2.0")
    assert cpe_for("Google Chrome", "153.0") == "cpe:2.3:a:google:chrome:153.0:*:*:*:*:*:*:*"
    assert cpe_for("Some Inhouse Tool", "1.0") is None            # never guessed


def test_ports_come_from_the_inventory_then_the_product():
    assert software_ports("PostgreSQL 18", {"port": 6543}, []) == [6543]
    assert software_ports("PostgreSQL 18", {}, [5433, 3389]) == [5432, 5433]
    assert software_ports("Google Chrome", {}, [443]) == []      # a desktop app has no service of its own


def test_desktop_app_scan_says_why_nothing_is_scanned():
    r = scan_software("10.0.0.5", "Google Chrome", "153.0", {}, [])
    assert r["services"] == [] and "no network service of its own" in r["reason"]
    assert r["version"] == "153.0" and r["version_source"] == "host's installed-software list"
    assert r["cpe"] == "cpe:2.3:a:google:chrome:153.0:*:*:*:*:*:*:*"    # no service, but NVD still lists CVEs by version


def test_closed_ports_say_so():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()   # a port nothing listens on
    r = scan_software("127.0.0.1", "PostgreSQL 18", "18.0", {"port": port}, [])
    assert r["services"] == [] and f"None of {port} answered" in r["reason"]


def test_open_port_is_reported_without_a_login():
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1); port = srv.getsockname()[1]
    try:
        r = scan_software("127.0.0.1", "PostgreSQL 18", "18.0", {"port": port}, [])
        assert [s["port"] for s in r["services"]] == [port] and r["services"][0]["open"] is True
    finally:
        srv.close()


def test_a_software_inherits_ownership_but_never_the_hosts_hardware():
    host = NS(id=7, name="pc-01", manufacturer="HP", model="EliteBook", cpu_cores=8, memory_gb=16.0, department="IT",
              location=None, platform_properties={"cpu": {"data": {"model": "i7"}}, "defender": {"data": {}}})
    child = NS(manufacturer=None, model=None, cpu_cores=None, memory_gb=None, department=None, location=None,
               platform_properties={})
    filled = inherit_from_host(child, host)
    assert child.department == "IT" and filled == ["department"]
    assert child.manufacturer is None and child.memory_gb is None
    assert "cpu" not in child.platform_properties and "defender" not in child.platform_properties
    assert child.platform_properties["inherited_from"]["asset_id"] == 7


def test_strip_removes_only_what_came_from_the_host():
    from grc.services.software_track import strip_host_hardware
    host = NS(manufacturer="HP", memory_gb=16.0, model="X", platform_properties={"cpu": {"a": 1}, "os": {"b": 2}})
    child = NS(manufacturer="HP", memory_gb=16.0, model="Own model", serial_number=None, cpu_cores=None,
               storage_gb=None, known_ips=None, network_segment=None, security_posture=None,
               platform_properties={"cpu": {"a": 1}, "os": {"b": 2}, "databases": {"data": []}, "inherited_from": {}})
    gone = strip_host_hardware(child, host)
    assert set(gone) == {"cpu", "os", "manufacturer", "memory_gb"}
    assert child.model == "Own model" and "databases" in child.platform_properties


def test_kind_decides_pages_and_whether_a_login_is_needed():
    from grc.services.software_track import software_kind
    assert software_kind("PostgreSQL 18", "postgresql-18")["kind"] == "database"
    assert software_kind("PostgreSQL 18")["needs_login"] is True
    assert software_kind("Google Chrome")["kind"] == "browser" and software_kind("Google Chrome")["needs_login"] is False
    assert software_kind("Zoom Workplace")["kind"] == "app"
    assert software_kind("Git")["kind"] == "developer"
    assert software_kind("Some Inhouse Tool")["kind"] == "generic"


def test_a_collector_refresh_keeps_the_tracking_link_not_the_hosts_hardware():
    from grc.services.software_track import keep_tracking
    old = {"inherited_from": {"asset_id": 7}, "cpu": {"x": 1}, "software_scan": {"status": "done"}, "version": "17"}
    new = keep_tracking(old, {"version": "18", "databases": ["postgres"]})
    assert new["version"] == "18" and new["databases"] == ["postgres"]
    assert new["inherited_from"]["asset_id"] == 7 and new["software_scan"]["status"] == "done"
    assert "cpu" not in new                                         # the host's hardware is never carried over
    assert keep_tracking({"cpu": {"x": 1}}, {"version": "18"}) == {"version": "18"}   # not a tracked software: untouched


def test_product_words_match_whole_words_and_python_takes_the_name_version():
    assert cpe_for("Git", "2.45.1").startswith("cpe:2.3:a:git-scm:git:2.45.1")
    assert cpe_for("GitHub Desktop", "3.4") is None                 # "git" is not a word in "github"
    assert cpe_for("Python 3.12.1 (64-bit)", "3.12.1150.0").startswith("cpe:2.3:a:python:python:3.12.1:")
    assert cpe_for("Python Launcher", "3.13.7150.0") is None
    assert cpe_for("Zoom Workplace", "6.2.11 (54321)").startswith("cpe:2.3:a:zoom:workplace_desktop:6.2.11:")
    assert cpe_for("Java 8 Update 401", "8.0.4010.10").startswith("cpe:2.3:a:oracle:jre:")


def test_known_cves_come_with_their_source_and_say_when_nvd_is_unreachable():
    from grc.services.software_track import known_cves_for
    got = known_cves_for("cpe:x", fetch=lambda c: {"total_results": 3, "items": [{"cve_id": "CVE-1"}], "fetched_at": "t"})
    assert got["source"] == "NVD (by CPE)" and got["total"] == 3 and got["items"][0]["cve_id"] == "CVE-1"
    down = known_cves_for("cpe:x", fetch=lambda c: None)
    assert down["total"] is None and "could not be reached" in down["note"]


def test_backfill_finds_the_software_a_login_was_made_for_or_leaves_it():
    from grc.services.software_track import login_owner
    pg = NS(id=347, name="PostgreSQL 18 @ PC", host_name="PC", ip_address="10.0.0.5", vendor="postgresql",
            os_normalized="postgresql-18", asset_type="application", platform_properties={})
    chrome = NS(id=322, name="Google Chrome @ PC", host_name="PC", ip_address="10.0.0.5", vendor=None,
                os_normalized="google-chrome", asset_type="application", platform_properties={})
    wiz = NS(id=331, name="PostgreSQL 18 @ PC", host_name="PC", ip_address="10.0.0.5", vendor="postgresql",
             os_normalized="postgresql-18", asset_type="application", platform_properties={"software_setup": {"connection_id": 44}})
    login = NS(id=31, console_url="PC", integration_type="postgres_sql", connection_name="PostgreSQL 18 @ 127.0.0.1:5433")
    assert login_owner(login, [pg, chrome]) is pg                     # the only PostgreSQL on that host
    assert login_owner(NS(id=44, console_url="PC", integration_type="postgres_sql", connection_name="x"), [pg, wiz, chrome]) is wiz
    assert login_owner(login, [pg, wiz, chrome]) is pg                 # two PostgreSQL: by setup, else by name, else none
    two = [pg, NS(**{**pg.__dict__, "id": 348})]
    assert login_owner(login, two) is None                            # cannot tell: left unbound (and still never served to Chrome)
    assert login_owner(NS(id=81, console_url="PC", integration_type="mysql_sql", connection_name="agent"), [pg, chrome], agent_asset_id=322) is chrome
