"""Two-way Help Desk <-> ITSM sync (itsm_integrations.sync_engine) against strict, stateful
mocks of all nine ticketing connectors (tests/itsm_sync_mocks.py + the real-HTTP CA SDM
mock): outbound create + update, comments both ways, inbound poll, loop prevention,
conflict rules, failure + retry, webhook verification (accepted / rejected) per provider,
and the vulnerability-ticket path. The Help Desk write operations (set_status / update /
assign) are replaced by small fakes that change the ticket the same way."""
import base64
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (
    Base, HDAgent, HDAttachment, HDCommunication, HDItsmSyncConfig, HDItsmSyncLog, HDItsmTicketLink, HDTicket,
    HDTicketActivity, HDTicketComment, HDTicketPriority, HDTicketStatus, IntegrationConnection, Team, VulnTicketLink,
)
from grc.modules.connectors.registry import get_provider_meta
from grc.modules.helpdesk_native import tickets as T
from grc.modules.itsm_integrations import sync_config as C
from grc.modules.itsm_integrations import sync_engine as E
from grc.services.connector_credentials import encrypt_credentials

from tests import ca_sdm_mock
from tests import itsm_sync_mocks as M

TID = 1
PROVIDERS = sorted(M.MOCKS) + ["broadcom_service_desk"]
assert len(PROVIDERS) == 9


@pytest.fixture()
def db(monkeypatch):
    monkeypatch.setenv("SESSION_SECRET", "test-secret")
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[m.__table__ for m in (
        HDTicket, HDTicketStatus, HDTicketPriority, Team, HDAgent, HDCommunication, HDTicketComment, HDTicketActivity,
        HDAttachment, HDItsmSyncConfig, HDItsmTicketLink, HDItsmSyncLog, IntegrationConnection, VulnTicketLink)])
    s = sessionmaker(bind=engine)()
    for i, (label, cat) in enumerate((("New", "Open"), ("In Progress", "Open"), ("On Hold", "Paused"), ("Resolved", "Resolved"))):
        s.add(HDTicketStatus(tenant_id=TID, label_agent=label, category=cat, order=i, enabled=True, is_initial=i == 0))
    for i, (name, level) in enumerate((("P1", "Urgent"), ("P2", "High"), ("P3", "Medium"), ("P4", "Low")), start=1):
        s.add(HDTicketPriority(tenant_id=TID, name=name, level=level, rank=i))
    s.add(Team(tenant_id=TID, name=M.GROUP))
    s.add(HDAgent(tenant_id=TID, user=M.AGENT, agent_name="Agent", is_active=True))
    s.commit()
    yield s
    s.close()


@pytest.fixture()
def hd(monkeypatch):
    """Help Desk writes: change the ticket like the real operations, and record the calls."""
    calls = []

    def set_status(db, tid, name, label, actor_email=None):
        st = db.query(HDTicketStatus).filter_by(tenant_id=tid, label_agent=label).first()
        t = db.get(HDTicket, int(name))
        t.status_id, t.status_category = st.id, st.category
        db.commit()
        calls.append(("status", label, actor_email))
        T._emit("status_changed", db, tid, t)  # the real op emits: the origin tag must stop a sync-back
        return {"ok": True}

    def update(db, tid, name, payload, actor_email=None):
        t = db.get(HDTicket, int(name))
        t.priority_id = db.query(HDTicketPriority).filter_by(tenant_id=tid, name=payload["priority"]).first().id
        db.commit()
        calls.append(("priority", payload["priority"], actor_email))
        return {"ok": True}

    def assign(db, tid, name, agent=T._UNSET, team=T._UNSET, actor_email=None):
        t = db.get(HDTicket, int(name))
        if agent is not T._UNSET:
            t.assigned_agent = agent
        if team is not T._UNSET:
            t.agent_group_id = db.query(Team).filter_by(tenant_id=tid, name=team).first().id
        db.commit()
        calls.append(("assign", agent if agent is not T._UNSET else team, actor_email))
        return {"ok": True}

    monkeypatch.setattr(T, "set_status", set_status)
    monkeypatch.setattr(T, "update", update)
    monkeypatch.setattr(T, "assign", assign)
    monkeypatch.setattr(T, "_emit", lambda event, db, tid, t: E.on_event(db, tid, event, t))
    return calls


