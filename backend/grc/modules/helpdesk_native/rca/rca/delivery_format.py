# Ported from Avacom (avacom/rca/delivery_format.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""What an incident's RCA looks like in each channel (Phase 6.5): an Adaptive Card for
Teams, blocks for Slack, an email, a Jira issue and a ServiceNow record, each with a link
back to the incident.

The texts come from the stored RCA, which the AI wrote from masked evidence; a log line
it quoted may have been written by anyone. So they are masked again here, kept on one
line, cleared of invisible characters, their links defanged (https[:]//...) and escaped
for the channel's markup: they cannot notify a whole Slack channel, hide where a link
goes or change how a command reads. The only link to follow is the one back to Avacom.
"""

import dataclasses
import datetime
import html
import re
import unicodedata

from grc.modules.helpdesk_native.rca.compat.models import IncidentSeverity
from grc.modules.helpdesk_native.rca.rca.redaction import Redactor

MAX_STEPS = 10
_URGENCY = {"critical": "1", "high": "2"}  # ServiceNow: 1 high, 2 medium, 3 low
QUESTIONS_FROM = ("critical", "high")  # a route sends the on-call questions (when set to) for these
ANSWER_WHERE = "Answer on the incident's Root cause tab, then analyze it again."
_LINK = re.compile(r"(?i)\b(https?|ftp|file)://")
_SLACK_SECTION_CHARS = 3000


@dataclasses.dataclass(frozen=True)
class Step:
    number: int
    action: str
    command: str
    host: str
    risk: str


@dataclasses.dataclass(frozen=True)
class Message:
    title: str
    incident: str
    severity: str
    summary: str
    facts: tuple[tuple[str, str], ...]
    cause: str
    impact: str
    steps: tuple[Step, ...]
    more_steps: int  # steps left out to keep the message short; the incident has them all
    link: str
    note: str
    questions: tuple[str, ...] = ()  # for the on-call: a route's option, severe incidents only
    incident_id: str = ""  # what the Teams bot's buttons act on
    analysis_id: str = ""


def _visible(text: str) -> str:
    """Without control and format characters (zero-width, bidi overrides): what shows is what is there."""
    return "".join(char for char in text if char.isspace() or unicodedata.category(char) not in ("Cc", "Cf"))


def line(redact: Redactor, value, limit: int = 600) -> str:
    """A text as the channels show it: masked, on one line, visible characters only, links defanged, clipped."""
    return _line(redact, value, limit)


def _line(redact: Redactor, value, limit: int = 600) -> str:
    text = str(value or "")[: limit * 4]  # bounded before any pattern runs
    text = " ".join(_visible(redact.text(text)).split())
    text = _LINK.sub(r"\1[:]//", text)
    return _clip(text, limit)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def severity_name(order) -> str:
    try:
        return IncidentSeverity.from_number(int(order)).value
    except (TypeError, ValueError):
        return "unknown"


def _confidence(cause: dict) -> tuple[str | None, str | None]:
    """The graded confidence, with the AI's own rating when it differs, and why it is not higher. An RCA
    written before the grading has only the AI's rating."""
    graded, claimed = cause.get("confidence"), cause.get("claimed_confidence")
    shown = f"{graded} (graded from the evidence; the AI said {claimed})" if claimed and claimed != graded \
        else graded
    basis = cause.get("confidence_basis") if isinstance(cause.get("confidence_basis"), dict) else {}
    reasons = [r for r in basis.get("reasons") or [] if isinstance(r, dict)]
    # what holds it at its level, else the AI's own lower rating; the texts name no ids the reader cannot open
    holding = [r for r in reasons if r.get("limit") == graded] or [r for r in reasons
                                                                   if r.get("code") == "claimed_lower"]
    return shown, holding[0].get("text") if holding else None


def compose(incident, report: dict, link: str, model: str | None = None,
            finished_at: datetime.datetime | None = None, questions: bool = False, analysis_id=None,
            masks: tuple[str, ...] = ()) -> Message:
    """The RCA as plain, masked texts; the channels format it. ``questions``: with the RCA's questions for
    the on-call, when the incident is critical or high. ``masks``: what to mask besides the usual."""
    redact = Redactor(extra=masks)
    name = _line(redact, incident.user_generated_name or incident.ai_generated_name or "Incident", 200)
    cause = report.get("probable_cause") or {}
    owner = report.get("owner") or {}
    severity = severity_name(incident.severity)
    analysed = finished_at.strftime("%Y-%m-%d %H:%M UTC") if finished_at else None
    confidence, not_higher = _confidence(cause)
    facts = (("Incident", name), ("Severity", severity), ("Category", report.get("category")),
             ("Component", report.get("component")), ("Confidence", confidence), ("Why not higher", not_higher),
             ("Owner", owner.get("team")), ("Analysed", analysed))
    steps = [item for item in report.get("fix_steps") or [] if isinstance(item, dict)]
    return Message(
        title=_line(redact, report.get("title") or name, 150),
        incident=name,
        severity=severity,
        summary=_line(redact, report.get("summary"), 1500),
        facts=tuple((label, _line(redact, value, 200)) for label, value in facts if value),
        cause=_line(redact, cause.get("statement"), 1500),
        impact=_line(redact, report.get("impact"), 800),
        steps=tuple(Step(number, _line(redact, item.get("action"), 300), _line(redact, item.get("command"), 300),
                         _line(redact, item.get("host"), 120), _line(redact, item.get("risk"), 10))
                    for number, item in enumerate(steps[:MAX_STEPS], 1)),
        more_steps=max(0, len(steps) - MAX_STEPS),
        link=link,
        note=f"Written by AI{f' ({model})' if model else ''} from masked evidence: check it before acting. "
             "Commands run only through a fix approved in Avacom.",
        questions=tuple(_line(redact, item.get("question"), 300) for item in report.get("oncall_questions") or []
                        if isinstance(item, dict) and item.get("question"))
        if questions and severity in QUESTIONS_FROM else (),
        incident_id=str(incident.id) if getattr(incident, "id", None) else "",
        analysis_id=str(analysis_id) if analysis_id else "",
    )


def _action(step: Step, more: bool) -> str:
    """The step's action; without its full stop when a command or host follows it."""
    return step.action.rstrip(" .") if more else step.action


def _step_text(step: Step, with_command: bool = True) -> str:
    where = f" on {step.host}" if step.host else ""
    command = f": {step.command}{where}" if step.command and with_command else where
    return f"{step.number}. {_action(step, bool(command))}{command} ({step.risk or 'unknown'} risk)"


def _more(message: Message, extra: int = 0) -> list[str]:
    left = message.more_steps + extra
    return [f"…and {left} more steps in Avacom."] if left else []


def _questions(message: Message) -> list[str]:
    return [f"{number}. {question}" for number, question in enumerate(message.questions, 1)] + [ANSWER_WHERE]


# --- plain text: email body, ServiceNow -----------------------------------------------
def plain_text(message: Message) -> str:
    lines = [message.title, "", message.summary, ""]
    lines += [f"{label}: {value}" for label, value in message.facts]
    lines += ["", "Probable cause", message.cause]
    if message.impact:
        lines += ["", "Impact", message.impact]
    if message.steps:
        lines += ["", "Steps"] + [_step_text(step) for step in message.steps] + _more(message)
    if message.questions:
        lines += ["", "Questions for the on-call"] + _questions(message)
    return "\n".join(lines + ["", f"Open in Avacom: {message.link}", message.note])


# --- Microsoft Teams: an Adaptive Card ------------------------------------------------
def _heading(text: str) -> dict:
    return {"type": "TextBlock", "text": text, "weight": "Bolder", "wrap": True}


def _runs(*runs: dict) -> dict:
    """RichTextBlock: its text runs are shown as they are, with no markdown."""
    return {"type": "RichTextBlock", "inlines": [{"type": "TextRun", **run} for run in runs]}


def teams_body(message: Message) -> list[dict]:
    """The card's body: the Teams channel's and the Teams bot's."""
    body = [_runs({"text": message.title, "weight": "Bolder", "size": "Medium"}), _runs({"text": message.summary}),
            {"type": "ColumnSet", "columns": [
                {"type": "Column", "width": "auto", "items": [_runs({"text": label, "weight": "Bolder"})
                                                              for label, _ in message.facts]},
                {"type": "Column", "width": "stretch", "items": [_runs({"text": value})
                                                                 for _, value in message.facts]}]},
            _heading("Probable cause"), _runs({"text": message.cause})]
    if message.impact:
        body += [_heading("Impact"), _runs({"text": message.impact})]
    if message.steps:
        body.append(_heading("Steps"))
        for step in message.steps:
            runs = [{"text": _step_text(step, with_command=False)}]
            if step.command:
                runs.append({"text": f"\n{step.command}", "fontType": "Monospace"})
            body.append(_runs(*runs))
        body += [_runs({"text": text, "isSubtle": True}) for text in _more(message)]
    if message.questions:
        body += [_heading("Questions for the on-call")] + [_runs({"text": line}) for line in _questions(message)]
    body.append(_runs({"text": message.note, "isSubtle": True, "size": "Small"}))
    return body


def for_teams(message: Message) -> dict:
    body = teams_body(message)
    card = {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard",
            "version": "1.4", "body": body,
            "actions": [{"type": "Action.OpenUrl", "title": "Open in Avacom", "url": message.link}]}
    return {"typeCard": "message",
            "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None,
                             "content": card}]}


