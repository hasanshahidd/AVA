import os
import uuid
from typing import List, Optional
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, status, Query, UploadFile, File
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import func
import logging

from ....models import (
    VulnerabilityReport, Vulnerability, VulnerabilitySLAConfig,
    GRCUser, get_db
)
from ....schemas import (
    VulnerabilityReportCreate, VulnerabilityReportUpdate, VulnerabilityReportResponse,
    MessageResponse
)
from ....routers.auth_router import require_auth, get_user_tenants, get_user_primary_tenant

router = APIRouter(tags=["Vulnerability Reports"])
logger = logging.getLogger(__name__)

UPLOAD_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__)))), "uploads", "reports")
os.makedirs(UPLOAD_DIR, exist_ok=True)


def validate_tenant_access(user: GRCUser, tenant_id: int, db: Session) -> None:
    user_tenants = get_user_tenants(user, db)
    if tenant_id not in user_tenants:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied to this tenant's data"
        )


def get_report_or_404(report_id: int, user_tenants: List[int], db: Session) -> VulnerabilityReport:
    report = db.query(VulnerabilityReport).filter(
        VulnerabilityReport.id == report_id,
        VulnerabilityReport.tenant_id.in_(user_tenants)
    ).first()
    if not report:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Vulnerability report not found"
        )
    return report


def get_sla_days(tenant_id: int, severity: str, db: Session) -> int:
    sla = db.query(VulnerabilitySLAConfig).filter(
        VulnerabilitySLAConfig.tenant_id == tenant_id,
        VulnerabilitySLAConfig.severity == severity,
        VulnerabilitySLAConfig.is_active == True
    ).first()
    if sla:
        return sla.remediation_days
    defaults = {"critical": 7, "high": 30, "medium": 90, "low": 180, "info": 365}
    return defaults.get(severity, 90)


def generate_vuln_id(tenant_id: int, db: Session) -> str:
    count = db.query(Vulnerability).filter(Vulnerability.tenant_id == tenant_id).count()
    return f"VULN-{count + 1:05d}"


