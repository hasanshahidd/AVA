"""Help Desk report library (Halo gap #3, rows 61-62): the catalogue of ready-made reports.

Pure data, no imports from the Help Desk package, so the Report Builder registry
(routers/reporting_router.py) can load it at import time. Every entry is a Report Builder
dataset ``hd_std_<key>``: it runs, previews, exports as CSV / XLSX / PDF and is emailed on a
schedule by the engine that already serves the eight standard reports. The builders that
fill each one live in helpdesk_native/report_library.py (a test keeps both in step).

Fields
  group    the library's section heading
  title    the report's name ("Help Desk: ..." is prefixed for the dataset label)
  purpose  one line, shown behind the (i) icon
  chart    table | bar | line | pie, drawn over ``x`` (labels) and ``y`` (value columns)
  columns  [(column, header)], in order; None = the standard report's own columns
  params   the parameters that apply: dates (created between), team, department, priority, process
  drill    list filters that open every row of a list-style report (/helpdesk/tickets?...)

Parameters are Report Builder filters on the ticket rows (created_at, agent_group_id,
department_id, priority_id, process), so a report's numbers cover the tickets the
parameters pick, and a row's own drill filters (``_drill``) plus the same parameters open
exactly the tickets it counts.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

ALL = ("dates", "team", "department", "priority", "process")
NO_PROCESS = ("dates", "team", "department", "priority")


def _r(group: str, title: str, purpose: str, chart: str, x: Optional[str], y: List[str],
       columns: Optional[List[Tuple[str, str]]], params=ALL, drill: Optional[Dict[str, str]] = None) -> dict:
    return {"group": group, "title": title, "purpose": purpose, "chart": chart, "x": x, "y": y,
            "columns": columns, "params": list(params), "drill": drill}


_SLA_COLS = [("tickets", "Tickets"), ("met", "SLA met"), ("breached", "SLA breached"), ("met_pct", "Met %")]
_SLA_Y = ["met", "breached"]
SLA, DESK, AGENTS, CSAT, CHANGE, PROBLEM, SERVICE, GOV, MIS = (
    "SLA", "Service desk", "Agents and workload", "Customer satisfaction", "Change", "Problem",
    "Knowledge and requests", "Approvals and escalations", "MIS and regulator packs")

CATALOG: Dict[str, dict] = {
    # ── the eight standard reports (their columns stay in reporting_router._HD_STD) ──
    "hd_std_open_by_team": _r(DESK, "Open tickets by team and priority",
        "Every open ticket counted per team and priority, with how many are unassigned, past their SLA, and the oldest.",
        "bar", "team", ["open", "breached"], None),
    "hd_std_sla_breaches": _r(SLA, "SLA breaches this month",
        "Each first-response or resolution deadline missed this calendar month: ticket, team, assignee, due time and hours late.",
        "table", None, [], None),
    "hd_std_daily_flow": _r(DESK, "Tickets created vs resolved per day (last 30 days)",
        "One row per day for the last 30 days: tickets opened, tickets resolved and the net change in the backlog.",
        "line", "day", ["created", "resolved"], None),
    "hd_std_agent_performance": _r(AGENTS, "Agent performance (last 30 days)",
        "Per agent: assigned, resolved, average first response and resolution, SLA %, first-contact resolution and utilisation.",
        "bar", "agent", ["assigned", "resolved"], None),
    "hd_std_change_success": _r(CHANGE, "Change success rate",
        "Per month, the post-implementation review outcomes of changes and the success rate.",
        "bar", "month", ["successful", "failed", "rolled_back"], None),
    "hd_std_problem_register": _r(PROBLEM, "Problem and known-error register",
        "Every problem with its status, known-error flag, root cause, workaround and number of linked incidents.",
        "table", None, [], None, drill={"process": "problem"}),
    "hd_std_contract_expiry": _r(GOV, "Contracts expiring in the next 90 days",
        "Active contracts ending in the next 90 days: party, end date, days left, auto-renew, notice period, value and owner.",
        "table", None, [], None, params=()),
    "hd_std_ola": _r(SLA, "OLA and underpinning contracts by team and month",
        "Per month, each team (OLA) and supplier (underpinning contract): legs met, breached and still running, and how many breached legs sat on a ticket whose SLA also breached.",
        "table", None, [], None, params=()),
    "hd_std_ola_legs": _r(SLA, "OLA and underpinning-contract legs",
        "Every team and supplier leg behind the OLA summary: ticket, party, start, due, stop and verdict.",
        "table", None, [], None, params=()),
    "hd_std_csat": _r(CSAT, "CSAT summary",
        "Customer satisfaction overall, per team and per agent: responses, average rating out of 5, % satisfied and dissatisfied.",
        "table", None, [], None),

    # ── SLA ──
    "hd_std_sla_by_team": _r(SLA, "SLA met and breached by team",
        "Per team, the tickets with an SLA verdict that met or breached it (the dashboard's breach rule) and the met rate.",
        "bar", "team", _SLA_Y, [("team", "Team")] + _SLA_COLS),
    "hd_std_sla_by_priority": _r(SLA, "SLA met and breached by priority",
        "Per priority, how many tickets met or breached their SLA and the met rate.",
        "bar", "priority", _SLA_Y, [("priority", "Priority")] + _SLA_COLS),
    "hd_std_sla_by_category": _r(SLA, "SLA met and breached by category",
        "Per ticket category, how many tickets met or breached their SLA and the met rate.",
        "bar", "category", _SLA_Y, [("category", "Category")] + _SLA_COLS),
    "hd_std_sla_by_month": _r(SLA, "SLA met and breached by month",
        "Per month the tickets were raised in, how many met or breached their SLA: the SLA trend for MIS packs.",
        "line", "month", _SLA_Y, [("month", "Month")] + _SLA_COLS),
    "hd_std_sla_by_agent": _r(SLA, "SLA breaches by agent",
        "Per assignee, how many of their tickets met or breached the SLA, worst first.",
        "bar", "agent", _SLA_Y, [("agent", "Agent")] + _SLA_COLS),
    "hd_std_at_risk": _r(SLA, "Tickets at risk of breach (next 24 hours)",
        "Open tickets whose next SLA deadline falls within 24 hours and has not been missed yet, soonest first.",
        "table", None, [], [("ticket", "Ticket"), ("subject", "Subject"), ("process", "Process"), ("priority", "Priority"),
                            ("team", "Team"), ("assigned_to", "Assigned to"), ("due", "Due"), ("hours_left", "Hours left")],
        drill={"sla": "at_risk"}),
    "hd_std_vuln_sla": _r(SLA, "Vulnerability-sourced tickets by SLA",
        "Tickets raised from vulnerability findings, per priority: open, SLA met, breached and at risk.",
        "bar", "priority", ["met", "breached", "at_risk"],
        [("priority", "Priority"), ("tickets", "Tickets"), ("open", "Open"), ("met", "SLA met"), ("breached", "SLA breached"),
         ("at_risk", "At risk (24h)"), ("met_pct", "Met %")], drill={"channel": "Security finding"}),

    # ── service desk ──
    "hd_std_backlog_ageing": _r(DESK, "Backlog ageing",
        "Open tickets by time since they were raised: under a day, 1-3, 3-7, 7-14 and 14+ days.",
        "bar", "age", ["open"], [("age", "Age"), ("open", "Open tickets"), ("unassigned", "Unassigned"),
                                 ("breached", "SLA breached")]),
    "hd_std_reopen_rate": _r(DESK, "Reopen rate by team",
        "Per team, the resolved tickets that were later moved back to an open status, and the reopen rate.",
        "bar", "team", ["reopened"], [("team", "Team"), ("resolved", "Resolved"), ("reopened", "Reopened"),
                                      ("reopen_pct", "Reopen %")]),
    "hd_std_fcr": _r(DESK, "First-contact resolution by team",
        "Per team, the resolved tickets closed with a single agent reply and never reopened.",
        "bar", "team", ["fcr"], [("team", "Team"), ("resolved", "Resolved"), ("fcr", "First-contact resolved"),
                                 ("fcr_pct", "First-contact %")]),
    "hd_std_mtta_mttr": _r(DESK, "MTTA and MTTR by priority",
        "Per priority, mean time to acknowledge (first response) and mean and median time to resolve, in hours.",
        "bar", "priority", ["mtta_hours", "mttr_hours"],
        [("priority", "Priority"), ("responded", "Responded"), ("mtta_hours", "MTTA (hours)"), ("resolved", "Resolved"),
         ("mttr_hours", "MTTR (hours)"), ("median_resolution_hours", "Median resolution (hours)")]),
    "hd_std_channel_mix": _r(DESK, "Channel mix",
        "Tickets by the channel they came in on (email, portal, agent, monitoring, vulnerability finding ...).",
        "pie", "channel", ["tickets"], [("channel", "Channel"), ("tickets", "Tickets"), ("share_pct", "Share %")]),
    "hd_std_top_categories": _r(DESK, "Top categories",
        "Ticket categories by volume, with how many are open, resolved and past their SLA.",
        "bar", "category", ["tickets"], [("category", "Category"), ("tickets", "Tickets"), ("open", "Open"),
                                         ("resolved", "Resolved"), ("breached", "SLA breached")]),
    "hd_std_top_cis": _r(DESK, "Top configuration items",
        "The configuration items with the most tickets, split by incidents, problems and changes.",
        "bar", "ci", ["tickets"], [("ci", "Configuration item"), ("tickets", "Tickets"), ("incidents", "Incidents"),
                                   ("problems", "Problems"), ("changes", "Changes"), ("open", "Open")]),
    "hd_std_by_department": _r(DESK, "Tickets by department",
        "Ticket volume per intake department, with open, resolved and SLA breached.",
        "bar", "department", ["tickets"], [("department", "Department"), ("tickets", "Tickets"), ("open", "Open"),
                                           ("resolved", "Resolved"), ("breached", "SLA breached")]),
    "hd_std_process_by_month": _r(DESK, "Ticket volume by process per month",
        "Per month, how many incidents, service requests, problems, changes and questions were raised.",
        "bar", "month", ["incident", "service_request", "problem", "change", "question"],
        [("month", "Month"), ("incident", "Incidents"), ("service_request", "Service requests"), ("problem", "Problems"),
         ("change", "Changes"), ("question", "Questions"), ("total", "Total")], params=NO_PROCESS),
    "hd_std_resolution_codes": _r(DESK, "Resolution codes",
        "Resolved tickets by the resolution code the agent chose when resolving.",
        "pie", "resolution_code", ["tickets"], [("resolution_code", "Resolution code"), ("tickets", "Tickets"),
                                                ("share_pct", "Share %")]),
    "hd_std_unassigned_open": _r(DESK, "Unassigned open tickets",
        "Every open ticket nobody is assigned to, oldest first.",
        "table", None, [], [("ticket", "Ticket"), ("subject", "Subject"), ("process", "Process"), ("priority", "Priority"),
                            ("team", "Team"), ("created", "Created"), ("age_days", "Age (days)"), ("sla", "SLA")],
        drill={"agent": "__none", "status": "__open"}),
    "hd_std_major_incidents": _r(DESK, "Major incidents",
        "Every declared major incident: who declared it and when, linked incidents, status and time to resolve.",
        "table", None, [], [("ticket", "Ticket"), ("subject", "Subject"), ("priority", "Priority"), ("team", "Team"),
                            ("declared_at", "Declared"), ("declared_by", "Declared by"), ("linked_incidents", "Linked incidents"),
                            ("status", "Status"), ("resolved", "Resolved"), ("hours_to_resolve", "Hours to resolve")],
        drill={"major": "major"}),

    # ── agents ──
    "hd_std_agent_utilisation": _r(AGENTS, "Agent utilisation and worklog hours",
        "Per agent: tickets assigned, resolved and open, plus hours logged and utilisation over the last 30 working days.",
        "bar", "agent", ["utilisation_pct"],
        [("agent", "Agent"), ("assigned", "Assigned"), ("resolved", "Resolved"), ("open_now", "Open now"),
         ("logged_hours_30d", "Logged hours (30 days)"), ("working_hours_30d", "Working hours (30 days)"),
         ("utilisation_pct", "Utilisation %")]),
    "hd_std_worklog_hours": _r(AGENTS, "Worklog hours by team and agent",
        "Time logged on the tickets in scope, per ticket team and the agent who logged it, with billable hours.",
        "bar", "agent", ["hours"], [("team", "Team"), ("agent", "Agent"), ("tickets", "Tickets"), ("entries", "Entries"),
                                    ("hours", "Hours"), ("billable_hours", "Billable hours")]),

    # ── customer satisfaction ──
    "hd_std_csat_trend": _r(CSAT, "CSAT trend by month",
        "Per month, rated tickets, the average rating out of 5, the share satisfied (4-5 stars) and dissatisfied (1-2).",
        "line", "month", ["avg_rating"], [("month", "Month"), ("rated", "Rated"), ("avg_rating", "Avg rating (/5)"),
                                          ("satisfied_pct", "Satisfied %"), ("dissatisfied", "Dissatisfied")]),
    "hd_std_csat_low": _r(CSAT, "Low CSAT scores",
        "Every ticket rated 1 or 2 stars, with the requester's comment, for follow-up.",
        "table", None, [], [("ticket", "Ticket"), ("subject", "Subject"), ("team", "Team"), ("assigned_to", "Assigned to"),
                            ("stars", "Stars"), ("comment", "Comment"), ("resolved", "Resolved")], drill={"csat": "1,2"}),

    # ── change ──
    "hd_std_change_types": _r(CHANGE, "Emergency vs normal changes",
        "Per change type (standard, normal, emergency): how many, implemented, successful, failed and the success rate.",
        "bar", "change_type", ["changes", "failed"],
        [("change_type", "Change type"), ("changes", "Changes"), ("implemented", "Implemented"), ("successful", "Successful"),
         ("failed", "Failed or rolled back"), ("success_pct", "Success %")], params=NO_PROCESS),
    "hd_std_failed_changes": _r(CHANGE, "Failed changes with PIR outcome",
        "Changes whose post-implementation review says failed or rolled back, with the review's findings.",
        "table", None, [], [("change", "Change"), ("subject", "Subject"), ("change_type", "Type"), ("risk", "Risk"),
                            ("outcome", "Outcome"), ("objectives_met", "Objectives met"), ("incidents_caused", "Incidents caused"),
                            ("lessons_learned", "Lessons learned"), ("reviewed_by", "Reviewed by"), ("reviewed_at", "Reviewed")],
        params=NO_PROCESS),
    "hd_std_change_calendar": _r(CHANGE, "Change calendar compliance",
        "Per month of the planned start: changes done inside their planned window, late, overdue, and planned inside a freeze.",
        "bar", "month", ["in_window", "late", "overdue"],
        [("month", "Month"), ("scheduled", "Scheduled"), ("in_window", "Done in window"), ("late", "Done late"),
         ("overdue", "Overdue, not done"), ("upcoming", "Upcoming"), ("in_freeze", "Planned in a freeze"),
         ("compliance_pct", "Compliance %")], params=NO_PROCESS),

    # ── problem ──
    "hd_std_problem_mttr": _r(PROBLEM, "Problem MTTR by priority",
        "Per priority: problems, how many are resolved, the mean and median time to resolve, and known errors.",
        "bar", "priority", ["mttr_hours"], [("priority", "Priority"), ("problems", "Problems"), ("open", "Open"),
                                            ("resolved", "Resolved"), ("mttr_hours", "MTTR (hours)"),
                                            ("median_hours", "Median (hours)"), ("known_errors", "Known errors")],
        params=NO_PROCESS),
    "hd_std_known_errors": _r(PROBLEM, "Known errors with workaround",
        "Every known error, its workaround (or that it has none) and how many incidents it covers.",
        "table", None, [], [("problem", "Problem"), ("subject", "Subject"), ("status", "Status"), ("priority", "Priority"),
                            ("team", "Team"), ("has_workaround", "Has workaround"), ("workaround", "Workaround"),
                            ("linked_incidents", "Linked incidents"), ("age_days", "Age (days)")], params=NO_PROCESS),

    # ── knowledge and requests ──
    "hd_std_kb_usage": _r(SERVICE, "Knowledge base usage and deflection",
        "Per article: views, helpful votes, tickets it was linked to, and views per linked ticket (a self-service indicator).",
        "bar", "article", ["views", "linked_tickets"],
        [("article", "Article"), ("status", "Status"), ("visibility", "Visibility"), ("views", "Views (all time)"),
         ("helpful", "Helpful"), ("not_helpful", "Not helpful"), ("linked_tickets", "Linked tickets"),
         ("resolved_linked", "Resolved linked tickets"), ("views_per_ticket", "Views per linked ticket")]),
    "hd_std_fulfilment": _r(SERVICE, "Request fulfilment time per catalogue item",
        "Per catalogue item: requests, fulfilled, mean and median fulfilment time, and fulfilled within SLA.",
        "bar", "item", ["avg_hours"], [("item", "Catalogue item"), ("requests", "Requests"), ("open", "Open"),
                                       ("fulfilled", "Fulfilled"), ("avg_hours", "Avg fulfilment (hours)"),
                                       ("median_hours", "Median (hours)"), ("within_sla_pct", "Within SLA %")],
        params=NO_PROCESS),

    # ── approvals and escalations ──
    "hd_std_approvals": _r(GOV, "Approvals turnaround",
        "Per approval kind (request, CAB, emergency CAB): decided, approved, rejected, pending and time to decide.",
        "bar", "kind", ["avg_hours"], [("kind", "Approval"), ("approvals", "Approvals"), ("approved", "Approved"),
                                       ("rejected", "Rejected"), ("pending", "Pending"), ("avg_hours", "Avg hours to decide"),
                                       ("median_hours", "Median hours"), ("oldest_pending_hours", "Oldest pending (hours)")]),
    "hd_std_escalations": _r(GOV, "Escalations by level",
        "How many tickets reached each escalation level: first and second SLA warning, breach, and each escalation rule.",
        "bar", "level", ["tickets"], [("level", "Level"), ("tickets", "Tickets"), ("escalations", "Escalations"),
                                      ("last", "Most recent")]),

    # ── MIS ──
    "hd_std_tat_monthly": _r(MIS, "TAT / MIS monthly summary",
        "Per month: raised, resolved, still open, mean first response and resolution, SLA met %, and CSAT. The board pack.",
        "line", "month", ["created", "resolved"],
        [("month", "Month"), ("created", "Raised"), ("resolved", "Resolved"), ("open", "Still open"),
         ("avg_first_response_hours", "Avg first response (hours)"), ("avg_resolution_hours", "Avg resolution (hours)"),
         ("fr_within_pct", "First response within SLA %"), ("res_within_pct", "Resolution within SLA %"),
         ("sla_met_pct", "SLA met %"), ("avg_csat", "Avg CSAT (/5)")]),
}

# the reports this catalogue adds (columns here); the eight standard ones keep theirs in reporting_router
LIBRARY = {k: v for k, v in CATALOG.items() if v["columns"] is not None}
