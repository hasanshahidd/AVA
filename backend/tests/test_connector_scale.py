"""Per-item connector reads at bank scale: one sync reads a bounded share and the next continues from a cursor
(providers/_device_reports.Rotation), the sync history says so, and what was not read keeps what the asset holds."""
import os

os.environ.setdefault("SESSION_SECRET", "test-connector-scale")

from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from grc.models import AuditLog, ITAsset, SyncHistory
from grc.modules.connectors import sync_runner
from grc.modules.connectors.base import AssetTicket
from grc.modules.connectors.providers import _device_reports as rep
from grc.modules.connectors.registry import get_provider_meta
from grc.services import connector_asset


def _rot(cursors, items, **kw):
    return rep.Rotation(cursors, "per agent", items, key=lambda i: i, **kw)


def test_rotation_stops_at_the_budget_notes_it_and_the_next_sync_continues():
    cursors = {}
    first = _rot(cursors, ["003", "001", "002", "005", "004"], max_items=2)
    assert list(first) == ["001", "002"]
    assert first.finish() == "read 2 of 5 this sync; the rest follow next sync"
    assert cursors == {"per agent": "002"}
    second = _rot(cursors, ["001", "002", "003", "004", "005"], max_items=2)
    assert list(second) == ["003", "004"] and second.read_keys == {"003", "004"}
    second.finish()
    third = _rot(cursors, ["001", "002", "003", "004", "005"], max_items=2)
    assert list(third) == ["005", "001"]                  # wraps round
    third.finish()
    assert cursors == {"per agent": "001"}


def test_rotation_reads_everything_when_it_fits_and_clears_the_cursor():
    cursors = {"per agent": "002"}
    rot = _rot(cursors, ["001", "002", "003"])
    assert list(rot) == ["003", "001", "002"]
    assert rot.finish() is None and cursors == {}


def test_rotation_time_budget_still_reads_one_item():
    rot = _rot({}, ["a", "b"], seconds=0)
    assert list(rot) == ["a"]


def test_rotation_item_the_loop_broke_on_is_read_again_next_time():
    cursors = {}
    rot = _rot(cursors, ["a", "b", "c"])
    for item in rot:
        if item == "b":
            break                                         # e.g. a 429: b was not read
    assert rot.finish() == "read 1 of 3 this sync; the rest follow next sync"
    assert list(_rot(cursors, ["a", "b", "c"], max_items=1)) == ["b"]


def test_rotation_cursor_survives_a_vanished_item():
    cursors = {"per agent": "002"}                       # 002 was removed from the console since
    assert list(_rot(cursors, ["001", "003"], max_items=1)) == ["003"]


def test_finish_notes_a_partial_read_on_the_adapter():
    ad = SimpleNamespace()
    rot = rep.rotation(ad, "sca", ["1", "2"], key=str, max_items=1)
    list(rot)
    assert rep.finish(ad, rot) is False
    assert ad.read_notes["sca"].startswith("read 1 of 2") and ad.cursors == {"sca": "1"}


def test_partial_record_keeps_the_fields_it_lacks():
    a = SimpleNamespace(platform_properties={})
    kw = dict(provider="wazuh", label="Wazuh", category="siem", connection_id=1, record_id="001")
    connector_asset.write_section(a, data={"agent_status": "active", "sca_score": 55},
                                  raw={"status": "active", "sca": {"score": 55}}, **kw)
    connector_asset.write_section(a, data={"agent_status": "disconnected"}, raw={"status": "disconnected"},
                                  partial=True, **kw)
    sec = a.platform_properties["connector_wazuh"]
    assert sec["data"] == {"agent_status": "disconnected", "sca_score": 55}
    assert sec["all_fields"] == {"status": "disconnected", "sca.score": 55}
    connector_asset.write_section(a, data={"agent_status": "active"}, raw={"status": "active"}, **kw)
    assert "sca_score" not in a.platform_properties["connector_wazuh"]["data"]   # a full read replaces


@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    ITAsset.__table__.metadata.create_all(eng, tables=[ITAsset.__table__, SyncHistory.__table__, AuditLog.__table__])
    s = sessionmaker(bind=eng, autoflush=False, future=True)()
    yield s
    s.close()


def test_cursors_come_from_the_newest_history_row_that_has_them(db):
    for meta in ({"cursors": {"sca": "001"}}, {"cursors": {"sca": "007"}}, {"events": []}, None):
        db.add(SyncHistory(tenant_id=1, connection_id=5, sync_type="scheduled", started_at=datetime.utcnow(),
                           status="success", sync_metadata=meta))
    db.add(SyncHistory(tenant_id=1, connection_id=6, sync_type="scheduled", started_at=datetime.utcnow(),
                       status="success", sync_metadata={"cursors": {"sca": "999"}}))
    db.commit()
    assert sync_runner.last_cursors(db, 5) == {"sca": "007"}
    assert sync_runner.last_cursors(db, 8) == {}


def test_partial_ticket_read_keeps_the_unread_open_tickets_and_drops_closed_ones(db):
    a = ITAsset(tenant_id=1, name="WS1", host_name="ws1", asset_type="workstation", platform_properties={
        "connector_freshservice": {"data": {"open_incidents": 2, "tickets": [
            {"number": "11", "kind": "incident", "priority": "4", "opened_at": "2026-12-01T00:00:00+00:00",
             "fields": {"custom_fields.zone": "dmz"}},
            {"number": "12", "kind": "incident", "priority": "1", "opened_at": "2026-12-02T00:00:00+00:00"}]}}})
    db.add(a)
    db.commit()
    meta = get_provider_meta("freshservice")
    adapter = SimpleNamespace(priority_defaults={"critical": "4", "high": "3", "medium": "2", "low": "1"},
                              asset_ticket_kinds=frozenset({"incident"}), open_ticket_ids={"11", "13"})
    conn = SimpleNamespace(id=3, tenant_id=1, integration_type="freshservice")
    fresh = [AssetTicket(ticket_id="13", priority="3", host_name="ws1", name="ws1")]   # 11 not viewed this sync
    before = {a.id: dict(a.platform_properties["connector_freshservice"]["data"])}
    result = SimpleNamespace(details={}, errors=[])
    sync_runner._write_ticket_summaries(adapter, fresh, before, conn, db, meta, result)
    assert not result.errors
    data = db.get(ITAsset, a.id).platform_properties["connector_freshservice"]["data"]
    assert data["open_incidents"] == 2                    # 13 (viewed) + 11 (still open, kept); 12 is closed
    assert sorted(t["number"] for t in data["tickets"]) == ["11", "13"]
    assert data["open_critical"] == 1 and data["open_high"] == 1
    fields = db.get(ITAsset, a.id).platform_properties["connector_freshservice"]["all_fields"]
    assert fields.get("tickets.0.fields.custom_fields.zone") == "dmz" or any(
        k.endswith("custom_fields.zone") for k in fields)
