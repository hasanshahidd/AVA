# Ported from Avacom (avacom/incident_report/document.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""A report version as a document: headings, paragraphs, label/value tables, tables and lists, in the template's
order. The printable page (``render``) and the Word file (``docx``) are both written from it, so they say the
same thing.

Every text is masked once more on its way into the document (``grc.modules.helpdesk_native.rca.incident_report.masking``): the facts and the
fields were masked when they were read or typed, and this holds even for a version stored before a mask was
added. The people who acted are shown as they signed in.
"""

import datetime
from dataclasses import dataclass, field

from grc.modules.helpdesk_native.rca.incident_report import templates
from grc.modules.helpdesk_native.rca.incident_report.facts import duration
from grc.modules.helpdesk_native.rca.incident_report.masking import Masker
from grc.modules.report_scheduler import house_dates

STATUS_TEXT = {"draft": "Draft", "in_review": "In review", "approved": "Approved"}
SOURCE_TEXT = {"incident": "Incident", "rca": "Root cause analysis", "fix": "Fix", "delivery": "RCA sent"}
HYPOTHESIS_TEXT = {"confirmed": "Confirmed", "likely": "Open", "ruled_out": "Ruled out"}


def human(value) -> str | None:
    """A stored code word as people read it: "critical" -> "Critical", "ruled_out" -> "Ruled out"."""
    text = " ".join(str(value or "").replace("_", " ").split())
    return text[:1].upper() + text[1:] if text else None


@dataclass
class Block:
    kind: str  # heading, para, pairs, table, bullets, signatures
    text: str = ""
    level: int = 2
    tone: str = ""  # para: muted, ai, warning
    rows: list = field(default_factory=list)
    headers: list = field(default_factory=list)
    timed: bool = False  # table: its first column is a time, kept on one line


@dataclass
class Document:
    title: str
    subtitle: str
    banner: str  # empty once approved
    blocks: list[Block]
    footer: str


def when(value: str | None, tz=None) -> str:
    """'30 Nov 2026, 02:40 GMT+5 (29 Nov, 21:40 UTC)' from an ISO time, in the workspace zone ``tz``
    (UTC when none); '15 Oct 2026' for a date alone; the text as it is when it is not a time."""
    if not value:
        return "-"
    try:
        moment = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    if "T" not in value and ":" not in value:  # a date alone
        return house_dates.fmt_date(moment)
    return house_dates.fmt_with_utc(moment, tz or datetime.timezone.utc)


def _number(value, unit: str, money: bool) -> str:
    if money:
        return f"{unit} {value:,.2f}".strip()
    return f"{value:,} {unit}".strip()


class _Builder:
    def __init__(self, report):
        self.report = report
        self.facts = report.facts or {}
        self.fields = report.fields or {}
        self.mask = Masker()
        self.mask_but_emails = Masker(emails=False)  # a contact's address is the point
        self.blocks: list[Block] = []
        self.tz = house_dates.session_tz(report)  # times in the workspace zone, with UTC alongside

    def when(self, value: str | None) -> str:
        return when(value, self.tz)

    # --- primitives -------------------------------------------------------------------------------------
    def t(self, value, emails: bool = True) -> str:
        if value is None:
            return "-"
        return (self.mask if emails else self.mask_but_emails).text(str(value))

    def heading(self, text: str, level: int = 2):
        self.blocks.append(Block("heading", text=text, level=level))

    def para(self, text: str, tone: str = ""):
        if text:
            self.blocks.append(Block("para", text=text, tone=tone))

    def pairs(self, rows: list[tuple[str, str]]):
        rows = [(label, value) for label, value in rows if value not in (None, "")]
        if rows:
            self.blocks.append(Block("pairs", rows=rows))

    def table(self, headers: list[str], rows: list[list[str]], timed: bool = False):
        if rows:
            self.blocks.append(Block("table", headers=headers, rows=rows, timed=timed))

    def bullets(self, items: list[str]):
        if items:
            self.blocks.append(Block("bullets", rows=items))

    # --- fields -----------------------------------------------------------------------------------------
    def value(self, key: str):
        return self.fields.get(key, {}).get("value")

    def field(self, key: str):
        spec = templates.FIELDS[key]
        item = self.fields.get(key) or {}
        value = item.get("value")
        if value in (None, "", []):
            required = self.report.stage in spec.required
            self.blocks.append(Block("pairs", rows=[(spec.label, "Required, not provided" if required
                                                     else "Not provided")], tone="missing"))
            return
        emails = spec.mask_emails
        if spec.kind == "long":
            self.heading(spec.label, 3)
            for paragraph in self.t(value, emails).split("\n\n"):
                self.para(paragraph.strip())
        elif spec.kind == "actions":
            self.heading(spec.label, 3)
            self.table(["#", "Action", "Owner", "Due", "Status"],
                       [[str(n), self.t(a.get("action")), self.t(a.get("owner")), a.get("due") or "-",
                         a.get("status") or "open"] for n, a in enumerate(value, 1)])
        else:
            if spec.kind in ("number", "money"):
                shown = _number(value, spec.unit, spec.kind == "money")
            elif spec.kind == "datetime":
                shown = self.when(value)
            elif spec.kind == "multi":
                shown = ", ".join(value)
            else:
                shown = self.t(value, emails)
            self.blocks.append(Block("pairs", rows=[(spec.label, shown)]))
        origin = item.get("origin")
        if origin == "ai":
            self.para("Drafted by AI, not yet reviewed by a person.", "ai")
        elif origin == "accepted":
            self.para(f"Drafted by AI; accepted by {item.get('accepted_by')} on {self.when(item.get('accepted_at'))}.",
                      "muted")

    # --- facts ------------------------------------------------------------------------------------------
    def fact_incident(self):
        incident, rca = self.facts.get("incident") or {}, self.facts.get("rca") or {}
        number = f"#{incident['number']}" if incident.get("number") else ""
        self.pairs([("Incident", self.t(incident.get("name"))), ("CAIVA reference", f"{number} {incident.get('id')}"),
                    ("Severity", human(incident.get("severity"))), ("Status", incident.get("status")),
                    ("Category", human(rca.get("category"))), ("Component at fault", self.t(rca.get("component"))),
                    ("Alerts", str(incident.get("alerts_count") or 0)),
                    ("Summary by the team", self.t(incident.get("summary")))])

    def fact_times(self):
        incident, durations = self.facts.get("incident") or {}, self.facts.get("durations") or {}
        by = lambda who: f" by {who}" if who else ""  # noqa: E731
        self.pairs([("First alert", self.when(incident.get("started_at"))),
                    ("Opened in CAIVA (detected)", self.when(incident.get("opened_at"))),
                    ("Acknowledged", self.when(incident.get("acknowledged_at")) + by(incident.get("acknowledged_by"))
                     if incident.get("acknowledged_at") else "Not recorded"),
                    (f"{incident.get('status') or 'Cancelled'} at", self.when(incident.get("cancelled_at")))
                    if incident.get("cancelled_at") else
                    ("Resolved", self.when(incident.get("resolved_at")) + by(incident.get("resolved_by"))
                     if incident.get("resolved_at") else "Not resolved"),
                    ("Time to acknowledge", duration(durations.get("to_acknowledge_s"))),
                    ("Time to resolve", "Not applicable: closed without a resolution" if incident.get("cancelled_at")
                     else duration(durations.get("to_resolve_s"))),
                    ("Duration from the first alert", duration(durations.get("outage_s")))])

    def fact_services(self):
        incident = self.facts.get("incident") or {}
        listed = lambda values: ", ".join(self.t(v) for v in values or []) or "-"  # noqa: E731
        self.pairs([("Services", listed(incident.get("services"))), ("Hosts", listed(incident.get("hosts"))),
                    ("Detected by", listed(incident.get("sources")))])

    def fact_technical_impact(self):
        rca = self.facts.get("rca")
        if rca and rca.get("impact"):
            self.pairs([("Technical impact (root cause analysis)", self.t(rca["impact"]))])

    def fact_cause(self):
        rca = self.facts.get("rca")
        if not rca:
            self.para("CAIVA has no root cause analysis of this incident yet.", "muted")
            return
        confidence = rca.get("confidence") or "unknown"
        if rca.get("claimed_confidence"):
            confidence += f" (the AI claimed {rca['claimed_confidence']}; the evidence allows {confidence})"
        self.pairs([("Probable cause", self.t(rca.get("cause"))), ("Confidence", confidence)])
        if rca.get("confidence_basis"):
            self.para("Basis of the confidence:", "muted")
            self.bullets([self.t(text) for text in rca["confidence_basis"]])
        if not rca.get("supported", True):
            self.para("The probable cause cites no evidence: treat it as a hypothesis.", "warning")
        self.para(f"From CAIVA's root cause analysis “{self.t(rca.get('title'))}”, written "
                  f"{self.when(rca.get('finished_at'))}" + (" by CAIVA AI" if rca.get("model") else "")
                  + "; every claim in it cites the alerts, metrics and logs it rests on.", "muted")

    def fact_hypotheses(self):
        rca = self.facts.get("rca") or {}
        if rca.get("hypotheses"):
            self.heading("Causes considered", 3)
            self.table(["Cause considered", "Outcome"], [[self.t(h["statement"]), HYPOTHESIS_TEXT.get(h["status"], "")]
                                                        for h in rca["hypotheses"]])

    def fact_findings(self):
        rca = self.facts.get("rca") or {}
        if rca.get("findings"):
            self.heading("Findings", 3)
            self.bullets([self.t(text) for text in rca["findings"]])

    def fact_related(self):
        rca = self.facts.get("rca") or {}
        if rca.get("related"):
            self.heading("Related past incidents", 3)
            self.bullets([f"{self.t(r['name'])}: {self.t(r['reason'])}" for r in rca["related"]])

    def fact_blind_spots(self):
        rca = self.facts.get("rca") or {}
        if rca.get("blind_spots"):
            self.heading("What the analysis could not see", 3)
            self.bullets([f"{s['area'].capitalize()}: {self.t(s['text'])}" for s in rca["blind_spots"]])

    def fact_timeline(self):
        events = self.facts.get("timeline") or []
        if not events:
            self.para("No dated events.", "muted")
            return
        self.table(["Time", "Event", "Recorded by"],
                   [[self.when(e.get("at")), self.t(e.get("event")), SOURCE_TEXT.get(e.get("source"), "")] for e in events],
                   timed=True)

    def fact_fix(self):
        fix = self.facts.get("fix")
        if not fix:
            self.para("No fix was prepared or approved in CAIVA for this incident.", "muted")
            return
        self.heading("Fix approved in CAIVA", 3)
        decided = "Rejected by" if fix.get("status") == "rejected" else "Approved by"
        self.pairs([("Status", fix.get("status")),
                    ("Prepared by", f"{fix.get('prepared_by')}, {self.when(fix.get('prepared_at'))}"),
                    ("Steps changed by", ", ".join(fix.get("edited_by") or []) or None),
                    (decided, f"{fix['decided_by']}, {self.when(fix.get('decided_at'))}" if fix.get("decided_by") else
                     "Not decided"),
                    ("Change ticket", self.t(fix.get("change_ticket")) if fix.get("change_ticket") else None),
                    ("Approval comment", self.t(fix.get("comment")) if fix.get("comment") else None),
                    ("Audit trail", fix.get("audit_trail")),
                    ("Approved steps (sha256)", fix.get("digest"))])
        self.table(["#", "Step", "Host", "Outcome", "Done by", "Finished"],
                   [[str(s.get("number")), self.t(s.get("action")) + (" (simulated)" if s.get("simulated") else ""),
                     self.t(s.get("host")) or "-", s.get("status") or "-",
                     s.get("done_by") or ("CAIVA" if s.get("exit_code") is not None else "-"),
                     self.when(s.get("finished_at"))] for s in fix.get("steps") or []])

    def fact_deliveries(self):
        deliveries = self.facts.get("deliveries") or []
        self.heading("Where the root cause analysis was sent", 3)
        if not deliveries:
            self.para("The root cause analysis was not sent from CAIVA.", "muted")
            return
        self.table(["Sent", "To", "Status", "By", "Reference"],
                   [[self.when(d.get("sent_at")), f"{self.t(d.get('route'))} ({d.get('channel')})", d.get("status"),
                     d.get("sent_by") if d.get("trigger") == "manual" else "CAIVA (automatic)",
                     self.t(d.get("reference")) if d.get("reference") else "-"] for d in deliveries], timed=True)

    def fact_signoff(self):
        r = self.report
        self.pairs([("Version", f"{r.version} ({r.stage} report)"), ("Status", STATUS_TEXT.get(r.status, r.status)),
                    ("Started by", f"{r.created_by}, {self.when(_iso(r.created_at))}"),
                    ("Changed by", ", ".join(r.editors or [])),
                    ("Submitted for review by", f"{r.submitted_by}, {self.when(_iso(r.submitted_at))}"
                     if r.submitted_by else None),
                    ("Approved by", f"{r.approved_by}, {self.when(_iso(r.approved_at))}" if r.approved_by else
                     "Not approved"),
                    ("Approval comment" if r.approved_by else "Review comment",
                     self.t(r.review_comment) if r.review_comment else None),
                    ("Facts read from CAIVA", self.when(self.facts.get("read_at"))),
                    ("Document fingerprint (sha256)", r.approved_digest)])
        self.blocks.append(Block("signatures", rows=[("Prepared by", r.submitted_by or r.created_by),
                                                     ("Approved by", r.approved_by or "")]))

    # --- the whole --------------------------------------------------------------------------------------
    def build(self) -> Document:
        template = templates.get(self.report.template)
        incident = self.facts.get("incident") or {}
        for section in template.sections:
            self.heading(section.title, 2)
            if section.intro:
                self.para(section.intro, "muted")
            for name in section.facts:
                getattr(self, f"fact_{name}")()
            for key in section.fields:
                self.field(key)
        r = self.report
        banner = "" if r.status == "approved" else (
            f"{STATUS_TEXT.get(r.status, r.status).upper()}: not approved. Do not send this version.")
        institution = self.t(self.value("institution")) if self.value("institution") else ""
        subtitle = " · ".join(part for part in [
            institution, f"{r.stage.capitalize()} report", f"version {r.version}",
            STATUS_TEXT.get(r.status, r.status), f"reference {self.t(self.value('regulator_reference'))}"
            if self.value("regulator_reference") else ""] if part)
        return Document(title=f"{template.name}: {self.t(incident.get('name'))}", subtitle=subtitle, banner=banner,
                        blocks=self.blocks, footer=template.disclaimer)


def _iso(moment: datetime.datetime | None) -> str | None:
    return moment.isoformat() + "Z" if moment else None


def build(report) -> Document:
    return _Builder(report).build()
