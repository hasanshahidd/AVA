"""Collab connectors: the workspace / tenant record, admin reports and Teams / SMTP devices.

Offline (FakeHTTP, a fake SMTP relay); payloads follow each vendor's documented response shape
(Slack Web API method pages, Microsoft Graph organization / teamwork / teamworkDevice, Webex
organizations + adminAudit/events, Zoom accounts settings + report/operationlogs). Linkage rules:
a workspace lands only on an asset that already carries its host (never created), an unmatched one is
counted in details["unmatched"]; a refused optional read is a note, never a failed sync.
"""
import os

os.environ.setdefault("SESSION_SECRET", "test-connector-collab-workspace")

from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AuditLog, ITAsset
from grc.modules.connectors import sync_runner
from grc.modules.connectors.providers import msteams, slack, smtp_email, webex, zoom
from grc.modules.risk_posture import telemetry as tel
from tests._connector_fakes import FakeHTTP, FakeResp

TOKENS = {"access_token": "tok", "expires_at": 9999999999}


@pytest.fixture()
def db(monkeypatch):
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[ITAsset.__table__, AuditLog.__table__])
    import grc.services.asset_criticality as crit
    monkeypatch.setattr(crit, "recompute_for_asset", lambda *a, **k: None)
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    yield s
    s.close()


@pytest.fixture()
def fake(monkeypatch):
    return FakeHTTP(monkeypatch)


def _conn(provider):
    return SimpleNamespace(id=9, tenant_id=1, category="collab", integration_type=provider,
                           provider_config={}, last_sync_at=None)


def _factors(asset):
    cat = tel.catalog()
    t = tel.asset_telemetry(asset, {"now": datetime.utcnow(), "by_asset": {}}, tel.default_config(cat), cat=cat)
    return {f["factor"]: f for f in t["factors"]}


# ─── Slack ─────────────────────────────────────────────────────────────

def _slack_routes(fake, *, access_logs_paid=True):
    ok = lambda body: FakeResp(json={"ok": True, **body})  # noqa: E731
    fake.add("POST", "/api/auth.test", ok({"url": "https://bank.slack.com/", "team": "Bank", "user": "caiva-bot",
                                          "team_id": "T1", "user_id": "UB1", "bot_id": "B1"}))
    fake.add("POST", "/api/team.info", ok({"team": {"id": "T1", "name": "Bank", "domain": "bank",
                                                    "email_domain": "bank.example", "icon": {"image_34": "https://a/34.png"}}}))
    fake.add("POST", "/api/team.preferences.list", ok({"display_real_names": True, "disable_file_uploads": "allow_all",
                                                      "msg_edit_window_mins": 15, "who_can_post_general": "admins"}))
    fake.add("POST", "/api/team.profile.get", ok({"profile": {"fields": [{"id": "Xf1", "label": "Department",
                                                                          "type": "options_list", "ordering": 0}]}}))
    fake.add("POST", "/api/bots.info", ok({"bot": {"id": "B1", "deleted": False, "name": "caiva", "app_id": "A1",
                                                   "updated": 1765600000, "user_id": "UB1"}}))
    fake.add("POST", "/api/team.billableInfo", ok({"billable_info": {"U1": {"billing_active": True},
                                                                     "U2": {"billing_active": False}}}))
    fake.add("POST", "/api/team.integrationLogs", lambda m, u, kw: FakeResp(json={
        "ok": True, "paging": {"count": 1000, "total": 2, "page": int(kw["data"]["page"]), "pages": 2},
        "logs": [{"service_id": "S1", "service_type": "Google Drive", "user_id": "U1", "user_name": "Jane Doe",
                  "channel": "C1", "date": "1392163200", "change_type": "enabled", "scope": "incoming-webhook",
                  "page": kw["data"]["page"]}]}))
    fake.add("POST", "/api/team.accessLogs", FakeResp(json={"ok": True, "paging": {"pages": 1}, "logins": [
        {"user_id": "U1", "username": "jane", "date_first": 1422922864, "date_last": 1422922864, "count": 1,
         "ip": "10.0.0.5", "user_agent": "SlackWeb", "isp": "BankNet", "country": "PK", "region": "SD"}]})
             if access_logs_paid else FakeResp(json={"ok": False, "error": "paid_only"}))


def _slack(**creds):
    return slack.META.adapter_cls(console_url=None, credentials={"bot_token": "xoxb-1", **creds}, config={})


