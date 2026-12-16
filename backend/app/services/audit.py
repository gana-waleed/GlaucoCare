"""Write audit entries. Each entry is added to the caller's transaction, so an
action and its audit line are saved together or not at all."""
import threading
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.models import AuditLog, User, utcnow

_lock = threading.Lock()
_last: datetime | None = None


def next_instant() -> datetime:
    """The time of an entry. Two entries written by this process never share one, so the log keeps
    the order things happened in even when the clock has not moved between them (it ticks coarsely
    on Windows). Two processes, such as the API and a separate worker, can still write in the same
    microsecond; those two entries then come back in a fixed but arbitrary order."""
    global _last
    with _lock:
        now = utcnow()
        if _last is not None and now <= _last:
            now = _last + timedelta(microseconds=1)
        _last = now
        return now


def record(db: Session, actor: User | None, action: str, resource_type: str, resource_id: str | None = None,
           patient_id: str | None = None, details: dict | None = None, organisation_id: str | None = None) -> None:
    db.add(AuditLog(
        occurred_at=next_instant(),
        organisation_id=organisation_id or (actor.organisation_id if actor else None),
        actor_id=actor.id if actor else None,
        actor_name=actor.full_name if actor else None,
        actor_role=actor.role if actor else None,
        action=action, resource_type=resource_type, resource_id=resource_id,
        patient_id=patient_id, details=details or {},
    ))
