"""CIS dashboard tables. All three are DERIVED from grc_compliance_plugin_runs (immutable) by refresh.refresh_asset,
which rewrites one asset's rows at a time; deleting them loses nothing (the next refresh rebuilds them)."""
from ...models._00_base import Base, Column, Integer, String, Float, DateTime, Boolean, ForeignKey, Index, datetime

__all__ = ["CisLatestResult", "CisAssetPosture", "CisScanSession"]

def _asset_fk():
    return ForeignKey("grc_it_assets.id", ondelete="CASCADE")


class CisLatestResult(Base):
    """The newest result of every currently applicable rule on an asset."""
    __tablename__ = "grc_cis_latest_result"

    tenant_id = Column(Integer, primary_key=True)
    asset_id = Column(Integer, _asset_fk(), primary_key=True)
    plugin_id = Column(Integer, primary_key=True)
    status = Column(String(30), nullable=False)
    prev_status = Column(String(30), nullable=True)
    status_changed_at = Column(DateTime, nullable=True)
    last_run_id = Column(Integer, nullable=True)
    started_at = Column(DateTime, nullable=True)
    method = Column(String(12), nullable=True)          # agent | agentless | manual
    benchmark = Column(String(500), nullable=True)
    section = Column(String(40), nullable=True)         # first segment of the CIS number ("18"); NULL = no CIS number
    severity = Column(String(20), nullable=True)
    error_code = Column(String(40), nullable=True)

    __table_args__ = (
        Index("ix_cis_latest_plugin_status", "tenant_id", "plugin_id", "status"),
        Index("ix_cis_latest_status_changed", "tenant_id", "status", "status_changed_at"),
    )


class CisAssetPosture(Base):
    """One row per inventory asset: the same numbers assets-overview computes (passed / (passed + failed) over the
    currently applicable rules), plus the scan history summary."""
    __tablename__ = "grc_cis_asset_posture"

    tenant_id = Column(Integer, nullable=False, index=True)
    asset_id = Column(Integer, _asset_fk(), primary_key=True)
    matched_benchmark = Column(String(500), nullable=True)
    applicable = Column(Integer, nullable=False, default=0)
    passed = Column(Integer, nullable=False, default=0)
    failed = Column(Integer, nullable=False, default=0)
    error = Column(Integer, nullable=False, default=0)
    na = Column(Integer, nullable=False, default=0)
    manual_pending = Column(Integer, nullable=False, default=0)
    never_run = Column(Integer, nullable=False, default=0)
    crit_high_failed = Column(Integer, nullable=False, default=0)
    score = Column(Float, nullable=True)                # NULL = nothing passed or failed yet (unmeasured, not 0)
    last_scan_at = Column(DateTime, nullable=True)
    last_method = Column(String(12), nullable=True)
    scans = Column(Integer, nullable=False, default=0)
    agent_scans = Column(Integer, nullable=False, default=0)
    agentless_scans = Column(Integer, nullable=False, default=0)
    manual_scans = Column(Integer, nullable=False, default=0)
    refreshed_at = Column(DateTime, default=datetime.utcnow)


class CisScanSession(Base):
    """One scan of one asset: the rows one scan-all / rescan / agent upload / recheck / manual save produced.
    `session_key` = the runs' scan_session_id, or "inf-<first run id>" for history grouped by the 5-minute gap."""
    __tablename__ = "grc_cis_scan_session"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False)
    asset_id = Column(Integer, _asset_fk(), nullable=False)
    session_key = Column(String(64), nullable=False)
    inferred = Column(Boolean, nullable=False, default=False)
    seq = Column(Integer, nullable=False)               # run number on this asset, 1 = first
    started_at = Column(DateTime, nullable=False)
    last_row_at = Column(DateTime, nullable=False)      # newest started_at among the session's rows
    completed_at = Column(DateTime, nullable=True)
    method = Column(String(12), nullable=True)
    mixed_method = Column(Boolean, nullable=False, default=False)
    integration_type = Column(String(50), nullable=True)
    agent_id = Column(Integer, nullable=True)
    connection_id = Column(Integer, nullable=True)
    triggered_by = Column(String(30), nullable=True)
    triggered_by_user_id = Column(Integer, nullable=True)
    rules_checked = Column(Integer, nullable=False, default=0)
    run_passed = Column(Integer, nullable=False, default=0)   # what the run itself returned
    run_failed = Column(Integer, nullable=False, default=0)
    run_error = Column(Integer, nullable=False, default=0)
    run_na = Column(Integer, nullable=False, default=0)
    passed = Column(Integer, nullable=False, default=0)       # posture after the run (carry forward)
    failed = Column(Integer, nullable=False, default=0)
    error = Column(Integer, nullable=False, default=0)
    na = Column(Integer, nullable=False, default=0)
    crit_high_failed = Column(Integer, nullable=False, default=0)
    score_after = Column(Float, nullable=True)
    newly_failed = Column(Integer, nullable=False, default=0)
    newly_fixed = Column(Integer, nullable=False, default=0)
    newly_errored = Column(Integer, nullable=False, default=0)
    is_partial = Column(Boolean, nullable=False, default=False)
    settled = Column(Boolean, nullable=False, default=True)

    __table_args__ = (
        Index("ix_cis_session_asset_started", "tenant_id", "asset_id", "started_at"),
        Index("ix_cis_session_started", "tenant_id", "started_at"),
    )
