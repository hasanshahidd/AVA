"""CAIVA's evidence sources for the ported RCA: what the platform recorded about a set of hosts, services
and users in a time window, as Avacom's ``EvidenceRecord`` (``compat.evidence``).

Avacom asks log and metric stores (MSN, Elastic, Splunk, Prometheus). CAIVA has none of those; it has:
- ``helpdesk``: the analysed ticket and its linked/child incidents (always), and the tickets on those CIs,
  services or requesters: their symptom/workaround/resolution notes, activity (status changes,
  assignments), internal notes, replies and work logs;
- ``changes``: change tickets on them, when planned, approved, implemented (the change calendar);
- ``asset_journal``: the field-level change journal of the discovered assets behind the CIs;
- ``connectors``: SIEM/EDR alerts a connector sync pulled about those hosts (``SyncHistory.sync_metadata``).
A host is a CMDB CI (by its name, or its asset's host name, FQDN or address); a service is a CI or a
business service. A source with nothing to say returns nothing: the RCA then says the evidence was thin.
"""
from __future__ import annotations

import datetime
import json
import re

from grc.models import (
    AuditLog,
    HDBusinessService,
    HDCommunication,
    HDConfigurationItem,
    HDTicket,
    HDTicketActivity,
    HDTicketCI,
    HDTicketComment,
    HDTicketWorklog,
    IntegrationConnection,
    ITAsset,
    SyncHistory,
)
from grc.modules.helpdesk_native.rca.compat.alerts import ANALYSED, ticket_notes
from grc.modules.helpdesk_native.rca.compat.db import existed_or_new_session
from grc.modules.helpdesk_native.rca.compat.evidence import EvidenceQuery, EvidenceRecord, EvidenceSource

MAX_TEXT = 2000
_TAGS = re.compile(r"<[^>]+>")
UTC = datetime.timezone.utc


def _naive(moment: datetime.datetime) -> datetime.datetime:
    return moment.astimezone(UTC).replace(tzinfo=None)


def _lower(names) -> set[str]:
    return {n.strip().lower() for n in names if isinstance(n, str) and n.strip()}


def _plain(text: str | None) -> str:
    return " ".join(_TAGS.sub(" ", text or "").split())[:MAX_TEXT]


class _Scope:
    """The CIs, assets and business services a query names, in one tenant."""

    def __init__(self, session, tenant_id, query: EvidenceQuery):
        hosts, services = _lower(query.hosts), _lower(query.services)
        self.ci_host: dict[int, str] = {}       # CI id -> the name the query used for it
        self.ci_service: dict[int, str] = {}
        cis = session.query(HDConfigurationItem).filter(HDConfigurationItem.tenant_id == tenant_id).all()
        asset_ids = {ci.ava_asset_id for ci in cis if ci.ava_asset_id}
        assets = {a.id: a for a in session.query(ITAsset).filter(
            ITAsset.tenant_id == tenant_id, ITAsset.id.in_(asset_ids))} if asset_ids else {}
        for ci in cis:
            asset = assets.get(ci.ava_asset_id)
            names = [ci.name] + ([asset.host_name, asset.fqdn, asset.ip_address] if asset else [])
            hit = next((n for n in names if isinstance(n, str) and n.strip().lower() in hosts), None)
            if hit:
                self.ci_host[ci.id] = hit
            if ci.name and ci.name.strip().lower() in services:
                self.ci_service[ci.id] = ci.name
        self.business: dict[int, str] = {
            bs.id: bs.name for bs in session.query(HDBusinessService).filter(
                HDBusinessService.tenant_id == tenant_id) if bs.name and bs.name.strip().lower() in services}
        for ci in cis:  # a CI of a business service the query names
            if ci.business_service_id in self.business and ci.id not in self.ci_service:
                self.ci_service[ci.id] = self.business[ci.business_service_id]
        self.ci_ids = set(self.ci_host) | set(self.ci_service)
        self.assets = {ci.ava_asset_id: ci.id for ci in cis if ci.id in self.ci_ids and ci.ava_asset_id}
        self.users = _lower(query.users)

    def ticket_ids(self, session, tenant_id, process: str | None = None, exclude_process: str | None = None) -> dict:
        """Ticket id -> the CI it is on, for the tickets on the scope's CIs or business services."""
        found: dict[int, int | None] = {}
        q = session.query(HDTicket.id, HDTicket.ci_id, HDTicket.business_service_id, HDTicket.raised_by,
                          HDTicket.assigned_agent, HDTicket.process).filter(HDTicket.tenant_id == tenant_id)
        for tid_, ci_id, bs_id, raised_by, agent, proc in q:
            if (process and proc != process) or (exclude_process and proc == exclude_process):
                continue
            if ci_id in self.ci_ids or bs_id in self.business or _lower([raised_by, agent]) & self.users:
                found[tid_] = ci_id if ci_id in self.ci_ids else None
        if self.ci_ids:
            for ticket_id, ci_id in session.query(HDTicketCI.ticket_id, HDTicketCI.ci_id).filter(
                    HDTicketCI.tenant_id == tenant_id, HDTicketCI.ci_id.in_(self.ci_ids)):
                found.setdefault(ticket_id, ci_id)
            if process or exclude_process:
                procs = dict(session.query(HDTicket.id, HDTicket.process).filter(
                    HDTicket.tenant_id == tenant_id, HDTicket.id.in_(list(found))))
                found = {k: v for k, v in found.items()
                         if (not process or procs.get(k) == process)
                         and (not exclude_process or procs.get(k) != exclude_process)}
        return found

    def entity(self, ci_id) -> dict:
        return {"host": self.ci_host.get(ci_id), "service": self.ci_service.get(ci_id)}


