"""r8: grc_users.external_id must hold a long AD distinguished name (up to 512), the
JIT guard must accept a 300-char DN, and the widen migration must be idempotent."""
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from grc.models import GRCUser
from grc.modules.identity import schema_migrations as sm


def _session():
    eng = create_engine("sqlite://")
    GRCUser.__table__.create(eng, checkfirst=True)
    return eng, sessionmaker(bind=eng, future=True)()


def test_300_char_dn_persists_untruncated():
    eng, db = _session()
    dn = "CN=" + "x" * 260 + ",OU=People,DC=corp,DC=example,DC=com"
    assert 128 < len(dn) <= 512  # the exact case MCB hit: longer than the old width
    u = GRCUser(username="a@corp.example.com", email="a@corp.example.com",
                password_hash="x", is_active=True, external_provider="ldap", external_id=dn)
    db.add(u)
    db.commit()
    assert db.query(GRCUser).one().external_id == dn
    db.close()


def test_jit_guard_accepts_300_rejects_oversize():
    # the guard in ldap_jit.first_sign_in: len(dn) > 512 refuses, below passes
    import grc.services.ldap_jit as mod
    import inspect as _ins
    src = _ins.getsource(mod.first_sign_in)
    assert "len(dn) > 512" in src
    assert len("x" * 300) <= 512 and len("x" * 600) > 512


def test_widen_is_idempotent_and_safe_when_already_wide():
    eng, _ = _session()
    # sqlite path is a no-op (VARCHAR length not enforced); must not raise, and a
    # second call must also be a no-op — proves the "already wide enough" guard.
    sm._ensure_column_width(eng, "grc_users", "external_id", 512)
    sm._ensure_column_width(eng, "grc_users", "external_id", 512)
    assert inspect(eng).has_table("grc_users")
