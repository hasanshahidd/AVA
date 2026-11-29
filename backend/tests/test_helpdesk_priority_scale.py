"""ai-rest: the Priority form's severity is the P1-P5 scale (sla_unify.CANON), not a free Urgent/High/Medium/Low
word: a rank sets the legacy level the scale gives it, and the AI's choices are the tenant's own P-rows."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-priority-scale")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import HDTicketPriority, get_db
from grc.modules.helpdesk_native import ai_assist_forms as forms, common, masters


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    HDTicketPriority.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([HDTicketPriority(tenant_id=1, name="P2 – High", level="High", code="P2", rank=2),
               HDTicketPriority(tenant_id=1, name="P1 – Critical", level="Urgent", code="P1", rank=1),
               HDTicketPriority(tenant_id=1, name="Legacy", level="Low"),
               HDTicketPriority(tenant_id=2, name="P3 – Other tenant", level="Medium", code="P3", rank=3)])
    s.commit()
    yield s
    s.close()


@pytest.fixture
def client(db, monkeypatch):
    monkeypatch.setattr(masters, "tenant_id", lambda db: 1)
    app = FastAPI()
    app.include_router(masters.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[common.require_settings_manage] = lambda: True
    return TestClient(app)


def test_a_rank_sets_the_level_the_scale_gives_it(db, client):
    assert client.post("/priorities", json={"name": "VIP outage", "rank": 1}).status_code == 200
    row = db.query(HDTicketPriority).filter_by(name="VIP outage").one()
    assert (row.rank, row.level) == (1, "Urgent")
    assert client.put(f"/priorities/{row.id}", json={"name": "VIP outage", "rank": 5}).status_code == 200
    db.refresh(row)
    assert (row.rank, row.level) == (5, "Low")
    assert client.post("/priorities", json={"name": "Bad", "rank": 9}).status_code == 422


def test_ai_severity_options_are_the_tenants_p_rows_in_order(db):
    assert forms.priority_ranks(db, 1, {}) == [("1", "Same severity as P1 – Critical"),
                                               ("2", "Same severity as P2 – High")]
    assert [f.key for f in forms.FORMS["priority"].fields] == ["rank", "description"]
