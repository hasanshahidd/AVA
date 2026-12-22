"""The AI systems register as one Excel workbook: Systems, Use cases and Risks sheets."""
from __future__ import annotations

import io
from typing import Any, Dict, List

from openpyxl import Workbook
from openpyxl.styles import Font
from sqlalchemy.orm import Session

from ..ai_observability.router import csv_safe
from .risks import STATUSES, list_risks
from .service import KINDS, STAGES, list_systems, list_use_cases

DECISION = {"approved": "Approved", "rejected": "Rejected", "waiting": "Waiting for approval"}


def _join(xs: List[Any]) -> str:
    return ", ".join(str(x) for x in xs if x)


def _sheets(db: Session, tid: int) -> Dict[str, List[List[Any]]]:
    stage, kind, status = dict(STAGES), dict(KINDS), dict(STATUSES)
    systems = [["Name", "Built in-house or vendor", "Lifecycle stage", "Owner", "Purpose", "Model", "Vendor", "Data used",
                "Data notes", "Discovered AI tools", "Runs on", "Gateway routes", "Criticality", "Use cases", "Open risks", "Updated"]]
    for s in list_systems(db, tid):
        c = s["criticality"]
        systems.append([s["name"], kind.get(s["kind"], s["kind"]), stage.get(s["stage"], s["stage"]), s["owner"], s["purpose"],
                        s["model"], s["vendor"], _join(s["data_classes"]), s["data_notes"],
                        _join(t["name"] for t in s["ai_items"]), _join(h["name"] for h in s["hosts"]),
                        _join(r["name"] for r in s["gateway_routes"]),
                        f"{c['name']}: {c['level'] or 'not scored'}" if c else None, s["use_cases"], s["risks"]["open"],
                        s["updated_at"]])
    ucs = [["Ticket", "Use case", "Decision", "Purpose", "Business owner", "Data classes", "Who is affected", "AI tools",
            "Known risks", "AI system", "Open risks", "Requested by", "Requested"]]
    for u in list_use_cases(db, tid):
        ucs.append([u["ticket_id"], u["subject"], DECISION.get(u["decision"], u["decision"].title()), u["purpose"], u["owner"],
                    _join(u["data_classes"]), u["affected"], _join(t["name"] for t in u["ai_tools"]),
                    {True: "Yes", False: "No"}.get(u["known_risks"]), (u["system"] or {}).get("name"), u["risks"]["open"],
                    u["requested_by"], u["requested_at"]])
    risks = [["Risk", "Category", "Likelihood", "Impact", "Score", "Level", "Status", "Owner", "Mitigation", "Review date",
              "Past review", "AI system", "Use case", "Source", "Description"]]
    for r in list_risks(db, tid):
        uc = r["use_case"]
        risks.append([r["title"], r["category"], r["likelihood"], r["impact"], r["score"], (r["level"] or "").title() or None,
                      status.get(r["status"], r["status"]), r["owner"], r["mitigation"], r["review_date"],
                      "Yes" if r["overdue"] else "No", (r["system"] or {}).get("name"),
                      f"#{uc['ticket_id']} {uc['subject'] or ''}".strip() if uc else None, r["source"], r["description"]])
    return {"Systems": systems, "Use cases": ucs, "Risks": risks}


def workbook(db: Session, tid: int) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    for title, rows in _sheets(db, tid).items():
        ws = wb.create_sheet(title)
        for row in rows:
            ws.append([csv_safe(v) for v in row])  # a typed "=..." stays text, never a formula
        for cell in ws[1]:
            cell.font = Font(bold=True)
        ws.freeze_panes = "A2"
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = min(60, max(12, *(len(str(c.value or "")) for c in col[:200])))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
