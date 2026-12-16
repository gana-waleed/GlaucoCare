"""Passwords, tokens, the signed-in user, role checks and the attempt limiter."""
import hashlib
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import ApiError
from app.db.session import get_db
from app.models import RefreshToken, User, utcnow

_hasher = PasswordHasher()                       # Argon2id with the library's recommended costs
_DUMMY_HASH = _hasher.hash("not a real password")
_bearer = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    """With no hash (unknown email) a dummy hash is still checked, so the reply takes about as long."""
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerificationError, InvalidHashError):
        return False


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


# ---------- things taken from the running app or the request ----------
def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def client_ip(request: Request) -> str:
    """The caller's address as the server sees it. Behind a reverse proxy this is the proxy
    unless the server is started with forwarded headers enabled (uvicorn --proxy-headers)."""
    return request.client.host if request.client else "unknown"


# ---------- access tokens ----------
def make_access_token(user: User, settings: Settings) -> str:
    now = int(time.time())
    claims = {"sub": user.id, "role": user.role, "typ": "access", "iat": now, "exp": now + settings.access_ttl_seconds}
    return jwt.encode(claims, settings.jwt_secret, algorithm="HS256")


def current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> User:
    if credentials is None:
        raise ApiError(401, "unauthorized", "Send the header Authorization: Bearer <access_token>.")
    try:
        claims = jwt.decode(credentials.credentials, settings.jwt_secret, algorithms=["HS256"],
                            options={"require": ["sub", "exp", "typ"]})
    except jwt.ExpiredSignatureError:
        raise ApiError(401, "token_expired", "The access token has expired. Call /auth/refresh.")
    except jwt.InvalidTokenError:
        raise ApiError(401, "unauthorized", "The access token is not valid.")
    user = db.get(User, claims["sub"]) if claims.get("typ") == "access" else None
    if user is None:
        raise ApiError(401, "unauthorized", "The access token is not valid.")
    return user


def require_roles(*roles: str):
    """Dependency: the signed-in user, or 403 when their role is not one of `roles`.

    The role is read from the database row, not from the token, so a role
    change takes effect at once. An account that still has the temporary
    password an admin gave it can do nothing here until the password is changed.
    """
    def check(user: User = Depends(current_user)) -> User:
        if user.role not in roles:
            raise ApiError(403, "forbidden", "Your role may not do this.")
        if user.role != "patient" and user.organisation_id is None:
            raise ApiError(403, "forbidden", "This staff account has no organisation.")
        if user.must_change_password:
            raise ApiError(403, "password_change_required", "Change the temporary password first: POST /me/password.")
        return user
    return check


# ---------- refresh tokens ----------
def issue_refresh_token(db: Session, user: User, settings: Settings) -> str:
    token = secrets.token_urlsafe(48)
    db.add(RefreshToken(user_id=user.id, token_hash=sha256(token),
                        expires_at=utcnow() + timedelta(days=settings.refresh_ttl_days)))
    return token


def use_refresh_token(db: Session, token: str) -> User:
    """Return the owner and cancel the token (each one works once).

    The token is spent with a single UPDATE that only succeeds while it is
    still unused, so two requests arriving together cannot both spend it.
    A token that was already used may have been copied, so every refresh
    token of that user is cancelled and they must sign in again.
    """
    digest, now = sha256(token), utcnow()
    spent = db.execute(update(RefreshToken).where(RefreshToken.token_hash == digest, RefreshToken.revoked_at.is_(None),
                                                  RefreshToken.expires_at > now).values(revoked_at=now))
    row = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == digest))
    if spent.rowcount == 1:
        return db.get(User, row.user_id)
    if row is not None and row.revoked_at is not None:
        revoke_all_refresh_tokens(db, row.user_id)
    db.commit()
    raise ApiError(401, "unauthorized", "The refresh token is not valid. Sign in again.")


def revoke_all_refresh_tokens(db: Session, user_id: str) -> None:
    db.execute(update(RefreshToken).where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
               .values(revoked_at=utcnow()))


# ---------- attempt limiter ----------
class AttemptLimiter:
    """Allows a key a fixed number of attempts inside a time window.

    An attempt is counted when it starts, under a lock, not when it fails. So
    many requests sent at the same moment cannot all slip past the count while
    the slow password check is still running. A success clears the key.

    Kept in memory, so it covers one server process. Run several processes and
    this must move to the database or to Redis.
    """
    def __init__(self, window_seconds: int):
        self.window = window_seconds
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def attempt(self, key: str, max_attempts: int) -> None:
        now = time.monotonic()
        with self._lock:
            hits = self._hits[key]
            while hits and hits[0] <= now - self.window:
                hits.popleft()
            if len(hits) >= max_attempts:
                wait = max(1, int(hits[0] + self.window - now) + 1)
                raise ApiError(429, "rate_limited", "Too many attempts. Try again later.",
                               headers={"Retry-After": str(wait)})
            hits.append(now)

    def reset(self, *keys: str) -> None:
        with self._lock:
            for key in keys:
                self._hits.pop(key, None)


def get_limiter(request: Request) -> AttemptLimiter:
    return request.app.state.limiter
