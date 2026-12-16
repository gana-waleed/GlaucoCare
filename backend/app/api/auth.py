"""Sign up, sign in, refresh and sign out."""
from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.users import user_out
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
    sha256,
    use_refresh_token,
    verify_password,
)
from app.db.session import get_db
from app.models import RefreshToken, User, utcnow
from app.schemas import LoginRequest, RefreshRequest, RegisterRequest, TokenPair
from app.services import audit

router = APIRouter(prefix="/auth", tags=["Auth"])


def token_pair(db: Session, user: User, settings: Settings) -> dict:
    refresh = issue_refresh_token(db, user, settings)
    db.commit()
    return {"access_token": make_access_token(user, settings), "refresh_token": refresh,
            "token_type": "bearer", "expires_in": settings.access_ttl_seconds, "user": user_out(db, user)}


@router.post("/register", response_model=TokenPair, status_code=201)
def register(request: Request, body: RegisterRequest, db: Session = Depends(get_db),
             settings: Settings = Depends(get_settings), limiter: AttemptLimiter = Depends(get_limiter)):
    """Self-registration always creates a patient. Staff accounts come from POST /users."""
    # Accounts are free to make, so the number one address can make is capped.
    limiter.attempt(f"register:{client_ip(request)}", settings.max_registrations_per_ip)
    user = User(email=body.email.lower(), password_hash=hash_password(body.password),
                full_name=body.full_name, phone=body.phone, role="patient")
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise ApiError(409, "email_taken", "An account with this email already exists.")
    return token_pair(db, user, settings)


@router.post("/login", response_model=TokenPair)
def login(request: Request, body: LoginRequest, db: Session = Depends(get_db),
          settings: Settings = Depends(get_settings), limiter: AttemptLimiter = Depends(get_limiter)):
    email = body.email.lower()
    # Two counters. Per email and address: stops one guesser after a few tries without letting
    # them lock the real owner out from elsewhere. Per email overall: caps a guesser who
    # keeps changing address.
    per_address, per_email = f"login:{email}:{client_ip(request)}", f"login:{email}"
    limiter.attempt(per_address, settings.max_failures)
    limiter.attempt(per_email, settings.max_failures_per_email)
    user = db.scalar(select(User).where(User.email == email))
    if not verify_password(body.password, user.password_hash if user else None):
        # The same answer for an unknown email and a wrong password, so emails cannot be probed.
        audit.record(db, user, "auth.login_failed", "user", user.id if user else None)
        db.commit()
        raise ApiError(401, "invalid_credentials", "Email or password is wrong.")
    limiter.reset(per_address, per_email)
    audit.record(db, user, "auth.login", "user", user.id)
    return token_pair(db, user, settings)


@router.post("/refresh", response_model=TokenPair)
def refresh(body: RefreshRequest, db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    user = use_refresh_token(db, body.refresh_token)
    return token_pair(db, user, settings)


@router.post("/logout", status_code=204)
def logout(body: RefreshRequest, user: User = Depends(current_user), db: Session = Depends(get_db)):
    row = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == sha256(body.refresh_token),
                                               RefreshToken.user_id == user.id))
    if row is not None and row.revoked_at is None:
        row.revoked_at = utcnow()
        db.commit()
    return Response(status_code=204)
