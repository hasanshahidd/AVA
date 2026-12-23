"""Ticketing connectors write nothing on assets (owner rule 22 Dec 2026: ticket priority is IT urgency, not
security, and the bank uses CAIVA's Help Desk). Every ticketing provider keeps no asset fields, so the sync
runs only the two-way ticket sync (auto-tickets out, statuses back): no asset-ticket or asset-module read,
no asset created or enriched. Vendor APIs are strict mocks (tests/vendor_mock.py) with no routes: any read
would show up in `calls`.
"""
import os

os.environ.setdefault("SESSION_SECRET", "test-connector-ticketing-asset-fields")

from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AuditLog, ITAsset
from grc.modules.connectors import sync_runner
from grc.modules.connectors.providers.bmc_remedy import BmcRemedyAdapter
from grc.modules.connectors.providers.broadcom_service_desk import BroadcomServiceDeskAdapter
from grc.modules.connectors.providers.freshservice import FreshserviceAdapter
from grc.modules.connectors.providers.halo_itsm import HaloAdapter
from grc.modules.connectors.providers.jira_service_management import JiraServiceManagementAdapter
from grc.modules.connectors.providers.manageengine_sdp import ManageEngineSdpAdapter
from grc.modules.connectors.providers.servicenow import ServiceNowAdapter
from grc.modules.connectors.providers.topdesk import TopdeskAdapter
from grc.modules.connectors.providers.zendesk import ZendeskAdapter
from grc.modules.connectors.registry import get_provider_meta
from grc.modules.risk_posture import telemetry as tel
from grc.services import itsm_service

from tests.vendor_mock import VendorMock


@pytest.fixture()
def db(monkeypatch):
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[ITAsset.__table__, AuditLog.__table__])
    # the status pull-back reads the Help Desk link tables: stubbed, but it must still run
    monkeypatch.setattr(itsm_service, "sync_ticket_statuses", lambda db, conn: {"synced": 2})
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    s.add_all([
        ITAsset(id=1, tenant_id=1, name="SRV01", host_name="srv01", serial_number="SN-1", ip_address="10.0.0.5",
                asset_type="server"),
        ITAsset(id=2, tenant_id=1, name="web", host_name="web", ip_address="10.0.0.7", asset_type="server"),
    ])
    s.commit()
    yield s
    s.close()


def _conn(provider):
    return SimpleNamespace(id=9, tenant_id=1, category="ticketing", integration_type=provider,
                           provider_config={}, last_sync_at=None, connection_name=provider)


def _sec(db, asset_id, provider):
    a = db.get(ITAsset, asset_id)
    db.refresh(a)
    return (a.platform_properties or {}).get(f"connector_{provider}")


def _sync(adapter, provider, db):
    return sync_runner._dispatch_sync(adapter, _conn(provider), db)


def _jira(**cfg):
    return JiraServiceManagementAdapter(console_url="https://bank.atlassian.net",
                                        credentials={"email": "it@bank.example", "api_token": "tok"}, config=cfg)


_SVC = {"username": "svc", "password": "pw"}
TICKETING = {  # provider: (adapter, vendor hosts)
    "servicenow": (lambda: ServiceNowAdapter(console_url="https://bank.service-now.com", credentials=_SVC),
                   ("bank.service-now.com",)),
    "bmc_remedy": (lambda: BmcRemedyAdapter(console_url="https://helix.bank.example", credentials=_SVC),
                   ("helix.bank.example",)),
    "broadcom_service_desk": (lambda: BroadcomServiceDeskAdapter(console_url="https://sdm.bank.example", credentials=_SVC),
                              ("sdm.bank.example",)),
    "halo_itsm": (lambda: HaloAdapter(console_url="https://bank.haloitsm.com",
                                      credentials={"client_id": "cid", "client_secret": "cs"}), ("bank.haloitsm.com",)),
    "jira_service_management": (lambda: _jira(assets_field="customfield_10050", assets_aql='objectType = "Servers"'),
                                ("bank.atlassian.net", "api.atlassian.com")),
    "freshservice": (lambda: FreshserviceAdapter(console_url="https://bank.freshservice.com", credentials={"api_key": "k"},
                                                 config={"requester_email": "sec@bank.example"}), ("bank.freshservice.com",)),
    "manageengine_sdp": (lambda: ManageEngineSdpAdapter(console_url="https://sdp.bank.example",
                                                        credentials={"api_key": "sdp-key"}), ("sdp.bank.example",)),
    "topdesk": (lambda: TopdeskAdapter(console_url="https://bank.topdesk.net",
                                       credentials={"username": "op", "app_password": "app-pw"}), ("bank.topdesk.net",)),
}


@pytest.mark.parametrize("provider", sorted(TICKETING))
def test_ticketing_sync_writes_nothing_on_assets_and_still_pulls_statuses(monkeypatch, db, provider):
    make, hosts = TICKETING[provider]
    assert get_provider_meta(provider).asset_fields == []
    m = VendorMock(*hosts)
    m.start(monkeypatch)
    try:
        res = _sync(make(), provider, db)
    finally:
        m.stop()
    assert res.success and not res.errors, res.errors
    assert (res.items_updated, res.details) == (2, {"synced": 2})       # the two-way status pull ran, nothing else
    assert m.calls == []                                                 # no open-ticket or asset-module read
    assert db.query(ITAsset).count() == 2 and not _sec(db, 1, provider) and not _sec(db, 2, provider)


def test_jira_without_assets_config_reads_nothing(monkeypatch, db):
    m = VendorMock("bank.atlassian.net", "api.atlassian.com")
    m.start(monkeypatch)
    try:
        res = _sync(_jira(), "jira_service_management", db)
    finally:
        m.stop()
    assert res.success and not res.errors and "asset_tickets" not in res.details
    assert not m.calls and not _sec(db, 1, "jira_service_management")


# ─── Zendesk: no CI / asset link on tickets ───────────────────────────────────────

def test_zendesk_has_no_asset_template():
    assert get_provider_meta("zendesk").asset_fields == []
    assert ZendeskAdapter(console_url="https://bank.zendesk.com", credentials={}).fetch_asset_tickets() is None


def test_ticketing_has_no_risk_posture_factors():
    assert not (tel.catalog().get("ticketing") or {}).get("factors")
