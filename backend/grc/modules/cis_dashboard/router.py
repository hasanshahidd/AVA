"""All CIS dashboard routes under /compliance-plugins, with the same asset-view permission as the CIS pages."""
from fastapi import APIRouter, Depends

from grc.routers.auth_router import require_tenant_permission

from . import asset, estate, estate_assets

router = APIRouter(prefix="/compliance-plugins", tags=["CIS Dashboard"],
                   dependencies=[Depends(require_tenant_permission("assets:asset_inventory:view"))])
for _r in (estate.router, estate_assets.router, asset.router):
    router.include_router(_r)
