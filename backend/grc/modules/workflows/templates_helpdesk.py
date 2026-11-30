"""Help Desk workflow templates: the standard ITIL flows (bank RFP "workflow configuration /
workflow management": status-based flows with approvals and SLA-aware routing).

Like the rest of the library they are never auto-installed: "Use template" creates a
DISABLED copy the admin reviews (the `setup` list says what to pick) and enables.
"""
from __future__ import annotations

from .templates import E, T, TEMPLATES, act, cond, end, switch, tpl, wait
from .templates_library import bell, mail

TID = "{{payload.ticket_id}}"
SUBJ = "{{payload.subject}}"


def note(id_, message, label="Internal note", internal=True):
    return act(id_, label, "helpdesk.add_note", ticket_id=TID, message=message, internal=internal)


def tell(id_, who, subject, message, label=None):
    return act(id_, label or f"Notify {who.replace('_', ' ')}", "helpdesk.notify_people", ticket_id=TID, who=who,
               subject=subject, message=message, email=True)


def look(id_="t", label="Check the ticket now"):
    return act(id_, label, "helpdesk.lookup_ticket", ticket_id=TID)


def escalate(id_, reason, label):
    return act(id_, label, "helpdesk.escalate", ticket_id=TID, reason=reason)


def approve(id_, kind, label, role="", quorum=1):
    return act(id_, label, "helpdesk.request_approval", ticket_id=TID, kind=kind, approver_role=role, quorum=quorum)


