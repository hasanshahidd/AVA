"""Host vs software on a host — THE one rule every host picker and management count uses.

Owner rule 2026-12-21: a host is a machine or device. Software / an application / a service that runs on a
host (a tracked child like "Docker Desktop @ PC") is NOT a host: it is never offered in a host-lane picker,
never counted as a separate unmanaged host, and it takes its host's management state.
"""
from typing import Any

# The engine's host lanes (pentest.service._HOST_LANES): only hosts are scanned in these.
HOST_LANES = ("windows", "linux", "network", "ad")


def runs_on_host(asset: Any) -> bool:
    """True for software / an application asset: linked to a parent host, or stored as an application."""
    if getattr(asset, "parent_asset_id", None) is not None:
        return True
    return any(str(getattr(asset, f, None) or "").strip().lower() == "application" for f in ("asset_role", "asset_type"))


def is_host_asset(asset: Any) -> bool:
    """A machine or device (what a host-lane picker lists)."""
    return not runs_on_host(asset)
