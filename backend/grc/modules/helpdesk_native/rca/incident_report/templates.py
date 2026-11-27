# Ported from Avacom (avacom/incident_report/templates.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""What an incident report asks for, per audience: a template names its sections, the facts each one shows
(read from AVACOM, never edited) and the fields people complete (some drafted by the AI first).

Two templates: ``sbp``, laid out to help a Pakistani bank prepare its incident reporting to the State Bank of
Pakistan, and ``pir``, the bank's own post-incident review. Another regulator is one more ``Template`` here;
the API serves the definitions and the UI and the exports render whatever they list. A template helps people
prepare a report; it is not a statement that the report meets any regulation.
"""

from dataclasses import asdict, dataclass, field

STAGES = ("initial", "final")
KINDS = ("text", "long", "number", "money", "date", "datetime", "choice", "multi", "actions")
ACTION_STATUSES = ("open", "in progress", "done")
INCIDENT_TYPES = ("IT system failure or degradation", "Cyber security incident", "Third-party or vendor failure",
                  "Payment system or channel disruption", "Data leakage or loss", "Other")
REPORTING_TRIGGERS = ("Financial loss", "Theft or leakage of confidential data",
                      "Customers without banking services for more than 2 hours",
                      "Digital channel outage over 30 minutes", "Raast or PRISM+ payments disrupted",
                      "Outsourced or cloud service disrupted", "None of these: reported voluntarily")
CHANNELS = ("Branch banking", "ATM", "Internet banking", "Mobile banking app", "RAAST", "IBFT / 1LINK",
            "Cards and POS", "SWIFT and correspondent banking", "Core banking", "Internal systems only")


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str  # one of KINDS
    help: str = ""
    required: tuple[str, ...] = ()  # the stages that cannot be submitted without it
    choices: tuple[str, ...] = ()
    ai: str = ""  # what the AI drafts here; empty: only people write it
    mask_emails: bool = True  # False: an email address is the point (a contact's)
    unit: str = ""


@dataclass(frozen=True)
class Section:
    key: str
    title: str
    facts: tuple[str, ...] = ()  # fact blocks, rendered from the report's facts (see render.py)
    fields: tuple[str, ...] = ()
    intro: str = ""


@dataclass(frozen=True)
class Template:
    key: str
    name: str
    audience: str
    sections: tuple[Section, ...]
    stages: tuple[str, ...] = STAGES
    guidance: dict[str, str] = field(default_factory=dict)  # per stage: what is due, as people should check it
    # per stage: {"hours", "basis"}: a reporting window the UI counts from the first alert, as a reminder only
    due: dict[str, dict] = field(default_factory=dict)
    sources: tuple[tuple[str, str], ...] = ()  # (what, where)
    disclaimer: str = ""

    def field_keys(self) -> list[str]:
        return [key for section in self.sections for key in section.fields]


FIELDS = {f.key: f for f in (
    Field("institution", "Reporting institution", "text", "The bank's registered name.", required=STAGES),
    Field("contact_name", "Contact person", "text", "Who the regulator calls about this incident.",
          required=STAGES),
    Field("contact_designation", "Designation", "text", required=STAGES),
    Field("contact_phone", "Phone", "text", required=STAGES),
    Field("contact_email", "Email", "text", mask_emails=False),
    Field("regulator_reference", "Regulator reference", "text",
          "The reference the regulator gave the first report, once it has one."),
    Field("reported_at", "Reported to the regulator at (UTC)", "datetime"),
    Field("executive_summary", "Executive summary", "long", required=STAGES,
          ai="Three to five sentences for senior management and the regulator: what failed, when, for how long, "
             "who was affected and whether service is restored."),
    Field("incident_type", "Type of incident", "choice", required=STAGES, choices=INCIDENT_TYPES),
    Field("reporting_trigger", "Why it is reported", "multi", "What makes the incident reportable.",
          required=STAGES, choices=REPORTING_TRIGGERS),
    Field("description", "What happened", "long",
          ai="A plain account of the incident in order: how it started, how it was detected, how it developed "
             "and how it ended."),
    Field("channels", "Channels and services affected", "multi", choices=CHANNELS),
    Field("customers_affected", "Customers affected", "number", "Count, or your best estimate.", unit="customers"),
    Field("transactions_affected", "Transactions failed or delayed", "number", unit="transactions"),
    Field("financial_impact", "Financial impact", "money", "Losses, compensation and costs so far.", unit="PKR"),
    Field("data_compromised", "Customer data compromised", "choice", required=("final",),
          choices=("No", "Yes", "Under investigation")),
    Field("amount_recovered", "Recovered or reimbursed to customers", "money", unit="PKR"),
    Field("third_parties", "Other institutions, vendors or payment systems affected", "text"),
    Field("estimated_restoration", "Estimated restoration (UTC)", "datetime",
          "While services are still down: when they should be back."),
    Field("customers_informed", "Customers informed", "choice", choices=("Yes", "No", "Not yet")),
    Field("impact_narrative", "Impact on customers and services", "long",
          ai="The impact on services and customers that the facts show; name figures only where people "
             "entered them."),
    Field("root_cause", "Root cause", "long", required=("final",),
          ai="The root cause and how it led to the symptoms, as the root cause analysis established it, and how "
             "sure that is."),
    Field("contributing_factors", "Contributing factors", "long",
          ai="Conditions that made the incident possible, worse or longer, from the findings and blind spots."),
    Field("actions_taken", "Actions taken", "long", required=STAGES,
          ai="What was done to contain and recover, who approved it and when service was restored."),
    Field("customer_communication", "Communication with customers", "long",
          "How customers were told and when, or why they were not."),
    Field("responsibility", "Responsibility", "long", "Who is accountable for the failure and the follow-up."),
    Field("preventive_actions", "Preventive and corrective actions", "actions", required=("final",),
          help="Each with an owner and a due date."),
    Field("lessons_learned", "Lessons learned", "long", required=("final",)),
    Field("what_went_well", "What went well", "long"),
    Field("steering_committee_review", "Reviewed by the IT Steering Committee on", "date"),
)}


def _section(key: str, title: str, facts: tuple[str, ...] = (), fields: tuple[str, ...] = (), intro: str = ""):
    return Section(key, title, facts, fields, intro)


SBP = Template(
    key="sbp",
    name="State Bank of Pakistan incident report",
    audience="regulator",
    sections=(
        _section("reporting", "Reporting institution",
                 fields=("institution", "contact_name", "contact_designation", "contact_phone", "contact_email",
                         "regulator_reference", "reported_at")),
        _section("summary", "Summary", fields=("executive_summary",)),
        _section("incident", "Incident", facts=("incident", "times"),
                 fields=("incident_type", "reporting_trigger", "description")),
        _section("services", "Systems and services affected", facts=("services",),
                 fields=("channels", "estimated_restoration")),
        _section("impact", "Impact", facts=("technical_impact",),
                 fields=("customers_affected", "transactions_affected", "financial_impact", "amount_recovered",
                         "data_compromised", "third_parties", "impact_narrative")),
        _section("cause", "Root cause", facts=("cause", "hypotheses", "findings", "related", "blind_spots"),
                 fields=("root_cause", "contributing_factors")),
        _section("timeline", "Timeline", facts=("timeline",)),
        _section("response", "Response and recovery", facts=("fix", "deliveries"),
                 fields=("actions_taken", "customers_informed", "customer_communication")),
        _section("prevention", "Preventive and corrective actions",
                 fields=("preventive_actions", "responsibility", "steering_committee_review")),
        _section("lessons", "Lessons learned", fields=("lessons_learned",)),
        _section("signoff", "Sign-off", facts=("signoff",)),
    ),
    guidance={
        "initial": "SBP's technology framework (BPRD Circular No. 05 of 2017, section 2.6(b)) asks for a report "
                   "to BPRD within 48 hours after an established breach that causes financial loss, theft of "
                   "confidential data, or leaves customers without banking services for more than 2 hours, on the "
                   "template of PSD Circular No. 03 of 2015 (Annexure-I). Digital channel outages over 30 minutes "
                   "are notified to SBP at once (PSP&OD Circular No. 01 of 2023). Check the current SBP "
                   "instructions that apply to your bank.",
        "final": "SBP's circulars set no deadline for a final IT incident report. The final report completes the "
                 "root cause, the impact, losses and recoveries, and the preventive actions with owners and dates, "
                 "for SBP when it asks and for the IT Steering Committee's review (section 2.6(a)).",
    },
    due={"initial": {"hours": 48, "basis": "BPRD Circular No. 05 of 2017, section 2.6(b): within 48 hours after "
                                           "the incident"}},
    sources=(
        ("SBP Enterprise Technology Governance & Risk Management Framework (BPRD Circular No. 05 of 2017), "
         "section 2.6", "https://www.sbp.org.pk/circulars/bprd-circular-no-05-of-2017"),
        ("Reporting template: PSD Circular No. 03 of 2015, Annexure-I",
         "https://www.sbp.org.pk/assets/documents/circulars/PSD-2015-C3-Annexure-A.pdf"),
        ("Compromised customer data: PSD Circular No. 09 of 2018",
         "https://www.sbp.org.pk/circulars/psd-circular-no-09-of-2018"),
        ("Digital channel downtime: PSP&OD Circular No. 01 of 2023",
         "https://www.sbp.org.pk/circulars/pspod-circular-no-01-of-2023"),
    ),
    disclaimer="Prepared with AVACOM to help with SBP reporting. The bank remains responsible for what it reports "
               "and for following the State Bank of Pakistan's current instructions.",
)

PIR = Template(
    key="pir",
    name="Post-incident review",
    audience="management",
    sections=(
        _section("summary", "Summary", facts=("incident", "times"), fields=("executive_summary", "incident_type")),
        _section("impact", "Impact on customers and services", facts=("services", "technical_impact"),
                 fields=("channels", "customers_affected", "transactions_affected", "financial_impact",
                         "impact_narrative")),
        _section("timeline", "Timeline", facts=("timeline",), fields=("description",)),
        _section("cause", "Root cause and contributing factors",
                 facts=("cause", "hypotheses", "findings", "related", "blind_spots"),
                 fields=("root_cause", "contributing_factors")),
        _section("response", "Actions taken", facts=("fix", "deliveries"),
                 fields=("actions_taken", "customer_communication")),
        _section("prevention", "Preventive and corrective actions", fields=("preventive_actions",)),
        _section("lessons", "Lessons learned", fields=("what_went_well", "lessons_learned")),
        _section("signoff", "Sign-off", facts=("signoff",)),
    ),
    guidance={
        "initial": "Initial review: the facts and the actions so far, while the incident is fresh.",
        "final": "Final review: root cause, contributing factors, preventive actions with owners and due dates, "
                 "and lessons learned.",
    },
    sources=(("Google SRE book: example postmortem", "https://sre.google/sre-book/example-postmortem/"),
             ("NIST SP 800-61 Rev. 3: incident response and lessons learned",
              "https://nvlpubs.nist.gov/nistpubs/SpecialPublications/NIST.SP.800-61r3.pdf")),
    disclaimer="Internal post-incident review prepared with AVACOM.",
)

TEMPLATES = {template.key: template for template in (SBP, PIR)}


def get(key: str) -> Template:
    try:
        return TEMPLATES[key]
    except KeyError:
        raise ValueError(f"no report template {key!r}") from None


def required_fields(template: Template, stage: str) -> list[str]:
    return [key for key in template.field_keys() if stage in FIELDS[key].required]


def ai_fields(template: Template) -> list[str]:
    return [key for key in template.field_keys() if FIELDS[key].ai]


def describe(template: Template) -> dict:
    """The template as the API serves it: its sections with their fields spelled out."""
    return {
        "key": template.key, "name": template.name, "audience": template.audience, "stages": list(template.stages),
        "guidance": template.guidance, "due": template.due, "disclaimer": template.disclaimer,
        "sources": [{"title": title, "url": url} for title, url in template.sources],
        "sections": [{"key": s.key, "title": s.title, "intro": s.intro, "facts": list(s.facts),
                      "fields": [{**asdict(FIELDS[k]), "required": list(FIELDS[k].required),
                                  "choices": list(FIELDS[k].choices), "ai": bool(FIELDS[k].ai)} for k in s.fields]}
                     for s in template.sections],
    }