@router.post("/reports", response_model=VulnerabilityReportResponse, status_code=status.HTTP_201_CREATED)
async def upload_report(
    file: UploadFile = File(...),
    name: str = Query(...),
    report_type: str = Query("vulnerability_scan"),
    description: Optional[str] = Query(None),
    scan_tool: Optional[str] = Query(None),
    tenant_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth)
):
    user_tenants = get_user_tenants(current_user, db)
    if not user_tenants:
        raise HTTPException(status_code=403, detail="User not associated with any tenant")
    
    if tenant_id:
        validate_tenant_access(current_user, tenant_id, db)
    else:
        tenant_id = get_user_primary_tenant(current_user, db)
        if not tenant_id:
            tenant_id = user_tenants[0]
    
    file_ext = os.path.splitext(file.filename)[1].lower()
    content = await file.read()
    try:
        vulnerabilities = parse_report(content, file.filename)
    except ValueError as e:   # unreadable / unsupported file: say so, store nothing
        raise HTTPException(status_code=400, detail=str(e))

    file_id = str(uuid.uuid4())
    file_path = os.path.join(UPLOAD_DIR, f"{file_id}{file_ext}")
    with open(file_path, "wb") as f:
        f.write(content)
    
    report = VulnerabilityReport(
        tenant_id=tenant_id,
        name=name,
        description=description,
        report_type=report_type,
        file_path=file_path,
        file_name=file.filename,
        file_type=file_ext[1:],
        scan_tool=scan_tool,
        scan_date=datetime.utcnow(),
        status="uploaded",
        uploaded_by=current_user.id,
        uploaded_at=datetime.utcnow()
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    
    from datetime import timedelta
    from ....models import ITAsset
    from ...asset_import.service import find_duplicate_vuln, link_vuln_to_asset
    assets = db.query(ITAsset).filter(ITAsset.tenant_id == tenant_id).all()
    created: List[Vulnerability] = []
    try:
        for vuln_data in vulnerabilities:
            if find_duplicate_vuln(db, tenant_id, vuln_data["title"], vuln_data.get("affected_host"),
                                   vuln_data.get("cve_id"), vuln_data.get("affected_port")):
                continue   # already in the register (same title, host, CVE and port)
            sla_days = get_sla_days(tenant_id, vuln_data.get("severity", "medium"), db)
            vuln = Vulnerability(
                tenant_id=tenant_id,
                report_id=report.id,
                vuln_id=generate_vuln_id(tenant_id, db),
                status="open",
                due_date=datetime.utcnow() + timedelta(days=sla_days),
                discovered_at=datetime.utcnow(),
                **vuln_data,
            )
            db.add(vuln)
            db.flush()
            link_vuln_to_asset(db, vuln, assets)
            created.append(vuln)

        report.total_vulnerabilities = len(created)
        for sev in ("critical", "high", "medium", "low", "info"):
            setattr(report, f"{sev}_count", sum(1 for v in created if v.severity == sev))
        report.status = "parsed"
        db.commit()
    except Exception as e:
        db.rollback()
        logger.exception("vuln report %s: import failed", report.id)
        report.status = "failed"
        db.commit()
        raise HTTPException(status_code=400, detail=f"The file was read but its findings could not be saved: {e}")
    
    db.refresh(report)
    
    return VulnerabilityReportResponse(
        id=report.id,
        tenant_id=report.tenant_id,
        name=report.name,
        description=report.description,
        report_type=report.report_type,
        file_path=report.file_path,
        file_name=report.file_name,
        file_type=report.file_type,
        scan_tool=report.scan_tool,
        scan_date=report.scan_date,
        scan_scope=report.scan_scope,
        asset_scope_ids=report.asset_scope_ids or [],
        total_vulnerabilities=report.total_vulnerabilities,
        critical_count=report.critical_count,
        high_count=report.high_count,
        medium_count=report.medium_count,
        low_count=report.low_count,
        info_count=report.info_count,
        status=report.status,
        uploaded_by=report.uploaded_by,
        uploaded_at=report.uploaded_at,
        created_at=report.created_at,
        updated_at=report.updated_at,
        uploader_name=report.uploader.display_name if report.uploader else None
    )


def parse_report(content: bytes, filename: str) -> List[dict]:
    """Findings in a scanner / register export (CSV in any delimiter or encoding, or any
    sheet of an .xlsx), via the shared import reader and the wizard's column mapping.
    Columns with no field are kept in template_fields["import_extra"]."""
    from ...asset_import import mapping as M, reader as R
    from ...asset_import.service import split_multi_cve
    t = R.read_table(content, filename, fields=M.VULN_FIELDS)
    headers = t["headers"]
    cols = [[r[i] for r in t["rows"][:25] if i < len(r)] for i in range(len(headers))]
    colmap = {h: g["field"] for h, g in M.guess_mapping(headers, cols, fields=M.VULN_FIELDS).items() if g["field"]}
    out = []
    for row in t["rows"]:
        rec = M.apply_mapping(headers, row, colmap)
        if not rec.get("title"):
            continue
        extra = {h: R.json_safe(row[i]) for i, h in enumerate(headers)
                 if h and h not in colmap and i < len(row) and str(row[i] if row[i] is not None else "").strip()}
        split_multi_cve(rec, extra)
        out.append({
            "title": str(rec["title"])[:500],
            "severity": rec.get("severity") or "medium",
            "template_fields": {"import_extra": extra} if extra else None,
            **{f: rec.get(f) for f in ("description", "cvss_score", "cve_id", "cwe_id", "affected_component",
                                       "affected_host", "affected_port", "affected_url", "evidence",
                                       "recommendation")},
        })
    return out


@router.get("/reports", response_model=List[VulnerabilityReportResponse])
def list_reports(
    tenant_id: Optional[int] = None,
    report_type: Optional[str] = None,
    status_filter: Optional[str] = None,
    scan_tool: Optional[str] = None,
    skip: int = 0,
    limit: int = 100,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth)
):
    user_tenants = get_user_tenants(current_user, db)
    if not user_tenants:
        return []
    
    query = db.query(VulnerabilityReport).options(
        joinedload(VulnerabilityReport.uploader)
    ).filter(VulnerabilityReport.tenant_id.in_(user_tenants))
    
    if tenant_id:
        validate_tenant_access(current_user, tenant_id, db)
        query = query.filter(VulnerabilityReport.tenant_id == tenant_id)
    if report_type:
        query = query.filter(VulnerabilityReport.report_type == report_type)
    if status_filter:
        query = query.filter(VulnerabilityReport.status == status_filter)
    if scan_tool:
        query = query.filter(VulnerabilityReport.scan_tool == scan_tool)
    
    reports = query.order_by(VulnerabilityReport.created_at.desc()).offset(skip).limit(limit).all()
    
    return [
        VulnerabilityReportResponse(
            id=r.id,
            tenant_id=r.tenant_id,
            name=r.name,
            description=r.description,
            report_type=r.report_type,
            file_path=r.file_path,
            file_name=r.file_name,
            file_type=r.file_type,
            scan_tool=r.scan_tool,
            scan_date=r.scan_date,
            scan_scope=r.scan_scope,
            asset_scope_ids=r.asset_scope_ids or [],
            total_vulnerabilities=r.total_vulnerabilities,
            critical_count=r.critical_count,
            high_count=r.high_count,
            medium_count=r.medium_count,
            low_count=r.low_count,
            info_count=r.info_count,
            status=r.status,
            uploaded_by=r.uploaded_by,
            uploaded_at=r.uploaded_at,
            created_at=r.created_at,
            updated_at=r.updated_at,
            uploader_name=r.uploader.display_name if r.uploader else None
        )
        for r in reports
    ]


