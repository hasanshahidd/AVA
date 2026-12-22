"""AI systems register tables (gap 3; registered by one star-import in grc/models/__init__.py).

Only what nothing else holds: the hand-entered AI systems and which system a use case belongs to. Use cases themselves
are the Help Desk "Register an AI use case" tickets; AI risks are grc_risks rows (register_type "AI")."""
from ...models._00_base import JSON, Base, Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, datetime

__all__ = ["AiSystem", "AiUseCaseLink"]


class AiSystem(Base):
    """One AI system or in-house model (a credit scoring model, a fraud model, a chatbot built on a vendor's API).
    Links point at what CAIVA already holds: discovered AI tools (catalogue keys), gateway routes and the CISO-approved
    criticality assessment of an AI item."""

    __tablename__ = "grc_ai_systems"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(200), nullable=False)
    kind = Column(String(20), nullable=False, default="vendor")          # in_house | vendor
    purpose = Column(Text, nullable=True)
    owner_user_id = Column(Integer, nullable=True)                        # grc_users.id in this tenant
    model = Column(String(200), nullable=True)
    vendor = Column(String(200), nullable=True)
    data_classes = Column(JSON, nullable=True)                            # ai_inventory.seed.DATA_CLASSES
    data_notes = Column(Text, nullable=True)
    stage = Column(String(20), nullable=False, default="planned")         # planned building testing live retired
    ai_item_keys = Column(JSON, nullable=True)                            # discovered AI tools (catalogue keys)
    gateway_route_ids = Column(JSON, nullable=True)                       # grc_ai_gateway_routes.id
    host_ids = Column(JSON, nullable=True)                                # inventory assets (PCs, servers) it runs on
    criticality_item_id = Column(Integer, nullable=True)                  # grc_ai_criticality_items.id
    notes = Column(Text, nullable=True)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_ai_system_name"),)


class AiUseCaseLink(Base):
    """The AI system a Help Desk use case ticket belongs to (one system per use case)."""

    __tablename__ = "grc_ai_use_case_links"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    ticket_id = Column(Integer, nullable=False)
    system_id = Column(Integer, ForeignKey("grc_ai_systems.id", ondelete="CASCADE"), nullable=False, index=True)
    updated_by = Column(Integer, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (UniqueConstraint("tenant_id", "ticket_id", name="uq_ai_use_case_link"),)
