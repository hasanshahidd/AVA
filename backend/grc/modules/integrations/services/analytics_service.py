import logging
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import func, and_, case, or_
from sqlalchemy.orm import Session

from grc.models import (
    IntegrationConnection,
    ITAsset,
    ScanRecord,
    SyncHistory,
    Vulnerability,
    VulnerabilityAssetLink,
    VulnerabilityControlLink,
    OutboundExceptionRequest,
)

logger = logging.getLogger(__name__)


SCANNER_SOURCES = ("nexpose", "nessus")

# The Vulnerability model never had ava_severity / ava_risk_score / time_to_remediate_hours columns,
# so every analytics endpoint raised AttributeError (HTTP 500). Map them onto what the model stores:
#   severity            -> Vulnerability.severity
#   risk score (0-10)   -> Vulnerability.composite_priority (the register's priority score)
#   time to remediate   -> closed_at minus first detection, in hours
_SEVERITY = Vulnerability.severity
_SCORE = Vulnerability.composite_priority
_TTR_HOURS = func.extract(
    "epoch",
    Vulnerability.closed_at - func.coalesce(Vulnerability.first_detected, Vulnerability.discovered_at, Vulnerability.created_at),
) / 3600.0


OPEN_STATUSES = ("open", "under_review", "in_remediation")


def scanner_asset_rows(db: Session, tenant_id: int, connection_id: Optional[int] = None):
    """One row per inventory asset that carries scanner-sourced findings (through the finding <-> asset
    links): (asset_id, total, critical, high, last_seen). ITAsset never had scanner_source /
    scanner_connection_id / total_vulns / is_assessed / last_scan_date columns, so "scanner assets" are
    derived from the findings the scanners actually imported — the same rows the finding tiles count."""
    q = (
        db.query(
            VulnerabilityAssetLink.asset_id,
            func.count(func.distinct(Vulnerability.id)),
            func.count(func.distinct(case((Vulnerability.severity == "critical", Vulnerability.id)))),
            func.count(func.distinct(case((Vulnerability.severity == "high", Vulnerability.id)))),
            func.max(func.coalesce(Vulnerability.last_seen, Vulnerability.discovered_at, Vulnerability.created_at)),
        )
        .join(Vulnerability, Vulnerability.id == VulnerabilityAssetLink.vulnerability_id)
        .join(ITAsset, ITAsset.id == VulnerabilityAssetLink.asset_id)
        .filter(Vulnerability.tenant_id == tenant_id, ITAsset.tenant_id == tenant_id,
                Vulnerability.source.in_(SCANNER_SOURCES), Vulnerability.template_type.is_(None))
    )
    if connection_id:
        q = q.filter(Vulnerability.connection_id == connection_id)
    return q.group_by(VulnerabilityAssetLink.asset_id).all()
FINDING_STATES = ("open", "closed", "overdue")
SEVERITIES = ("critical", "high", "medium", "low", "info")


def scanner_findings_query(db: Session, tenant_id: int, *, connection_id: Optional[int] = None,
                           severity: Optional[str] = None, state: Optional[str] = None,
                           search: Optional[str] = None, now: Optional[datetime] = None):
    """The rows behind the dashboard tiles, on the overview's own basis: every scanner-sourced
    Vulnerability row of the tenant (raw rows, not de-duplicated). `state` follows get_overview:
    open = the three open statuses, closed = everything else, overdue = open and past its due date.
    `severity` is a csv of known severities; anything unknown is ignored (never reaches SQL)."""
    q = db.query(Vulnerability).filter(
        Vulnerability.tenant_id == tenant_id,
        Vulnerability.source.in_(SCANNER_SOURCES), Vulnerability.template_type.is_(None),
    )
    if connection_id:
        q = q.filter(Vulnerability.connection_id == connection_id)
    wanted = [s for s in (severity or "").lower().split(",") if s in SEVERITIES]
    if wanted:
        q = q.filter(_SEVERITY.in_(wanted))
    if state == "open":
        q = q.filter(Vulnerability.status.in_(OPEN_STATUSES))
    elif state == "closed":
        q = q.filter(or_(Vulnerability.status.notin_(OPEN_STATUSES), Vulnerability.status.is_(None)))
    elif state == "overdue":
        q = q.filter(Vulnerability.status.in_(OPEN_STATUSES), Vulnerability.due_date.isnot(None),
                     Vulnerability.due_date < (now or datetime.utcnow()))
    if search:
        like = f"%{search.strip()[:120]}%"
        q = q.filter(or_(Vulnerability.title.ilike(like), Vulnerability.cve_id.ilike(like),
                         Vulnerability.affected_host.ilike(like), Vulnerability.vuln_id.ilike(like)))
    return q


