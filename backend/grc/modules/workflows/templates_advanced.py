"""Advanced templates: real use cases built on the newer steps (Parallel, Wait until, Run another
workflow, Set variables / formulas, Business hours, Ask AI) and on the integrations (ServiceNow /
Jira, PagerDuty, Slack, Teams, HTTP API), plus the triggers that had only one template.

Like every template these are created switched OFF; people, connections, secrets and the
workflow a "Run workflow" step calls are picked by the user (see `setup`).
"""
from __future__ import annotations

from typing import Dict, List, Optional

from .templates import E, T, TEMPLATES, act, approval, cond, each, end, switch, tpl, wait
from .templates_library import APPROVERS, PEOPLE, V, VUL_LINK, bell, mail, ticket

HD = "/helpdesk"
TID = "{{payload.ticket_id}}"
FIXED = "remediated,verified,closed"
ITSM = "Pick your ticketing connection (ServiceNow, Jira Service Management, ...)"
PD = "Workflows → Settings: add the PagerDuty integration key as the secret pagerduty_key"
SUB = "Pick the workflow to run (e.g. your shared 'notify the security team' flow)"


# ── builders for the newer step types ──────────────────────────────────────

def parallel(id_: str, label: str, branches: int) -> dict:
    return {"id": id_, "type": "parallel", "label": label, "config": {"branches": branches}}


def until(id_: str, label: str, action: str, params: dict, rules: list, every_minutes: int, timeout_hours: int,
          match: str = "all") -> dict:
    """Wait until a lookup matches: edge 'met' when it does, 'timeout' when time runs out."""
    return {"id": id_, "type": "wait_until", "label": label, "config": {
        "check": {"action": action, "params": params}, "match": match,
        "rules": [{"field": f, "op": o, "value": v} for f, o, v in rules],
        "every_minutes": every_minutes, "timeout_hours": timeout_hours}}


def calc(id_: str, label: str, **formulas: str) -> dict:
    """Set variables; read them later as {{vars.var.<name>}}."""
    return {"id": id_, "type": "set_vars", "label": label,
            "config": {"assignments": [{"name": k, "formula": v} for k, v in formulas.items()]}}


def office_hours(id_: str = "bh", label: str = "Wait for office hours") -> dict:
    return {"id": id_, "type": "business_hours", "label": label, "config": {}}


def subflow(id_: str, label: str, payload: Optional[Dict[str, str]] = None, wait_for_it: bool = True) -> dict:
    return {"id": id_, "type": "subflow", "label": label,
            "config": {"workflow_id": None, "payload": payload or {}, "wait": wait_for_it}}


def ai(id_: str, label: str, task: str, text: str, labels: str = "") -> dict:
    params = {"task": task, "text": text}
    if labels:
        params["labels"] = labels
    return act(id_, label, "ai.generate", **params)


def retry(node: dict, attempts: int, delays: List[int]) -> dict:
    node["config"]["retry"] = {"attempts": attempts, "delays_minutes": delays}
    return node


def note(id_, message, ticket_id=TID, label="Internal note"):
    return act(id_, label, "helpdesk.add_note", ticket_id=ticket_id, message=message, internal=True)


RISK = ('round(float(coalesce({{payload.cvss_score}}, 0)) * 10 + (25 if {{payload.kev_flag}} else 0) '
        '+ (15 if float(coalesce({{payload.epss_score}}, 0)) >= 0.5 else 0))')