# --- Slack: blocks --------------------------------------------------------------------
def _slack(text: str) -> str:
    """Slack's own escaping: no <!channel>, no <link|disguise>; commands lose their backticks."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _slack_clip(text: str, limit: int) -> str:
    """Clipped without cutting an escape like &amp; in two."""
    if len(text) <= limit:
        return text
    text = text[: limit - 1]
    cut = text.rfind("&")
    if cut != -1 and ";" not in text[cut:]:
        text = text[:cut]
    return text + "…"


def _slack_steps(message: Message) -> str:
    lines, used = ["*Steps*"], len("*Steps*")
    for count, step in enumerate(message.steps):
        command = f": `{step.command.replace('`', chr(39))}`" if step.command else ""
        where = f" on {step.host}" if step.host else ""
        line = (_slack(f"{step.number}. {_action(step, bool(command + where))}") + _slack(command + where)
                + f" ({_slack(step.risk or 'unknown')} risk)")
        if used + len(line) + 60 > _SLACK_SECTION_CHARS:  # room for the "more steps" line
            return "\n".join(lines + _more(message, extra=len(message.steps) - count))
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines + _more(message))


def for_slack(message: Message, channel: str = "") -> dict:
    def section(text):
        return {"type": "section", "text": {"type": "mrkdwn", "text": _slack_clip(text, _SLACK_SECTION_CHARS)}}

    blocks = [{"type": "header", "text": {"type": "plain_text", "text": _clip(message.title, 150)}},
              section(_slack(message.summary)),
              {"type": "section", "fields": [{"type": "mrkdwn", "text": f"*{label}*\n{_slack(value)}"}
                                             for label, value in message.facts[:10]]},
              section(f"*Probable cause*\n{_slack(message.cause)}")]
    if message.impact:
        blocks.append(section(f"*Impact*\n{_slack(message.impact)}"))
    if message.steps:
        blocks.append(section(_slack_steps(message)))
    if message.questions:
        blocks.append(section("*Questions for the on-call*\n" + "\n".join(_slack(line) for line in _questions(message))))
    blocks += [{"type": "actions", "elements": [
                   {"type": "button", "text": {"type": "plain_text", "text": "Open in Avacom"}, "url": message.link}]},
               {"type": "context", "elements": [{"type": "mrkdwn", "text": _slack(message.note)}]}]
    return {"message": _slack_clip(_slack(f"{message.title}: {message.cause}"), _SLACK_SECTION_CHARS),
            "blocks": blocks, "channel": channel}


# --- email ----------------------------------------------------------------------------
def subject(message: Message) -> str:
    return _clip(f"[{message.severity}] RCA: {message.title}", 200)


def for_email(message: Message, to: list[str], from_email: str, from_name: str = "") -> dict:
    esc = html.escape
    facts = "".join(f"<tr><td style='padding:2px 12px 2px 0;color:#555'>{esc(label)}</td><td>{esc(value)}</td></tr>"
                    for label, value in message.facts)
    steps = "".join(
        f"<li>{esc(step.action)}"
        + (f"<br><code>{esc(step.command)}</code>" if step.command else "")
        + (f" on <b>{esc(step.host)}</b>" if step.host else "")
        + f" <i>({esc(step.risk or 'unknown')} risk)</i></li>" for step in message.steps)
    more = "".join(f"<p>{esc(text)}</p>" for text in _more(message))
    impact = f"<h3>Impact</h3><p>{esc(message.impact)}</p>" if message.impact else ""
    asked = (f"<h3>Questions for the on-call</h3><ol>{''.join(f'<li>{esc(q)}</li>' for q in message.questions)}</ol>"
             f"<p>{esc(ANSWER_WHERE)}</p>") if message.questions else ""
    page = (f"<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px'>"
            f"<h2>{esc(message.title)}</h2><p>{esc(message.summary)}</p><table>{facts}</table>"
            f"<h3>Probable cause</h3><p>{esc(message.cause)}</p>{impact}"
            + (f"<h3>Steps</h3><ol>{steps}</ol>{more}" if message.steps else "") + asked
            + f"<p><a href=\"{esc(message.link, quote=True)}\">Open in Avacom</a></p>"
            f"<p style='color:#777;font-size:12px'>{esc(message.note)}</p></div>")
    return {"from_email": from_email, "from_name": from_name, "to_email": to, "subject": subject(message),
            "body": plain_text(message), "html": page}


# --- Jira: an issue -------------------------------------------------------------------
_JIRA_MARKUP = "\\[]{}!|~*_+^-?#"
_NOFORMAT = re.compile(r"(?i)\{noformat")


def _jira(text: str) -> str:
    """Jira wiki markup: no links, images, macros, mentions or formatting from the RCA's texts."""
    return "".join("\\" + char if char in _JIRA_MARKUP else char for char in text)


