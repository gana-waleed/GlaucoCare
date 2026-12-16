"""Health check and the audit log."""
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import API_VERSION
from app.core.security import require_roles
from app.db.session import get_db
from app.models import AuditLog, User, utcnow
from app.schemas import AuditAction, AuditLogPage, Health

router = APIRouter()


@router.get("/health", response_model=Health, tags=["System"])
def health():
    return {"status": "ok", "api_version": API_VERSION, "time": utcnow()}


@router.get("/audit-logs", response_model=AuditLogPage, tags=["Audit"])
def list_audit_logs(
    patient_id: uuid.UUID | None = None, actor_id: uuid.UUID | None = None, action: AuditAction | None = None,
    from_: datetime | None = Query(None, alias="from"), to: datetime | None = None,
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
    user: User = Depends(require_roles("admin")), db: Session = Depends(get_db),
):
    """Read-only, and limited to the admin's own organisation."""
    where = [AuditLog.organisation_id == user.organisation_id]
    if patient_id:
        where.append(AuditLog.patient_id == str(patient_id))
    if actor_id:
        where.append(AuditLog.actor_id == str(actor_id))
    if action:
        where.append(AuditLog.action == action)
    if from_:
        where.append(AuditLog.occurred_at >= from_)
    if to:
        where.append(AuditLog.occurred_at <= to)
    total = db.scalar(select(func.count()).select_from(AuditLog).where(*where))
    rows = db.scalars(select(AuditLog).where(*where).order_by(AuditLog.occurred_at.desc(), AuditLog.id)
                      .offset((page - 1) * page_size).limit(page_size)).all()
    return {"items": rows, "page": page, "page_size": page_size, "total": total}