class AnalyticsService:

    @staticmethod
    def list_findings(db: Session, tenant_id: int, *, connection_id: Optional[int] = None,
                      severity: Optional[str] = None, state: Optional[str] = None,
                      search: Optional[str] = None, skip: int = 0, limit: int = 50) -> Dict[str, Any]:
        q = scanner_findings_query(db, tenant_id, connection_id=connection_id, severity=severity, state=state, search=search)
        total = q.count()
        rows = q.order_by(Vulnerability.id.desc()).offset(max(0, skip)).limit(max(0, min(limit, 500))).all()
        return {
            "total": total,
            "rows": [{
                "id": v.id, "vuln_id": v.vuln_id, "title": v.title, "severity": v.severity, "status": v.status,
                "cve_id": v.cve_id, "affected_host": v.affected_host, "source": v.source,
                "connection_id": v.connection_id,
                "due_date": v.due_date.isoformat() if v.due_date else None,
                "discovered_at": v.discovered_at.isoformat() if v.discovered_at else None,
            } for v in rows],
        }

    @staticmethod
    def get_overview(db: Session, tenant_id: int, connection_id: Optional[int] = None) -> Dict[str, Any]:
        base_filter = [
            Vulnerability.tenant_id == tenant_id,
            Vulnerability.source.in_(SCANNER_SOURCES), Vulnerability.template_type.is_(None),
        ]
        if connection_id:
            base_filter.append(Vulnerability.connection_id == connection_id)

        total = db.query(func.count(Vulnerability.id)).filter(*base_filter).scalar() or 0

        severity_counts = dict(
            db.query(
                _SEVERITY,
                func.count(Vulnerability.id),
            ).filter(*base_filter).group_by(_SEVERITY).all()
        )

        status_counts = dict(
            db.query(
                Vulnerability.status,
                func.count(Vulnerability.id),
            ).filter(*base_filter).group_by(Vulnerability.status).all()
        )

        open_statuses = ("open", "under_review", "in_remediation")
        open_count = sum(status_counts.get(s, 0) for s in open_statuses)
        closed_count = sum(v for k, v in status_counts.items() if k not in open_statuses)

        now = datetime.utcnow()
        overdue = db.query(func.count(Vulnerability.id)).filter(
            *base_filter,
            Vulnerability.status.in_(open_statuses),
            Vulnerability.due_date.isnot(None),
            Vulnerability.due_date < now,
        ).scalar() or 0

        asset_ids = sorted(r[0] for r in scanner_asset_rows(db, tenant_id, connection_id))
        total_assets = len(asset_ids)

        return {
            "total_vulnerabilities": total,
            "asset_ids": asset_ids,   # the assets total_assets counts (for the drill-down)
            "open_vulnerabilities": open_count,
            "closed_vulnerabilities": closed_count,
            "overdue_vulnerabilities": overdue,
            "total_assets": total_assets,
            "severity_distribution": {
                "critical": severity_counts.get("critical", 0),
                "high": severity_counts.get("high", 0),
                "medium": severity_counts.get("medium", 0),
                "low": severity_counts.get("low", 0),
                "info": severity_counts.get("info", 0),
            },
            "status_distribution": status_counts,
        }

    @staticmethod
    def get_trends(
        db: Session,
        tenant_id: int,
        days: int = 30,
        connection_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        now = datetime.utcnow()
        start = now - timedelta(days=days)

        base_filter = [
            Vulnerability.tenant_id == tenant_id,
            Vulnerability.source.in_(SCANNER_SOURCES), Vulnerability.template_type.is_(None),
        ]
        if connection_id:
            base_filter.append(Vulnerability.connection_id == connection_id)

        new_vulns = db.query(
            func.date(Vulnerability.created_at),
            func.count(Vulnerability.id),
        ).filter(
            *base_filter,
            Vulnerability.created_at >= start,
        ).group_by(func.date(Vulnerability.created_at)).all()

        closed_vulns = db.query(
            func.date(Vulnerability.closed_at),
            func.count(Vulnerability.id),
        ).filter(
            *base_filter,
            Vulnerability.closed_at.isnot(None),
            Vulnerability.closed_at >= start,
        ).group_by(func.date(Vulnerability.closed_at)).all()

        new_by_date = {str(d): c for d, c in new_vulns}
        closed_by_date = {str(d): c for d, c in closed_vulns}

        trend_data = []
        for i in range(days):
            date = (start + timedelta(days=i)).strftime("%Y-%m-%d")
            trend_data.append({
                "date": date,
                "new": new_by_date.get(date, 0),
                "closed": closed_by_date.get(date, 0),
            })

        return {"period_days": days, "trends": trend_data}

    @staticmethod
    def get_mttr(
        db: Session,
        tenant_id: int,
        connection_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        base_filter = [
            Vulnerability.tenant_id == tenant_id,
            Vulnerability.source.in_(SCANNER_SOURCES), Vulnerability.template_type.is_(None),
            Vulnerability.closed_at.isnot(None),
        ]
        if connection_id:
            base_filter.append(Vulnerability.connection_id == connection_id)

        result = db.query(
            _SEVERITY,
            func.avg(_TTR_HOURS),
            func.min(_TTR_HOURS),
            func.max(_TTR_HOURS),
            func.count(Vulnerability.id),
        ).filter(*base_filter).group_by(_SEVERITY).all()

        mttr_data = {}
        overall_sum = 0
        overall_count = 0
        for severity, avg_h, min_h, max_h, count in result:
            mttr_data[severity or "unknown"] = {
                "avg_hours": round(float(avg_h), 1) if avg_h else 0,
                "avg_days": round(float(avg_h) / 24, 1) if avg_h else 0,
                "min_hours": int(min_h) if min_h else 0,
                "max_hours": int(max_h) if max_h else 0,
                "count": count,
            }
            overall_sum += (float(avg_h) or 0) * count
            overall_count += count

        overall_avg = round(overall_sum / overall_count, 1) if overall_count > 0 else 0

        return {
            "overall_mttr_hours": overall_avg,
            "overall_mttr_days": round(overall_avg / 24, 1) if overall_avg else 0,
            "by_severity": mttr_data,
        }

    @staticmethod
    def get_sla_compliance(
        db: Session,
        tenant_id: int,
        connection_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        from grc.modules.vuln_management.sla_due import effective_due, sla_days
        now = datetime.utcnow()
        base_filter = [
            Vulnerability.tenant_id == tenant_id,
            Vulnerability.source.in_(SCANNER_SOURCES), Vulnerability.template_type.is_(None),
        ]
        if connection_id:
            base_filter.append(Vulnerability.connection_id == connection_id)

        open_statuses = ("open", "under_review", "in_remediation")
        days = sla_days(db, [tenant_id])
        # effective due date (stored, else first detection + SLA days): scan imports never stamp due_date
        rows = [(st, closed, effective_due(due, disc, sev, days)) for st, closed, due, disc, sev in db.query(
            Vulnerability.status, Vulnerability.closed_at, Vulnerability.due_date, Vulnerability.discovered_at,
            Vulnerability.severity).filter(*base_filter).all()]
        rows = [r for r in rows if r[2] is not None]
        total_with_sla = len(rows)
        on_time_closed = sum(1 for _, c, d in rows if c is not None and c <= d)
        late_closed = sum(1 for _, c, d in rows if c is not None and c > d)
        currently_overdue = sum(1 for st, _, d in rows if st in open_statuses and d < now)
        within_sla = sum(1 for st, _, d in rows if st in open_statuses and d >= now)

        # met / (met + breached): breached = closed late or still open past due. None = nothing judged yet ("—")
        judged = on_time_closed + late_closed + currently_overdue
        compliance_rate = round(on_time_closed / judged * 100, 1) if judged else None

        return {
            "total_with_sla": total_with_sla,
            "on_time_closed": on_time_closed,
            "late_closed": late_closed,
            "currently_overdue": currently_overdue,
            "within_sla": within_sla,
            "compliance_rate": compliance_rate,
        }

    @staticmethod
    def get_top_affected_assets(
        db: Session,
        tenant_id: int,
        limit: int = 10,
        connection_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        rows = sorted(scanner_asset_rows(db, tenant_id, connection_id), key=lambda r: (-r[1], r[0]))[: max(0, limit)]
        assets = {a.id: a for a in db.query(ITAsset).filter(ITAsset.id.in_([r[0] for r in rows])).all()} if rows else {}
        return [
            {
                "id": aid,
                "name": assets[aid].name,
                "ip_address": assets[aid].ip_address,
                "host_name": assets[aid].host_name,
                "criticality": assets[aid].criticality,
                "total_vulns": total,
                "critical_vulns": critical,
                "severe_vulns": high,
            }
            for (aid, total, critical, high, _seen) in rows if aid in assets
        ]

    @staticmethod
    def get_scanner_coverage(
        db: Session,
        tenant_id: int,
        connection_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        rows = scanner_asset_rows(db, tenant_id, connection_id)
        total_scanner_assets = len(rows)
        total_all_assets = db.query(func.count(ITAsset.id)).filter(
            ITAsset.tenant_id == tenant_id,
        ).scalar() or 0
        # assessed = has scanner findings; stale = its newest scanner finding was last seen over 30 days ago
        assessed = total_scanner_assets
        stale_threshold = datetime.utcnow() - timedelta(days=30)
        stale_ids = sorted(r[0] for r in rows if r[4] is not None and r[4] < stale_threshold)
        stale = len(stale_ids)

        coverage_pct = round((total_scanner_assets / total_all_assets * 100), 1) if total_all_assets > 0 else 0

        return {
            "total_assets": total_all_assets,
            "scanner_assets": total_scanner_assets,
            "scanner_asset_ids": sorted(r[0] for r in rows),
            "stale_asset_ids": stale_ids,
            "assessed_assets": assessed,
            "stale_assets": stale,
            "coverage_percentage": coverage_pct,
        }

    @staticmethod
    def get_connection_stats(
        db: Session,
        tenant_id: int,
    ) -> List[Dict[str, Any]]:
        connections = db.query(IntegrationConnection).filter(
            IntegrationConnection.tenant_id == tenant_id,
        ).all()

        stats = []
        for conn in connections:
            vuln_count = db.query(func.count(Vulnerability.id)).filter(
                Vulnerability.tenant_id == tenant_id,
                Vulnerability.connection_id == conn.id,
                Vulnerability.source.in_(SCANNER_SOURCES), Vulnerability.template_type.is_(None),
            ).scalar() or 0

            conn_asset_ids = sorted(r[0] for r in scanner_asset_rows(db, tenant_id, conn.id))
            asset_count = len(conn_asset_ids)

            last_sync = db.query(SyncHistory).filter(
                SyncHistory.connection_id == conn.id,
            ).order_by(SyncHistory.started_at.desc()).first()

            stats.append({
                "connection_id": conn.id,
                "connection_name": conn.connection_name,
                "is_active": conn.is_active,
                "status": conn.status,
                "total_vulns": vuln_count,
                # the inventory assets this connection imported (the rows total_assets counts)
                "asset_ids": conn_asset_ids,
                "total_assets": asset_count,
                "last_sync_at": conn.last_sync_at.isoformat() if conn.last_sync_at else None,
                "last_sync_status": conn.last_sync_status,
                "last_sync_duration_ms": last_sync.duration_ms if last_sync else None,
                "consecutive_failures": conn.consecutive_failures,
            })

        return stats

    @staticmethod
    def get_exception_analytics(
        db: Session,
        tenant_id: int,
        connection_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        base_filter = [OutboundExceptionRequest.tenant_id == tenant_id]
        if connection_id:
            base_filter.append(OutboundExceptionRequest.connection_id == connection_id)

        total = db.query(func.count(OutboundExceptionRequest.id)).filter(*base_filter).scalar() or 0

        status_counts = dict(
            db.query(
                OutboundExceptionRequest.status,
                func.count(OutboundExceptionRequest.id),
            ).filter(*base_filter).group_by(OutboundExceptionRequest.status).all()
        )

        type_counts = dict(
            db.query(
                OutboundExceptionRequest.exception_type,
                func.count(OutboundExceptionRequest.id),
            ).filter(*base_filter).group_by(OutboundExceptionRequest.exception_type).all()
        )

        push_counts = dict(
            db.query(
                OutboundExceptionRequest.push_status,
                func.count(OutboundExceptionRequest.id),
            ).filter(
                *base_filter,
                OutboundExceptionRequest.push_status.isnot(None),
            ).group_by(OutboundExceptionRequest.push_status).all()
        )

        return {
            "total": total,
            "by_status": status_counts,
            "by_type": type_counts,
            "by_push_status": push_counts,
        }

    @staticmethod
    def get_scoring_distribution(
        db: Session,
        tenant_id: int,
        connection_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        base_filter = [
            Vulnerability.tenant_id == tenant_id,
            Vulnerability.source.in_(SCANNER_SOURCES), Vulnerability.template_type.is_(None),
            _SCORE.isnot(None),
        ]
        if connection_id:
            base_filter.append(Vulnerability.connection_id == connection_id)

        avg_score = db.query(func.avg(_SCORE)).filter(*base_filter).scalar()
        max_score = db.query(func.max(_SCORE)).filter(*base_filter).scalar()
        min_score = db.query(func.min(_SCORE)).filter(*base_filter).scalar()

        severity_dist = dict(
            db.query(
                _SEVERITY,
                func.count(Vulnerability.id),
            ).filter(*base_filter).group_by(_SEVERITY).all()
        )

        return {
            "avg_score": round(float(avg_score), 2) if avg_score else 0,
            "max_score": round(float(max_score), 2) if max_score else 0,
            "min_score": round(float(min_score), 2) if min_score else 0,
            "severity_distribution": severity_dist,
        }
