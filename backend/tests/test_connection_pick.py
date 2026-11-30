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