class CaSdm:
    """The real-HTTP CA SDM mock behind the same test helpers as itsm_sync_mocks."""
    provider = "broadcom_service_desk"
    credentials = {"username": ca_sdm_mock.USER, "password": ca_sdm_mock.PASSWORD}
    config = {}
    group_value = M.GROUP

    def install(self, monkeypatch):
        monkeypatch.setenv("ALLOW_PRIVATE_CONNECTOR_HOSTS", "127.0.0.1")
        self.srv, self.state, self.base = ca_sdm_mock.serve()
        return self

    @property
    def writes(self):
        return sum(1 for r in self.state.requests if not r.startswith(("GET", "POST rest_access")))

    def _in(self, rid):
        return next(r for r in self.state.objs["in"] if r["ref_num"] == rid)

    def view(self, rid):
        r = self._in(rid)
        name = lambda v: (v or {}).get("@COMMON_NAME") if isinstance(v, dict) else v  # noqa: E731
        logs = [a for a in self.state.objs["alg"] if (a.get("call_req_id") or {}).get("@id") == r["@id"]]
        return {"status": name(r.get("status")), "priority": name(r.get("priority")), "group": name(r.get("group")),
                "assignee": None, "resolution": None,
                "comments": [(a["description"], not a.get("internal")) for a in logs]}

    def ext_set(self, rid, f, v):
        self._in(rid)[f] = {"@COMMON_NAME": v}
        self._in(rid)["last_mod_dt"] = int(datetime.now(timezone.utc).timestamp()) + 60

    def ext_comment(self, rid, text, public):
        self.state.add("alg", {"call_req_id": {"@id": self._in(rid)["@id"]}, "type": {"@REL_ATTR": "LOG"},
                               "description": text, "internal": 0 if public else 1, "time_stamp": 1})


@pytest.fixture()
def tool(monkeypatch, request):
    mock = CaSdm() if request.param == "broadcom_service_desk" else M.MOCKS[request.param]()
    mock.install(monkeypatch)
    yield mock
    if isinstance(mock, CaSdm):
        mock.srv.shutdown()


def connect(db, mock, *, enabled=True):
    conn = IntegrationConnection(tenant_id=TID, integration_type=mock.provider, category="ticketing",
                                 connection_name=f"{mock.provider} prod", console_url=mock.base,
                                 encrypted_credentials=encrypt_credentials(mock.credentials),
                                 provider_config=dict(mock.config), is_active=True)
    db.add(conn)
    db.commit()
    cfg = E.config_row(db, TID, conn)
    cfg.enabled = enabled
    if mock.group_value:
        cfg.group_map = [{"hd": M.GROUP, "ext": mock.group_value}]
    db.commit()
    return conn, cfg


def ticket(db, status="New", priority="P2"):
    st = db.query(HDTicketStatus).filter_by(label_agent=status).first()
    pr = db.query(HDTicketPriority).filter_by(name=priority).first()
    team = db.query(Team).first()
    t = HDTicket(tenant_id=TID, subject="Core switch flapping", description="<p>Port 24 flaps</p>",
                 status_id=st.id, status_category=st.category, priority_id=pr.id, agent_group_id=team.id,
                 assigned_agent=M.AGENT, updated_at=datetime.utcnow() - timedelta(hours=1))
    db.add(t)
    db.commit()
    return t


def cls_of(mock):
    return get_provider_meta(mock.provider).adapter_cls


def logs(db, **kw):
    return db.query(HDItsmSyncLog).filter_by(**kw).all()


# ── the full round trip, per provider ──────────────────────────────────────