HD = [
    # ── Incident: L1 -> L2 -> L3 ──────────────────────────────────────────
    tpl("hd_incident_tiers", "Incident L1 → L2 → L3 escalation", "Help Desk",
        "Every new incident starts with L1. If it is still open after 2 hours it moves to L2, and after 4 more "
        "hours to L3; the team lead is told at each step. Tiers follow your support-group mapping (Help Desk → "
        "Escalation). Adjust the waits to your SLA.",
        trigger_type="event", event="ticket.created", filter_rules=[("process", "eq", "incident")],
        nodes=[T("Incident raised"), wait("w1", "Give L1 2 hours", 2, "hours"), look("t1", "Still open?"),
               cond("o1", "Open at L1?", ("vars.t1.is_open", "eq", True)),
               escalate("l2", "Not resolved by L1 within 2 hours", "Escalate to L2"),
               tell("n2", "team_lead", "Incident #{{payload.ticket_id}} moved to L2", SUBJ, "Tell the L2 lead"),
               wait("w2", "Give L2 4 hours", 4, "hours"), look("t2", "Still open?"),
               cond("o2", "Open at L2?", ("vars.t2.is_open", "eq", True)),
               escalate("l3", "Not resolved by L2 within 4 hours", "Escalate to L3"),
               tell("n3", "team_lead", "Incident #{{payload.ticket_id}} moved to L3", SUBJ, "Tell the L3 lead"),
               end()],
        edges=[E("trigger", "w1"), E("w1", "t1"), E("t1", "o1"), E("o1", "l2", "true"), E("o1", "end", "false"),
               E("l2", "n2"), E("l2", "end", "error"), E("n2", "w2"), E("n2", "w2", "error"), E("w2", "t2"),
               E("t2", "o2"), E("o2", "l3", "true"), E("o2", "end", "false"), E("l3", "n3"), E("l3", "end", "error"),
               E("n3", "end"), E("n3", "end", "error")]),

    tpl("hd_sla_warning_escalate", "SLA at risk: escalate one tier", "Help Desk",
        "When an open incident has used 90% of its response or resolution time, move it one tier up and tell the "
        "assignee and the team lead before the SLA breaches.",
        trigger_type="event", event="ticket.sla_warning",
        filter_rules=[("process", "eq", "incident"), ("level", "eq", 2)],
        nodes=[T("SLA 90% used"),
               escalate("up", "SLA {{payload.clock}} time 90% used (due {{payload.due_at}})", "Escalate one tier"),
               tell("a", "assignee", "SLA at risk: #{{payload.ticket_id}}", "{{payload.subject}}: the {{payload.clock}} "
                    "deadline is {{payload.due_at}}.", "Tell the assignee"),
               tell("l", "team_lead", "SLA at risk: #{{payload.ticket_id}} escalated", SUBJ, "Tell the team lead"),
               end()],
        edges=[E("trigger", "up"), E("up", "a"), E("up", "a", "error"), E("a", "l"), E("a", "l", "error"),
               E("l", "end"), E("l", "end", "error")]),

    # ── Service request approval ───────────────────────────────────────────
    tpl("hd_request_approval", "Service request approval", "Help Desk",
        "Every new service request needs a sign-off before work starts: the request waits in 'pending approval' "
        "(SLA paused) and the requester is told. Approvers decide in Help Desk → My Approvals.",
        trigger_type="event", event="ticket.created", filter_rules=[("process", "eq", "service_request")],
        nodes=[T("Request raised"), approve("ap", "request", "Ask for sign-off"),
               tell("r", "requester", "Request #{{payload.ticket_id}} is waiting for approval",
                    "We'll start on '{{payload.subject}}' as soon as it is approved.", "Tell the requester")],
        edges=[E("trigger", "ap"), E("ap", "r")],
        setup=["Optional: set an approver role code (e.g. ROLE-LINE-MANAGER) on 'Ask for sign-off'"]),

    tpl("hd_request_decided", "Service request decided: fulfil or close", "Help Desk",
        "When a service request approval is decided: approved goes to the assignee to fulfil, rejected gets a "
        "reply to the requester.",
        trigger_type="event", event="ticket.approval_decided", filter_rules=[("process", "eq", "service_request")],
        nodes=[T("Approval decided"), switch("s", "Decision", "{{payload.decision}}", ["approved", "rejected"]),
               tell("ok", "assignee", "Approved: fulfil request #{{payload.ticket_id}}", SUBJ, "Tell the fulfiller"),
               note("no", "Your request was not approved. Reply to this ticket if you need to discuss it.",
                    "Reply to the requester", internal=False), end()],
        edges=[E("trigger", "s"), E("s", "ok", "approved"), E("s", "no", "rejected"), E("s", "end", "default"),
               E("ok", "end"), E("no", "end")]),

    # ── Access request approval ────────────────────────────────────────────
    tpl("hd_access_request", "Access request approval", "Help Desk",
        "Access requests (request category containing 'access') need the owner's sign-off, then a provisioning "
        "task is raised for the identity team. Rejections are answered on the ticket.",
        trigger_type="event", event="ticket.approval_decided",
        filter_rules=[("process", "eq", "service_request"), ("request_category", "contains", "access")],
        nodes=[T("Access approval decided"), switch("s", "Decision", "{{payload.decision}}", ["approved", "rejected"]),
               act("task", "Raise provisioning task", "helpdesk.create_linked_ticket", ticket_id=TID,
                   process="service_request", subject="Provision access for request #{{payload.ticket_id}}",
                   description="Approved access request: {{payload.subject}}. Grant exactly what was approved.",
                   team=""),
               tell("r", "requester", "Access request #{{payload.ticket_id}} approved",
                    "Provisioning task #{{vars.task.ticket_id}} is with the identity team.", "Tell the requester"),
               note("no", "Your access request was not approved by the owner.", "Reply: not approved", internal=False),
               end()],
        edges=[E("trigger", "s"), E("s", "task", "approved"), E("s", "no", "rejected"), E("s", "end", "default"),
               E("task", "r"), E("r", "end"), E("no", "end")],
        setup=["Set the identity team on 'Raise provisioning task'",
               "Pair with 'Access request: ask for sign-off' so new access requests open the approval"]),

    tpl("hd_access_request_open", "Access request: ask for sign-off", "Help Desk",
        "A new access request opens an owner sign-off (role-gated) and tells the requester it is waiting.",
        trigger_type="event", event="ticket.created",
        filter_rules=[("process", "eq", "service_request"), ("request_category", "contains", "access")],
        nodes=[T("Access requested"), approve("ap", "request", "Ask the owner to sign off", role="ROLE-SERVICE-OWNER"),
               tell("r", "requester", "Access request #{{payload.ticket_id}} is waiting for the owner",
                    "You'll hear back as soon as it is decided.", "Tell the requester")],
        edges=[E("trigger", "ap"), E("ap", "r")],
        setup=["Check the approver role code on 'Ask the owner to sign off' matches your role map"]),

    # ── Change: normal CAB / emergency ECAB ────────────────────────────────
    tpl("hd_change_cab", "Normal change: CAB approval with reminder", "Help Desk",
        "When a normal change goes to CAB: alert the CAB members, and if CAB has not decided within 2 days, "
        "tell the change team lead.",
        trigger_type="event", event="ticket.approval_requested",
        filter_rules=[("process", "eq", "change"), ("kind", "eq", "cab")],
        nodes=[T("CAB approval requested"),
               bell("b", "CAB: change #{{payload.ticket_id}} needs your vote", SUBJ, "warning",
                    link="/helpdesk/portal/my-approvals"),
               wait("w", "Give CAB 2 days", 2, "days"), look(),
               cond("p", "Still waiting for CAB?", ("vars.t.approval_state", "eq", "pending_approval")),
               tell("lead", "team_lead", "CAB decision overdue: change #{{payload.ticket_id}}", SUBJ,
                    "Tell the change lead"), end()],
        edges=[E("trigger", "b"), E("b", "w"), E("w", "t"), E("t", "p"), E("p", "lead", "true"),
               E("p", "end", "false"), E("lead", "end")],
        setup=["Pick the CAB members on 'Notify the team'"]),

    tpl("hd_change_ecab", "Emergency change: ECAB fast approval", "Help Desk",
        "An emergency change goes to the emergency CAB: page the ECAB members now and chase the lead if there is "
        "no decision within 2 hours.",
        trigger_type="event", event="ticket.approval_requested",
        filter_rules=[("process", "eq", "change"), ("kind", "eq", "ecab")],
        nodes=[T("ECAB approval requested"),
               bell("b", "EMERGENCY change #{{payload.ticket_id}}: ECAB vote needed", SUBJ, "error",
                    link="/helpdesk/portal/my-approvals"),
               mail("m", "ECAB vote needed now: change #{{payload.ticket_id}}", "{{payload.subject}}",
                    label="Email ECAB"),
               wait("w", "Give ECAB 2 hours", 2, "hours"), look(),
               cond("p", "Still waiting?", ("vars.t.approval_state", "eq", "pending_approval")),
               tell("lead", "team_lead", "ECAB decision overdue: change #{{payload.ticket_id}}", SUBJ,
                    "Chase the change lead"), end()],
        edges=[E("trigger", "b"), E("b", "m"), E("m", "w"), E("m", "w", "error"), E("w", "t"), E("t", "p"),
               E("p", "lead", "true"), E("p", "end", "false"), E("lead", "end")],
        setup=["Pick the ECAB members on 'Notify the team' and 'Email ECAB'"]),

    tpl("hd_change_implemented", "Change implemented: post-implementation review", "Help Desk",
        "When a change moves to review, ask the implementer to record the post-implementation review and close it.",
        trigger_type="event", event="change.implemented",
        nodes=[T("Change in review"), note("n", "Implemented. Record the post-implementation review, then complete."),
               tell("a", "assignee", "PIR due: change #{{payload.ticket_id}}", SUBJ, "Tell the implementer")],
        edges=[E("trigger", "n"), E("n", "a")]),

    # ── Problem -> known error ─────────────────────────────────────────────
    tpl("hd_problem_known_error", "Problem → known error → permanent fix", "Help Desk",
        "When a problem becomes a known error: raise a linked change for the permanent fix and tell the problem "
        "owner, so the workaround is not the end of the story.",
        trigger_type="event", event="problem.known_error",
        nodes=[T("Known error recorded"),
               act("chg", "Raise the fix change", "helpdesk.create_linked_ticket", ticket_id=TID, process="change",
                   subject="Permanent fix for problem #{{payload.ticket_id}}", description=SUBJ),
               note("n", "Known error recorded. Permanent fix tracked in change #{{vars.chg.ticket_id}}."),
               tell("a", "assignee", "Known error: change #{{vars.chg.ticket_id}} raised", SUBJ, "Tell the problem owner")],
        edges=[E("trigger", "chg"), E("chg", "n"), E("n", "a")]),

    # ── one per remaining Help Desk trigger ────────────────────────────────
    tpl("hd_major_incident_declared", "Major incident declared: mobilise", "Help Desk",
        "When an incident is declared major: alert the on-call people, note the bridge on the ticket and tell "
        "the team lead.",
        trigger_type="event", event="major_incident.declared",
        nodes=[T("Major incident declared"),
               bell("b", "MAJOR incident #{{payload.ticket_id}}", "{{payload.subject}}. Bridge: {{payload.major_bridge_url}}",
                    "error", link="/helpdesk/incidents"),
               note("n", "Major incident declared by {{payload.major_declared_by}}. Comms owner: "
                         "{{payload.major_comms_owner}}."),
               tell("l", "team_lead", "Major incident #{{payload.ticket_id}}", SUBJ, "Tell the team lead")],
        edges=[E("trigger", "b"), E("b", "n"), E("n", "l")], setup=["Pick the on-call people"]),

    tpl("hd_priority_urgent", "Priority raised to Urgent: alert", "Help Desk",
        "When a ticket's priority becomes Urgent, tell the assignee and the team lead.",
        trigger_type="event", event="ticket.priority_changed", filter_rules=[("priority", "eq", "Urgent")],
        nodes=[T("Now Urgent"), tell("a", "assignee", "Now Urgent: #{{payload.ticket_id}}", SUBJ, "Tell the assignee"),
               tell("l", "team_lead", "Now Urgent: #{{payload.ticket_id}}", "Was {{payload.old_priority}}.",
                    "Tell the team lead")],
        edges=[E("trigger", "a"), E("a", "l"), E("a", "l", "error")]),

    tpl("hd_team_changed", "Ticket moved to another team: tell its lead", "Help Desk",
        "Whenever a ticket is moved to a different team, the new team's lead is told.",
        trigger_type="event", event="ticket.updated", filter_rules=[("changed_fields", "contains", "agent_group_id")],
        nodes=[T("Team changed"), tell("l", "team_lead", "Ticket #{{payload.ticket_id}} moved to your team", SUBJ,
                                      "Tell the new team lead")],
        edges=[E("trigger", "l")]),

    tpl("hd_low_csat", "Low satisfaction rating: team lead review", "Help Desk",
        "A rating of 2 stars or fewer is flagged to the team lead and noted on the ticket for review.",
        trigger_type="event", event="ticket.csat_received", filter_rules=[("stars", "lte", 2)],
        nodes=[T("Low rating"), note("n", "Customer rated {{payload.stars}}/5. Team lead review requested."),
               tell("l", "team_lead", "Low rating on #{{payload.ticket_id}}: {{payload.stars}}/5", SUBJ,
                    "Tell the team lead")],
        edges=[E("trigger", "n"), E("n", "l")]),
]

TEMPLATES.extend(HD)
