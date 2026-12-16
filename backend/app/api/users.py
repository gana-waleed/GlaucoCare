"""The signed-in user, staff accounts and linking a patient account to a clinic record."""
from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import ApiError
from app.core.security import (
    AttemptLimiter,
    client_ip,
    current_user,
    get_limiter,
    get_settings,
    hash_password,
    issue_refresh_token,
    make_access_token,
    require_roles,
    sha256,
    verify_password,
)
from app.db.session import get_db
from app.models import LinkCode, Organisation, Patient, RefreshToken, User, as_utc, utcnow
from app.schemas import (
    LinkRequest,
    MeUpdate,
    OrganisationOut,
    PasswordChange,
    TokenPair,
    UserCreate,
    UserOut,
    UserPage,
)
from app.services import audit

router = APIRouter(tags=["Users"])


def user_out(db: Session, user: User) -> dict:
    patient_id = None
    if user.role == "patient":
        patient_id = db.scalar(select(Patient.id).where(Patient.user_id == user.id))
    return {"id": user.id, "email": user.email, "full_name": user.full_name, "phone": user.phone,
            "role": user.role, "organisation_id": user.organisation_id, "patient_id": patient_id,
            "must_change_password": user.must_change_password, "created_at": user.created_at}


def normalise_code(code: str) -> str:
    return code.replace("-", "").replace(" ", "").upper()


@router.get("/me", response_model=UserOut)
def get_me(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return user_out(db, user)


@router.patch("/me", response_model=UserOut)
def update_me(body: MeUpdate, user: User = Depends(current_user), db: Session = Depends(get_db)):
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(user, field, value)
    db.commit()
    return user_out(db, user)


@router.post("/me/password", response_model=TokenPair)
def change_password(body: PasswordChange, user: User = Depends(current_user), db: Session = Depends(get_db),
                    settings: Settings = Depends(get_settings), limiter: AttemptLimiter = Depends(get_limiter)):
    """Change the caller's own password. Every other session of the account is signed out
    and a fresh token pair is returned for this one.

    This is how a temporary password set by an admin stops being known to the admin.
    """
    key = f"password:{user.id}"
    limiter.attempt(key, settings.max_failures)
    if not verify_password(body.current_password, user.password_hash):
        raise ApiError(401, "invalid_credentials", "The current password is wrong.")
    if body.new_password == body.current_password:
        raise ApiError(422, "validation_error", "The request is not valid.",
                       [{"field": "new_password", "issue": "must differ from the current password"}])
    limiter.reset(key)
    user.password_hash = hash_password(body.new_password)
    user.must_change_password = False
    # The old refresh tokens are deleted, not marked as used: a device that still holds one is simply
    # signed out. Marking them used would make that device's next refresh look like a stolen token
    # being replayed, and that would sign this session out as well.
    db.execute(delete(RefreshToken).where(RefreshToken.user_id == user.id))
    audit.record(db, user, "auth.password_change", "user", user.id)
    refresh = issue_refresh_token(db, user, settings)
    db.commit()
    return {"access_token": make_access_token(user, settings), "refresh_token": refresh, "token_type": "bearer",
            "expires_in": settings.access_ttl_seconds, "user": user_out(db, user)}


@router.post("/me/link", response_model=UserOut)
def link_me(request: Request, body: LinkRequest, user: User = Depends(require_roles("patient")),
            db: Session = Depends(get_db), settings: Settings = Depends(get_settings),
            limiter: AttemptLimiter = Depends(get_limiter)):
    """Tie this patient account to the clinic record the one-time code was made for."""
    if db.scalar(select(Patient.id).where(Patient.user_id == user.id)):
        raise ApiError(409, "already_linked", "This account is already linked to a clinic record.")
    # Counted per account and per address: a guesser cannot get fresh tries by registering more accounts.
    per_account, per_address = f"link:{user.id}", f"link-address:{client_ip(request)}"
    limiter.attempt(per_account, settings.max_failures)
    limiter.attempt(per_address, settings.max_link_attempts_per_ip)
    row = db.scalar(select(LinkCode).where(LinkCode.code_hash == sha256(normalise_code(body.code))))
    patient = db.get(Patient, row.patient_id) if row else None
    if row is None or row.used_at is not None or as_utc(row.expires_at) <= utcnow() or patient.user_id is not None:
        raise ApiError(400, "invalid_link_code", "The link code is wrong, used or expired.")
    row.used_at = utcnow()
    patient.user_id = user.id
    audit.record(db, user, "patient.update", "patient", patient.id, patient.id,
                 {"linked_account": True}, organisation_id=patient.organisation_id)
    db.commit()
    limiter.reset(per_account)
    return user_out(db, user)


@router.get("/organisation", response_model=OrganisationOut)
def get_organisation(user: User = Depends(require_roles("doctor", "admin")), db: Session = Depends(get_db)):
    return db.get(Organisation, user.organisation_id)


@router.get("/users", response_model=UserPage)
def list_users(page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
               user: User = Depends(require_roles("admin")), db: Session = Depends(get_db)):
    where = User.organisation_id == user.organisation_id
    total = db.scalar(select(func.count()).select_from(User).where(where))
    rows = db.scalars(select(User).where(where).order_by(User.created_at, User.id)
                      .offset((page - 1) * page_size).limit(page_size)).all()
    return {"items": [user_out(db, u) for u in rows], "page": page, "page_size": page_size, "total": total}


@router.post("/users", response_model=UserOut, status_code=201)
def create_user(body: UserCreate, user: User = Depends(require_roles("admin")), db: Session = Depends(get_db)):
    """An admin can create staff only inside their own organisation.

    The password the admin sets is temporary: the new account can sign in but can do
    nothing until its owner has replaced it with POST /me/password.
    """
    new = User(email=body.email.lower(), password_hash=hash_password(body.temporary_password),
               full_name=body.full_name, role=body.role, organisation_id=user.organisation_id,
               must_change_password=True)
    db.add(new)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise ApiError(409, "email_taken", "An account with this email already exists.")
    audit.record(db, user, "user.create", "user", new.id, details={"role": new.role})
    db.commit()
    return user_out(db, new)
