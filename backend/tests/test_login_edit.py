"""Editing a saved database login: only what changed moves, a blank password keeps the stored one, and the
software asset's CIS-scan connection keeps its asset binding (credentials_extra_json.asset_id)."""
from types import SimpleNamespace as NS

from grc.modules.asset_discovery.services.login_edit import apply_to_connection, apply_to_profile, merged_login

ENC = lambda s: f"enc({s})"   # noqa: E731 - stand-in for encrypt_secret


def test_blank_password_keeps_the_stored_one_and_unchanged_fields_stay():
    extra = {"postgres_host": "10.0.0.5", "postgres_port": 5432, "postgres_database": "postgres"}
    v, creds = merged_login("postgres", extra, "app", 5432, {"port": 6432}, stored_password="old-secret")
    assert (v["host"], v["port"], v["username"], v["password"], v["database"]) == ("10.0.0.5", 6432, "app", "old-secret", "postgres")
    assert creds["postgres_port"] == 6432 and creds["postgres_password"] == "old-secret" and v["integration_type"] == "postgres_sql"


def test_changes_land_on_the_profile_and_the_bound_connection_keeps_its_asset():
    v, _ = merged_login("mysql", {"mysql_host": "db1", "mysql_port": 3306}, "root", 3306,
                        {"host": "db2", "username": "audit", "password": "new"}, stored_password="old")
    prof = NS(extra_json={"mysql_host": "db1", "mysql_port": 3306, "other": 1}, username="root", port=3306, secret_encrypted="enc(old)")
    apply_to_profile(prof, "mysql", v, ENC)
    assert prof.extra_json["mysql_host"] == "db2" and prof.extra_json["other"] == 1
    assert prof.username == "audit" and prof.secret_encrypted == "enc(new)"
    conn = NS(credentials_extra_json={"asset_id": 42, "mysql_host": "db1"}, console_port=3306, username="root", password="enc(old)", status="error")
    apply_to_connection(conn, "mysql", v, ENC)
    assert conn.credentials_extra_json["asset_id"] == 42                      # the binding is kept
    assert conn.credentials_extra_json["mysql_host"] == "db2" and conn.credentials_extra_json["mysql_password"] == "enc(new)"
    assert (conn.username, conn.password, conn.status) == ("audit", "enc(new)", "connected")
