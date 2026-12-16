"""Report rules that do not depend on HTTP: the draft text, rebuilding a draft
after a new analysis, and what a patient is told.

One scan has at most one report. It starts as a draft written by the system,
a doctor adds an assessment and a recommendation and signs it, and from then
on nothing about it can change.

Every change to a report is one UPDATE whose WHERE clause carries the
conditions that must hold (not signed; for a doctor's write, the version the
doctor was looking at). The database then decides between two writers that
arrive together, instead of the code reading first and writing after.
"""
import logging

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models import Analysis, Report, Scan, utcnow

log = logging.getLogger("glaucocare.reports")
FLAG_TEXT = {"too_dark": "too dark", "too_bright": "too bright", "blurred": "out of focus",
             "disc_not_found": "the optic disc could not be found", "not_a_fundus_image": "not a fundus photograph"}
NEEDS_REVIEW = "This is a screening suggestion, not a diagnosis, and needs clinician review."


def draft_text(a: Analysis) -> str:
    """The system-written part of a report. Built from a fixed template, so it can
    only ever repeat what the analysis row says."""
    model = f"Model {a.model_name} {a.model_version}."
    if a.outcome == "ungradable":
        reasons = ", ".join(FLAG_TEXT.get(f, f) for f in (a.quality or {}).get("flags", [])) or "low image quality"
        return f"The photograph could not be graded ({reasons}). No AI suggestion was made. Retake the photograph. {model}"
    numbers = f"calibrated probability {a.probability:.2f}, threshold {a.threshold:.2f}"
    quality = f"Image quality score {(a.quality or {}).get('score', 0):.2f}."
    if a.outcome == "abstained":
        return (f"The AI model was not confident enough to make a suggestion ({numbers}). "
                f"Clinician review is needed. {quality} {model}")
    # Worded as what the model did, not as a finding about the eye: a model that
    # does not flag a photograph has not shown that the eye is healthy.
    finding = ("AI screening flagged this photograph for referral (possible glaucoma)" if a.prediction == "referable"
               else "AI screening did not flag this photograph for referral")
    return f"{finding} ({numbers}). {quality} {model} {NEEDS_REVIEW}"


def rebuild_for(db: Session, scan: Scan, analysis: Analysis) -> Report | None:
    """Called by the worker when an analysis completes: create the scan's draft, or
    rebuild it from the new analysis. A signed report is never touched."""
    report = db.scalar(select(Report).where(Report.scan_id == scan.id))
    now = utcnow()
    if report is None:
        report = Report(scan_id=scan.id, patient_id=scan.patient_id, organisation_id=scan.organisation_id,
                        analysis_id=analysis.id, draft_text=draft_text(analysis), created_at=now, updated_at=now)
        db.add(report)
        return report
    # The doctor's assessment and recommendation were about the previous analysis, so they are cleared.
    # The version goes up, which makes any write that was prepared against the old version fail.
    rebuilt = db.execute(update(Report).where(Report.id == report.id, Report.status != "signed").values(
        analysis_id=analysis.id, draft_text=draft_text(analysis), version=Report.version + 1, status="draft",
        clinician_assessment=None, recommendation=None, updated_at=now))
    if rebuilt.rowcount == 0:
        log.warning("analysis %s finished for scan %s whose report is already signed; report left as it is",
                    analysis.id, scan.id)
        return None
    db.refresh(report)
    return report


def patient_result(report: Report) -> str:
    """What the patient is told. It follows the signing doctor's decision, never the model alone."""
    if report.clinician_assessment == "inconclusive" or report.recommendation == "repeat_imaging":
        return "inconclusive"
    return "referral_advised" if report.recommendation == "refer_to_specialist" else "no_signs_found"
