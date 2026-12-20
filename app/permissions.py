"""Role-based permissions, enforced by the backend.

Roles and permissions are intentionally defined in one place so the UI and the
API cannot drift apart. A browser hiding a button is never the control; every
endpoint that writes data depends on one of the ``require(...)`` checks below.
"""

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from .db import SessionLocal
from .models import Admin

# --- Permission keys -------------------------------------------------------
P = {
    "registrations_view": "registrations.view",
    "registrations_edit": "registrations.edit",
    "registrations_decide": "registrations.decide",
    "payments_view": "payments.view",
    "payments_verify": "payments.verify",
    "payments_refund": "payments.refund",
    "payments_configure": "payments.configure",
    "seats_manage": "seats.manage",
    "departments_manage": "departments.manage",
    "content_edit": "content.edit",
    "settings_edit": "settings.edit",
    "notifications_manage": "notifications.manage",
    "reports_view": "reports.view",
    "audit_view": "audit.view",
    "admins_manage": "admins.manage",
    "backup_manage": "backup.manage",
}

ROLES = ("super_admin", "admin", "payment_manager", "registration_manager", "viewer")

_MATRIX = {
    "super_admin": {"*"},
    "admin": {
        "registrations.view", "registrations.edit", "registrations.decide",
        "payments.view", "payments.verify", "payments.refund", "payments.configure",
        "seats.manage", "departments.manage", "content.edit", "settings.edit",
        "notifications.manage", "reports.view", "audit.view", "backup.manage",
    },
    "payment_manager": {
        "registrations.view", "payments.view", "payments.verify", "payments.refund",
        "payments.configure", "reports.view",
    },
    "registration_manager": {
        "registrations.view", "registrations.edit", "registrations.decide",
        "seats.manage", "departments.manage", "reports.view",
    },
    "viewer": {
        "registrations.view", "payments.view", "reports.view",
    },
}


def permissions_for(role: str) -> set[str]:
    granted = _MATRIX.get(role or "", set())
    if "*" in granted:
        return set(P.values())
    return set(granted)


def has_permission(role: str, permission: str) -> bool:
    return permission in permissions_for(role)


def role_summary() -> dict:
    return {role: sorted(permissions_for(role)) for role in ROLES}


# --- Dependencies ----------------------------------------------------------

def _session() -> Session:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def current_admin(request: Request, db: Session = Depends(_session)) -> Admin:
    """Signed-in, enabled administrator. Disabled accounts lose access immediately."""
    admin_id = request.session.get("admin_id")
    if not admin_id:
        raise HTTPException(401, "Admin sign-in required")
    user = db.get(Admin, admin_id)
    if not user:
        request.session.clear()
        raise HTTPException(401, "Session expired")
    if not getattr(user, "active", True):
        request.session.clear()
        raise HTTPException(403, "This account has been disabled")
    return user


def require(*permissions: str):
    """Dependency factory: the signed-in admin must hold every listed permission."""
    wanted = tuple(permissions)

    def dependency(user: Admin = Depends(current_admin)) -> Admin:
        granted = permissions_for(user.role)
        missing = [p for p in wanted if p not in granted]
        if missing:
            raise HTTPException(403, f"Your role ({user.role}) cannot perform this action")
        return user

    return dependency