@pytest.mark.parametrize("tool", PROVIDERS, indirect=True)
def test_round_trip_out_in_without_echo(db, hd, tool):
    conn, cfg = connect(db, tool)
    cls = cls_of(tool)
    writable = E.adapter_for(conn).writable
    t = ticket(db)
    db.add(HDCommunication(tenant_id=TID, reference_ticket_id=t.id, sent_or_received="Sent", sender=M.AGENT,
                           content="<p>Looking at it now</p>"))
    db.add(HDTicketComment(tenant_id=TID, reference_ticket_id=t.id, commented_by=M.AGENT, content="<p>Suspect the SFP</p>"))
    db.commit()

    # OUT: create + first sync sends status, priority, assignee, group and the conversation
    link = E.create_external(db, TID, conn, cfg, t)
    rid = link.external_id
    v = tool.view(rid)
    assert v["status"] == cls.status_defaults["new"]
    assert v["priority"] == cls.priority_defaults["high"]
    if "assignee" in writable:
        assert v["assignee"] == M.AGENT
    if "group" in writable:
        assert v["group"] == tool.group_value
    texts = [(c[0], c[1]) for c in v["comments"]]
    assert any("Looking at it now" in c and pub for c, pub in texts)
    assert any("Suspect the SFP" in c and not pub for c, pub in texts)
    assert logs(db, action="create", result="ok")

    # loop prevention: nothing changed, nothing is written
    before = tool.writes
    assert E.reconcile(db, TID, conn, cfg, link)["ok"]
    assert tool.writes == before

    # OUT update: a Help Desk status + priority change reaches the tool
    t.status_id = db.query(HDTicketStatus).filter_by(label_agent="On Hold").first().id
    t.priority_id = db.query(HDTicketPriority).filter_by(name="P1").first().id
    db.commit()
    E.reconcile(db, TID, conn, cfg, link)
    v = tool.view(rid)
    assert v["status"] == cls.status_defaults["on_hold"]
    assert v["priority"] == cls.priority_defaults["critical"]

    # IN (poll): the tool resolves it, drops the priority and adds a comment
    tool.ext_set(rid, "status", cls.status_defaults["resolved"])
    tool.ext_set(rid, "priority", cls.priority_defaults["low"])
    tool.ext_comment(rid, "Replaced the SFP module", True)
    hd.clear()
    E.poll(db)
    db.refresh(t)
    assert t.status.label_agent == "Resolved" and t.priority.name == "P4"
    assert ("status", "Resolved", f"itsm:{tool.provider}") in hd
    label = get_provider_meta(tool.provider).label
    reply = db.query(HDCommunication).filter(HDCommunication.content.contains("Replaced the SFP module")).one()
    assert f"From {label}" in reply.content and reply.sender == label

    # ...and none of it is echoed back out
    before = tool.writes
    E.reconcile(db, TID, conn, cfg, link)
    assert tool.writes == before
    assert not [l for l in logs(db, result="error")]


@pytest.mark.parametrize("tool", ["servicenow", "jira_service_management", "zendesk", "freshservice", "halo_itsm", "topdesk"],
                         indirect=True)
def test_attachments_go_out(db, hd, tool, tmp_path, monkeypatch):
    from grc.modules.helpdesk_native import attachments
    monkeypatch.setattr(attachments, "ATTACH_ROOT", str(tmp_path))
    conn, cfg = connect(db, tool)
    t = ticket(db)
    key = "ab" * 16
    (tmp_path / str(TID)).mkdir()
    (tmp_path / str(TID) / key).write_bytes(b"switch log")
    db.add(HDAttachment(tenant_id=TID, ticket_id=t.id, filename="switch.log", content_type="text/plain",
                        size_bytes=10, storage_key=key))
    db.commit()
    link = E.create_external(db, TID, conn, cfg, t)
    assert tool.view(link.external_id)["files"] == ["switch.log"]
    E.reconcile(db, TID, conn, cfg, link)
    assert tool.view(link.external_id)["files"] == ["switch.log"]  # sent once


# ── conflicts ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("tool", ["servicenow"], indirect=True)
@pytest.mark.parametrize("rule,hd_newer,winner", [
    ("hd_wins", False, "help_desk"), ("external_wins", True, "external"),
    ("latest_wins", True, "help_desk"), ("latest_wins", False, "external")])
