"""Is the patient's consent for AI screening in force right now?

Consent rows are only ever added; the newest one decides. This is asked at
upload, when a new analysis is requested, and again by the worker just before
the model runs, so a withdrawal also stops a job that was already queued.
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Consent


def has_active_consent(db: Session, patient_id: str) -> bool:
    newest = db.scalar(select(Consent.granted).where(Consent.patient_id == patient_id, Consent.type == "ai_screening")
                       .order_by(Consent.recorded_at.desc(), Consent.id.desc()).limit(1))
    return bool(newest)
