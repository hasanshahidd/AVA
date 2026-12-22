"""Developer portal / partner documentation URL: GET the given URL (same guards as the web front-end source);
if it is a spec, add it like an upload; if it is a page, follow its OpenAPI / Swagger / Postman links on the
same origin (GET, at most MAX_LINKS) and add each spec found. Links to other hosts are listed, not fetched."""
from __future__ import annotations

import re
from functools import partial
from urllib.parse import urljoin

from sqlalchemy.orm import Session

from grc.modules.pentest import api_scan_tools as tools

from .. import service
from ..spec_parser import SpecError, parse_spec
from .extract import origin
from .upsert import upsert_found_api
from .web_frontend import check_target

MAX_LINKS = 10
_LINK = re.compile(r"""(?:href|src|data-url|url)\s*[=:]\s*["']([^"'<>\s]+)["']""", re.I)
_SPECISH = re.compile(r"(openapi|swagger|api-docs|postman|\.ya?ml(\?|$)|\.json(\?|$))", re.I)


def _add_spec(db: Session, tid: int, text: str, url: str, base_url: str | None, user) -> dict:
    try:
        a = service.create_api(db, tid, text=text, filename=url.rsplit("/", 1)[-1][:255], base_url=base_url,
                               source_url=url, user=user)
        created = True
    except service.CatalogueError as e:
        db.rollback()
        # already catalogued with a spec: keep it, just record that the portal lists it too
        parsed = parse_spec(text, url)
        base = base_url or (parsed["base_urls"][0] if parsed["base_urls"] else "")
        a = service.find_api_by_base_url(db, tid, base) if base else None
        if a is None:
            return {"spec_url": url, "skipped": str(e)}
        created = False
    upsert_found_api(db, tid, base_url=a.platform_properties["base_url"], source="portal",
                     label="Developer portal", detail={"spec_url": url[:500]}, user=user)
    db.commit()
    return {"spec_url": url, "api_asset_id": a.id, "name": a.name, "created": created}


def read_portal(db: Session, tid: int, url: str, base_url: str | None = None, fetch=None, user=None) -> dict:
    page, pin = check_target(db, tid, url)
    fetch = fetch or partial(service._fetch, pin=pin)     # links on another origin are never fetched
    text = fetch(page)
    if not text:
        raise service.CatalogueError(f"{page} did not answer 200 to a GET (a redirect is not followed).")
    try:
        parse_spec(text, page)
        return {"specs": [_add_spec(db, tid, text, page, base_url, user)], "not_fetched": []}
    except SpecError:
        pass
    specs, not_fetched, links = [], [], []
    for m in _LINK.finditer(text):
        link = urljoin(page, m.group(1))
        if _SPECISH.search(link) and link not in links:
            links.append(link)
    for link in links:
        ok, why = tools.allowed("GET", link, page, test_environment=False)
        reason = (f"more than {MAX_LINKS} links" if len(specs) >= MAX_LINKS else why if not ok
                  else "another origin" if origin(link) != origin(page) else None)
        if reason:
            not_fetched.append({"url": link[:300], "reason": reason})
            continue
        body = fetch(link)
        if not body:
            specs.append({"spec_url": link, "skipped": "no answer 200"})
            continue
        try:
            parse_spec(body, link)
        except SpecError as e:
            specs.append({"spec_url": link, "skipped": str(e)})
            continue
        specs.append(_add_spec(db, tid, body, link, base_url, user))
    if not links:
        raise service.CatalogueError("The page is not a spec and links to no OpenAPI, Swagger or Postman file.")
    return {"specs": specs, "not_fetched": not_fetched[:100]}
