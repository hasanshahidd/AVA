"""Network alarm SMS / Telegram / WhatsApp channels: payloads, masking, validation, SMS rate limit + summary,
test-message endpoint. All HTTP is mocked."""
from datetime import datetime, timedelta

import pytest

from grc.modules.connectors import guarded_http
from grc.modules.netmon import alarms, channels
from tests.pg_scratch import scratch_session

SID, TOKEN = "AC" + "a" * 32, "b" * 32
TG = "123456789:" + "A" * 35


class _R:
    def __init__(self, status=200, body=None):
        self.status_code, self._b = status, body or {}

    def json(self):
        return self._b


@pytest.fixture
def http(monkeypatch):
    class Calls(list):
        status: list = []
    calls = Calls()
    calls.status = []

    def fake(method, url, **kw):
        calls.append((method, url, kw))
        return _R(calls.status.pop(0) if calls.status else 200, {"description": "Bad Request: chat not found"})
    monkeypatch.setattr(guarded_http, "request", fake)
    monkeypatch.setenv("FRONTEND_BASE_URL", "https://caiva.example.com")
    return calls


def _cfg(**sms):
    return {"sms": {"provider": "twilio", "to": ["+966501234567"], "twilio_sid": SID, "twilio_token": TOKEN,
                    "twilio_from": "+15551234567", "max_per_hour": 2, **sms},
            "telegram": {"bot_token": TG, "chat_id": "-100123"}, "min_severity": "major"}


def test_validation_and_sms_text(monkeypatch):
    monkeypatch.setenv("FRONTEND_BASE_URL", "https://caiva.example.com")
    ok = channels.validate(_cfg())
    assert ok["sms"]["to"] == ["+966501234567"] and channels.configured(ok) == ["sms", "telegram"]
    for bad, why in ((_cfg(to=["0501234567"]), "international"), (_cfg(twilio_sid="XX1"), "Account SID"),
                     (_cfg(twilio_token="short"), "auth token"), (_cfg(provider="gateway", gateway_url="http://x/{to}/{text}"), "https://"),
                     (_cfg(provider="gateway", gateway_url="https://x/send?to={to}"), "{text}"), (_cfg(max_per_hour=0), "between"),
                     ({"telegram": {"bot_token": "nope", "chat_id": "1"}}, "bot token"),
                     ({"telegram": {"bot_token": TG, "chat_id": "chat"}}, "chat ID"), ({"whatsapp_to": ["+1"]}, "international")):
        with pytest.raises(ValueError, match=__import__("re").escape(why)):
            channels.validate(bad)
    t = channels.sms_text("ALARM", "critical", "access-sw-03 is not answering " + "x" * 200, 42)
    assert len(t) <= 160 and t.startswith("CAIVA ALARM CRITICAL: access-sw-03") and t.endswith("nv=alarms&alarm=42")


def test_masking_round_trip():
    with scratch_session(full_schema=True) as db:
        from grc.models import Tenant
        db.add(Tenant(id=1, name="t1", slug="t1"))
        db.flush()
        pub = alarms.save_settings(db, 1, {"notify": _cfg(provider="gateway", gateway_url="https://sms.example/send?k=SECRET&to={to}&m={text}")}, "admin")
        n = pub["notify"]
        assert TOKEN not in str(pub) and TG not in str(pub) and "SECRET" not in str(pub)
        assert n["sms"]["twilio_token"].startswith("••••") and n["telegram"]["bot_token"].endswith(TG[-4:])
        # the form sends the masked values back unchanged: secrets kept
        alarms.save_settings(db, 1, {"notify": {**n, "min_severity": "critical"}}, "admin")
        stored = alarms.settings(db, 1)["notify"]
        assert stored["sms"]["twilio_token"] == TOKEN and stored["telegram"]["bot_token"] == TG
        assert "SECRET" in stored["sms"]["gateway_url"] and stored["min_severity"] == "critical"
        # a new value replaces; blanking Telegram turns it off
        alarms.save_settings(db, 1, {"notify": {"telegram": {"bot_token": "", "chat_id": ""}}}, "admin")
        assert channels.configured(alarms.settings(db, 1)["notify"]) == ["sms"]