def _jira_commands(message: Message) -> list[str]:
    """Commands verbatim, in a noformat block (a command cannot end the block)."""
    lines = [f"{step.number} ({step.host or 'no host'}): {_NOFORMAT.sub('{ noformat', step.command)}"
             for step in message.steps if step.command]
    return ["", "h3. Commands", "{noformat}", *lines, "{noformat}"] if lines else []


def for_jira(message: Message, project_key: str, issue_type: str = "Task") -> dict:
    lines = [_jira(message.summary), ""]
    lines += [f"*{label}:* {_jira(value)}" for label, value in message.facts]
    lines += ["", "h3. Probable cause", _jira(message.cause)]
    if message.impact:
        lines += ["", "h3. Impact", _jira(message.impact)]
    if message.steps:
        lines += ["", "h3. Steps"] + [f"# {_jira(_step_text(step, with_command=False))}" for step in message.steps]
        lines += [_jira(text) for text in _more(message)] + _jira_commands(message)
    if message.questions:
        lines += ["", "h3. Questions for the on-call"] + [_jira(line) for line in _questions(message)]
    lines += ["", f"[Open in Avacom|{message.link}]", f"_{_jira(message.note)}_"]
    return {"summary": _clip(f"RCA: {message.title}", 250), "description": "\n".join(lines),
            "issue_type": issue_type, "project_key": project_key, "labels": ["avacom-rca"]}


# --- ServiceNow: a record -------------------------------------------------------------
def for_servicenow(message: Message, table: str = "incident") -> dict:
    urgency = _URGENCY.get(message.severity, "3")
    return {"table_name": table,
            "payload": {"short_description": _clip(f"RCA: {message.title}", 160), "description": plain_text(message),
                        "urgency": urgency, "impact": urgency}}
