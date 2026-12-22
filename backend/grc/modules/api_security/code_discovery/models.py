"""The last "read APIs from code" of each repository asset (one row per repo). Kept off grc_it_assets: the
result can list thousands of routes. Registered by one star-import in grc/models/__init__.py; create_all builds
it (additive, no migration). Importing this module also arms the after-repo-scan hook (hook.py)."""
from ....models._00_base import Base, Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, datetime

__all__ = ["ApiCodeRead"]


class ApiCodeRead(Base):
    """result: JSON {routes, outbound, unsafe, specs, frameworks, files_read, ...} (no secret value ever);
    finding_vids: JSON list of the register vuln_ids this repo's last read wrote, so the next read can close
    the ones it no longer sees without touching findings another repo wrote."""

    __tablename__ = "grc_api_code_reads"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    asset_id = Column(Integer, ForeignKey("grc_it_assets.id", ondelete="CASCADE"), nullable=False, index=True)
    status = Column(String(20), nullable=False, default="running")     # running | done | failed
    trigger = Column(String(20), nullable=True)                         # manual | after-scan
    error = Column(Text, nullable=True)
    commit_sha = Column(String(64), nullable=True)
    result = Column(Text, nullable=True)
    finding_vids = Column(Text, nullable=True)
    started_at = Column(DateTime, default=datetime.utcnow)
    finished_at = Column(DateTime, nullable=True)

    __table_args__ = (UniqueConstraint("asset_id", name="uq_api_code_read_asset"),)


from . import hook  # noqa: E402,F401 - registers the after-repo-scan listeners
