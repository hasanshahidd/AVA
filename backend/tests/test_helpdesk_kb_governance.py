"""r18 KB governance: version history (create, no-op, legacy baseline, restore, diff), controlled documents
(publish blocked without approval, submit, named-reviewer RBAC, approve / reject), the "Due for review" flag,
route permissions and tenant isolation. Articles that are not controlled keep today's behaviour."""
import os
from datetime import date, timedelta

os.environ.setdefault("SESSION_SECRET", "test-hd-kb-governance")

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from grc.models import (GRCUser, HDAgent, HDArticle, HDArticleCategory, HDArticleFeedback, HDArticleVersion,
                        HDAttachment)
from grc.modules.helpdesk_native import common, itsm_seed, kb
from grc.modules.helpdesk_native import kb_governance as gov
from grc.modules.helpdesk_native import router as hd_router


class _U:
    def __init__(self, email):
        self.email = email


AUTHOR, REVIEWER, OTHER = _U("author@bank.com"), _U("reviewer@bank.com"), _U("other@bank.com")


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for m in (GRCUser, HDAgent, HDArticleCategory, HDArticle, HDArticleFeedback, HDAttachment, HDArticleVersion):
        m.__table__.create(engine)
    s = sessionmaker(bind=engine)()
    s.add_all([GRCUser(id=i + 1, username=u.email.split("@")[0], email=u.email, password_hash="x")
               for i, u in enumerate((AUTHOR, REVIEWER, OTHER))])
    s.add_all([HDArticleCategory(id=1, tenant_id=1, category_name="Policies", controlled=True),
               HDArticleCategory(id=2, tenant_id=1, category_name="How-to"),
               HDArticleCategory(id=9, tenant_id=2, category_name="Theirs")])
    s.add(HDArticle(id=50, tenant_id=2, title="Other tenant", status="Published", content="secret"))
    s.commit()
    for mod in (kb, gov):
        monkeypatch.setattr(mod, "tenant_id", lambda _db: 1)
        monkeypatch.setattr(mod, "hd_audit", lambda *a, **k: None)
    yield s
    s.close()


def _new(db, **kw):
    body = {"title": "Reset VPN", "content": "<p>Step one</p>", "status": "Draft", "category_id": 2, **kw}
    return kb.create_article(db, 1, AUTHOR.email, body)["article"]


def _versions(db, name):
    return gov.r_versions(name, db=db, _=True)["versions"]


def _err(fn):
    with pytest.raises(HTTPException) as e:
        fn()
    return e.value


# ─── version history ─────────────────────────────────────────────────────────
def test_every_save_is_a_version_and_a_no_op_save_is_not(db):
    name = _new(db)
    kb.update_article(db, 1, name, OTHER.email, {"content": "<p>Step one</p><p>Step two</p>"})
    kb.update_article(db, 1, name, OTHER.email, {"title": "Reset VPN"})  # nothing changed
    vs = _versions(db, name)
    assert [v["version"] for v in vs] == [2, 1]
    assert vs[0]["author"] == OTHER.email and vs[1]["author"] == AUTHOR.email
    assert vs[1]["category"] == "How-to" and vs[0]["created"].endswith("Z")


def test_an_article_from_before_history_keeps_its_old_state_as_version_1(db):
    db.add(HDArticle(id=7, tenant_id=1, title="Legacy", status="Published", content="old body", author="old@bank.com"))
    db.commit()
    kb.update_article(db, 1, "7", AUTHOR.email, {"content": "new body"})
    old = gov.r_version("7", 1, db=db, _=True)
    assert (old["content"], old["author"], old["note"]) == ("old body", "old@bank.com", "Before version history began")
    assert gov.r_version("7", 2, db=db, _=True)["content"] == "new body"


def test_versions_are_never_rewritten_and_restore_makes_a_new_one(db):
    name = _new(db, status="Published")
    kb.update_article(db, 1, name, AUTHOR.email, {"title": "Reset VPN (new)", "content": "<p>Wrong</p>"})
    res = gov.r_restore(name, 1, db=db, user=OTHER, _=True)
    assert res["version"] == 3 and res["status"] == "Published"  # not controlled: the status stays
    a = kb._get_article(db, 1, name)
    assert (a.title, a.content) == ("Reset VPN", "<p>Step one</p>")
    v3 = gov.r_version(name, 3, db=db, _=True)
    assert v3["note"] == "Restored from version 1" and v3["author"] == OTHER.email
    assert gov.r_version(name, 2, db=db, _=True)["content"] == "<p>Wrong</p>"  # history untouched