ADV = [
    # ═════════════ Vulnerabilities: risk logic ═════════════
    tpl("adv_vuln_risk_score_router", "Score new findings and route by risk", "Vulnerabilities",
        "Works out a risk score (CVSS x 10, +25 if on CISA KEV, +15 if EPSS is 50% or more) and a priority band. "
        "P1 opens a ticket, alerts and emails at the same time; P2 opens a ticket and assigns the owner; "
        "P3 only notifies.",
        trigger_type="event", event="vulnerability.created",
        nodes=[T("New finding"),
               calc("r", "Risk score and band", risk=RISK,
                    band='"P1" if (' + RISK + ') >= 90 else ("P2" if (' + RISK + ') >= 60 else "P3")'),
               switch("sw", "Which band?", "{{vars.var.band}}", ["P1", "P2"]),
               parallel("p1", "P1: all at once", 3),
               act("p1t", "Ticket", "vulnerability.push_to_helpdesk", vulnerability_id=V),
               bell("p1b", "P1 risk {{vars.var.risk}}: {{payload.title}}", "{{payload.cve_id}} on {{payload.affected_host}}",
                    "error", link=VUL_LINK, label="Alert"),
               mail("p1m", "P1 finding: {{payload.title}}", "Risk score {{vars.var.risk}}. {{payload.cve_id}} on "
                    "{{payload.affected_host}}.", label="Email"),
               act("p2t", "Ticket (P2)", "vulnerability.push_to_helpdesk", vulnerability_id=V),
               act("p2o", "Assign owner", "vulnerability.assign_owner", vulnerability_id=V, user_id=""),
               bell("p3", "P3 finding: {{payload.title}}", "Risk score {{vars.var.risk}}", "info", link=VUL_LINK,
                    label="Notify (P3)"),
               end()],
        edges=[E("trigger", "r"), E("r", "sw"), E("sw", "p1", "P1"), E("p1", "p1t", "branch_1"), E("p1", "p1b", "branch_2"),
               E("p1", "p1m", "branch_3"), E("p1", "end", "done"), E("sw", "p2t", "P2"), E("p2t", "p2o"), E("p2o", "end"),
               E("sw", "p3", "default"), E("p3", "end")],
        setup=["Pick the owner to assign", PEOPLE]),

    tpl("adv_vuln_due_date_plan", "Remediation plan with a due date by severity", "Vulnerabilities",
        "Every new critical or high finding gets a remediation plan whose target date follows your policy "
        "(critical 7 days, high 30 days).",
        trigger_type="event", event="vulnerability.created", filter_rules=[("severity", "in", "critical,high")],
        nodes=[T("Critical/high found"),
               calc("d", "Target date", days='7 if {{payload.severity}} == "critical" else 30',
                    due='date_only(add_days(now(), 7 if {{payload.severity}} == "critical" else 30))'),
               act("pl", "Remediation plan", "vulnerability.create_remediation_plan", vulnerability_id=V,
                   title="Fix {{payload.cve_id}} by {{vars.var.due}}", fix_type="patch",
                   summary="Policy: fix {{payload.severity}} findings within {{vars.var.days}} days."),
               bell("b", "Plan due {{vars.var.due}}: {{payload.title}}", "", "info", link=VUL_LINK)],
        edges=[E("trigger", "d"), E("d", "pl"), E("pl", "b")], setup=[PEOPLE]),

    tpl("adv_vuln_sla_escalation_ladder", "Overdue finding: escalation ladder", "Vulnerabilities",
        "When a finding passes its due date: tell the owner, then check every hour for a day. Fixed: stop. "
        "Still open: wait for office hours, email the manager and open a high-impact ticket.",
        trigger_type="event", event="vulnerability.sla_breached",
        nodes=[T("Past due date"),
               bell("o", "Overdue: {{payload.title}}", "Due {{payload.due_date}}. Fix it or ask for an exception.",
                    "warning", link=VUL_LINK, label="Tell the owner"),
               until("w", "Fixed within a day?", "vulnerability.lookup", {"vulnerability_id": V},
                     [("vars.w.status", "in", FIXED)], 60, 24),
               office_hours(),
               mail("m", "Escalation: {{payload.title}} is overdue", "{{payload.cve_id}} on {{payload.affected_host}} "
                    "was due {{payload.due_date}} and is still open.", label="Email the manager"),
               ticket("t", "Overdue finding: {{payload.title}}", "{{payload.cve_id}} on {{payload.affected_host}}, "
                      "due {{payload.due_date}}.", "High", "High"),
               end()],
        edges=[E("trigger", "o"), E("o", "w"), E("w", "end", "met"), E("w", "bh", "timeout"), E("bh", "m"),
               E("m", "t"), E("t", "end")],
        setup=[PEOPLE]),

    tpl("adv_kev_fix_and_verify", "KEV finding: ticket, wait for the fix, rescan to verify", "Vulnerabilities",
        "A finding added to CISA KEV gets a remediation ticket. When the ticket is resolved, the host is "
        "rescanned to prove the fix. If nothing happens within a week, the team is alerted.",
        trigger_type="event", event="vulnerability.kev_flagged",
        nodes=[T("Added to KEV"),
               act("tk", "Remediation ticket", "vulnerability.push_to_helpdesk", vulnerability_id=V),
               until("w", "Ticket resolved?", "helpdesk.lookup_ticket", {"ticket_id": "{{vars.tk.ticket_id}}"},
                     [("vars.w.is_open", "eq", False)], 240, 168),
               act("f", "Find the host", "asset.find", host_name="{{payload.affected_host}}"),
               cond("has", "In inventory?", ("vars.f.found", "eq", True)),
               act("sc", "Rescan to verify", "scan.run_asset", asset_id="{{vars.f.asset_id}}", coverage="auto"),
               bell("late", "KEV fix not done after a week: {{payload.title}}", "{{payload.cve_id}}", "error",
                    link=VUL_LINK, label="Alert: still open"),
               end()],
        edges=[E("trigger", "tk"), E("tk", "w"), E("w", "f", "met"), E("f", "has"), E("has", "sc", "true"),
               E("has", "end", "false"), E("sc", "end"), E("w", "late", "timeout"), E("late", "end")],
        setup=[PEOPLE]),

    tpl("adv_exception_ai_review", "Risk exception: AI summary, then a person decides", "Vulnerabilities",
        "When someone asks to accept a risk, AI summarises the justification for the approver, who approves or "
        "denies. The decision is recorded on the finding under the approver's name.",
        trigger_type="event", event="vulnerability.exception_requested",
        nodes=[T("Exception requested"),
               ai("s", "Summarise the request", "summarize",
                  "{{payload.title}} ({{payload.cve_id}}, {{payload.severity}}). Justification: "
                  "{{payload.exception_justification}}"),
               approval("ap", "Accept this risk?", "Risk exception: {{payload.title}}",
                        "AI summary (check it): {{vars.s.result}}", 72),
               act("ok", "Record approval", "vulnerability.decide_exception", vulnerability_id=V, decision="approve",
                   decided_by="{{vars.ap.decided_by_id}}", comment="Approved in workflow"),
               act("no", "Record denial", "vulnerability.decide_exception", vulnerability_id=V, decision="deny",
                   decided_by="{{vars.ap.decided_by_id}}", comment="Denied in workflow"),
               end()],
        edges=[E("trigger", "s"), E("s", "ap"), E("s", "ap", "error"), E("ap", "ok", "approved"),
               E("ap", "no", "rejected"), E("ok", "end"), E("no", "end")],
        setup=[APPROVERS]),

    tpl("adv_exception_revoked_reopen", "Risk exception revoked: reopen and assign", "Vulnerabilities",
        "When a risk exception is revoked, the finding goes back to open, gets an owner and its ticket is raised.",
        trigger_type="event", event="vulnerability.exception_revoked",
        nodes=[T("Exception revoked"),
               act("st", "Reopen", "vulnerability.set_status", vulnerability_id=V, status="open",
                   note="Risk exception revoked; back in the queue."),
               act("ow", "Assign owner", "vulnerability.assign_owner", vulnerability_id=V, user_id=""),
               act("tk", "Raise ticket", "vulnerability.push_to_helpdesk", vulnerability_id=V)],
        edges=[E("trigger", "st"), E("st", "ow"), E("ow", "tk")],
        setup=["Pick the owner to assign"]),

    tpl("adv_retest_router", "Retest result: verify or reopen", "Vulnerabilities",
        "When a retest is recorded: a pass marks the finding verified; a fail reopens it and tells the owner.",
        trigger_type="event", event="vulnerability.retest_recorded",
        nodes=[T("Retest recorded"), switch("r", "Result?", "{{payload.result}}", ["pass", "fail"]),
               act("v", "Mark verified", "vulnerability.set_status", vulnerability_id=V, status="verified",
                   note="Retest passed."),
               act("o", "Reopen", "vulnerability.set_status", vulnerability_id=V, status="open", note="Retest failed."),
               bell("b", "Retest failed for finding #{{payload.vulnerability_id}}", "{{payload.findings}}", "warning",
                    link=VUL_LINK),
               end()],
        edges=[E("trigger", "r"), E("r", "v", "pass"), E("v", "end"), E("r", "o", "fail"), E("o", "b"), E("b", "end"),
               E("r", "end", "default")],
        setup=[PEOPLE]),

    # ═════════════ Integrations: full cycles ═════════════
    tpl("adv_itsm_full_cycle", "ServiceNow / Jira: open, update and close with the finding", "Integrations",
        "A critical finding opens a ticket in your ITSM tool. CAIVA checks it every 4 hours: when the finding is "
        "fixed the ticket is closed with a note; after 30 days still open, a comment is added and the team alerted.",
        trigger_type="event", event="vulnerability.created", filter_rules=[("severity", "eq", "critical")],
        nodes=[T("Critical found"),
               act("i", "Open ITSM ticket", "itsm.create_ticket", connection_id="", summary="{{payload.title}}",
                   description="{{payload.cve_id}} on {{payload.affected_host}} (CVSS {{payload.cvss_score}}).",
                   severity="critical"),
               until("w", "Fixed?", "vulnerability.lookup", {"vulnerability_id": V},
                     [("vars.w.status", "in", FIXED)], 240, 720),
               act("c", "Close ITSM ticket", "itsm.close_ticket", connection_id="", ticket_id="{{vars.i.ticket_id}}",
                   resolution_note="Fixed and confirmed in CAIVA ({{vars.w.status}})."),
               act("n", "Comment: still open", "itsm.add_comment", connection_id="", ticket_id="{{vars.i.ticket_id}}",
                   text="Still open in CAIVA after 30 days. Please update the plan.", public=False),
               bell("b", "ITSM ticket {{vars.i.ticket_id}} open 30 days", "{{payload.title}}", "warning", link=VUL_LINK),
               end()],
        edges=[E("trigger", "i"), E("i", "w"), E("w", "c", "met"), E("c", "end"), E("w", "n", "timeout"),
               E("n", "b"), E("b", "end")],
        setup=[ITSM, PEOPLE]),

    tpl("adv_pagerduty_full_cycle", "PagerDuty: page on-call, resolve when fixed", "Integrations",
        "A critical KEV finding pages on-call. When the finding is fixed, the PagerDuty incident is resolved "
        "automatically; if it is still open after 3 days, the team is alerted.",
        trigger_type="event", event="vulnerability.kev_flagged", filter_rules=[("severity", "eq", "critical")],
        nodes=[T("Critical KEV"),
               act("pd", "Page on-call", "pagerduty.trigger", routing_key="{{secret.pagerduty_key}}",
                   summary="KEV: {{payload.cve_id}} on {{payload.affected_host}}",
                   dedup_key="caiva-vuln-{{payload.vulnerability_id}}", severity="critical", source="CAIVA"),
               until("w", "Fixed?", "vulnerability.lookup", {"vulnerability_id": V},
                     [("vars.w.status", "in", FIXED)], 60, 72),
               act("rs", "Resolve incident", "pagerduty.resolve", routing_key="{{secret.pagerduty_key}}",
                   dedup_key="caiva-vuln-{{payload.vulnerability_id}}"),
               bell("b", "Paged KEV still open after 3 days: {{payload.title}}", "", "error", link=VUL_LINK),
               end()],
        edges=[E("trigger", "pd"), E("pd", "w"), E("w", "rs", "met"), E("rs", "end"), E("w", "b", "timeout"),
               E("b", "end")],
        setup=[PD, PEOPLE]),

    tpl("adv_daily_digest_chat", "Weekday morning digest to Slack and Teams", "Integrations",
        "Every weekday at 08:00 UTC, posts the open KEV and overdue findings to Slack and Teams at the same time. "
        "Nothing is posted on a quiet day.",
        trigger_type="schedule", cron="0 8 * * 1-5",
        nodes=[T("Weekday 08:00"),
               act("k", "Open KEV findings", "vulnerability.search", kev_only=True, limit=50),
               act("o", "Overdue findings", "vulnerability.search", overdue_only=True, limit=50),
               cond("any", "Anything to report?", ("vars.k.count", "gt", 0), ("vars.o.count", "gt", 0), match="any"),
               parallel("p", "Post everywhere", 2),
               act("s", "Slack", "notify.slack", connection_id="", channel_id="#security",
                   title="Daily: {{vars.k.count}} KEV, {{vars.o.count}} overdue",
                   message="{{vars.k.summary}}\n{{vars.o.summary}}", severity="warning", link=VUL_LINK),
               act("t", "Teams", "notify.teams", connection_id="", channel_id="",
                   title="Daily: {{vars.k.count}} KEV, {{vars.o.count}} overdue",
                   message="{{vars.k.summary}}\n{{vars.o.summary}}", severity="warning", link=VUL_LINK),
               end()],
        edges=[E("trigger", "k"), E("k", "o"), E("o", "any"), E("any", "p", "true"), E("any", "end", "false"),
               E("p", "s", "branch_1"), E("p", "t", "branch_2"), E("p", "end", "done")],
        setup=["Pick your Slack and Teams connections and channels"]),

    tpl("adv_asset_to_cmdb_api", "New asset: send it to your CMDB API", "Integrations",
        "Each new asset is posted to an outside CMDB / inventory API, retried if the API is briefly down; "
        "the team is told if it still fails.",
        trigger_type="event", event="asset.created",
        nodes=[T("Asset added"),
               retry(act("h", "Send to CMDB", "http.request", method="POST", url="https://cmdb.example.com/api/assets",
                         headers='{"Authorization": "Bearer {{secret.cmdb_token}}", "Content-Type": "application/json"}',
                         body='{"name": "{{payload.name}}", "ip": "{{payload.ip_address}}", '
                              '"criticality": "{{payload.criticality}}", "caiva_id": "{{payload.asset_id}}"}'), 3, [5, 30]),
               bell("f", "Could not send {{payload.name}} to the CMDB", "", "error", label="Alert on failure"),
               end()],
        edges=[E("trigger", "h"), E("h", "end"), E("h", "f", "error"), E("f", "end")],
        setup=["Change the URL to your CMDB API",
               "Workflows → Settings: add the CMDB host to Allowed hosts and its token as the secret cmdb_token", PEOPLE]),

    tpl("adv_webhook_ai_intake", "Alert from another tool: AI sorts it into the right queue", "Integrations",
        "Another tool posts an alert to this workflow's webhook. AI classifies it; security incidents become "
        "high-impact incidents, access requests become service requests, the rest is noted for review.",
        trigger_type="webhook",
        nodes=[T("Alert received"),
               ai("c", "Classify with AI", "classify", "{{payload.title}} {{payload.description}}",
                  "security incident, access request, other"),
               switch("k", "What is it?", "{{vars.c.label}}", ["security incident", "access request"]),
               ticket("s", "Security alert: {{payload.title}}", "{{payload.description}}\nAI: {{vars.c.result}}",
                      "High", "High", label="Incident"),
               ticket("a", "Access request: {{payload.title}}", "{{payload.description}}", process="service_request",
                      label="Service request"),
               bell("o", "Alert to review: {{payload.title}}", "AI: {{vars.c.result}}", "info", label="For review"),
               end()],
        edges=[E("trigger", "c"), E("c", "k"), E("c", "o", "error"), E("k", "s", "security incident"), E("s", "end"),
               E("k", "a", "access request"), E("a", "end"), E("k", "o", "default"), E("o", "end")],
        setup=["Copy this workflow's webhook URL into the other tool (send title and description)", PEOPLE]),

    # ═════════════ Help Desk ═════════════
    tpl("adv_major_incident_war_room", "Major incident: open the war room everywhere", "Help Desk",
        "When a major incident is declared, at the same time: page on-call, post to Slack and Teams, and tell "
        "the requester and team lead. Then note on the ticket that the war room is open.",
        trigger_type="event", event="major_incident.declared",
        nodes=[T("Major incident"), parallel("p", "Everyone at once", 4),
               act("pd", "Page on-call", "pagerduty.trigger", routing_key="{{secret.pagerduty_key}}",
                   summary="Major incident: {{payload.subject}}", dedup_key="caiva-major-{{payload.ticket_id}}",
                   severity="critical"),
               act("s", "Slack", "notify.slack", connection_id="", channel_id="#incidents",
                   title="Major incident: {{payload.subject}}", message="Bridge: {{payload.major_bridge_url}}",
                   severity="critical", link=HD),
               act("t", "Teams", "notify.teams", connection_id="", channel_id="", title="Major incident: {{payload.subject}}",
                   message="Bridge: {{payload.major_bridge_url}}", severity="critical", link=HD),
               act("tl", "Tell the team lead", "helpdesk.notify_people", ticket_id=TID, who="team_lead",
                   subject="Major incident: {{payload.subject}}", message="Bridge: {{payload.major_bridge_url}}"),
               note("n", "War room opened: on-call paged, Slack and Teams told."), end()],
        edges=[E("trigger", "p"), E("p", "pd", "branch_1"), E("p", "s", "branch_2"), E("p", "t", "branch_3"),
               E("p", "tl", "branch_4"), E("p", "n", "done"), E("n", "end")],
        setup=[PD, "Pick your Slack and Teams connections and channels"]),

    tpl("adv_ticket_sla_breach_by_impact", "Ticket SLA breached: escalate by impact", "Help Desk",
        "High-impact tickets that breach their SLA alert the team lead and the assignee at the same time; "
        "others get a note and a reminder to the assignee.",
        trigger_type="event", event="ticket.sla_breached",
        nodes=[T("SLA breached"), cond("hi", "High impact?", ("impact", "eq", "High")),
               parallel("p", "Escalate", 2),
               act("lead", "Team lead", "helpdesk.notify_people", ticket_id=TID, who="team_lead",
                   subject="SLA breached: {{payload.subject}}", message="High-impact ticket past its SLA."),
               act("as", "Assignee", "helpdesk.notify_people", ticket_id=TID, who="assignee",
                   subject="SLA breached: {{payload.subject}}", message="Please update the ticket now."),
               note("n", "SLA breached. Reminder sent to the assignee."),
               act("r", "Remind assignee", "helpdesk.notify_people", ticket_id=TID, who="assignee",
                   subject="SLA breached: {{payload.subject}}", message="This ticket is past its SLA."),
               end()],
        edges=[E("trigger", "hi"), E("hi", "p", "true"), E("p", "lead", "branch_1"), E("p", "as", "branch_2"),
               E("p", "end", "done"), E("hi", "n", "false"), E("n", "r"), E("r", "end")]),

    tpl("adv_ticket_assigned_office_hours", "Ticket assigned: tell the agent during office hours", "Help Desk",
        "When a ticket is assigned, the agent is told, but only during office hours (night and weekend "
        "assignments wait for the next working morning).",
        trigger_type="event", event="ticket.assigned",
        nodes=[T("Ticket assigned"), office_hours(),
               act("n", "Tell the agent", "helpdesk.notify_people", ticket_id=TID, who="assignee",
                   subject="Assigned to you: {{payload.subject}}", message="Priority {{payload.priority_id}}.", email=True)],
        edges=[E("trigger", "bh"), E("bh", "n")]),

    tpl("adv_ticket_status_watch", "Ticket status changed by hand: log it", "Help Desk",
        "When someone changes a ticket's status, an internal note records it for the audit trail.",
        trigger_type="event", event="ticket.updated", filter_rules=[("changed_fields", "contains", "status")],
        nodes=[T("Ticket updated"),
               note("n", "Status changed to {{payload.status_category}} (fields: {{payload.changed_fields}}).")],
        edges=[E("trigger", "n")]),

    tpl("adv_change_approved_window", "Change approved: tell the implementer in office hours", "Help Desk",
        "When a change is approved, the assignee is told during office hours to carry it out, with a reminder "
        "of the back-out plan.",
        trigger_type="event", event="change.approved",
        nodes=[T("Change approved"), office_hours(),
               act("n", "Tell the implementer", "helpdesk.notify_people", ticket_id=TID, who="assignee",
                   subject="Approved: {{payload.subject}}",
                   message="Change ({{payload.change_type}}, risk {{payload.change_risk}}) is approved. Keep the "
                           "back-out plan ready.", email=True)],
        edges=[E("trigger", "bh"), E("bh", "n")]),

    tpl("adv_change_state_router", "Change state changed: route by state", "Help Desk",
        "One flow for change approvals: approved tells the assignee, rejected tells the requester, anything "
        "else adds a note.",
        trigger_type="event", event="change.state_changed",
        nodes=[T("Change state changed"), switch("s", "New state?", "{{payload.approval_state}}", ["approved", "rejected"]),
               act("a", "Tell the assignee", "helpdesk.notify_people", ticket_id=TID, who="assignee",
                   subject="Change approved: {{payload.subject}}", message="You can go ahead."),
               act("r", "Tell the requester", "helpdesk.notify_people", ticket_id=TID, who="requester",
                   subject="Change rejected: {{payload.subject}}", message="See the ticket for the reason."),
               note("n", "Change state: {{payload.old_approval_state}} → {{payload.approval_state}}."), end()],
        edges=[E("trigger", "s"), E("s", "a", "approved"), E("a", "end"), E("s", "r", "rejected"), E("r", "end"),
               E("s", "n", "default"), E("n", "end")]),

    tpl("adv_change_closed_review", "Change closed: post-implementation review", "Help Desk",
        "When a change is closed, an internal note opens the post-implementation review and the team lead is "
        "asked to complete it within 2 days.",
        trigger_type="event", event="change.closed",
        nodes=[T("Change closed"),
               note("n", "Post-implementation review: did the change meet its goal? Any incidents caused?"),
               act("l", "Ask the team lead", "helpdesk.notify_people", ticket_id=TID, who="team_lead",
                   subject="Review the change: {{payload.subject}}", message="Please complete the review within 2 days.")],
        edges=[E("trigger", "n"), E("n", "l")]),

    # ═════════════ Inventory / CIS / Discovery / Pentest ═════════════
    tpl("adv_internet_asset_harden", "New internet-facing asset: scan and harden at once", "Inventory",
        "A new internet-facing asset is made high criticality, then a vulnerability scan and a CIS benchmark "
        "scan start at the same time, and the team is told.",
        trigger_type="event", event="asset.created", filter_rules=[("internet_facing", "eq", True)],
        nodes=[T("Internet-facing asset added"),
               act("c", "Set criticality high", "asset.set_criticality", asset_id="{{payload.asset_id}}", criticality="high"),
               parallel("p", "Scan in parallel", 2),
               act("v", "Vulnerability scan", "scan.run_asset", asset_id="{{payload.asset_id}}", coverage="auto"),
               act("cis", "CIS benchmark scan", "cis.scan_asset", asset_id="{{payload.asset_id}}"),
               bell("b", "New internet-facing asset scanned: {{payload.name}}", "{{payload.ip_address}}", "info",
                    link="/assets"),
               end()],
        edges=[E("trigger", "c"), E("c", "p"), E("p", "v", "branch_1"), E("p", "cis", "branch_2"), E("p", "b", "done"),
               E("b", "end")],
        setup=[PEOPLE]),

    tpl("adv_cis_grade_router", "CIS scan finished: grade and act", "CIS Hardening",
        "Grades each CIS benchmark scan (A at 90% or more, B at 70%, otherwise C). C opens a hardening ticket, "
        "B notifies, A is recorded as fine.",
        trigger_type="event", event="cis.scan_completed",
        nodes=[T("CIS scan done"),
               calc("g", "Grade", grade='"A" if float(coalesce({{payload.pass_rate}}, 0)) >= 90 else ("B" if float(coalesce({{payload.pass_rate}}, 0)) >= 70 else "C")'),
               switch("s", "Grade?", "{{vars.var.grade}}", ["C", "B"]),
               ticket("t", "Harden asset #{{payload.asset_id}} (CIS grade C)",
                      "{{payload.failed}} checks failed, pass rate {{payload.pass_rate}}%.", "Medium", "Medium"),
               bell("b", "CIS grade B on asset #{{payload.asset_id}}", "Pass rate {{payload.pass_rate}}%", "warning",
                    link="/assets"),
               end()],
        edges=[E("trigger", "g"), E("g", "s"), E("s", "t", "C"), E("t", "end"), E("s", "b", "B"), E("b", "end"),
               E("s", "end", "default")],
        setup=[PEOPLE]),

    tpl("adv_agent_offline_office_ticket", "Agent offline: ticket in office hours", "Inventory",
        "When a CAIVA agent stops reporting, a ticket is opened at the start of office hours so someone "
        "checks the machine.",
        trigger_type="event", event="agent.offline",
        nodes=[T("Agent offline"), office_hours(),
               ticket("t", "Agent offline on asset #{{payload.asset_id}}",
                      "Last heartbeat {{payload.last_heartbeat_at}}.", "Medium", "Medium")],
        edges=[E("trigger", "bh"), E("bh", "t")]),

    tpl("adv_device_found_auto_adopt", "Unknown device: add to inventory if known by IP", "Discovery",
        "When discovery finds an unknown device, CAIVA looks it up by IP. Already in inventory: nothing to do. "
        "Otherwise it is added and the team is told.",
        trigger_type="event", event="discovery.device_found",
        nodes=[T("Device found"), act("f", "Look up by IP", "asset.find", ip_address="{{payload.ip_address}}"),
               cond("k", "Already known?", ("vars.f.found", "eq", True)),
               act("a", "Add to inventory", "discovery.adopt_device", observation_id="{{payload.observation_id}}"),
               bell("b", "New device added: {{payload.host_name}}", "{{payload.ip_address}}", "info", link="/assets"),
               end()],
        edges=[E("trigger", "f"), E("f", "k"), E("k", "end", "true"), E("k", "a", "false"), E("a", "b"), E("b", "end")],
        setup=[PEOPLE]),

    tpl("adv_pentest_failed_ai", "Pentest run failed: AI suggests why", "AI Pentest",
        "When a pentest run fails, AI suggests the likely cause from where it stopped, and a ticket is opened "
        "with that suggestion for the engineer to check.",
        trigger_type="event", event="pentest.run_failed",
        nodes=[T("Pentest failed"),
               ai("a", "Suggest a fix", "suggest_fix",
                  "Pentest run {{payload.pentest_run_id}} failed in phase {{payload.phase}} after "
                  "{{payload.assets_done}} of {{payload.total_assets}} assets."),
               ticket("t", "Pentest run {{payload.pentest_run_id}} failed",
                      "Phase {{payload.phase}}.\nAI suggestion (check before acting):\n{{vars.a.result}}", "Medium", "Medium"),
               ticket("t2", "Pentest run {{payload.pentest_run_id}} failed", "Phase {{payload.phase}}.", "Medium", "Medium",
                      label="Ticket (no AI)"),
               end()],
        edges=[E("trigger", "a"), E("a", "t"), E("t", "end"), E("a", "t2", "error"), E("t2", "end")]),

    tpl("adv_report_failed_ticket", "Scheduled report failed: ticket", "Reporting",
        "When a scheduled report fails to deliver, a ticket is opened with the error.",
        trigger_type="event", event="report.delivered", filter_rules=[("status", "eq", "failed")],
        nodes=[T("Report delivered"),
               ticket("t", "Report '{{payload.name}}' failed", "{{payload.error}}", "Low", "Medium")],
        edges=[E("trigger", "t")]),

    # ═════════════ Reusable building blocks (Run another workflow) ═════════════
    tpl("adv_reusable_notify_security", "Reusable: notify the security team", "Workflows",
        "A building block other workflows call with 'Run workflow': it emails and notifies the security team "
        "with the title and message it is given. Change it once, every caller follows.",
        trigger_type="manual",
        nodes=[T("Called by another workflow"),
               parallel("p", "Notify", 2),
               bell("b", "{{payload.title}}", "{{payload.message}}", "warning"),
               mail("m", "{{payload.title}}", "{{payload.message}}"),
               end()],
        edges=[E("trigger", "p"), E("p", "b", "branch_1"), E("p", "m", "branch_2"), E("p", "end", "done")],
        setup=[PEOPLE]),

    tpl("adv_critical_uses_shared_flow", "Critical finding: use the shared security alert", "Workflows",
        "Calls your shared 'notify the security team' workflow for each critical finding, so the alert "
        "wording and recipients live in one place.",
        trigger_type="event", event="vulnerability.created", filter_rules=[("severity", "eq", "critical")],
        nodes=[T("Critical found"),
               subflow("s", "Run: notify security team", {"title": "Critical: {{payload.title}}",
                                                          "message": "{{payload.cve_id}} on {{payload.affected_host}}"}),
               bell("f", "Shared alert flow failed for {{payload.title}}", "", "error", label="Fallback alert"),
               end()],
        edges=[E("trigger", "s"), E("s", "end", "done"), E("s", "f", "error"), E("f", "end")],
        setup=[SUB, PEOPLE]),

    # ═════════════ Cross-module: the whole lifecycle ═════════════
    tpl("adv_full_vuln_lifecycle", "Critical finding: full lifecycle, from triage to verified", "Cross-module",
        "End to end: score the finding, then at the same time raise the ticket, create the remediation plan "
        "and alert. Wait up to 14 days for the fix: fixed is rescanned and marked verified; still open asks an "
        "approver whether to request a risk exception.",
        trigger_type="event", event="vulnerability.created", filter_rules=[("severity", "eq", "critical")],
        nodes=[T("Critical found"),
               calc("r", "Risk score", risk=RISK),
               parallel("p", "Start remediation", 3),
               act("tk", "Ticket", "vulnerability.push_to_helpdesk", vulnerability_id=V),
               act("pl", "Remediation plan", "vulnerability.create_remediation_plan", vulnerability_id=V,
                   title="Fix {{payload.cve_id}}", fix_type="patch", summary="Risk score {{vars.var.risk}}."),
               bell("b", "Critical (risk {{vars.var.risk}}): {{payload.title}}", "{{payload.cve_id}} on "
                    "{{payload.affected_host}}", "error", link=VUL_LINK, label="Alert"),
               until("w", "Fixed within 14 days?", "vulnerability.lookup", {"vulnerability_id": V},
                     [("vars.w.status", "in", "remediated,verified")], 240, 336),
               act("f", "Find the host", "asset.find", host_name="{{payload.affected_host}}"),
               cond("has", "In inventory?", ("vars.f.found", "eq", True)),
               act("sc", "Rescan", "scan.run_asset", asset_id="{{vars.f.asset_id}}", coverage="auto"),
               act("v", "Mark verified", "vulnerability.set_status", vulnerability_id=V, status="verified",
                   note="Verified by workflow after the fix; rescan started."),
               approval("ap", "Request a risk exception?", "Still open after 14 days: {{payload.title}}",
                        "Approve to open a risk-exception request; reject to keep it in the fix queue.", 72),
               act("ex", "Request exception", "vulnerability.request_exception", vulnerability_id=V,
                   requested_by="{{vars.ap.decided_by_id}}",
                   justification="Open 14 days past detection; approved for exception review in workflow."),
               bell("keep", "Keep fixing: {{payload.title}}", "Exception not requested.", "warning", link=VUL_LINK,
                    label="Keep in queue"),
               end()],
        edges=[E("trigger", "r"), E("r", "p"), E("p", "tk", "branch_1"), E("p", "pl", "branch_2"), E("p", "b", "branch_3"),
               E("p", "w", "done"), E("w", "f", "met"), E("f", "has"), E("has", "sc", "true"), E("has", "v", "false"),
               E("sc", "v"), E("v", "end"), E("w", "ap", "timeout"), E("ap", "ex", "approved"), E("ex", "end"),
               E("ap", "keep", "rejected"), E("keep", "end")],
        setup=[APPROVERS, PEOPLE]),

    tpl("adv_kev_bulk_sweep_parallel", "Weekly KEV sweep: plan for every open KEV finding", "Vulnerabilities",
        "Every Monday, finds open KEV findings and, for each one, creates a remediation plan and raises its "
        "ticket. A summary is sent when the sweep starts.",
        trigger_type="schedule", cron="0 7 * * 1",
        nodes=[T("Monday 07:00"), act("q", "Open KEV findings", "vulnerability.search", kev_only=True, limit=100),
               cond("any", "Any?", ("vars.q.count", "gt", 0)),
               each("fe", "Each finding", "{{vars.q.ids}}"),
               act("pl", "Remediation plan", "vulnerability.create_remediation_plan", vulnerability_id="{{item}}",
                   title="KEV fix", fix_type="patch"),
               act("tk", "Raise ticket", "vulnerability.push_to_helpdesk", vulnerability_id="{{item}}"),
               bell("b", "KEV sweep: {{vars.q.count}} findings", "{{vars.q.summary}}", "info", link=VUL_LINK),
               end()],
        edges=[E("trigger", "q"), E("q", "any"), E("any", "fe", "true"), E("any", "end", "false"),
               E("fe", "pl", "each"), E("pl", "tk"), E("fe", "b", "done"), E("b", "end")],
        setup=[PEOPLE]),
]

TEMPLATES.extend(ADV)
