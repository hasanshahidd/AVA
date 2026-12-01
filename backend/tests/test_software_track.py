"""A tracked software becomes a full asset: inheritance from the host and its CPE identity."""
from types import SimpleNamespace as NS

from grc.services.software_track import cpe_for, inherit_from_host


def test_cpe_only_for_known_products():
    assert cpe_for("PostgreSQL 18", "18.0-2") == "cpe:2.3:a:postgresql:postgresql:18.0:*:*:*:*:*:*:*"
    assert cpe_for("MariaDB 12.3 (x64)", "12.3.2.0").startswith("cpe:2.3:a:mariadb:mariadb:12.3.2.0")
    assert cpe_for("Google Chrome", "153.0") == "cpe:2.3:a:google:chrome:153.0:*:*:*:*:*:*:*"
    assert cpe_for("Some Inhouse Tool", "1.0") is None            # never guessed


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


def test_the_cve_matcher_names_tracked_software_by_its_real_vendor():
    from grc.modules.pentest.service import _software_cpe
    assert _software_cpe("WinRAR 7.13 (64-bit)", "7.13.0")[0] == "cpe:2.3:a:rarlab:winrar:7.13.0:*:*:*:*:*:*:*"
    assert _software_cpe("PostgreSQL 18", "18.0")[0].startswith("cpe:2.3:a:postgresql:postgresql:18.0")   # unchanged
    assert _software_cpe("Inhouse Tool", "1.2")[0].startswith("cpe:2.3:a:inhouse_tool:inhouse_tool:1.2")  # as before
