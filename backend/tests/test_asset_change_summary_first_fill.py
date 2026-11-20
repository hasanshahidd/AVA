"""The inventory 'Changes' column must not count discovery populating a fresh asset."""
from grc.routers.entity_extras_router import _is_first_fill


def _row(source, fields):
    return {"detail": "x", "source": source, "fields": fields}


def test_discovery_filling_empty_fields_is_not_a_change():
    adopt = _row("discovery", [{"field": "discovery_state", "old": "discovered", "new": "unmanaged"}])
    fill = _row("discovery", [{"field": "host_name", "old": None, "new": "web01"},
                              {"field": "os_version", "old": "", "new": "Ubuntu 24.04"}])
    link = _row("discovery", [{"field": "credential_profile_id", "old": None, "new": 2}])
    easm = _row("discovery", [{"field": "internet_facing", "old": False, "new": True}])
    assert _is_first_fill(fill) and _is_first_fill(link) and _is_first_fill(easm)
    assert _is_first_fill(adopt)              # onboarding state flip, not a change


def test_real_changes_still_count():
    assert not _is_first_fill(_row("discovery", [{"field": "os_version", "old": "22.04", "new": "24.04"}]))
    assert not _is_first_fill(_row("user", [{"field": "owner_name", "old": None, "new": "Ali"}]))
    assert not _is_first_fill(_row("api", []))
    assert not _is_first_fill("legacy-string-row")