class _Source(EvidenceSource):
    def _query_evidence(self, query: EvidenceQuery) -> list[EvidenceRecord]:
        start, end = _naive(query.start), _naive(query.end)
        with existed_or_new_session() as session:
            scope = _Scope(session, self.tenant_id, query)
            if not scope.ci_ids and not scope.business and not scope.users and not ANALYSED.get():
                return []
            return self._records(session, scope, start, end, query.limit)

    def _record(self, when, message, **fields) -> EvidenceRecord:
        return EvidenceRecord(timestamp=when.replace(tzinfo=UTC), source=self.provider_id, message=message[:MAX_TEXT],
                              **{k: v for k, v in fields.items() if v is not None})


class HelpdeskSource(_Source):
    LABEL = "Help Desk tickets"

    def _records(self, session, scope, start, end, limit):
        tid = self.tenant_id
        on = scope.ticket_ids(session, tid, exclude_process="change")
        for ticket_id in ANALYSED.get():  # the analysed ticket and its incidents: always their whole record
            on.setdefault(ticket_id, None)
        if not on:
            return []
        ids = list(on)
        out = []
        for t in session.query(HDTicket).filter(HDTicket.tenant_id == tid, HDTicket.id.in_(list(ANALYSED.get()))):
            notes = ticket_notes(t)
            if notes:  # its symptom, workaround and resolution notes, as of its last update
                when = max(min(t.updated_at or t.created_at or end, end), start)
                out.append(self._record(when, f"{(t.process or 'incident').title()} #{t.id} “{t.subject}” "
                                        f"record: {_plain(notes)}", category="ticket_record", action="recorded",
                                        user=t.assigned_agent, reference={"ticket": t.id}, **scope.entity(on[t.id])))
        for t in session.query(HDTicket).filter(HDTicket.tenant_id == tid, HDTicket.id.in_(ids),
                                                HDTicket.created_at.between(start, end)):
            out.append(self._record(t.created_at, f"{(t.process or 'incident').title()} #{t.id} opened: {t.subject}",
                                    category="ticket", action="opened", user=t.raised_by,
                                    reference={"ticket": t.id}, **scope.entity(on[t.id])))
        for a in session.query(HDTicketActivity).filter(HDTicketActivity.tenant_id == tid,
                                                        HDTicketActivity.ticket_id.in_(ids),
                                                        HDTicketActivity.created_at.between(start, end)):
            out.append(self._record(a.created_at, f"Ticket #{a.ticket_id}: {_plain(a.action)}", category="activity",
                                    reference={"ticket": a.ticket_id}, **scope.entity(on[a.ticket_id])))
        for c in session.query(HDTicketComment).filter(HDTicketComment.tenant_id == tid,
                                                       HDTicketComment.reference_ticket_id.in_(ids),
                                                       HDTicketComment.created_at.between(start, end)):
            out.append(self._record(c.created_at, f"Note on #{c.reference_ticket_id}: {_plain(c.content)}",
                                    category="note", user=c.commented_by, reference={"ticket": c.reference_ticket_id},
                                    **scope.entity(on[c.reference_ticket_id])))
        for m in session.query(HDCommunication).filter(HDCommunication.tenant_id == tid,
                                                       HDCommunication.reference_ticket_id.in_(ids),
                                                       HDCommunication.created_at.between(start, end)):
            out.append(self._record(m.communication_date or m.created_at,
                                    f"{'Reply' if m.sent_or_received == 'Sent' else 'Message'} on "
                                    f"#{m.reference_ticket_id}: {_plain(m.content)}", category="reply",
                                    user=m.sender, reference={"ticket": m.reference_ticket_id},
                                    **scope.entity(on[m.reference_ticket_id])))
        day_start, day_end = start.date(), end.date()
        for w in session.query(HDTicketWorklog).filter(HDTicketWorklog.tenant_id == tid,
                                                       HDTicketWorklog.ticket_id.in_(ids),
                                                       HDTicketWorklog.work_date.between(day_start, day_end)):
            when = max(min(w.created_at or end, end), start)
            out.append(self._record(when, f"Work log on #{w.ticket_id} ({w.minutes} min): {_plain(w.note)}",
                                    category="worklog", user=w.agent, reference={"ticket": w.ticket_id},
                                    **scope.entity(on[w.ticket_id])))
        return out