def test_slack_workspace_lands_on_the_matching_asset_with_logs_in_history(fake, db):
    known = ITAsset(tenant_id=1, name="bank.slack.com", host_name="bank.slack.com", asset_type="application")
    db.add(known)
    db.commit()
    _slack_routes(fake)
    res = sync_runner._dispatch_sync(_slack(admin_token="xoxp-admin"), _conn("slack"), db)
    assert res.success, res.errors
    assert db.query(ITAsset).count() == 1 and res.details["workspace_asset_id"] == known.id   # linked, not duplicated
    assert "unmatched" not in res.details
    db.refresh(known)
    data = known.platform_properties["connector_slack"]["data"]
    assert data["team_name"] == "Bank" and data["file_uploads"] == "allow_all" and data["edit_window_mins"] == 15
    assert data["email_domain"] == "bank.example"                         # sign-up domain, not an address
    assert res.details["workspace"]["team.email_domain"] == "bank.example"
    assert data["members"] == 2 and data["billable_members"] == 1 and data["bot_app_id"] == "A1"
    logs = res.details["reports"]["integration_logs"]
    assert logs["count"] == 2                                              # both pages followed
    assert res.details["reports"]["access_logs"]["rows"][0]["country"] == "PK"
    kept = str(res.details["reports"]) + str(res.details["workspace"])
    assert "Jane" not in kept and "'jane'" not in kept and "caiva-bot" not in kept  # people's names never kept
    # read methods are form-encoded; admin reads use the admin token, workspace reads the bot token
    _, kw = fake.last("POST", "/api/team.accessLogs")
    assert kw["headers"]["Authorization"] == "Bearer xoxp-admin" and "json" not in kw
    _, kw = fake.last("POST", "/api/team.info")
    assert kw["headers"]["Authorization"] == "Bearer xoxb-1"
    assert res.details["extra_reads"]["admin.teams.settings.info"].startswith("not read: Enterprise Grid")


def test_slack_unmatched_workspace_is_counted_and_a_paid_report_is_a_note(fake, db):
    _slack_routes(fake, access_logs_paid=False)
    res = sync_runner._dispatch_sync(_slack(), _conn("slack"), db)
    assert res.success and not res.errors
    assert db.query(ITAsset).count() == 0                                  # a vendor cloud workspace is never created
    assert res.details["unmatched"] == {"workspace": 1}
    assert res.details["workspace"]["team.name"] == "Bank"                 # still kept on the sync history
    assert res.details["extra_reads"]["team.accessLogs"] == "not read: Slack team.accessLogs failed: paid_only"
    assert "access_logs" not in res.details["reports"]


# ─── Microsoft Teams: tenant + Teams Rooms devices ──────────────────────

ORG = {"id": "TEN-1", "displayName": "Bank Ltd", "tenantType": "AAD", "countryLetterCode": "PK",
       "createdDateTime": "2015-01-01T00:00:00Z", "onPremisesSyncEnabled": True,
       "technicalNotificationMails": ["it-admin@bank.example"], "businessPhones": ["+92 21 000"],
       "verifiedDomains": [{"name": "bank.onmicrosoft.com", "isInitial": True, "isDefault": False},
                           {"name": "bank.example", "isInitial": False, "isDefault": True}],
       "directorySizeQuota": {"used": 1200, "total": 300000}}
TEAMS_DEVICES = [{"id": "TD-1", "deviceType": "teamsRoom", "healthStatus": "critical", "activityState": "idle",
                  "companyAssetTag": "AT-77", "createdDateTime": "2025-01-01T00:00:00Z", "notes": "Ask Jane",
                  "currentUser": {"id": "U9", "displayName": "Jane Doe"}, "createdBy": {"user": {"displayName": "Admin"}},
                  "hardwareDetail": {"serialNumber": "TR-SN-1", "uniqueId": "UQ1", "macAddresses": ["AA-BB-CC-00-11-22"],
                                     "manufacturer": "Yealink", "model": "MVC640"}},
                 {"id": "TD-2", "deviceType": "teamsPanel", "healthStatus": "healthy", "hardwareDetail": {}}]
HEALTH = {"id": "TD-1", "connection": {"connectionStatus": "connected"},
          "loginStatus": {"teamsConnection": {"connectionStatus": "connected"}},
          "softwareUpdateHealth": {"operatingSystemSoftwareUpdateStatus": {
              "softwareFreshness": "updateAvailable", "currentVersion": "10.0.22621.4317", "availableVersion": "23H2"}}}


