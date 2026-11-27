# Ported from Avacom (avacom/alert_grouping/settings.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""A tenant's alert grouping settings, stored as ``alert_grouping`` in its configuration.

- ``dimension_grouping`` (off): group alerts by canonical dimensions, next to the CEL rules;
- ``window_minutes`` (30): an incident takes alerts while its last alert is this recent;
- ``topology`` (off) and ``topology_hops`` (1): also join services related in the service topology;
- ``notify`` ("changes"): incident updates reach workflows only for a new kind of alert, a higher
  severity or a status change; "every" sends every update, as before;
- ``merge_suggestions`` (off): ask the AI which open incidents are one fault, for a person to confirm
  (``merge_suggestions``);
- ``fields``: the tenant's own field lists, ``{provider type or "*": {dimension: [field, ...]}}``,
  which replace the defaults for that provider and dimension.
"""

import logging
import re
from dataclasses import dataclass, field

from grc.modules.helpdesk_native.rca.alert_grouping.dimensions import CANONICAL, is_unstable

logger = logging.getLogger(__name__)
KEY = "alert_grouping"
NOTIFY_MODES = ("changes", "every")
MAX_FIELDS = 12
_PROVIDER = re.compile(r"^(\*|[a-z0-9][a-z0-9_-]{0,63})$")
# labels.instance, impactedEntities[type=HOST].name, tags:env (see dimensions)
_PART = r"[A-Za-z0-9_@/-]+(\[[A-Za-z0-9_]+=[A-Za-z0-9_.-]+\])?"
_PATH = re.compile(rf"^{_PART}(\.{_PART}){{0,5}}(:[A-Za-z0-9_.-]+)?$")


class InvalidSettings(ValueError):
    pass


@dataclass(frozen=True)
class GroupingSettings:
    dimension_grouping: bool = False
    window_minutes: int = 30
    topology: bool = False
    topology_hops: int = 1
    notify: str = "changes"
    fields: dict = field(default_factory=dict)
    merge_suggestions: bool = False

    def as_dict(self) -> dict:
        return {"dimension_grouping": self.dimension_grouping, "window_minutes": self.window_minutes,
                "topology": self.topology, "topology_hops": self.topology_hops, "notify": self.notify,
                "fields": self.fields, "merge_suggestions": self.merge_suggestions}


def check_fields(fields) -> dict:
    """The tenant's field lists, checked: known dimensions, plain dotted paths, no unstable field."""
    if fields is None:
        return {}
    if not isinstance(fields, dict):
        raise InvalidSettings("fields must map a provider type to its dimensions")
    checked = {}
    for provider, dimensions in fields.items():
        if not isinstance(provider, str) or not _PROVIDER.match(provider):
            raise InvalidSettings(f"{provider!r} is not a provider type")
        if not isinstance(dimensions, dict):
            raise InvalidSettings(f"{provider}: map each dimension to a list of fields")
        for dimension, paths in dimensions.items():
            if dimension not in CANONICAL:
                raise InvalidSettings(f"{provider}: {dimension!r} is not one of {', '.join(CANONICAL)}")
            if not isinstance(paths, list) or len(paths) > MAX_FIELDS:
                raise InvalidSettings(f"{provider}.{dimension}: a list of at most {MAX_FIELDS} fields")
            if not paths:  # an empty list: the built-in one (not "read nothing")
                continue
            for path in paths:
                if not isinstance(path, str) or not _PATH.match(path):
                    raise InvalidSettings(f"{provider}.{dimension}: {path!r} is not a field path such as labels.host")
                if is_unstable(path):
                    raise InvalidSettings(f"{provider}.{dimension}: {path} changes with every pod, process or "
                                          "container, so it never groups alerts")
            checked.setdefault(provider, {})[dimension] = list(dict.fromkeys(paths))
    return checked


def parse(raw) -> GroupingSettings:
    """Settings from a stored or submitted mapping; InvalidSettings when a value is out of range."""
    raw = raw or {}
    if not isinstance(raw, dict):
        raise InvalidSettings("the settings must be an object")
    window = raw.get("window_minutes", 30)
    hops = raw.get("topology_hops", 1)
    notify = raw.get("notify", "changes")
    for name in ("dimension_grouping", "topology", "merge_suggestions"):
        if not isinstance(raw.get(name, False), bool):
            raise InvalidSettings(f"{name} must be true or false")
    if isinstance(window, bool) or not isinstance(window, int) or not 1 <= window <= 1440:
        raise InvalidSettings("window_minutes must be a whole number from 1 to 1440")
    if isinstance(hops, bool) or not isinstance(hops, int) or not 1 <= hops <= 3:
        raise InvalidSettings("topology_hops must be 1, 2 or 3")
    if notify not in NOTIFY_MODES:
        raise InvalidSettings(f"notify must be one of {', '.join(NOTIFY_MODES)}")
    return GroupingSettings(dimension_grouping=raw.get("dimension_grouping", False), window_minutes=window,
                            topology=raw.get("topology", False), topology_hops=hops, notify=notify,
                            fields=check_fields(raw.get("fields")),
                            merge_suggestions=raw.get("merge_suggestions", False))


def from_configuration(configuration: dict | None) -> GroupingSettings:
    """The tenant's settings; the defaults when none are stored or the stored ones are broken."""
    try:
        return parse((configuration or {}).get(KEY))
    except InvalidSettings:
        return GroupingSettings()


def load(tenant_id: str) -> GroupingSettings:
    from grc.modules.helpdesk_native.rca.compat.db import get_tenant_config

    try:
        return from_configuration(get_tenant_config(tenant_id))
    except Exception:  # the database is not reachable: group with the defaults
        logger.exception("could not read the alert grouping settings", extra={"tenant_id": tenant_id})
        return GroupingSettings()