def test_payloads_rate_limit_and_summary(http):
    from grc.models import NetNotifyLog, Tenant
    with scratch_session(full_schema=True) as db:
        db.add(Tenant(id=1, name="t1", slug="t1"))
        db.flush()
        alarms.save_settings(db, 1, {"notify": _cfg()}, "admin")
        t0 = datetime(2026, 12, 2, 10, 0)
        for i in range(4):
            alarms.raise_alarm(db, 1, f"down:{i}", kind="unreachable", source="poll", severity="critical",
                               title=f"access-sw-0{i} not answering", now=t0 + timedelta(minutes=i))
        sms = [c for c in http if "twilio" in c[1]]
        tg = [c for c in http if "telegram" in c[1]]
        assert len(sms) == 2 and len(tg) == 4                    # SMS capped at 2/hour, Telegram not limited
        m, url, kw = sms[0]
        assert m == "POST" and url.endswith(f"/Accounts/{SID}/Messages.json") and kw["auth"] == (SID, TOKEN)
        assert kw["data"]["To"] == "+966501234567" and kw["data"]["From"] == "+15551234567"
        assert len(kw["data"]["Body"]) <= 160 and "access-sw-00" in kw["data"]["Body"]
        assert tg[0][1] == f"https://api.telegram.org/bot{TG}/sendMessage" and tg[0][2]["json"]["chat_id"] == "-100123"
        assert db.query(NetNotifyLog).filter(NetNotifyLog.kind == "suppressed").count() == 2
        # still inside the hour: no summary yet
        assert channels.flush_sms_summary(db, 1, alarms.settings(db, 1)["notify"], t0 + timedelta(minutes=30)) == 0
        # the hour has room again: one summary SMS for both suppressed alarms, only once
        n = alarms.settings(db, 1)["notify"]
        assert channels.flush_sms_summary(db, 1, n, t0 + timedelta(minutes=70)) == 2
        body = [c for c in http if "twilio" in c[1]][-1][2]["data"]["Body"]
        assert body.startswith("CAIVA: 2 more network alarm messages") and len(body) <= 160
        assert channels.flush_sms_summary(db, 1, n, t0 + timedelta(minutes=75)) == 0


def test_gateway_and_errors_never_leak_secrets(http, monkeypatch):
    with scratch_session(full_schema=True) as db:
        from grc.models import Tenant
        db.add(Tenant(id=1, name="t1", slug="t1"))
        db.flush()
        cfg = channels.validate(_cfg(provider="gateway", gateway_url="https://sms.example/send?key=SECRET&to={to}&msg={text}"))
        http.status.extend([200, 400])                          # gateway ok, Telegram refuses
        errs = channels.send(db, 1, cfg, text="hello", sms="CAIVA ALARM: a & b")
        assert http[0][0] == "GET" and http[0][1] == "https://sms.example/send?key=SECRET&to=%2B966501234567&msg=CAIVA%20ALARM%3A%20a%20%26%20b"
        assert "chat not found" in errs["telegram"].lower() or "add the bot" in errs["telegram"]

        def boom(method, url, **kw):
            raise guarded_http.ConnectionError(f"cannot connect to {url}")
        monkeypatch.setattr(guarded_http, "request", boom)
        errs = channels.send(db, 1, cfg, text="hello", sms="x")
        assert "SECRET" not in str(errs) and TG not in str(errs) and "ConnectionError" in errs["sms"]


def test_whatsapp_reuses_helpdesk_channel(monkeypatch):
    from grc.models import HDWhatsAppChannel, Tenant
    from grc.modules.helpdesk_native import whatsapp as wa
    sent = []
    monkeypatch.setattr(wa, "send", lambda ch, n, t: sent.append((ch.tenant_id, n, t)))
    with scratch_session(full_schema=True) as db:
        db.add(Tenant(id=1, name="t1", slug="t1"))
        db.flush()
        cfg = channels.validate({"whatsapp_to": ["+966 50 123 4567"]})
        assert channels.send(db, 1, cfg, text="hi", sms="hi")["whatsapp"].startswith("WhatsApp is not connected")
        db.add(HDWhatsAppChannel(tenant_id=1, provider="twilio", enabled=True, channel_key="k" * 20))
        db.flush()
        assert channels.send(db, 1, cfg, text="hi", sms="hi") == {} and sent == [(1, "+966501234567", "hi")]


def test_test_endpoint_permission_and_unsaved_form(http):
    from grc.models import GRCUser, NetNotifyLog, Tenant
    from grc.modules.netmon import router
    route = next(r for r in router.router.routes if r.path == "/netmon/notify/test")
    assert router._require_execute in [d.dependency for d in route.dependencies]       # settings permission
    with scratch_session(full_schema=True) as db:
        db.add(Tenant(id=1, name="t1", slug="t1", primary_contact_email="boss@t1.test"))
        boss = GRCUser(username="boss", email="boss@t1.test", is_active=True)
        db.add(boss)
        db.flush()
        r = router.notify_test(router.NotifyTest(channel="telegram"), db, boss)
        assert r == {"ok": False, "error": "This channel is not filled in yet: complete it first."}
        r = router.notify_test(router.NotifyTest(channel="telegram", notify={"telegram": {"bot_token": TG, "chat_id": "@noc_alerts"}}), db, boss)
        assert r == {"ok": True, "error": None} and http[-1][2]["json"]["chat_id"] == "@noc_alerts"
        assert channels.configured(alarms.settings(db, 1)["notify"]) == []                 # the test never saves
        with pytest.raises(Exception) as e:
            router.notify_test(router.NotifyTest(channel="sms", notify={"sms": {"provider": "twilio", "to": ["12"]}}), db, boss)
        assert getattr(e.value, "status_code", None) == 422
        assert db.query(NetNotifyLog).filter(NetNotifyLog.kind == "test").count() == 1