@router.get("/reports/{report_id}", response_model=VulnerabilityReportResponse)
def get_report(
    report_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth)
):
    user_tenants = get_user_tenants(current_user, db)
    if not user_tenants:
        raise HTTPException(status_code=403, detail="User not associated with any tenant")
    
    report = db.query(VulnerabilityReport).options(
        joinedload(VulnerabilityReport.uploader)
    ).filter(
        VulnerabilityReport.id == report_id,
        VulnerabilityReport.tenant_id.in_(user_tenants)
    ).first()
    
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")
    
    return VulnerabilityReportResponse(
        id=report.id,
        tenant_id=report.tenant_id,
        name=report.name,
        description=report.description,
        report_type=report.report_type,
        file_path=report.file_path,
        file_name=report.file_name,
        file_type=report.file_type,
        scan_tool=report.scan_tool,
        scan_date=report.scan_date,
        scan_scope=report.scan_scope,
        asset_scope_ids=report.asset_scope_ids or [],
        total_vulnerabilities=report.total_vulnerabilities,
        critical_count=report.critical_count,
        high_count=report.high_count,
        medium_count=report.medium_count,
        low_count=report.low_count,
        info_count=report.info_count,
        status=report.status,
        uploaded_by=report.uploaded_by,
        uploaded_at=report.uploaded_at,
        created_at=report.created_at,
        updated_at=report.updated_at,
        uploader_name=report.uploader.display_name if report.uploader else None
    )


@router.delete("/reports/{report_id}", response_model=MessageResponse)
def delete_report(
    report_id: int,
    db: Session = Depends(get_db),
    current_user: GRCUser = Depends(require_auth)
):
    user_tenants = get_user_tenants(current_user, db)
    report = get_report_or_404(report_id, user_tenants, db)
    
    if report.file_path and os.path.exists(report.file_path):
        try:
            os.remove(report.file_path)
        except:
            pass
    
    db.delete(report)
    db.commit()
    
    return MessageResponse(message="Report deleted successfully")
