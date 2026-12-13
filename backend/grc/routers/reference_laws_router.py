"""Reference Laws router.

Exposes a small catalogue of authoritative legal/regulatory reference texts
(e.g. the KSA Personal Data Protection Law) so users can list the available
reference laws and preview the full law text.

The law texts are pre-extracted (from their source PDFs) and stored as JSON
under ``grc/seed_data/reference_laws/``. No runtime PDF parsing is needed;
the router only reads the on-disk JSON, so there is no new runtime
dependency. Drop a new ``*.json`` file in that folder and it appears as an
option automatically.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException

from ..models import GRCUser
from .auth_router import require_auth

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/governance/reference-laws", tags=["Reference Laws"])



# ─── Catalogue discovery ─────────────────────────────────────────────────────

def _laws_dir() -> Path:
    """Location of the pre-extracted reference-law JSON files.

    This file lives at ``grc/routers/reference_laws_router.py`` so the seed
    folder is ``grc/seed_data/reference_laws`` (two parents up, then down).
    """
    return Path(__file__).resolve().parent.parent / "seed_data" / "reference_laws"


def _build_catalog() -> List[Dict[str, Any]]:
    """Load every reference-law JSON into memory."""
    directory = _laws_dir()
    if not directory.is_dir():
        logger.warning("Reference laws directory not found at %s", directory)
        return []

    laws: List[Dict[str, Any]] = []
    for path in sorted(directory.glob("*.json")):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:  # noqa: BLE001 — a malformed file must not 500 the list
            logger.exception("Failed to load reference law %s", path.name)
            continue
        # Stable id: explicit `id` field, else the filename stem.
        law_id = str(data.get("id") or path.stem).strip()
        meta = data.get("metadata") or {}
        content = data.get("content") or ""
        if not law_id or not content.strip():
            continue
        laws.append({"id": law_id, "metadata": meta, "content": content})
    return laws


_CATALOG_CACHE: Optional[List[Dict[str, Any]]] = None


def _get_catalog() -> List[Dict[str, Any]]:
    global _CATALOG_CACHE
    if _CATALOG_CACHE is None:
        _CATALOG_CACHE = _build_catalog()
    return _CATALOG_CACHE


def _find_law(law_id: str) -> Optional[Dict[str, Any]]:
    for law in _get_catalog():
        if law["id"] == law_id:
            return law
    return None


def _summary(law: Dict[str, Any]) -> Dict[str, Any]:
    """Public, content-free metadata for the list endpoint."""
    meta = law.get("metadata") or {}
    content = law.get("content") or ""
    return {
        "id": law["id"],
        "name": meta.get("name") or law["id"],
        "short_name": meta.get("short_name"),
        "jurisdiction": meta.get("jurisdiction"),
        "authority": meta.get("authority"),
        "category": meta.get("category") or "Reference Law",
        "description": meta.get("description"),
        "version": meta.get("version"),
        "doc_type_hint": meta.get("doc_type_hint") or "policy",
        "tags": meta.get("tags") or [],
        "article_count": meta.get("article_count"),
        "word_count": meta.get("word_count") or len(content.split()),
    }


# ─── Endpoints ───────────────────────────────────────────────────────────────

@router.get("")
def list_reference_laws(user: GRCUser = Depends(require_auth)):
    """Return metadata for every available reference law."""
    catalog = _get_catalog()
    laws = [_summary(law) for law in catalog]
    return {"total": len(laws), "laws": laws}


@router.get("/{law_id}/content")
def get_reference_law_content(law_id: str, user: GRCUser = Depends(require_auth)):
    """Return the full text of a reference law for preview."""
    law = _find_law(law_id)
    if not law:
        raise HTTPException(status_code=404, detail="Reference law not found")
    summary = _summary(law)
    return {**summary, "content": law["content"]}