class ChangeSource(_Source):
    LABEL = "Changes"

    def _records(self, session, scope, start, end, limit):
        on = scope.ticket_ids(session, self.tenant_id, process="change")
        if not on:
            return []
        out = []
        for c in session.query(HDTicket).filter(HDTicket.tenant_id == self.tenant_id, HDTicket.id.in_(list(on))):
            what = f"Change #{c.id} “{c.subject}” ({c.change_type or 'normal'}, risk {c.change_risk or 'unknown'})"
            moments = [(c.created_at, "raised", "change raised"), (c.approved_at, "approved", "change approved"),
                       (c.planned_start, "started", "planned start of the change window"),
                       (c.planned_end, "ended", "planned end of the change window"),
                       (c.resolution_date, "implemented", "change closed")]
            for when, action, words in moments:
                if when and start <= when <= end:
                    out.append(self._record(when, f"{what}: {words}; state {c.approval_state or 'draft'}",
                                            category="change", action=action, user=c.approved_by or c.raised_by,
                                            severity="notice", reference={"ticket": c.id},
                                            attributes={"change_type": c.change_type, "risk": c.change_risk,
                                                        "approval_state": c.approval_state},
                                            **scope.entity(on[c.id])))
        return out


class AssetJournalSource(_Source):
    LABEL = "Asset change journal"

    def _records(self, session, scope, start, end, limit):
        if not scope.assets:
            return []
        rows = (session.query(AuditLog)
                .filter(AuditLog.tenant_id == self.tenant_id, AuditLog.action == "asset.updated",
                        AuditLog.resource_type == "it_asset", AuditLog.resource_id.in_(list(scope.assets)),
                        AuditLog.timestamp.between(start, end))
                .order_by(AuditLog.timestamp.desc()).limit(limit))
        out = []
        for row in rows:
            changes = row.changes if isinstance(row.changes, dict) else {}
            fields = [f for f in changes.get("fields") or [] if isinstance(f, dict)][:20]
            named = ", ".join(str(f.get("field") or f.get("label") or "") for f in fields[:8] if f)
            out.append(self._record(row.timestamp, f"Asset changed: {changes.get('detail') or 'fields changed'}"
                                    + (f" ({named})" if named else ""), category="asset_change",
                                    action="changed", severity="notice",
                                    attributes={"source": changes.get("source"), "fields": fields},
                                    reference={"audit_log": row.id, "asset": row.resource_id},
                                    **scope.entity(scope.assets[row.resource_id])))
        return out


class ConnectorSource(_Source):
    LABEL = "SIEM / EDR connectors"

    def _records(self, session, scope, start, end, limit):
        hosts = {name.lower(): ci_id for ci_id, name in scope.ci_host.items()}
        if not hosts:
            return []
        out = []
        q = (session.query(SyncHistory, IntegrationConnection.integration_type)
             .join(IntegrationConnection, IntegrationConnection.id == SyncHistory.connection_id)
             .filter(SyncHistory.tenant_id == self.tenant_id, SyncHistory.completed_at.between(start, end)))
        for history, kind in q:
            meta = history.sync_metadata if isinstance(history.sync_metadata, dict) else {}
            for event in meta.get("events") or []:
                host = str((event or {}).get("host") or "").lower()
                if host not in hosts:
                    continue
                out.append(self._record(history.completed_at, f"{kind} alert: {event.get('rule') or 'alert'}",
                                        category="security_alert", severity=event.get("severity"),
                                        attributes={"cves": event.get("cves") or [], "event_id": event.get("id")},
                                        reference={"sync": history.id, "event": event.get("id")},
                                        **scope.entity(hosts[host])))
        return out


SOURCES = {"helpdesk": HelpdeskSource, "changes": ChangeSource, "asset_journal": AssetJournalSource,
           "connectors": ConnectorSource}