def test_diff_shows_changed_fields_and_lines(db):
    name = _new(db)
    _new(db, title="Keeps How-to non-empty")  # a category keeps at least one article
    kb.update_article(db, 1, name, AUTHOR.email, {"title": "Reset the VPN", "category_id": 1,
                                                  "content": "<p>Step one</p><p>Step two</p>"})
    d = gov.r_diff(name, 1, 2, db=db, _=True)
    assert {"field": "Title", "before": "Reset VPN", "after": "Reset the VPN"} in d["fields"]
    assert {"field": "Category", "before": "How-to", "after": "Policies"} in d["fields"]
    assert {"op": "same", "text": "Step one"} in d["lines"] and {"op": "added", "text": "Step two"} in d["lines"]
    back = gov.r_diff(name, 2, 1, db=db, _=True)["lines"]
    assert {"op": "removed", "text": "Step two"} in back


def test_missing_version_is_404(db):
    name = _new(db)
    assert _err(lambda: gov.r_diff(name, 1, 9, db=db, _=True)).status_code == 404
    assert _err(lambda: gov.r_restore(name, 9, db=db, user=AUTHOR, _=True)).status_code == 404


# ─── controlled documents ────────────────────────────────────────────────────
def test_uncontrolled_articles_publish_exactly_as_before(db):
    name = _new(db)
    kb.update_article(db, 1, name, AUTHOR.email, {"status": "Published", "visibility": "internal"})  # AI capture path
    kb.update_article(db, 1, name, AUTHOR.email, {"visibility": "public"})  # one KB author's portal approval
    a = kb._get_article(db, 1, name)
    assert (a.status, a.visibility) == ("Published", "public")


def test_controlled_publish_is_blocked_without_approval(db):
    e = _err(lambda: _new(db, category_id=1, status="Published"))  # controlled by its category
    assert e.status_code == 409 and "controlled" in e.detail
    name = _new(db, category_id=1)  # a draft is fine
    for change in ({"status": "Published"}, {"status": "Published", "visibility": "internal"}):
        assert _err(lambda: kb.update_article(db, 1, name, AUTHOR.email, change)).status_code == 409
        db.rollback()
    assert kb._get_article(db, 1, name).status == "Draft"


def test_a_published_article_marked_controlled_cannot_be_edited_live(db):
    name = _new(db, status="Published")
    gov.r_governance(name, gov.GovernanceBody(controlled=True, owner=AUTHOR.email, reviewer=REVIEWER.email),
                     db=db, user=OTHER, _=True)
    assert _err(lambda: kb.update_article(db, 1, name, AUTHOR.email, {"content": "unreviewed"})).status_code == 409
    db.rollback()
    kb.update_article(db, 1, name, AUTHOR.email, {"status": "Draft", "content": "reviewed soon"})  # taking it down is allowed


def _submitted(db, **kw):
    name = _new(db, category_id=1, **kw)
    gov.r_submit(name, gov.SubmitBody(reviewer=REVIEWER.email), db=db, user=AUTHOR, _=True)
    return name


def test_named_reviewer_approves_and_it_is_published(db):
    name = _submitted(db, visibility="public")
    assert kb._get_article(db, 1, name).review_state == "pending"
    st = gov.r_decide(name, gov.DecideBody(decision="approve", comment="Checked"), db=db, user=REVIEWER, _=True)
    a = kb._get_article(db, 1, name)
    assert (a.status, a.visibility, st["review_state"], st["reviewed_by"]) == ("Published", "public", "approved", REVIEWER.email)
    assert a.review_due == date.today() + timedelta(days=gov.REVIEW_CYCLE_DAYS)
    assert _versions(db, name)[0]["note"] == f"Approved by {REVIEWER.email}"


def test_only_the_named_reviewer_decides(db):
    name = _submitted(db)
    for who in (OTHER, AUTHOR):
        e = _err(lambda: gov.r_decide(name, gov.DecideBody(decision="approve"), db=db, user=who, _=True))
        assert e.status_code == 403
    assert kb._get_article(db, 1, name).status == "Draft"


def test_the_reviewer_cannot_approve_a_version_they_wrote(db):
    name = _submitted(db)
    db.rollback()
    kb.update_article(db, 1, name, REVIEWER.email, {"content": "<p>reviewer edit</p>"})  # an edit withdraws it
    assert kb._get_article(db, 1, name).review_state is None
    db.query(HDArticle).filter(HDArticle.id == int(name)).update({"review_state": "pending"})
    db.commit()
    e = _err(lambda: gov.r_decide(name, gov.DecideBody(decision="approve"), db=db, user=REVIEWER, _=True))
    assert e.status_code == 403 and "wrote" in e.detail


