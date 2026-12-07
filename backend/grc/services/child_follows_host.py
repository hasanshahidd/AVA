"""Tracked software (a child application asset) lives on its host, so it follows the host's IP and host name.

5 Dec 2026: DESKTOP-CE3EFJB moved from 192.168.1.3 to .6 and its tracked MariaDB, PostgreSQL and Edge kept .3 (WinRAR
kept 10.11.11.139): their pages and any scan through their own lane would point at a stale, possibly someone else's, IP.
One before_flush listener covers every path that changes a host (agent heartbeat, discovery, wizard, edit)."""
from sqlalchemy import event, inspect, update
from sqlalchemy.orm import Session

from ..models import ITAsset

FOLLOW = ("ip_address", "host_name")


def _on_before_flush(session: Session, _ctx, _instances) -> None:
    for obj in list(session.dirty):
        if not isinstance(obj, ITAsset) or obj.id is None or obj.asset_type == "application":
            continue
        st = inspect(obj)
        changed = {c: getattr(obj, c) for c in FOLLOW if st.attrs[c].history.has_changes() and getattr(obj, c)}
        if changed:
            session.execute(update(ITAsset).where(ITAsset.parent_asset_id == obj.id, ITAsset.asset_type == "application")
                            .values(**changed).execution_options(synchronize_session="fetch"))


event.listen(Session, "before_flush", _on_before_flush)
