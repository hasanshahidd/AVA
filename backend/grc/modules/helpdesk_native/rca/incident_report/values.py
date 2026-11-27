# Ported from Avacom (avacom/incident_report/values.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""What people may write into a report's fields, checked per kind and masked before it is stored: a secret, card
number or IBAN typed into a report never reaches the database, an export or the AI. Email addresses are masked
too, except where the field is a contact's address (``grc.modules.helpdesk_native.rca.incident_report.masking``)."""

import datetime

from grc.modules.helpdesk_native.rca.incident_report.templates import ACTION_STATUSES, FIELDS
from grc.modules.helpdesk_native.rca.incident_report.masking import Masker

MAX_TEXT = 300
MAX_LONG = 8000
MAX_ACTIONS = 50
MAX_NUMBER = 10**15


class InvalidValue(ValueError):
    """A value a field does not take; the message is safe to show."""


def _text(value, limit: int, emails: bool, one_line: bool, label: str) -> str:
    if not isinstance(value, str):
        raise InvalidValue(f"{label}: expected text")
    text = Masker(emails=emails).text(value)
    text = " ".join(text.split()) if one_line else "\n".join(line.rstrip() for line in text.strip().split("\n"))
    if len(text) > limit:
        raise InvalidValue(f"{label}: at most {limit} characters")
    return text


def _number(value, label: str, whole: bool) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:  # NaN
        raise InvalidValue(f"{label}: expected a number")
    if value < 0 or value > MAX_NUMBER:
        raise InvalidValue(f"{label}: must be between 0 and {MAX_NUMBER}")
    if whole and value != int(value):
        raise InvalidValue(f"{label}: expected a whole number")
    return int(value) if whole else round(float(value), 2)


def _moment(value, label: str) -> str:
    if not isinstance(value, str):
        raise InvalidValue(f"{label}: expected a date and time")
    try:
        moment = datetime.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if moment.tzinfo is not None:
            moment = moment.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    except (ValueError, OverflowError):
        raise InvalidValue(f"{label}: expected a date and time such as 2026-10-15T09:30Z") from None
    return moment.replace(second=0, microsecond=0).isoformat(timespec="minutes") + "Z"


def _date(value, label: str) -> str:
    if not isinstance(value, str):
        raise InvalidValue(f"{label}: expected a date")
    try:
        return datetime.date.fromisoformat(value.strip()[:10]).isoformat()
    except ValueError:
        raise InvalidValue(f"{label}: expected a date such as 2026-11-30") from None


def _action(item, label: str) -> dict:
    if not isinstance(item, dict):
        raise InvalidValue(f"{label}: each action needs an action, an owner and a due date")
    action = _text(item.get("action") or "", 500, True, True, f"{label} (action)")
    owner = _text(item.get("owner") or "", 200, True, True, f"{label} (owner)")  # a team or a person, not an address
    due = _date(item["due"], f"{label} (due date)") if item.get("due") else ""
    status = item.get("status") or "open"
    if status not in ACTION_STATUSES:
        raise InvalidValue(f"{label}: status is one of {', '.join(ACTION_STATUSES)}")
    if not action:
        raise InvalidValue(f"{label}: each action needs its text")
    return {"action": action, "owner": owner, "due": due, "status": status}


def empty(value) -> bool:
    return value is None or value == "" or value == []


def clean(key: str, value):
    """The value as stored, or None to clear the field. Raises InvalidValue."""
    spec = FIELDS[key]
    label = spec.label
    if empty(value):
        return None
    if spec.kind in ("text", "long"):
        text = _text(value, MAX_TEXT if spec.kind == "text" else MAX_LONG, spec.mask_emails, spec.kind == "text",
                     label)
        return text or None
    if spec.kind in ("number", "money"):
        return _number(value, label, whole=spec.kind == "number")
    if spec.kind == "datetime":
        return _moment(value, label)
    if spec.kind == "date":
        return _date(value, label)
    if spec.kind == "choice":
        if value not in spec.choices:
            raise InvalidValue(f"{label}: one of {', '.join(spec.choices)}")
        return value
    if spec.kind == "multi":
        if not isinstance(value, list) or any(v not in spec.choices for v in value):
            raise InvalidValue(f"{label}: a list of {', '.join(spec.choices)}")
        return [c for c in spec.choices if c in value]  # in the template's order, each once
    if spec.kind == "actions":
        if not isinstance(value, list) or len(value) > MAX_ACTIONS:
            raise InvalidValue(f"{label}: a list of at most {MAX_ACTIONS} actions")
        return [_action(item, f"{label} {number}") for number, item in enumerate(value, 1)] or None
    raise InvalidValue(f"{label}: cannot be set")
