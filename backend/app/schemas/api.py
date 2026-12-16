"""Request and response bodies. Field names and rules follow docs/api-contracts/openapi.yaml."""
from datetime import date, datetime, timezone
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, PlainSerializer, field_validator

from app.models import as_utc


def _iso(dt: datetime) -> str:
    return as_utc(dt).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


UtcDateTime = Annotated[datetime, PlainSerializer(_iso, return_type=str)]
Role = Literal["patient", "doctor", "admin"]
Sex = Literal["male", "female"]
Name = Annotated[str, Field(min_length=1, max_length=200)]
Phone = Annotated[str, Field(min_length=3, max_length=32)]
Password = Annotated[str, Field(min_length=10, max_length=200)]


class In(BaseModel):
    """Base for request bodies: unknown fields are an error, as the contract says."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Page(Out):
    page: int
    page_size: int
    total: int


# ---------- system ----------
class Health(Out):
    status: Literal["ok"]
    api_version: str
    time: UtcDateTime


# ---------- auth and users ----------
class RegisterRequest(In):
    email: EmailStr
    password: Password
    full_name: Name
    phone: Phone | None = None


class LoginRequest(In):
    email: EmailStr
    password: str = Field(max_length=200)


class RefreshRequest(In):
    refresh_token: str = Field(min_length=1, max_length=200)


class UserOut(Out):
    id: str
    email: str
    full_name: str
    phone: str | None
    role: Role
    organisation_id: str | None
    patient_id: str | None
    must_change_password: bool
    created_at: UtcDateTime


class TokenPair(Out):
    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: UserOut


class MeUpdate(In):
    full_name: Name = None
    phone: Phone | None = None


class PasswordChange(In):
    current_password: str = Field(max_length=200)
    new_password: Password


class UserCreate(In):
    email: EmailStr
    full_name: Name
    role: Literal["doctor", "admin"]
    temporary_password: Password


class UserPage(Page):
    items: list[UserOut]


class OrganisationOut(Out):
    id: str
    name: str
    type: Literal["clinic", "hospital"]


class LinkCodeOut(Out):
    code: str
    expires_at: UtcDateTime


class LinkRequest(In):
    code: str = Field(min_length=8, max_length=16)


# ---------- patients and consent ----------
class RiskFactors(In):
    family_history_glaucoma: bool | None = None
    diabetes: bool | None = None
    hypertension: bool | None = None
    high_myopia: bool | None = None


def _past(v: date | None) -> date | None:
    if v is not None and not (date(1900, 1, 1) <= v <= date.today()):
        raise ValueError("must be a past date")
    return v


class PatientCreate(In):
    full_name: Name
    date_of_birth: date
    sex: Sex
    phone: Phone | None = None
    email: EmailStr | None = None
    medical_record_number: Annotated[str, Field(min_length=1, max_length=64)] | None = None
    risk_factors: RiskFactors = RiskFactors()

    _dob = field_validator("date_of_birth")(_past)


class PatientUpdate(In):
    full_name: Name = None
    date_of_birth: date = None
    sex: Sex = None
    phone: Phone | None = None
    email: EmailStr | None = None
    medical_record_number: Annotated[str, Field(min_length=1, max_length=64)] | None = None
    risk_factors: RiskFactors = None

    _dob = field_validator("date_of_birth")(_past)


class PatientOut(Out):
    id: str
    organisation_id: str
    user_id: str | None
    full_name: str
    date_of_birth: date
    sex: Sex
    phone: str | None
    email: str | None
    medical_record_number: str | None
    risk_factors: dict[str, bool | None]
    has_active_consent: bool
    last_scan_at: UtcDateTime | None
    created_at: UtcDateTime
    updated_at: UtcDateTime


class PatientPage(Page):
    items: list[PatientOut]


class ConsentCreate(In):
    type: Literal["ai_screening"]
    granted: bool
    method: Literal["in_app", "paper", "verbal"]
    note: Annotated[str, Field(max_length=2000)] | None = None


class ConsentOut(Out):
    id: str
    patient_id: str
    type: str
    granted: bool
    method: str
    note: str | None
    recorded_by: str
    recorded_at: UtcDateTime


class ConsentList(Out):
    items: list[ConsentOut]


# ---------- scans and analyses ----------
Eye = Literal["right", "left"]


class ModelRef(Out):
    name: str
    version: str


class AbstainBand(Out):
    low: float
    high: float


class ModelInfo(Out):
    name: str
    version: str
    task: Literal["referable_glaucoma_screening"]
    input_size: int
    threshold: float
    abstain_band: AbstainBand
    loaded_at: UtcDateTime


class QualityOut(Out):
    gradable: bool
    score: float
    flags: list[str]


class AnalysisResult(Out):
    prediction: Literal["referable", "non_referable"]
    probability: float
    threshold: float
    heatmap_url: str | None
    heatmap_url_expires_at: UtcDateTime | None
    cup_to_disc_ratio: float | None


class AnalysisError(Out):
    code: str
    message: str


class AnalysisOut(Out):
    id: str
    scan_id: str
    status: Literal["queued", "processing", "completed", "failed"]
    outcome: Literal["screened", "ungradable", "abstained"] | None
    model: ModelRef | None
    quality: QualityOut | None
    result: AnalysisResult | None
    abstain_reason: str | None
    error: AnalysisError | None
    queued_at: UtcDateTime
    started_at: UtcDateTime | None
    completed_at: UtcDateTime | None


class ReportSummary(Out):
    id: str
    status: str
    signed_at: UtcDateTime | None


class ScanOut(Out):
    id: str
    patient_id: str
    eye: Eye
    captured_at: UtcDateTime
    uploaded_by: str
    uploaded_at: UtcDateTime
    image_url: str
    image_url_expires_at: UtcDateTime
    width: int
    height: int
    latest_analysis: AnalysisOut | None
    report: ReportSummary | None


class ScanPage(Page):
    items: list[ScanOut]


class ScanAccepted(Out):
    scan: ScanOut
    analysis: AnalysisOut


# ---------- reports ----------
ReportStatus = Literal["draft", "changes_requested", "signed"]
Assessment = Literal["agree", "disagree", "inconclusive"]
Recommendation = Literal["routine_follow_up", "repeat_imaging", "refer_to_specialist"]


class ReportOut(Out):
    id: str
    patient_id: str
    patient_name: str
    scan_id: str
    eye: Eye
    captured_at: UtcDateTime
    analysis_id: str
    analysis_outcome: Literal["screened", "ungradable", "abstained"]
    status: ReportStatus
    version: int
    draft_text: str
    clinician_assessment: Assessment | None
    recommendation: Recommendation | None
    clinician_notes: str | None
    decision_comment: str | None
    signed_by: str | None
    signed_by_name: str | None
    signed_at: UtcDateTime | None
    created_at: UtcDateTime
    updated_at: UtcDateTime


class ReportPage(Page):
    items: list[ReportOut]


class ReportUpdate(In):
    version: int                     # the version the doctor was looking at
    clinician_assessment: Assessment | None = None
    recommendation: Recommendation | None = None
    clinician_notes: Annotated[str, Field(max_length=5000)] | None = None


class ReportDecision(In):
    decision: Literal["approve", "request_changes"]
    version: int                     # the version the doctor was looking at
    comment: Annotated[str, Field(max_length=2000)] | None = None


class PatientReport(Out):
    """What a patient sees: no probability, no heat map, no draft text."""
    id: str
    eye: Eye
    captured_at: UtcDateTime
    signed_at: UtcDateTime
    doctor_name: str
    organisation_name: str
    screening_result: Literal["no_signs_found", "referral_advised", "inconclusive"]
    recommendation: Recommendation
    clinician_notes: str | None


class PatientReportPage(Page):
    items: list[PatientReport]


class Dashboard(Out):
    patients_total: int
    scans_today: int
    analyses_in_progress: int
    reports_pending_review: int


# ---------- audit ----------
AuditAction = Literal[
    "auth.login", "auth.login_failed", "patient.create", "patient.read", "patient.update", "consent.record",
    "scan.upload", "scan.read", "analysis.run", "analysis.read", "report.read", "report.update",
    "report.approve", "report.request_changes", "user.create", "auth.password_change",
]


class AuditLogOut(Out):
    id: str
    occurred_at: UtcDateTime
    actor_id: str | None
    actor_name: str | None
    actor_role: Role | None
    action: str
    resource_type: str
    resource_id: str | None
    patient_id: str | None
    details: dict


class AuditLogPage(Page):
    items: list[AuditLogOut]
