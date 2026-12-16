"""Database tables.

IDs are UUID strings and times are stored in UTC, so the same tables work on
SQLite (development and tests) and on PostgreSQL.
"""
import uuid
from datetime import date, datetime, timezone

from sqlalchemy import JSON, Boolean, Date, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def new_id() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(dt: datetime) -> datetime:
    """SQLite returns datetimes without a time zone; they were stored in UTC."""
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class Base(DeclarativeBase):
    pass


ID = String(36)


class Organisation(Base):
    """A clinic or a hospital. Staff and patients belong to exactly one."""
    __tablename__ = "organisations"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(200))
    type: Mapped[str] = mapped_column(String(20))            # clinic | hospital
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class User(Base):
    """Someone who can sign in. Patients have no organisation; staff always have one."""
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)   # stored in lower case
    password_hash: Mapped[str] = mapped_column(String(255))
    full_name: Mapped[str] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(32), default=None)
    role: Mapped[str] = mapped_column(String(20))            # patient | doctor | admin
    # True while the account still has the temporary password an admin gave it.
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    organisation_id: Mapped[str | None] = mapped_column(ForeignKey("organisations.id"), default=None, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RefreshToken(Base):
    """Only the SHA-256 of a refresh token is kept, so a copy of the database cannot be used to sign in."""
    __tablename__ = "refresh_tokens"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Patient(Base):
    """A clinic's record of a patient. user_id is set once the patient links their own account."""
    __tablename__ = "patients"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    organisation_id: Mapped[str] = mapped_column(ForeignKey("organisations.id"), index=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), unique=True, default=None)
    full_name: Mapped[str] = mapped_column(String(200), index=True)
    date_of_birth: Mapped[date] = mapped_column(Date)
    sex: Mapped[str] = mapped_column(String(10))             # male | female
    phone: Mapped[str | None] = mapped_column(String(32), default=None)
    email: Mapped[str | None] = mapped_column(String(320), default=None)
    medical_record_number: Mapped[str | None] = mapped_column(String(64), default=None)
    risk_factors: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Consent(Base):
    """Append-only. The newest row for a patient is the consent in force."""
    __tablename__ = "consents"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    patient_id: Mapped[str] = mapped_column(ForeignKey("patients.id"), index=True)
    type: Mapped[str] = mapped_column(String(30))            # ai_screening
    granted: Mapped[bool] = mapped_column(Boolean)
    method: Mapped[str] = mapped_column(String(20))          # in_app | paper | verbal
    note: Mapped[str | None] = mapped_column(Text, default=None)
    recorded_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class LinkCode(Base):
    """One-time code that ties a patient's own account to a clinic record. Stored hashed."""
    __tablename__ = "link_codes"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    patient_id: Mapped[str] = mapped_column(ForeignKey("patients.id"), index=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class Scan(Base):
    """One fundus photograph of one eye. The image itself is in file storage under storage_key."""
    __tablename__ = "scans"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    patient_id: Mapped[str] = mapped_column(ForeignKey("patients.id"), index=True)
    organisation_id: Mapped[str] = mapped_column(ForeignKey("organisations.id"), index=True)
    eye: Mapped[str] = mapped_column(String(5))              # right | left
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    uploaded_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    storage_key: Mapped[str] = mapped_column(String(200))
    sha256: Mapped[str] = mapped_column(String(64))
    width: Mapped[int] = mapped_column()
    height: Mapped[int] = mapped_column()


class Analysis(Base):
    """One run of the model on a scan. This table is also the job queue: a row starts as
    'queued', a worker moves it to 'processing' and then to 'completed' or 'failed'.
    Rows are never overwritten by a new run, so every result stays tied to its model version."""
    __tablename__ = "analyses"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    scan_id: Mapped[str] = mapped_column(ForeignKey("scans.id"), index=True)
    status: Mapped[str] = mapped_column(String(12), default="queued", index=True)   # queued|processing|completed|failed
    outcome: Mapped[str | None] = mapped_column(String(12), default=None)           # screened|ungradable|abstained
    model_name: Mapped[str | None] = mapped_column(String(100), default=None)
    model_version: Mapped[str | None] = mapped_column(String(50), default=None)
    quality: Mapped[dict | None] = mapped_column(JSON, default=None)
    prediction: Mapped[str | None] = mapped_column(String(15), default=None)
    probability: Mapped[float | None] = mapped_column(default=None)
    threshold: Mapped[float | None] = mapped_column(default=None)
    heatmap_key: Mapped[str | None] = mapped_column(String(200), default=None)
    abstain_reason: Mapped[str | None] = mapped_column(String(30), default=None)
    error_code: Mapped[str | None] = mapped_column(String(40), default=None)
    error_message: Mapped[str | None] = mapped_column(String(300), default=None)
    details: Mapped[dict | None] = mapped_column(JSON, default=None)                # disc position, raw measurements
    attempts: Mapped[int] = mapped_column(default=0)
    requested_by: Mapped[str | None] = mapped_column(ID, default=None)
    queued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class Report(Base):
    """The report of one scan. draft -> signed, or draft -> changes_requested -> draft.
    Once signed, the API refuses every change to it and every new analysis of its scan."""
    __tablename__ = "reports"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    scan_id: Mapped[str] = mapped_column(ForeignKey("scans.id"), unique=True)
    patient_id: Mapped[str] = mapped_column(ForeignKey("patients.id"), index=True)
    organisation_id: Mapped[str] = mapped_column(ForeignKey("organisations.id"), index=True)
    analysis_id: Mapped[str] = mapped_column(ForeignKey("analyses.id"))
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)
    version: Mapped[int] = mapped_column(default=1)
    draft_text: Mapped[str] = mapped_column(Text)
    clinician_assessment: Mapped[str | None] = mapped_column(String(15), default=None)   # agree|disagree|inconclusive
    recommendation: Mapped[str | None] = mapped_column(String(25), default=None)
    clinician_notes: Mapped[str | None] = mapped_column(Text, default=None)
    decision_comment: Mapped[str | None] = mapped_column(Text, default=None)
    signed_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"), default=None)
    # The signer's name as it was at signing. Kept here so a later rename cannot change a signed report.
    signed_by_name: Mapped[str | None] = mapped_column(String(200), default=None)
    signed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditLog(Base):
    """Append-only record of who read or changed what. The API has no way to edit or delete a row."""
    __tablename__ = "audit_logs"
    id: Mapped[str] = mapped_column(ID, primary_key=True, default=new_id)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    organisation_id: Mapped[str | None] = mapped_column(ID, default=None, index=True)
    actor_id: Mapped[str | None] = mapped_column(ID, default=None, index=True)
    actor_name: Mapped[str | None] = mapped_column(String(200), default=None)
    actor_role: Mapped[str | None] = mapped_column(String(20), default=None)
    action: Mapped[str] = mapped_column(String(40), index=True)
    resource_type: Mapped[str] = mapped_column(String(20))
    resource_id: Mapped[str | None] = mapped_column(ID, default=None)
    patient_id: Mapped[str | None] = mapped_column(ID, default=None, index=True)
    details: Mapped[dict] = mapped_column(JSON, default=dict)
