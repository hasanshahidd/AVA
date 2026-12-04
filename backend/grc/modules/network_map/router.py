"""Network map API: the inventory drawn as a network diagram (read-only)."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from grc.models import GRCUser, get_db
from grc.routers.auth_router import get_user_tenants, require_auth, require_tenant_permission

from . import service

router = APIRouter(prefix="/network-map", tags=["Network map"],
                   dependencies=[Depends(require_tenant_permission("assets:asset_inventory:view"))])


@router.get("")
def network_map(db: Session = Depends(get_db), current_user: GRCUser = Depends(require_auth)):
    return service.build(db, get_user_tenants(current_user, db))
