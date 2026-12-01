"""Track as asset: the ways offered per software and host, and the key an unidentified entry gets."""
from grc.services.software_setup import ensure_key, find_entry, setup_ways, sql_kind


def ways(**kw):
    base = dict(name="X", host="pc-01", kind=None, benchmark=False, agent=False, host_login=False, saved_logins=0)
    return [w["way"] for w in setup_ways(**{**base, **kw})]


def test_desktop_app_is_only_tracked_and_says_why():
    out = setup_ways(name="Google Chrome", host="pc-01", kind=None, benchmark=False, agent=False, host_login=True, saved_logins=0)
    assert [w["way"] for w in out] == ["track"]
    assert "no login of its own" in out[0]["why"] and "Only databases" not in out[0]["why"]


def test_database_offers_saved_login_only_when_one_exists_then_new_login_then_track():
    assert ways(kind="postgres", benchmark=True, saved_logins=2) == ["saved_login", "new_login", "track"]
    assert ways(kind="postgres", benchmark=True, saved_logins=0) == ["new_login", "track"]


def test_agent_managed_host_asks_no_login_and_says_where_its_cis_runs():
    out = setup_ways(name="PostgreSQL 18", host="pc-01", kind="postgres", benchmark=True, agent=True, host_login=True, saved_logins=3)
    assert [w["way"] for w in out] == ["agent"]
    assert "No login is needed" in out[0]["why"] and "PostgreSQL CIS checks run through PostgreSQL 18's own CAIVA agent" in out[0]["why"]


def test_benchmarked_app_scans_through_the_host_login_only_when_there_is_one():
    assert ways(benchmark=True, host_login=True) == ["host_connection", "track"]
    no_login = setup_ways(name="Chrome", host="pc-01", kind=None, benchmark=True, agent=False, host_login=False, saved_logins=0)
    assert [w["way"] for w in no_login] == ["track"] and "connect pc-01 with a login first" in no_login[0]["why"]


def test_sql_kind_by_key_prefix():
    assert sql_kind("postgresql-18") == "postgres" and sql_kind("mariadb-12.3") == "mysql"
    assert sql_kind("sql-server-2019") == "mssql" and sql_kind("google-chrome") is None and sql_kind(None) is None


def test_unidentified_entry_gets_a_stable_unique_key():
    inv = [{"name": "Google Chrome", "version": "1", "software_key": "google-chrome"},
           {"name": "Google Chrome", "version": "2"},              # no key: a scan never identified it
           {"name": "Notepad++ (64-bit)", "version": "8.6"}]
    e = find_entry(inv, None, "Google Chrome", "2")
    assert e is inv[1]
    assert ensure_key(inv, e) == "google-chrome-2"               # name taken -> name + version
    assert ensure_key(inv, e) == "google-chrome-2"               # idempotent: stored on the entry
    assert find_entry(inv, "google-chrome-2") is inv[1]          # found by key next time
    n = find_entry(inv, None, "notepad++ (64-bit)", "8.6")
    assert ensure_key(inv, n) == "notepad"


def test_find_entry_by_name_needs_an_unambiguous_match():
    inv = [{"name": "Git", "version": "2.52.0"}, {"name": "Git", "version": "2.55.0"}]
    assert find_entry(inv, None, "git", "2.55.0") is inv[1]
    assert find_entry(inv, None, "git", "9.9") is None           # two copies, neither this version
    assert find_entry(inv, "nope", None) is None



def test_a_reinventory_keeps_the_pending_login_of_a_tracked_software():
    from grc.modules.compliance_plugins.services.software_normaliser import preserve_promotions
    prev = [{"software_key": "mariadb-12", "promoted_asset_id": 9, "login_pending": True},
            {"software_key": "git", "promoted_asset_id": 4}]
    out = preserve_promotions(prev, [{"software_key": "mariadb-12"}, {"software_key": "git"}, {"software_key": "x"}])
    assert out[0] == {"software_key": "mariadb-12", "promoted_asset_id": 9, "login_pending": True}
    assert out[1] == {"software_key": "git", "promoted_asset_id": 4} and "promoted_asset_id" not in out[2]


def test_what_happens_next_names_only_the_real_lanes():
    from grc.services.software_setup import tracked_next
    t = tracked_next(name="WinRAR", host="pc-01", mode="track", kind=None, benchmark=False, host_agent=False,
                     windows=True, connectors=["Nessus"])
    assert t == ("Tracked. CAIVA has no CIS benchmark for WinRAR, so no CIS checks run. Vulnerabilities come from the "
                 "installed-software CVE matcher (CPE + grype) on its version, pc-01's scans in the Scan launcher "
                 "(Host > Windows, with pc-01's WinRM login) and the Nessus sync.")
    pg = tracked_next(name="PostgreSQL 18", host="srv", mode="scan", kind="postgres", benchmark=True, host_agent=False,
                      windows=False, connectors=[])
    assert "CIS runs through its PostgreSQL login" in pg and "Host > Linux and the Database lane, with srv's SSH login" in pg
    ag = tracked_next(name="nginx", host="web", mode="agent", kind=None, benchmark=True, host_agent=True, windows=False, connectors=[])
    assert "CIS runs through its CAIVA agent" in ag and "web's CAIVA agent vulnerability pass" in ag and "Scan launcher" not in ag
    for t in (t, pg, ag):
        assert "NVD" not in t and "without a login" not in t