def test_conflict_rule(db, hd, tool, rule, hd_newer, winner):
    conn, cfg = connect(db, tool)
    cfg.conflict_rule = rule
    t = ticket(db)
    link = E.create_external(db, TID, conn, cfg, t)
    # both sides change the priority before the next sync (the mock's record time is 2026-11-28 10:00 UTC)
    t.priority_id = db.query(HDTicketPriority).filter_by(name="P1").first().id
    db.commit()
    t.updated_at = datetime(2026, 11, 28, 11 if hd_newer else 9)
    db.commit()
    tool.ext_set(link.external_id, "priority", "4")
    E.reconcile(db, TID, conn, cfg, link)
    db.refresh(t)
    if winner == "help_desk":
        assert tool.view(link.external_id)["priority"] == "1" and t.priority.name == "P1"
    else:
        assert t.priority.name == "P4" and tool.view(link.external_id)["priority"] == "4"
    (c,) = logs(db, action="conflict")
    assert c.result == "conflict" and c.detail["winner"] == winner and c.detail["rule"] == rule
    before = tool.writes
    E.reconcile(db, TID, conn, cfg, link)  # settled: no ping-pong
    assert tool.writes == before


def test_default_rule_is_latest_wins(db):
    conn = IntegrationConnection(tenant_id=TID, integration_type="servicenow", category="ticketing",
                                 connection_name="sn", console_url="https://x")
    db.add(conn)
    db.commit()
    assert E.config_row(db, TID, conn).conflict_rule == "latest_wins"


# ── failures, retry, mapping gaps, directions ──────────────────────────────

@pytest.mark.parametrize("tool", ["servicenow"], indirect=True)
def test_failed_push_is_kept_and_retry_sends_it(db, hd, tool, monkeypatch):
    conn, cfg = connect(db, tool)
    t = ticket(db)
    link = E.create_external(db, TID, conn, cfg, t)
    real = tool.route
    monkeypatch.setattr(tool, "route", lambda m, p, q, kw: M.Resp(500, {}) if m == "PATCH" else real(m, p, q, kw))
    t.priority_id = db.query(HDTicketPriority).filter_by(name="P1").first().id
    db.commit()
    assert not E.reconcile(db, TID, conn, cfg, link)["ok"]
    E.reconcile(db, TID, conn, cfg, link)  # the same failure again is not a second log row
    (err,) = logs(db, result="error", action="priority")
    assert "500" in err.error and M.SECRET not in err.error
    monkeypatch.setattr(tool, "route", real)
    assert E.retry(db, TID, err.id, "admin@x")["ok"]
    assert tool.view(link.external_id)["priority"] == "1"
    assert db.get(HDItsmSyncLog, err.id).retried_at is not None


@pytest.mark.parametrize("tool", ["zendesk"], indirect=True)
def test_unmapped_value_is_skipped_and_out_only_direction_ignores_inbound(db, hd, tool):
    conn, cfg = connect(db, tool)
    cfg.directions = {**E.DEFAULT_DIRECTIONS, "priority": "out"}
    cfg.group_map = []  # no row for the Network team
    db.commit()
    t = ticket(db)
    link = E.create_external(db, TID, conn, cfg, t)
    assert tool.view(link.external_id)["group"] is None
    assert "no mapping" in logs(db, action="group", result="skipped")[0].error
    tool.ext_set(link.external_id, "priority", "low")
    E.reconcile(db, TID, conn, cfg, link)
    db.refresh(t)
    assert t.priority.name == "P2"  # out-only: the tool's change is not applied here


@pytest.mark.parametrize("tool", ["jira_service_management"], indirect=True)
def test_resolution_goes_out_as_a_comment_where_there_is_no_field(db, hd, tool):
    conn, cfg = connect(db, tool)
    t = ticket(db)
    link = E.create_external(db, TID, conn, cfg, t)
    t.resolution_details = "Firmware 9.3 fixed it"
    db.commit()
    E.reconcile(db, TID, conn, cfg, link)
    assert ("Resolution: Firmware 9.3 fixed it", True) in tool.view(link.external_id)["comments"]
    E.reconcile(db, TID, conn, cfg, link)
    assert [c for c in tool.view(link.external_id)["comments"] if c[0].startswith("Resolution")] == \
        [("Resolution: Firmware 9.3 fixed it", True)]
    assert not db.query(HDCommunication).filter(HDCommunication.content.contains("Firmware")).all()  # not imported back


