"""One-off: remove what PCs deleted BEFORE the full-cascade delete (1f8d7090) left behind (owner yes, 2026-12-14).

  1. findings no asset is linked to any more whose affected_host is one of --host (the deleted PCs' names);
     a Help Desk ticket auto-raised only from them is cancelled (same as asset_purge)
  2. Help Desk CMDB items of assets that no longer exist, and the software CIs (AVA-SW-<id>-...) of those
     assets; tickets on them stay, unlinked, with a note

    cd backend && venv/bin/python scripts/purge_deleted_asset_leftovers.py --tenant ava \
        --host DESKTOP-U2RL7AM --host DESKTOP-CE3EFJB            # dry run: counts only
    ... --apply                                                  # do it (one transaction)
"""
from __future__ import annotations

import argparse
import html
import re
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from grc.db import tenant_db_url  # noqa: E402
from grc.services import asset_purge as P  # noqa: E402

_ORPHANS = ("SELECT v.id FROM grc_vulnerabilities v WHERE v.tenant_id = :tid AND lower(v.affected_host) = ANY(:hosts) "
            "AND NOT EXISTS (SELECT 1 FROM grc_vulnerability_asset_links l WHERE l.vulnerability_id = v.id)")
_SW = re.compile(r"^AVA-SW-(\d+)-")


def _gone_cis(db, tid):
    """CMDB items of assets that no longer exist: host CIs (ava_asset_id) and software CIs (AVA-SW-<id>-)."""
    live = {i for (i,) in db.execute(text("SELECT id FROM grc_it_assets WHERE tenant_id = :tid"), {"tid": tid})}
    out = {}
    for cid, code, name, aid in db.execute(text(
            "SELECT id, code, name, ava_asset_id FROM grc_hd_ci WHERE tenant_id = :tid "
            "AND (ava_asset_id IS NOT NULL OR code LIKE 'AVA-SW-%')"), {"tid": tid}):
        m = _SW.match(code or "")
        owner = aid if aid is not None else (int(m.group(1)) if m else None)
        if owner is not None and owner not in live:
            out[cid] = name
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tenant", required=True)
    ap.add_argument("--host", action="append", default=[], help="a deleted PC's name (repeatable)")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    db = sessionmaker(bind=create_engine(tenant_db_url(a.tenant)))()
    try:
        tid = db.execute(text("SELECT id FROM grc_tenants ORDER BY id LIMIT 1")).scalar()
        hosts = [h.lower() for h in a.host]
        p = {"tid": tid, "hosts": hosts}
        vids = [i for (i,) in db.execute(text(_ORPHANS), p)] if hosts else []
        p["vids"] = vids
        cols = P._columns(db)
        auto = P._ids(db, P._AUTO_TICKETS, p, {"grc_hd_ticket", "grc_vuln_ticket_links", "grc_integration_connections"},
                      P._tables(cols)) if vids else []
        cis = _gone_cis(db, tid)
        on_ci = [i for (i,) in db.execute(text(
            "SELECT id FROM grc_hd_ticket WHERE tenant_id = :tid AND (ci_id = ANY(:c) OR id IN ("
            "SELECT ticket_id FROM grc_hd_ticket_ci WHERE tenant_id = :tid AND ci_id = ANY(:c)))"),
            {"tid": tid, "c": list(cis)})] if cis else []
        print(f"tenant {a.tenant}: {len(vids)} orphan findings of {a.host}; {len(auto)} auto tickets to cancel; "
              f"{len(cis)} Help Desk CMDB items of deleted assets; {len(on_ci)} tickets on them (kept, unlinked)")
        if not a.apply:
            print("dry run: nothing changed (add --apply)")
            return 0
        if auto:
            P._close_tickets(db, SimpleNamespace(tenant_id=tid, id=0, name=", ".join(a.host)), auto, auto)
            db.flush()
        if on_ci:
            from grc.models import HDConfigurationItem, HDTicket, HDTicketComment
            for t in db.query(HDTicket).filter(HDTicket.id.in_(on_ci)).all():
                ci = db.get(HDConfigurationItem, t.ci_id) if t.ci_id else None
                what = html.escape(ci.name if ci else "the asset")
                db.add(HDTicketComment(tenant_id=tid, reference_ticket_id=t.id, commented_by="CAIVA",
                                       content=f"<p>Asset <strong>{what}</strong> was deleted from the IT asset inventory.</p>"))
            db.flush()
        db.info["basis_stale"] = True
        n_v = P._delete(db, cols, "grc_vulnerabilities", "tenant_id = :tid AND id = ANY(:vids)", p) if vids else 0
        n_c = P._delete(db, cols, "grc_hd_ci", "tenant_id = :tid AND id = ANY(:cis)", {"tid": tid, "cis": list(cis)}) if cis else 0
        db.commit()
        print(f"done: deleted {n_v} findings and {n_c} CMDB items")
        return 0
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