def _teams():
    return msteams.META.adapter_cls(console_url=None, credentials={"client_id": "c", "client_secret": "s"},
                                    config={"ms_tenant_id": "t"}, oauth_tokens=dict(TOKENS))


def _teams_routes(fake):
    fake.add("GET", "/v1.0/organization", FakeResp(json={"value": [ORG]}))
    fake.add("GET", "/v1.0/teamwork", FakeResp(json={"id": "tw", "isTeamsEnabled": True, "region": "EU"}))
    fake.add("GET", "/beta/teamwork/devices/TD-1/health", FakeResp(json=HEALTH))
    fake.add("GET", "/beta/teamwork/devices/TD-2/health", FakeResp(status=404, json={}))
    fake.add("GET", "/beta/teamwork/devices", FakeResp(json={"value": TEAMS_DEVICES}))


def test_teams_devices_and_tenant_land_on_matching_assets(fake, db):
    room = ITAsset(tenant_id=1, name="board-room-pc", asset_type="infrastructure", serial_number="TR-SN-1")
    apex = ITAsset(tenant_id=1, name="bank.example", host_name="bank.example", asset_type="domain")
    db.add_all([room, apex])
    db.commit()
    _teams_routes(fake)
    res = sync_runner._dispatch_sync(_teams(), _conn("msteams"), db)
    assert res.success, res.errors
    assert res.details["assets"]["updated"] == 1                          # the room PC matched by serial
    assert res.details["unmatched"] == {"devices without an identity": 1}  # TD-2: no serial / MAC / name / IP
    db.refresh(room)
    data = room.platform_properties["connector_msteams"]["data"]
    assert data["health_status"] == "critical" and data["os_freshness"] == "updateAvailable"
    assert (room.manufacturer, room.model, room.primary_mac) == ("Yealink", "MVC640", "aa:bb:cc:00:11:22")
    assert room.os_version == "10.0.22621.4317"
    assert "Jane" not in str(room.platform_properties)
    by = _factors(room)
    assert by["msteams__health_status"]["score"] == 1.0 and by["msteams__os_freshness"]["score"] == 1.0
    db.refresh(apex)                                                         # the tenant, on its default domain
    tenant = apex.platform_properties["connector_msteams"]["data"]
    assert tenant["tenant_name"] == "Bank Ltd" and tenant["teams_region"] == "EU" and tenant["directory_sync"] is True
    assert "it-admin@" not in str(res.details) and "+92 21" not in str(res.details)
    assert res.details["extra_reads"]["teamsAppSettings"].startswith("not read: ")


def test_teams_tenant_without_its_domain_asset_is_counted_not_created(fake, db):
    _teams_routes(fake)
    res = sync_runner._dispatch_sync(_teams(), _conn("msteams"), db)
    assert res.success
    assert res.details["unmatched"] == {"devices without an identity": 1, "workspace": 1}
    assert not db.query(ITAsset).filter(ITAsset.host_name == "bank.example").count()
    assert res.details["workspace"]["organization.displayName"] == "Bank Ltd"


# ─── Webex org + admin audit events; Zoom account settings + operation logs ─────

def test_webex_org_and_admin_audit_events_in_history(fake, db):
    fake.add("GET", "/v1/people/me", FakeResp(json={"id": "P1", "orgId": "ORG-1"}))
    fake.add("GET", "/v1/organizations/ORG-1", FakeResp(json={"id": "ORG-1", "displayName": "Bank", "created": "2015-01-01T00:00:00Z"}))
    fake.add("GET", "/v1/adminAudit/events", FakeResp(json={"items": [{
        "id": "E1", "created": "2026-12-01T00:00:00Z", "actorOrgId": "ORG-1", "actorId": "A1",
        "data": {"actorName": "Jane Admin", "actorEmail": "jane@bank.example", "targetName": "John User",
                 "eventCategory": "USERS", "actionText": "Jane Admin modified a user", "actorIp": "10.0.0.9",
                 "targetType": "USER", "targetId": "U7"}}]}))
    fake.add("GET", "/v1/devices", FakeResp(status=403, json={}))
    a = webex.META.adapter_cls(console_url=None, credentials={"access_token": "wx"}, config={})
    res = sync_runner._dispatch_sync(a, _conn("webex"), db)
    assert res.success and res.details["workspace"]["organization.displayName"] == "Bank"
    assert res.details["unmatched"] == {"workspace": 1}                    # an org has no host to match
    row = res.details["reports"]["admin_audit_events"]["rows"][0]
    assert row["data.eventCategory"] == "USERS" and "jane@" not in str(res.details) and "John User" not in str(res.details)
    _, kw = fake.last("GET", "/v1/adminAudit/events")
    assert kw["params"]["orgId"] == "ORG-1" and kw["params"]["max"] == 200


