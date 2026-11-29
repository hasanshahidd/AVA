"""Approval endpoints let a NAMED approver act even without the general portal permission.

A catalogue request's stage can name a line manager from the directory, or a fallback
approver, who holds no Help Desk role at all. Telling them "Permission denied" on the very
approval they were asked to sign leaves the request stuck. So My Approvals and the portal
vote accept either:

* the usual permission (helpdesk:requests:*), with the existing per-approval filters; or
* no permission, in which case the caller sees and votes ONLY on pending approvals whose
  active stage names them (approvals.stage_approver_emails, the same list notify asks).

General ticket access is never widened: the agent queue and ticket detail keep their gates.
"""
from __future__ import annotations

from typing import Optional

from fastapi import Cookie, Depends, Header, HTTPException, Request, status
from sqlalchemy.orm import Session

from ...models import get_db
from ...routers.auth_router import require_tenant_permission


def permission_or_named(perm: str):
    """Dependency: True when the caller holds `perm`, False when they don't (the endpoint
    must then limit itself to approvals naming them). 401 (not signed in) still raises."""
    check = require_tenant_permission(perm)

    def dep(request: Request,
            token: Optional[str] = Cookie(None, alias="grc_auth_token"),
            authorization: Optional[str] = Header(None, alias="Authorization"),
            db: Session = Depends(get_db)) -> bool:
        try:
            return check(request=request, token=token, authorization=authorization, db=db)
        except HTTPException as exc:
            if exc.status_code == status.HTTP_401_UNAUTHORIZED:
                raise
            return False  # deactivated users are still refused by current_user_email (require_auth)

    return dep


def is_named(db: Session, tid: int, ap, email: Optional[str]) -> bool:
    """Is `email` one of the people the approval's active stage is waiting on?"""
    from . import approvals  # lazy: approvals pulls in notify
    return ap is not None and ap.state == "pending" and \
        (email or "").strip().lower() in approvals.stage_approver_emails(db, tid, ap)
