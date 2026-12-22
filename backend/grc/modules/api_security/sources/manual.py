"""Manual entry: the "Add API" form and a CSV of the same columns. Domain, channel and exposure typed by a
person are that API's manual classification (kept across every later sync)."""
from __future__ import annotations

import csv
import io

from sqlalchemy.orm import Session

from .. import classify, service
from .upsert import upsert_found_api

COLUMNS = ("name", "base_url", "domain", "channel", "owner", "exposure", "auth_type", "notes")
MAX_CSV_BYTES = 2 * 1024 * 1024
MAX_CSV_ROWS = 2000


def add_manual(db: Session, tid: int, row: dict, user=None):
    """One API from the form / a CSV row. Raises CatalogueError / ValueError (shown to the user)."""
    row = {k: (str(row.get(k) or "").strip() or None) for k in COLUMNS}
    if not row["base_url"]:
        raise service.CatalogueError("The base URL is required.")
    channels = [c.strip() for c in (row["channel"] or "").replace(";", ",").split(",") if c.strip()]
    choice = {"domain": row["domain"], "channels": channels or None, "exposure": row["exposure"]}
    lists = classify.public_lists()
    for k, key in (("domain", "domains"), ("channels", "channels"), ("exposure", "exposures")):
        known = {d["key"] for d in lists[key]}
        bad = [v for v in (choice[k] if isinstance(choice[k], list) else [choice[k]]) if v and v not in known]
        if bad:
            raise ValueError(f"Unknown {k} '{bad[0]}'. Use one of: {', '.join(sorted(known))}.")
    a, created = upsert_found_api(db, tid, base_url=row["base_url"], source="manual", label="Manual entry",
                                  name=row["name"], fill={"owner": row["owner"], "auth_type": row["auth_type"],
                                                          "notes": row["notes"]}, user=user)
    if row["name"] and not created and a.name == a.host_name:
        a.name = row["name"][:255]              # a person's name beats the host name another source used
    if any(choice.values()):
        classify.set_manual(db, a, {k: v for k, v in choice.items() if v}, user=user)
    return a, created


def add_csv(db: Session, tid: int, raw: bytes, user=None) -> dict:
    if len(raw) > MAX_CSV_BYTES:
        raise service.CatalogueError("The CSV is larger than 2 MB.")
    rd = csv.DictReader(io.StringIO(raw.decode("utf-8-sig", "replace")))
    cols = {(c or "").strip().lower().replace(" ", "_"): c for c in rd.fieldnames or []}
    if "base_url" not in cols:
        raise service.CatalogueError(f"The CSV needs a base_url column (columns: {', '.join(COLUMNS)}).")
    out = {"added": [], "updated": [], "errors": []}
    for i, r in enumerate(rd, start=2):
        if i - 1 > MAX_CSV_ROWS:
            out["errors"].append({"line": i, "error": f"more than {MAX_CSV_ROWS} rows: the rest was not read"})
            break
        row = {k: r.get(cols[k]) for k in COLUMNS if k in cols}
        try:
            with db.begin_nested():
                a, created = add_manual(db, tid, row, user=user)
        except (service.CatalogueError, ValueError) as e:
            out["errors"].append({"line": i, "error": str(e)})
            continue
        (out["added"] if created else out["updated"]).append({"id": a.id, "name": a.name, "line": i})
    db.commit()
    return out
