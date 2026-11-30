"""A per-asset CIS scan binds the asset's own saved login. A database set up as its own asset (setup-software
mode=scan) shares its host's name with the host's WinRM/SSH login, so the scan must pick the login of the
runner the asset needs, not whichever connection was saved first for that host name."""
from types import SimpleNamespace as NS

from grc.modules.compliance_plugins.services.connection_matcher import pick_for_asset, preferred_runner_for_asset

HOST_WINRM = NS(id=9, console_url="DESKTOP-CE3EFJB", integration_type="windows_winrm")
PG_LOGIN = NS(id=31, console_url="DESKTOP-CE3EFJB", integration_type="postgres_sql")
OTHER = NS(id=40, console_url="web-01", integration_type="linux_ssh")


def asset(**kw):
    base = dict(host_name="DESKTOP-CE3EFJB", ip_address="192.168.1.5", vendor=None, os_normalized=None, asset_type="server")
    return NS(**{**base, **kw})


def test_database_child_binds_its_own_database_login_not_the_hosts_winrm():
    pg = asset(vendor="postgresql", os_normalized="postgresql-18", asset_type="application")
    assert preferred_runner_for_asset(pg) == "postgres_sql"
    assert pick_for_asset(pg, [HOST_WINRM, PG_LOGIN, OTHER]) is PG_LOGIN


def test_host_keeps_its_os_login():
    win = asset(os_normalized="windows-11-25h2")
    assert pick_for_asset(win, [HOST_WINRM, PG_LOGIN]) is HOST_WINRM


def test_without_a_login_of_its_runner_the_first_match_stays():
    pg = asset(vendor="postgresql", asset_type="application")
    assert pick_for_asset(pg, [HOST_WINRM]) is HOST_WINRM        # unchanged behaviour: the scan then skips SQL rules
    assert pick_for_asset(asset(host_name="nowhere", ip_address=""), [HOST_WINRM]) is None


# ── a database login saved for a software asset is bound to THAT asset (credentials_extra_json.asset_id) ──
def _child(i, **kw):
    return asset(id=i, parent_asset_id=296, asset_type="application", **kw)


PG_BOUND = NS(id=53, console_url="DESKTOP-CE3EFJB", integration_type="postgres_sql", credentials_extra_json={"asset_id": 347})
MARIADB_AGENT = NS(id=81, console_url="DESKTOP-CE3EFJB", integration_type="mysql_sql", credentials_extra_json={"asset_id": 360})
LEGACY_PG = NS(id=31, console_url="DESKTOP-CE3EFJB", integration_type="postgres_sql", credentials_extra_json={"postgres_host": "127.0.0.1"})


def test_chrome_on_a_host_with_a_postgresql_login_gets_no_connection():
    chrome = _child(322, os_normalized="google-chrome")
    assert pick_for_asset(chrome, [PG_BOUND, MARIADB_AGENT]) is None
    assert pick_for_asset(chrome, [LEGACY_PG]) is None          # an unbound database login never serves another software


def test_postgresql_gets_its_own_login_and_the_host_keeps_its_os_login():
    pg = _child(347, vendor="postgresql", os_normalized="postgresql-18")
    assert pick_for_asset(pg, [HOST_WINRM, MARIADB_AGENT, PG_BOUND]) is PG_BOUND
    host = asset(id=296, os_normalized="windows-11-25h2")
    assert pick_for_asset(host, [PG_BOUND, MARIADB_AGENT, HOST_WINRM]) is HOST_WINRM
    assert pick_for_asset(host, [PG_BOUND]) is None              # a software's login is not the host's


def test_a_software_without_its_own_login_scans_through_the_hosts_os_login_only():
    chrome = _child(322, os_normalized="google-chrome")
    assert pick_for_asset(chrome, [PG_BOUND, HOST_WINRM]) is HOST_WINRM


def test_a_bound_login_is_found_even_if_its_console_url_moved():
    pg = _child(347, vendor="postgresql", os_normalized="postgresql-18")
    moved = NS(id=54, console_url="127.0.0.1", integration_type="postgres_sql", credentials_extra_json={"asset_id": 347})
    assert pick_for_asset(pg, [moved]) is moved