def test_reject_needs_a_comment_and_keeps_the_draft(db):
    name = _submitted(db)
    assert _err(lambda: gov.r_decide(name, gov.DecideBody(decision="reject"), db=db, user=REVIEWER, _=True)).status_code == 400
    st = gov.r_decide(name, gov.DecideBody(decision="reject", comment="Cite the policy"), db=db, user=REVIEWER, _=True)
    a = kb._get_article(db, 1, name)
    assert (a.status, st["review_state"], st["review_comment"]) == ("Draft", "rejected", "Cite the policy")


@pytest.mark.parametrize("body, msg", [
    ({"reviewer": "nobody@bank.com"}, "user of this workspace"),
    ({"reviewer": AUTHOR.email}, "someone else"),
    ({}, "Name a reviewer"),
])
def test_bad_submissions_are_refused(db, body, msg):
    name = _new(db, category_id=1)
    e = _err(lambda: gov.r_submit(name, gov.SubmitBody(**body), db=db, user=AUTHOR, _=True))
    assert e.status_code == 400 and msg in e.detail


def test_an_uncontrolled_article_is_not_submitted(db):
    name = _new(db)
    assert _err(lambda: gov.r_submit(name, gov.SubmitBody(reviewer=REVIEWER.email), db=db, user=AUTHOR, _=True)).status_code == 400


def test_due_for_review_flag_in_the_list(db):
    overdue = _new(db, category_id=1, title="Overdue")
    gov.r_governance(overdue, gov.GovernanceBody(controlled=True, review_due=date.today() - timedelta(days=1)),
                     db=db, user=OTHER, _=True)
    pending = _submitted(db, title="Pending")
    fine = _new(db, title="Fine")
    rows = {r["name"]: r for r in kb.list_articles(db, 1, published_only=False)["articles"]}
    assert rows[overdue]["due_for_review"] and rows[pending]["due_for_review"] and not rows[fine]["due_for_review"]
    assert rows[fine]["controlled"] is False and rows[pending]["review_state"] == "pending"
    portal = kb.list_articles(db, 1)["articles"]  # the requester list never carries governance fields
    assert all("review_state" not in r and "controlled" not in r for r in portal)


def test_category_controlled_switch(db):
    gov.r_category_controlled("2", gov.ControlledBody(controlled=True), db=db, user=OTHER, _=True)
    assert _err(lambda: _new(db, status="Published")).status_code == 409


# ─── permissions + tenant isolation ──────────────────────────────────────────
def _deps(path, method):
    for r in hd_router.helpdesk_native_router.routes:
        if r.path == path and method in r.methods:
            return {d.call for d in r.dependant.dependencies}
    raise AssertionError(f"no route {method} {path}")


def test_route_permissions():
    base = "/helpdesk/articles/{name}"
    for path in (f"{base}/versions", f"{base}/versions/diff", f"{base}/versions/{{version}}"):
        assert common.require_kb_view in _deps(path, "GET")
    assert common.require_kb_author in _deps(f"{base}/versions/{{version}}/restore", "POST")
    assert common.require_kb_author in _deps(f"{base}/review/submit", "POST")
    assert common.require_kb_view in _deps(f"{base}/review/decide", "POST")  # + the named-reviewer check
    assert common.require_settings_manage in _deps(f"{base}/governance", "PUT")
    assert common.require_settings_manage in _deps("/helpdesk/kb/categories/{name}/controlled", "PUT")


def test_another_tenants_article_is_not_found(db):
    calls = (lambda: gov.r_versions("50", db=db, _=True),
             lambda: gov.r_restore("50", 1, db=db, user=AUTHOR, _=True),
             lambda: gov.r_governance("50", gov.GovernanceBody(controlled=True), db=db, user=OTHER, _=True),
             lambda: gov.r_submit("50", gov.SubmitBody(reviewer=REVIEWER.email), db=db, user=AUTHOR, _=True),
             lambda: gov.r_decide("50", gov.DecideBody(decision="approve"), db=db, user=REVIEWER, _=True),
             lambda: gov.r_category_controlled("9", gov.ControlledBody(controlled=True), db=db, user=OTHER, _=True))
    for call in calls:
        assert _err(call).status_code == 404
    db.add(HDArticleVersion(tenant_id=2, article_id=50, version=1, content="secret"))
    db.commit()
    name = _new(db)
    assert all(v["version"] == 1 for v in _versions(db, name))
    assert gov._latest(db, 1, 50) is None


def test_boot_heal_adds_the_table_and_columns():
    assert "grc_hd_article_version" in {m.__tablename__ for m in itsm_seed._ITSM_MODELS}
    cols = {c for c, _ in itsm_seed._ARTICLE_ALTER_COLUMNS}
    assert {"controlled", "owner", "reviewer", "review_due", "review_state"} <= cols
    assert "controlled" in {c for c, _ in itsm_seed._ARTICLE_CATEGORY_ALTER_COLUMNS}
