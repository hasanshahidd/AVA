"""API candidates from data CAIVA already has: inventory / EASM / discovery hosts whose name looks like an API
(api., gateway., openapi, graphql, /v1 ...) and web assets, that have no API in the catalogue yet. Nothing is
scanned: the list offers a one-click probe, which is the catalogue's existing spec probe on that asset."""
from __future__ import annotations

import re

from sqlalchemy import func
from sqlalchemy.orm import Session

from grc.models import ITAsset

from .. import service
from ..classify import words

_API_WORDS = {"api", "apis", "gateway", "apigw", "gw", "apim", "openapi", "swagger", "graphql", "gql", "rest",
              "mapi", "esb", "bff", "middleware", "ws", "soap", "services", "developer", "developers", "sandbox",
              "openbanking", "partner", "partners", "b2b"}
_VERSION = re.compile(r"(?:^|[./\-_])v\d{1,2}(?:$|[./\-_])", re.I)
MAX_CANDIDATES = 500


def _why(text: str) -> str | None:
    t = (text or "").lower()
    hit = sorted(set(words(t)) & _API_WORDS)
    if hit:
        return f"'{hit[0]}' in {text}"
    if _VERSION.search(t):
        return f"version marker in {text}"
    return None


def list_candidates(db: Session, tid: int) -> list:
    api_hosts = {(a.host_name or "").lower() for a in
                 db.query(ITAsset.host_name).filter(ITAsset.tenant_id == tid, ITAsset.asset_type == "api")}
    q = (db.query(ITAsset).filter(ITAsset.tenant_id == tid, ITAsset.asset_type != "api",
                                  func.coalesce(ITAsset.status, "active") != "decommissioned")
         .order_by(ITAsset.id))
    out = []
    for a in q.yield_per(500):
        host = (a.host_name or a.fqdn or a.ip_address or "").lower()
        if not host or host in api_hosts:
            continue
        names = [n for n in (a.host_name, a.fqdn, a.name, *(a.dns_aliases or [])) if n]
        reason = next((r for r in map(_why, names) if r), None)
        if reason is None and (a.asset_type or "").lower() in service._WEB_TYPES:
            reason = f"web asset ({a.asset_type})"
        if reason is None:
            continue
        out.append({"asset_id": a.id, "name": a.name, "host": host, "asset_type": a.asset_type,
                    "origin_source": a.origin_source, "internet_facing": bool(a.internet_facing), "reason": reason})
        if len(out) >= MAX_CANDIDATES:
            break
    return out