# ── event hook + origin tag ────────────────────────────────────────────────

@pytest.mark.parametrize("tool", ["servicenow"], indirect=True)
def test_auto_create_on_ticket_created_and_origin_tag(db, hd, tool, monkeypatch):
    conn, cfg = connect(db, tool)
    cfg.auto_create = True
    db.commit()
    started = []

    class Now:  # run the background job inline
        def __init__(self, target, args, daemon):
            self.target, self.args = target, args

        def start(self):
            started.append(self.args[2])
            self.target(*self.args)

    monkeypatch.setattr(E.threading, "Thread", Now)
    t = ticket(db)
    assert E.on_event(db, TID, "ticket_created", t) == 1
    link = db.query(HDItsmTicketLink).one()
    assert link.ticket_id == t.id and link.external_id in tool.recs
    token = E._INBOUND.set(True)
    try:
        assert E.on_event(db, TID, "status_changed", t) == 0  # inbound writes never trigger a sync-back
    finally:
        E._INBOUND.reset(token)
    cfg.enabled = False
    db.commit()
    assert E.on_event(db, TID, "status_changed", t) == 0


# ── webhooks ───────────────────────────────────────────────────────────────

def _signed(mode, secret, body):
    if mode == "hub_sha256":
        return {"X-Hub-Signature": "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()}
    if mode == "zendesk":
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        sig = base64.b64encode(hmac.new(secret.encode(), ts.encode() + body, hashlib.sha256).digest()).decode()
        return {"X-Zendesk-Webhook-Signature": sig, "X-Zendesk-Webhook-Signature-Timestamp": ts}
    return {"X-CAIVA-Token": secret}


_PAYLOAD = {"servicenow": lambda rid: {"number": rid}, "jira_service_management": lambda rid: {"issue": {"key": rid}},
            "zendesk": lambda rid: {"ticket_id": rid}, "freshservice": lambda rid: {"ticket_id": rid},
            "manageengine_sdp": lambda rid: {"request_id": rid}, "halo_itsm": lambda rid: {"id": int(rid)},
            "bmc_remedy": lambda rid: {"incident_number": rid}, "topdesk": lambda rid: {"id": rid}}


@pytest.mark.parametrize("tool", PROVIDERS, indirect=True)
def test_webhook_verified_or_rejected(db, hd, tool):
    conn, cfg = connect(db, tool)
    cls = cls_of(tool)
    t = ticket(db)
    link = E.create_external(db, TID, conn, cfg, t)
    if not cls.webhook_mode:  # CA SDM: poll only, honestly
        assert E.handle_webhook(db, conn, b"{}", {})[0] == 404
        with pytest.raises(ValueError):
            C.rotate_secret(db, TID, conn)
        return
    secret = C.rotate_secret(db, TID, conn)
    assert secret not in (cfg.webhook_secret_enc or "")
    body = json.dumps(_PAYLOAD[tool.provider](link.external_id)).encode()

    status, _, job = E.handle_webhook(db, conn, body, _signed(cls.webhook_mode, "wrong-secret", body))
    assert status == 401 and job is None
    assert logs(db, action="webhook", result="rejected")

    tool.ext_set(link.external_id, "status", cls.status_defaults["on_hold"])
    status, out, job = E.handle_webhook(db, conn, body, _signed(cls.webhook_mode, secret, body))
    assert (status, out, job) == (202, {"matched": True}, ("link", link.id))
    E.run_webhook_job(db, conn, job)  # what the endpoint runs in the background
    db.refresh(t)
    assert t.status.label_agent == "On Hold"


def test_token_webhook_also_takes_an_hmac_signature_and_zendesk_rejects_stale_timestamps():
    body = b'{"number": "INC1"}'
    sig = "sha256=" + hmac.new(b"s3", body, hashlib.sha256).hexdigest()
    assert E.verify_webhook("token", "s3", body, {"x-caiva-signature": sig})
    assert not E.verify_webhook("token", "s3", body + b" ", {"x-caiva-signature": sig})
    assert not E.verify_webhook("token", None, body, {"x-caiva-token": ""})
    old = (datetime.now(timezone.utc) - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    stale = base64.b64encode(hmac.new(b"s3", old.encode() + body, hashlib.sha256).digest()).decode()
    assert not E.verify_webhook("zendesk", "s3", body, {"X-Zendesk-Webhook-Signature": stale,
                                                       "X-Zendesk-Webhook-Signature-Timestamp": old})


@pytest.mark.parametrize("tool", ["servicenow"], indirect=True)
def test_webhook_for_a_pushed_vulnerability_refreshes_its_status(db, hd, tool, monkeypatch):
    conn, cfg = connect(db, tool)
    secret = C.rotate_secret(db, TID, conn)
    db.add(VulnTicketLink(tenant_id=TID, vulnerability_id=7, connection_id=conn.id, external_ticket_id="INC900"))
    db.commit()
    seen = []
    from grc.services import itsm_service
    monkeypatch.setattr(itsm_service, "sync_ticket_statuses", lambda db_, c: seen.append(c.id) or {})
    body = b'{"number": "INC900"}'
    status, _, job = E.handle_webhook(db, conn, body, {"X-CAIVA-Token": secret})
    assert status == 202 and job == ("vuln", conn.id)
    E.run_webhook_job(db, conn, job)
    assert seen == [conn.id]


def test_webhook_refused_while_sync_is_off(db):
    conn = IntegrationConnection(tenant_id=TID, integration_type="servicenow", category="ticketing",
                                 connection_name="sn", console_url="https://x")
    db.add(conn)
    db.commit()
    assert E.handle_webhook(db, conn, b"{}", {"X-CAIVA-Token": "x"})[0] == 409


# ── mapping screen ─────────────────────────────────────────────────────────

def test_suggested_maps_and_validation(db):
    conn = IntegrationConnection(tenant_id=TID, integration_type="servicenow", category="ticketing",
                                 connection_name="sn", console_url="https://x")
    db.add(conn)
    db.commit()
    cfg = E.config_row(db, TID, conn)
    assert cfg.status_map[:4] == [{"hd": "New", "ext": "1"}, {"hd": "In Progress", "ext": "2"},
                                  {"hd": "On Hold", "ext": "3"}, {"hd": "Resolved", "ext": "6"}]
    assert cfg.priority_map == [{"hd": "P1", "ext": "1"}, {"hd": "P2", "ext": "2"}, {"hd": "P3", "ext": "3"},
                                {"hd": "P4", "ext": "4"}]
    with pytest.raises(ValueError):
        C.save_config(db, TID, conn, {"priority_map": [{"hd": "Highest", "ext": "1"}]}, "a@x")  # not a DB priority
    with pytest.raises(ValueError):
        C.save_config(db, TID, conn, {"conflict_rule": "coin_flip"}, "a@x")
    with pytest.raises(ValueError):
        C.save_config(db, TID, conn, {"directions": {"status": "sideways"}}, "a@x")
    before, after = C.save_config(db, TID, conn, {"enabled": True, "group_map": [{"hd": M.GROUP, "ext": "Net Ops"}]}, "a@x")
    assert before["enabled"] is False and after["enabled"] is True
    assert E.map_out(cfg, "group", M.GROUP) == "Net Ops" and E.map_in(cfg, "group", "net ops") == M.GROUP


def test_every_ticketing_connector_is_two_way():
    from grc.modules.connectors.registry import list_providers
    keys = sorted(p.provider for p in list_providers("ticketing"))
    assert keys == sorted(PROVIDERS)
    for p in list_providers("ticketing"):
        cls = p.adapter_cls
        assert cls.get_record is not E.TicketingAdapter.get_record, p.provider
        assert cls.status_defaults and cls.priority_defaults, p.provider
