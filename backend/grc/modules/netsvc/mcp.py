"""Network tools for AI assistants over MCP (POST /netsvc/mcp, same JSON-RPC handler as /db-health/mcp).

Read tools: active alarms, device status, top talkers, path trace, service availability.
Write tools (safe, reversible): acknowledge an alarm with a note, open a maintenance window, open a Help Desk
ticket for an alarm. They need the same permission as the buttons in the UI (assets:asset_inventory:edit),
act as the signed-in user and leave an audit-log row. Nothing here ever talks to a device.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from grc.modules.db_health.mcp_server import _INT, ToolError, handle

EDIT = "assets:asset_inventory:edit"
_STR = {"type": "string"}
SERVER = {"name": "caiva-network", "instructions": "Network monitoring of your CAIVA workspace: alarms, devices, traffic, "
          "paths and business services. Write tools act as you and need the same permission as in the app."}


def _alarm(db: Session, tids: List[int], alarm_id: int):
    from grc.models import NetAlarm
    a = db.query(NetAlarm).filter(NetAlarm.id == alarm_id, NetAlarm.tenant_id.in_(tids)).first()
    if a is None:
        raise ToolError("Alarm not found")
    return a


def tools_for(user) -> Dict[str, tuple]:
    from grc.modules.netmon import alarms

    who = user.display_name or user.username or user.email

    def may_edit(db: Session) -> None:
        from grc.routers.admin_router import check_permission
        if not check_permission(user, db, EDIT):
            raise ToolError(f"You do not have permission to change network monitoring ({EDIT}).")

    def audit(db: Session, tid: int, action: str, kind: str, rid: Optional[int], changes: Dict[str, Any]) -> None:
        from grc.models import AuditLog
        db.add(AuditLog(tenant_id=tid, user_id=user.id, action=f"mcp:{action}", resource_type=kind, resource_id=rid,
                        changes={**changes, "via": "MCP"}))

    # ── read ──
    def list_active_alarms(db, tids, severity: Optional[str] = None):
        from grc.models import NetAlarm
        q = db.query(NetAlarm).filter(NetAlarm.tenant_id.in_(tids), NetAlarm.state.in_(alarms.ACTIVE))
        if severity:
            q = q.filter(NetAlarm.severity.in_(severity.split(",")))
        rows = q.order_by(NetAlarm.last_seen.desc()).limit(200).all()
        rows.sort(key=lambda a: (alarms.SEV_RANK.get(a.severity, 9), a.root_cause_id is not None))
        return {"items": [{k: v for k, v in alarms.serialise(a).items() if k != "comments"} for a in rows]}

    def device_status(db, tids, asset_id: int):
        from grc.models import ITAsset, NetAlarm
        from grc.modules.netmon.router import _iface, _latest_rows
        a = db.query(ITAsset).filter(ITAsset.id == asset_id, ITAsset.tenant_id.in_(tids)).first()
        if a is None:
            raise ToolError("Device not found")
        ifs = [_iface(r) for r in _latest_rows(db, tids, asset_id)]
        al = db.query(NetAlarm).filter(NetAlarm.tenant_id.in_(tids), NetAlarm.asset_id == asset_id, NetAlarm.state.in_(alarms.ACTIVE)).all()
        return {"device": {"id": a.id, "name": a.name, "ip": a.ip_address},
                "reachable": not any(x.kind == "unreachable" for x in al),
                "alarms": [{"id": x.id, "severity": x.severity, "title": x.title, "state": x.state} for x in al],
                "interfaces": {"total": len(ifs), "down": sum(1 for i in ifs if i["admin_up"] and i["oper_up"] is False),
                               "busiest": sorted(ifs, key=lambda i: -max(i["in_util"] or 0, i["out_util"] or 0))[:5]}}

    def top_talkers(db, tids, hours: int = 24, by: str = "source"):
        from grc.modules.netflow import analysis
        key = {"source": "by_source", "destination": "by_destination", "conversation": "by_conversation",
               "application": "by_application", "protocol": "by_protocol", "internet": "internet_talkers"}.get(by)
        if key is None:
            raise ToolError("by must be source, destination, conversation, application, protocol or internet")
        s = analysis.summary(db, tids, max(1, min(int(hours), 24 * 30)))
        return {"hours": s["hours"], "totals": s["totals"], "top": s[key]}

    def path_trace(db, tids, source: str, destination: str):
        from grc.modules.netflow.router import run_trace
        return run_trace(db, tids, source, destination)

    def service_availability(db, tids, service_id: Optional[int] = None):
        from grc.models import NetService
        from .sla import report
        q = db.query(NetService).filter(NetService.tenant_id.in_(tids))
        if service_id:
            q = q.filter(NetService.id == service_id)
        out = []
        for s in q.order_by(NetService.name).all():
            r = report(db, s)
            out.append({"id": s.id, "name": s.name, "target": r["target"], "status": r["status"], "down_now": r["down_now"],
                        **{k: r[k]["pct"] for k in ("day", "week", "month")}})
        if service_id and not out:
            raise ToolError("Service not found")
        return {"items": out}

    # ── write ──
    def acknowledge_alarm(db, tids, alarm_id: int, note: Optional[str] = None):
        may_edit(db)
        a = _alarm(db, tids, alarm_id)
        audit(db, a.tenant_id, "acknowledge_alarm", "net_alarm", a.id, {"note": (note or "")[:2000]})
        alarms.acknowledge(db, a, who, (note or "")[:2000] or None)
        return {"alarm": alarms.serialise(a)}

    def open_maintenance(db, tids, name: str, hours: int, asset_ids: Optional[List[int]] = None, reason: Optional[str] = None):
        from grc.models import ITAsset, NetMaintenance
        may_edit(db)
        tid = tids[0]
        if not 1 <= int(hours) <= 24 * 14:
            raise ToolError("A maintenance window lasts 1 hour to 14 days")
        ids = sorted({int(i) for i in asset_ids or []})
        if ids and {i for (i,) in db.query(ITAsset.id).filter(ITAsset.tenant_id == tid, ITAsset.id.in_(ids)).all()} != set(ids):
            raise ToolError("Some devices are not in this workspace's inventory")
        now = datetime.utcnow()
        w = NetMaintenance(tenant_id=tid, name=(name or "Maintenance").strip()[:200], reason=(reason or "").strip()[:2000] or None,
                           asset_ids=ids, starts_at=now, ends_at=now + timedelta(hours=int(hours)), created_by=f"{who} (via AI assistant)")
        db.add(w)
        db.flush()
        audit(db, tid, "open_maintenance", "net_maintenance", w.id, {"name": w.name, "asset_ids": ids, "hours": int(hours)})
        db.commit()
        return {"window": {"id": w.id, "name": w.name, "asset_ids": ids, "starts_at": w.starts_at.isoformat() + "Z",
                           "ends_at": w.ends_at.isoformat() + "Z"}}

    def create_ticket(db, tids, alarm_id: int):
        may_edit(db)
        a = _alarm(db, tids, alarm_id)
        audit(db, a.tenant_id, "create_ticket", "net_alarm", a.id, {})
        try:
            return {"ticket": alarms.open_ticket(db, a, who)}
        except Exception:  # noqa: BLE001 - Help Desk not set up: say so, keep details in the log
            db.rollback()
            raise ToolError("Could not open a Help Desk ticket; check that Help Desk can create tickets in this workspace.")

    for fn in (acknowledge_alarm, open_maintenance, create_ticket):
        fn.write = True                                  # announced as not read-only
    return {
        "list_active_alarms": (list_active_alarms, "Active network alarms, worst first (severity filter: critical,major,...).",
                               {"severity": _STR}, []),
        "device_status": (device_status, "Is a device reachable, its active alarms and its busiest / down ports.",
                          {"asset_id": _INT}, ["asset_id"]),
        "top_talkers": (top_talkers, "Who uses the network most (by source, destination, conversation, application, protocol or internet).",
                        {"hours": _INT, "by": _STR}, []),
        "path_trace": (path_trace, "Hop-by-hop path between two devices (asset id, name or IP) with ports, link load and alarms.",
                       {"source": _STR, "destination": _STR}, ["source", "destination"]),
        "service_availability": (service_availability, "Availability % (day / 7 days / 30 days) and SLA status of business services.",
                                 {"service_id": _INT}, []),
        "acknowledge_alarm": (acknowledge_alarm, "Acknowledge an alarm, with an optional note. Needs edit permission.",
                              {"alarm_id": _INT, "note": _STR}, ["alarm_id"]),
        "open_maintenance": (open_maintenance, "Start a maintenance window now for some devices (empty = whole network) "
                             "so their alarms do not notify. Needs edit permission.",
                             {"name": _STR, "hours": _INT, "asset_ids": {"type": "array", "items": {"type": "integer"}}, "reason": _STR},
                             ["name", "hours"]),
        "create_ticket": (create_ticket, "Open a Help Desk incident for an alarm (once). Needs edit permission.",
                          {"alarm_id": _INT}, ["alarm_id"]),
    }


def handle_for(db: Session, tids: List[int], user, msg: Any) -> Optional[Dict[str, Any]]:
    return handle(db, tids, msg, tools_for(user), SERVER)
