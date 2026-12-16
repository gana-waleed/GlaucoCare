"""Patients of an organisation, their consent records and their link codes.

Every query is filtered by the caller's organisation. A record of another
organisation answers 404, the same as a record that does not exist.
"""
import secrets
import uuid
from datetime import timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import ApiError, not_found
from app.core.security import get_settings, require_roles, sha256
from app.db.session import get_db
from app.models import Consent, LinkCode, Patient, Scan, User, utcnow
from app.schemas import (
    ConsentCreate,
    ConsentList,
    ConsentOut,
    LinkCodeOut,
    PatientCreate,
    PatientOut,
    PatientPage,
    PatientUpdate,
)
from app.services import audit
from app.services.consent import has_active_consent

router = APIRouter(prefix="/patients")
staff = require_roles("doctor", "admin")
RISK_KEYS = ("family_history_glaucoma", "diabetes", "hypertension", "high_myopia")
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"      # no 0/O, 1/I/L: easy to read aloud


def get_patient(db: Session, user: User, patient_id: uuid.UUID) -> Patient:
    patient = db.get(Patient, str(patient_id))
    if patient is None or patient.organisation_id != user.organisation_id:
        raise not_found()
    return patient


def patient_out(db: Session, p: Patient) -> dict:
    return {
        "id": p.id, "organisation_id": p.organisation_id, "user_id": p.user_id, "full_name": p.full_name,
        "date_of_birth": p.date_of_birth, "sex": p.sex, "phone": p.phone, "email": p.email,
        "medical_record_number": p.medical_record_number,
        "risk_factors": {k: (p.risk_factors or {}).get(k) for k in RISK_KEYS},
        "has_active_consent": has_active_consent(db, p.id),
        "last_scan_at": db.scalar(select(func.max(Scan.captured_at)).where(Scan.patient_id == p.id)),
        "created_at": p.created_at, "updated_at": p.updated_at,
    }


@router.get("", response_model=PatientPage, tags=["Patients"])
def list_patients(search: str | None = Query(None, max_length=100), page: int = Query(1, ge=1),
                  page_size: int = Query(20, ge=1, le=100), user: User = Depends(staff), db: Session = Depends(get_db)):
    where = [Patient.organisation_id == user.organisation_id]
    if search and search.strip():
        # autoescape: a % or _ typed by the user is matched literally, not as a wildcard
        s = search.strip()
        where.append(or_(Patient.full_name.istartswith(s, autoescape=True),
                         Patient.phone.startswith(s, autoescape=True),
                         Patient.medical_record_number.istartswith(s, autoescape=True)))
    total = db.scalar(select(func.count()).select_from(Patient).where(*where))
    rows = db.scalars(select(Patient).where(*where).order_by(Patient.updated_at.desc(), Patient.id)
                      .offset((page - 1) * page_size).limit(page_size)).all()
    audit.record(db, user, "patient.read", "patient", details={"list": True, "returned": len(rows)})
    db.commit()
    return {"items": [patient_out(db, p) for p in rows], "page": page, "page_size": page_size, "total": total}


@router.post("", response_model=PatientOut, status_code=201, tags=["Patients"])
def create_patient(body: PatientCreate, user: User = Depends(staff), db: Session = Depends(get_db)):
    data = body.model_dump()
    data["email"] = data["email"].lower() if data["email"] else None
    patient = Patient(organisation_id=user.organisation_id, **data)
    db.add(patient)
    db.flush()
    audit.record(db, user, "patient.create", "patient", patient.id, patient.id)
    db.commit()
    return patient_out(db, patient)


@router.get("/{patient_id}", response_model=PatientOut, tags=["Patients"])
def read_patient(patient_id: uuid.UUID, user: User = Depends(staff), db: Session = Depends(get_db)):
    patient = get_patient(db, user, patient_id)
    audit.record(db, user, "patient.read", "patient", patient.id, patient.id)
    db.commit()
    return patient_out(db, patient)


@router.patch("/{patient_id}", response_model=PatientOut, tags=["Patients"])
def update_patient(patient_id: uuid.UUID, body: PatientUpdate, user: User = Depends(staff),
                   db: Session = Depends(get_db)):
    patient = get_patient(db, user, patient_id)
    changes = body.model_dump(exclude_unset=True)
    if "risk_factors" in changes:
        # Only the risk factors that were sent are changed; the others keep their value.
        sent = body.risk_factors.model_dump(exclude_unset=True)
        changes["risk_factors"] = {**(patient.risk_factors or {}), **sent}
    if changes.get("email"):
        changes["email"] = changes["email"].lower()
    for field, value in changes.items():
        setattr(patient, field, value)
    patient.updated_at = utcnow()
    audit.record(db, user, "patient.update", "patient", patient.id, patient.id, {"fields": sorted(changes)})
    db.commit()
    return patient_out(db, patient)


@router.post("/{patient_id}/link-code", response_model=LinkCodeOut, status_code=201, tags=["Patients"])
def create_link_code(patient_id: uuid.UUID, user: User = Depends(staff), db: Session = Depends(get_db),
                     settings: Settings = Depends(get_settings)):
    patient = get_patient(db, user, patient_id)
    if patient.user_id is not None:
        raise ApiError(409, "already_linked", "This record is already linked to an account.")
    now = utcnow()
    db.execute(update(LinkCode).where(LinkCode.patient_id == patient.id, LinkCode.used_at.is_(None))
               .values(used_at=now))      # a new code cancels the previous unused one
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    row = LinkCode(patient_id=patient.id, code_hash=sha256(code), created_by=user.id,
                   expires_at=now + timedelta(hours=settings.link_code_ttl_hours))
    db.add(row)
    audit.record(db, user, "patient.update", "patient", patient.id, patient.id, {"link_code_created": True})
    db.commit()
    return {"code": f"{code[:4]}-{code[4:]}", "expires_at": row.expires_at}


@router.get("/{patient_id}/consents", response_model=ConsentList, tags=["Consent"])
def list_consents(patient_id: uuid.UUID, user: User = Depends(staff), db: Session = Depends(get_db)):
    patient = get_patient(db, user, patient_id)
    rows = db.scalars(select(Consent).where(Consent.patient_id == patient.id)
                      .order_by(Consent.recorded_at.desc(), Consent.id.desc())).all()
    return {"items": rows}


@router.post("/{patient_id}/consents", response_model=ConsentOut, status_code=201, tags=["Consent"])
def record_consent(patient_id: uuid.UUID, body: ConsentCreate, user: User = Depends(staff),
                   db: Session = Depends(get_db)):
    """Consent rows are never edited or deleted. Withdrawing is a new row with granted=false."""
    patient = get_patient(db, user, patient_id)
    row = Consent(patient_id=patient.id, recorded_by=user.id, **body.model_dump())
    db.add(row)
    db.flush()
    audit.record(db, user, "consent.record", "consent", row.id, patient.id,
                 {"granted": row.granted, "method": row.method})
    db.commit()
    return row
