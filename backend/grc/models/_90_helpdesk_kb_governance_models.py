from ._89_helpdesk_announcement_models import *  # noqa: F401,F403 — Base, Column types, datetime, Index, ForeignKey

# =============================================================================
# Help Desk KB version history (r18, Halo #29): every article save that changes its title, content, category,
# visibility or status writes one immutable row here (kb_governance.record). No route updates or deletes a row.
# New table only; itsm_seed.ensure_itsm_tables creates it on existing tenants.
# =============================================================================


class HDArticleVersion(Base):
    __tablename__ = "grc_hd_article_version"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    # soft link (no FK): the history of a deleted article stays for the audit trail
    article_id = Column(Integer, nullable=False, index=True)
    version = Column(Integer, nullable=False)
    title = Column(String(255), nullable=True)
    content = Column(Text, nullable=True)
    category_id = Column(Integer, nullable=True)
    category_name = Column(String(255), nullable=True)  # as it was, so history reads right after a rename/delete
    visibility = Column(String(10), nullable=True)
    status = Column(String(30), nullable=True)
    author = Column(String(255), nullable=True)          # who saved this version
    note = Column(String(255), nullable=True)            # "Restored from version 3", "Approved by …"
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (Index("uq_hd_article_version", "tenant_id", "article_id", "version", unique=True),)
