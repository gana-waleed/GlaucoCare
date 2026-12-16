"""Reports: the doctor's work list, editing, signing, and the patient's own signed reports.

The rule this module exists to keep: nothing produced by the model reaches a
patient until a doctor has reviewed it and signed.
"""
import uuid
from datetime import datetime, time, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, func, select, update
from sqlalchemy.orm import Session

from app.core.errors import ApiError, not_found
from app.core.security import require_roles
from app.db.session import get_db
from app.models import Analysis, Organisation, Patient, Report, Scan, User, utcnow
from app.schemas import (
    Dashboard,
    PatientReportPage,
    ReportDecision,
    ReportOut,
    ReportPage,
    ReportStatus,
    ReportUpdate,
)
from app.services import audit
from app.services.reports import patient_result

router = APIRouter()
staff = require_roles("doctor", "admin")
doctor_only = require_roles("doctor")
IN_PROGRESS = ("queued", "processing")


def report_out(db: Session, r: Report) -> dict:
    scan, analysis = db.get(Scan, r.scan_id), db.get(Analysis, r.analysis_id)
    return {
        "id": r.id, "patient_id": r.patient_id, "patient_name": db.get(Patient, r.patient_id).full_name,
        "scan_id": r.scan_id, "eye": scan.eye, "captured_at": scan.captured_at, "analysis_id": r.analysis_id,
        "analysis_outcome": analysis.outcome, "status": r.status, "version": r.version, "draft_text": r.draft_text,
        "clinician_assessment": r.clinician_assessment, "recommendation": r.recommendation,
        "clinician_notes": r.clinician_notes, "decision_comment": r.decision_comment, "signed_by": r.signed_by,
        "signed_by_name": r.signed_by_name, "signed_at": r.signed_at,
        "created_at": r.created_at, "updated_at": r.updated_at,
    }


def get_report(db: Session, user: User, report_id: uuid.UUID) -> Report:
    report = db.get(Report, str(report_id))
    if report is None or report.organisation_id != user.organisation_id:
        raise not_found()
    return report


def refused(db: Session, report: Report, version: int, approving: bool = False) -> ApiError:
    """A conditional write changed nothing. Read the row as it is now and say why."""
    db.rollback()
    db.refresh(report)
    if report.status == "signed":
        return ApiError(409, "report_already_signed", "A signed report cannot be changed.")
    if report.version != version:
        return ApiError(409, "report_changed", "The report was rebuilt from a new analysis. Load it again and review it.")
    if approving and db.scalar(select(Analysis.id).where(Analysis.scan_id == report.scan_id,
                                                         Analysis.status.in_(IN_PROGRESS)).limit(1)):
        return ApiError(409, "analysis_in_progress", "A new analysis of this scan is still running.")
    return ApiError(409, "report_incomplete", "Set clinician_assessment and recommendation before approving.")


@router.get("/reports", response_model=ReportPage, tags=["Reports"])
def list_reports(status: ReportStatus | None = None, patient_id: uuid.UUID | None = None, page: int = Query(1, ge=1),
                 page_size: int = Query(20, ge=1, le=100), user: User = Depends(staff), db: Session = Depends(get_db)):
    where = [Report.organisation_id == user.organisation_id]
    if status:
        where.append(Report.status == status)
    if patient_id:
        where.append(Report.patient_id == str(patient_id))
    total = db.scalar(select(func.count()).select_from(Report).where(*where))
    # Unsigned first, oldest at the top: the report that has waited longest is the next one to review.
    signed_last = case((Report.status == "signed", 1), else_=0)
    rows = db.scalars(select(Report).where(*where).order_by(signed_last, Report.created_at, Report.id)
                      .offset((page - 1) * page_size).limit(page_size)).all()
    audit.record(db, user, "report.read", "report", details={"list": True, "returned": len(rows)})
    db.commit()
    return {"items": [report_out(db, r) for r in rows], "page": page, "page_size": page_size, "total": total}


@router.get("/reports/{report_id}", response_model=ReportOut, tags=["Reports"])
def read_report(report_id: uuid.UUID, user: User = Depends(staff), db: Session = Depends(get_db)):
    report = get_report(db, user, report_id)
    audit.record(db, user, "report.read", "report", report.id, report.patient_id)
    db.commit()
    return report_out(db, report)


@router.patch("/reports/{report_id}", response_model=ReportOut, tags=["Reports"])
def update_report(report_id: uuid.UUID, body: ReportUpdate, user: User = Depends(doctor_only),
                  db: Session = Depends(get_db)):
    """The edit applies only to the version the doctor was looking at. If the worker has
    rebuilt the draft from a newer analysis since, the edit is refused, not applied to it."""
    report = get_report(db, user, report_id)
    changes = body.model_dump(exclude_unset=True)
    version = changes.pop("version")
    written = db.execute(update(Report).where(Report.id == report.id, Report.version == version,
                                              Report.status != "signed")
                         .values(**changes, status="draft", updated_at=utcnow()))   # an edit answers a "changes requested"
    if written.rowcount == 0:
        raise refused(db, report, version)
    audit.record(db, user, "report.update", "report", report.id, report.patient_id, {"fields": sorted(changes)})
    db.commit()
    db.refresh(report)
    return report_out(db, report)


