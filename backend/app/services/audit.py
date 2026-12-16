"""Write audit entries. Each entry is added to the caller's transaction, so an
action and its audit line are saved together or not at all."""
from sqlalchemy.orm import Session

from app.models import AuditLog, User


def record(db: Session, actor: User | None, action: str, resource_type: str, resource_id: str | None = None,
           patient_id: str | None = None, details: dict | None = None, organisation_id: str | None = None) -> None:
    db.add(AuditLog(
        organisation_id=organisation_id or (actor.organisation_id if actor else None),
        actor_id=actor.id if actor else None,
        actor_name=actor.full_name if actor else None,
        actor_role=actor.role if actor else None,
        action=action, resource_type=resource_type, resource_id=resource_id,
        patient_id=patient_id, details=details or {},
    ))