def test_zoom_account_settings_and_operation_logs_in_history(fake, db):
    fake.add("GET", "/v2/users/sec@bank.example", FakeResp(json={"id": "U1"}))
    fake.add("GET", "/v2/rooms", FakeResp(status=403, json={"code": 4711}))
    fake.add("GET", "/v2/accounts/me/settings", lambda m, u, kw: FakeResp(json=(
        {"in_meeting": {"waiting_room": True}, "security": {"password_requirement": {"minimum_password_length": 8}}}
        if (kw.get("params") or {}).get("option") == "security" else
        {"schedule_meeting": {"host_video": False}, "recording": {"cloud_recording": True}})))
    fake.add("GET", "/v2/report/operationlogs", FakeResp(json={"next_page_token": "", "operation_logs": [
        {"time": "2026-12-01T00:00:00Z", "operator": "jane@bank.example", "category_type": "Zoom Rooms",
         "action": "Update", "operation_detail": "Room settings changed"}]}))
    a = zoom.META.adapter_cls(console_url=None, credentials={"client_id": "c", "client_secret": "s"},
                              config={"zoom_account_id": "acc", "organiser_email": "sec@bank.example"},
                              oauth_tokens=dict(TOKENS))
    res = sync_runner._dispatch_sync(a, _conn("zoom"), db)
    assert res.success and "403" in res.details["devices_error"]
    assert res.details["workspace"]["account_settings.recording.cloud_recording"] is True
    assert res.details["workspace"]["account_security.in_meeting.waiting_room"] is True
    assert res.details["reports"]["operation_logs"]["rows"][0]["category_type"] == "Zoom Rooms"
    assert "jane@" not in str(res.details)


# ─── SMTP: the bank's relay ────────────────────────────────────────────

class _Sock:
    def getpeername(self):
        return ("10.60.0.25", 587)


class _Relay:
    """smtplib.SMTP stand-in: what a real relay answers to connect + EHLO."""
    def __init__(self, host, port, timeout=None, context=None):
        self.greeting = (220, b"mail.bank.example ESMTP Postfix")
        self.ehlo_resp = b"mail.bank.example\nPIPELINING\nSIZE 35882577\nAUTH PLAIN LOGIN"
        self.esmtp_features = {"pipelining": "", "size": "35882577", "auth": " PLAIN LOGIN"}
        self.sock = _Sock()

    def ehlo(self):
        return 250, self.ehlo_resp

    def starttls(self, context=None):
        return 220, b"ready"

    def login(self, *a):
        return 235, b"ok"

    def quit(self):
        return 221, b"bye"


def _smtp(host):
    return smtp_email.META.adapter_cls(console_url=None, credentials={},
                                       config={"smtp_host": host, "security": "none", "from_address": "a@b.example"})


def test_smtp_relay_lands_on_its_asset_and_scores_plaintext(monkeypatch, db):
    monkeypatch.setattr(smtp_email, "_PinnedSMTP", _Relay)
    known = ITAsset(tenant_id=1, name="mail.bank.example", host_name="mail.bank.example", asset_type="infrastructure")
    db.add(known)
    db.commit()
    a = _smtp("mail.bank.example")
    monkeypatch.setattr(a, "test_connection", lambda: SimpleNamespace(success=True, message="ok", details={}))
    res = sync_runner._dispatch_sync(a, _conn("smtp_email"), db)
    assert res.success, res.errors
    assert db.query(ITAsset).count() == 1 and res.details["assets"]["updated"] == 1
    db.refresh(known)
    data = known.platform_properties["connector_smtp_email"]["data"]
    assert data["banner"] == "mail.bank.example ESMTP Postfix" and data["max_size"] == "35882577"
    assert data["auth_mechanisms"] == ["LOGIN", "PLAIN"] and data["encrypted"] is False
    assert known.ip_address == "10.60.0.25"
    assert _factors(known)["smtp_email__encrypted"]["score"] == 1.0


def test_smtp_public_mail_service_is_not_an_asset(monkeypatch):
    monkeypatch.setattr(smtp_email, "_PinnedSMTP", _Relay)
    assert _smtp("smtp.office365.com").fetch_devices() == []
    assert smtp_email._cert_time("Jun  1 12:00:00 2030 GMT").startswith("2030-06-01T12:00:00")
