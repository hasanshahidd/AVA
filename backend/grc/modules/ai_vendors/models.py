"""AI vendor facts that grc_vendors has no column for (registered by one star-import in grc/models/__init__.py).

Everything else stays on grc_vendors (_35): name, website, data location (geographic_locations), contract dates,
risk rating and the next review date (next_reassessment_date). Questionnaire answers are grc_vendor_assessments +
grc_vendor_questionnaire_responses against the tenant's "AI vendor questionnaire" template."""
from ...models._00_base import (JSON, Base, Column, Date, DateTime, ForeignKey, Integer, String, UniqueConstraint,
                                datetime)

__all__ = ["AiVendorProfile"]


class AiVendorProfile(Base):
    """One per AI vendor: marks a grc_vendors row as an AI vendor and keeps its AI-specific facts."""

    __tablename__ = "grc_ai_vendor_profiles"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    vendor_id = Column(Integer, ForeignKey("grc_vendors.id"), nullable=False, index=True)
    # The AI catalogue provider name it stands for ("OpenAI", "Microsoft"...): how its tools and accounts are found.
    # A profile is kept when its vendor is removed, so seeding never brings a removed vendor back.
    provider = Column(String(120), nullable=True, index=True)
    trains_on_data = Column(String(16), nullable=False, default="unknown")    # no | opt_out | yes | unknown
    contract_status = Column(String(16), nullable=False, default="none")     # none | in_progress | signed | ended
    dpa_status = Column(String(16), nullable=False, default="none")          # none | requested | signed
    dpa_signed_on = Column(Date, nullable=True)
    dpa_expires_on = Column(Date, nullable=True)
    certifications = Column(JSON, default=list)
    last_reviewed_at = Column(DateTime, nullable=True)
    last_reviewed_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (UniqueConstraint("tenant_id", "vendor_id", name="uq_ai_vendor_profile_vendor"),)
