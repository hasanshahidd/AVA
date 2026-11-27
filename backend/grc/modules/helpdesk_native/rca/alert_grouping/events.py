# Ported from Avacom (avacom/alert_grouping/events.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""What an alert changed in its incident, and who hears about it.

An alert joining or repeating in an open incident is one of:

- ``new_alert_type``: a kind of alert the incident did not have (another check, another tool);
- ``escalated``: its severity is above the incident's;
- ``resolved``: the incident's alerts resolved it;
- ``repeat``: a known kind again (the same alert firing again, or the same check on another
  host): it only bumps the incident's counts.

An incident set back from resolved to firing or acknowledged (by a person, or by its topology
application's alerts) is ``reopened``.

Incident ``updated`` events carry the kind (``incident.event_kind``, and ``incident.event_kinds``
when there are several) and the name of the alert that made the change (``incident.event_alert``).
A new kind of alert, an escalation or a reopening also has the incident analysed again
(``grc.modules.helpdesk_native.rca.rca.reanalysis``). A workflow's incident trigger runs on ``updated`` for every change but a
repeat; it lists ``repeat`` (or ``new_alert_type``, ``escalated``) to run on that kind alone, and
a tenant whose ``notify`` setting is "every" sends repeats to ``updated`` too, as before. Updates
that do not come from an alert (a status set by hand, a merge) carry no kind and run ``updated``.
"""

import re
from enum import Enum


class EventKind(str, Enum):
    NEW_ALERT_TYPE = "new_alert_type"
    ESCALATED = "escalated"
    RESOLVED = "resolved"
    REOPENED = "reopened"
    REPEAT = "repeat"


KIND_EVENTS = tuple(kind.value for kind in EventKind)  # the trigger events a workflow may list besides created/updated/deleted
_ORDER = (EventKind.ESCALATED, EventKind.REOPENED, EventKind.RESOLVED, EventKind.NEW_ALERT_TYPE, EventKind.REPEAT)
_NUMBERS = re.compile(r"\d+(?:[.,]\d+)?")
_SPACES = re.compile(r"\s+")
_STATE_PREFIX = re.compile(r"^\s*\[(firing|resolved)[^\]]*\]\s*", re.IGNORECASE)  # Grafana's "[FIRING:2] ..."


def alert_kind(alert: dict, dimensions: dict | None = None) -> str:
    """The tool and the alert's name without its numbers, and without its own host, device and
    service when ``dimensions`` gives them: "Disk 91% full on db-a" and "Disk 95% full on db-b"
    from the same tool are one kind."""
    source = alert.get("source") or []
    tool = alert.get("providerType") or (source[0] if isinstance(source, list) and source else source) or ""
    name = _STATE_PREFIX.sub("", str(alert.get("name") or "")).casefold()
    for key in ("endpoint", "host", "device_ip", "service"):
        value = (dimensions or {}).get(key)
        if value and len(value) > 2:
            name = re.sub(rf"(?<![\w.-]){re.escape(value)}(?:\.[\w.-]+)?(?![\w-])", f"<{key}>", name)
    name = _SPACES.sub(" ", _NUMBERS.sub("#", name)).strip()
    return f"{str(tool).lower()}:{name}"


def classify(*, kind: str, known_kinds: set, severity_before: int | None, severity_after: int | None,
             resolved: bool = False) -> list[EventKind]:
    """The kinds of change, most important first; never empty (at least a repeat)."""
    kinds = set()
    if severity_before is not None and severity_after is not None and severity_after > severity_before:
        kinds.add(EventKind.ESCALATED)
    if resolved:
        kinds.add(EventKind.RESOLVED)
    if kind not in known_kinds:
        kinds.add(EventKind.NEW_ALERT_TYPE)
    if not kinds:
        kinds.add(EventKind.REPEAT)
    return [k for k in _ORDER if k in kinds]


def mark(incident_dto, kinds: list[EventKind] | None, alert_name: str | None = None) -> None:
    """Put the kinds, and the name of the alert that made the change, on the incident a workflow
    receives (``incident.event_kind``, ``incident.event_alert``)."""
    values = [k.value for k in kinds] if kinds else []
    incident_dto.event_kind = values[0] if values else None
    incident_dto.event_kinds = values
    incident_dto.event_alert = alert_name or None


def reopened(status_before, status_after) -> bool:
    """A resolved incident set back to firing or acknowledged."""
    def value(status):
        return getattr(status, "value", status)

    return value(status_before) == "resolved" and value(status_after) in ("firing", "acknowledged")


def is_quiet(kinds: list[EventKind] | None) -> bool:
    """A change that only bumps counts."""
    return bool(kinds) and all(k == EventKind.REPEAT for k in kinds)


def workflow_wants(trigger_events, action: str, kinds: list[str] | None, notify: str = "changes") -> bool:
    """Whether an incident trigger listing ``trigger_events`` runs for this event."""
    events = set(trigger_events or [])
    if action != "updated" or not kinds:
        return action in events
    if events & set(kinds):
        return True
    if "updated" not in events:
        return False
    return notify == "every" or any(k != EventKind.REPEAT.value for k in kinds)
