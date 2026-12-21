"""A pasted login keeps no stray whitespace (a trailing newline made SSH answer "Authentication (password) failed"),
and a rejected login says so in plain words."""
import importlib

import pytest
from pydantic import ValidationError

from grc.services.login_input import clean_login, clean_password

disc = importlib.import_module("grc.modules.asset_discovery.router")
assets_router = importlib.import_module("grc.routers.assets_router")


def test_clean_password_drops_pasted_newlines_tabs_and_trailing_spaces_only():
    assert clean_password("s3cret \n") == "s3cret"
    assert clean_password("\ts3cret\r\n") == "s3cret"
    assert clean_password("s3cret\n \t") == "s3cret"
    assert clean_password(" s3cret") == " s3cret"            # a leading space may be part of the password
    assert clean_password("pa ss") == "pa ss"
    assert clean_password(None) is None
    assert clean_login("  admin \n") == "admin"


def test_saved_login_create_trims_user_and_password():
    c = disc.CredentialIn(name="ssh", kind="ssh", username=" root\n", secret="pw \n", domain=" CORP ")
    assert (c.username, c.secret, c.domain) == ("root", "pw", "CORP")


def test_saved_key_secret_is_kept_byte_for_byte():
    key = "-----BEGIN KEY-----\nabc\n-----END KEY-----\n"
    assert disc.CredentialIn(name="k", kind="ssh", username="u", secret=key, secret_kind="ssh_key").secret == key


def test_saved_login_with_only_whitespace_password_is_refused():
    with pytest.raises(ValidationError):
        disc.CredentialIn(name="ssh", kind="ssh", username="u", secret="\n\t")


def test_login_edit_and_connect_forms_trim():
    e = disc.CredentialEditIn(host=" 10.0.0.5 ", username="u ", password="pw\n", test_host="10.0.0.5\n")
    assert (e.host, e.username, e.password, e.test_host) == ("10.0.0.5", "u", "pw", "10.0.0.5")
    d = disc.DeviceConnectBody(username=" admin", password="pw \r\n")
    assert (d.username, d.password) == ("admin", "pw")
    s = disc.ServiceConnectBody(kind="postgres", username="pg ", password="pw\t")
    assert (s.username, s.password) == ("pg", "pw")
    a = assets_router.AssetServiceCollectBody(username=" sa", password="pw\n", host=" db1 ")
    assert (a.username, a.password, a.host) == ("sa", "pw", "db1")


def test_rejected_login_names_the_user_and_host():
    prof = type("P", (), {"username": "root"})()
    msg = disc._connect_error(prof, "10.0.0.5", Exception("Authentication (password) failed."))
    assert msg.startswith("Login failed for user root on host 10.0.0.5: wrong username or password")
    assert disc._connect_error(prof, "10.0.0.5", Exception("timed out")) == "timed out"   # not a login problem


def test_rejected_login_note_still_reads_as_rejected():
    o = type("O", (), {"resolution": "unclaimed",
                       "resolution_note": "Login failed for user root on host 10.0.0.5: wrong username or password"})()
    assert disc._attempt_status(o)["code"] == "rejected"