@router.post("/reports/{report_id}/decision", response_model=ReportOut, tags=["Reports"])
def decide_report(report_id: uuid.UUID, body: ReportDecision, user: User = Depends(doctor_only),
                  db: Session = Depends(get_db)):
    report = get_report(db, user, report_id)
    now = utcnow()
    same_version = (Report.id == report.id, Report.version == body.version, Report.status != "signed")
    if body.decision == "request_changes":
        if not (body.comment or "").strip():
            raise ApiError(422, "validation_error", "The request is not valid.",
                           [{"field": "comment", "issue": "a comment is required when requesting changes"}])
        written = db.execute(update(Report).where(*same_version).values(
            status="changes_requested", decision_comment=body.comment.strip(), updated_at=now))
        if written.rowcount == 0:
            raise refused(db, report, body.version)
        audit.record(db, user, "report.request_changes", "report", report.id, report.patient_id)
        db.commit()
        db.refresh(report)
        return report_out(db, report)

    # Approve. Everything that must be true is in the WHERE clause of one statement: the version
    # the doctor saw, not yet signed, assessment and recommendation present, and no newer analysis
    # of the scan on its way. Checking these first and writing afterwards would leave a gap in
    # which the worker could rebuild the draft and the doctor would sign something else.
    running = (select(Analysis.id).where(Analysis.scan_id == report.scan_id, Analysis.status.in_(IN_PROGRESS))
               .exists())
    written = db.execute(update(Report).where(
        *same_version, Report.clinician_assessment.is_not(None), Report.recommendation.is_not(None), ~running,
    ).values(status="signed", signed_by=user.id, signed_by_name=user.full_name, signed_at=now, updated_at=now))
    if written.rowcount == 0:
        raise refused(db, report, body.version, approving=True)
    db.refresh(report)                # the audit entry records the row that was actually signed
    audit.record(db, user, "report.approve", "report", report.id, report.patient_id,
                 {"version": report.version, "analysis_id": report.analysis_id,
                  "assessment": report.clinician_assessment, "recommendation": report.recommendation})
    db.commit()
    return report_out(db, report)


@router.get("/me/reports", response_model=PatientReportPage, tags=["Reports"])
def my_reports(page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
               user: User = Depends(require_roles("patient")), db: Session = Depends(get_db)):
    """Signed reports of the clinic record this account is linked to. An unlinked account gets an empty list."""
    patient = db.scalar(select(Patient).where(Patient.user_id == user.id))
    if patient is None:
        return {"items": [], "page": page, "page_size": page_size, "total": 0}
    where = [Report.patient_id == patient.id, Report.status == "signed"]
    total = db.scalar(select(func.count()).select_from(Report).where(*where))
    rows = db.scalars(select(Report).where(*where).order_by(Report.signed_at.desc(), Report.id)
                      .offset((page - 1) * page_size).limit(page_size)).all()
    organisation = db.get(Organisation, patient.organisation_id).name
    items = []
    for r in rows:
        scan = db.get(Scan, r.scan_id)
        items.append({"id": r.id, "eye": scan.eye, "captured_at": scan.captured_at, "signed_at": r.signed_at,
                      "doctor_name": r.signed_by_name, "organisation_name": organisation,
                      "screening_result": patient_result(r), "recommendation": r.recommendation,
                      "clinician_notes": r.clinician_notes})
    audit.record(db, user, "report.read", "report", None, patient.id, {"list": True, "returned": len(rows)},
                 organisation_id=patient.organisation_id)
    db.commit()
    return {"items": items, "page": page, "page_size": page_size, "total": total}


@router.get("/dashboard", response_model=Dashboard, tags=["System"])
def dashboard(user: User = Depends(staff), db: Session = Depends(get_db)):
    org = user.organisation_id
    midnight = datetime.combine(utcnow().date(), time.min, timezone.utc)       # "today" is the UTC day

    def count(model, *where):
        return db.scalar(select(func.count()).select_from(model).where(*where))

    in_progress = db.scalar(select(func.count()).select_from(Analysis).join(Scan, Scan.id == Analysis.scan_id)
                            .where(Scan.organisation_id == org, Analysis.status.in_(IN_PROGRESS)))
    return {"patients_total": count(Patient, Patient.organisation_id == org),
            "scans_today": count(Scan, Scan.organisation_id == org, Scan.uploaded_at >= midnight),
            "analyses_in_progress": in_progress,
            "reports_pending_review": count(Report, Report.organisation_id == org, Report.status == "draft")}
