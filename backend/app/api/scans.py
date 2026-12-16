"""Upload a fundus photograph, follow its analysis, and fetch the image files.

The upload answers at once with status 'queued'. The model runs in the worker
(app/services/worker.py); the client polls GET /analyses/{id} until it is done.
"""
import hashlib
import io
import threading
import uuid
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile
from PIL import Image, UnidentifiedImageError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.patients import get_patient
from app.core.config import API_PREFIX, Settings
from app.core.errors import ApiError, not_found
from app.core.security import get_settings, require_roles
from app.db.session import get_db
from app.models import Analysis, Report, Scan, User, as_utc, new_id, utcnow
from app.schemas import AnalysisOut, Eye, ModelInfo, ScanAccepted, ScanOut, ScanPage
from app.services import audit
from app.services.consent import has_active_consent
from app.services.inference.engine import ModelPackageError
from app.services.storage import MEDIA

router = APIRouter()
staff = require_roles("doctor", "admin")
FORMATS = {"JPEG": "jpg", "PNG": "png"}
POLL_SECONDS = "2"
_decode_slots: threading.BoundedSemaphore | None = None
_slots_lock = threading.Lock()


def decode_slots(settings: Settings) -> threading.BoundedSemaphore:
    """Decoding a large image takes a lot of memory for a moment, so only a few run at once."""
    global _decode_slots
    with _slots_lock:
        if _decode_slots is None:
            _decode_slots = threading.BoundedSemaphore(settings.max_parallel_decodes)
        return _decode_slots


def base_url(request: Request) -> str:
    return str(request.base_url).rstrip("/") + API_PREFIX


def analysis_out(request: Request, a: Analysis) -> dict:
    result = None
    if a.outcome in ("screened", "abstained"):
        url, expires = (None, None)
        if a.heatmap_key:
            url, expires = request.app.state.storage.signed_url(base_url(request), a.heatmap_key)
        result = {"prediction": a.prediction, "probability": a.probability, "threshold": a.threshold,
                  "heatmap_url": url, "heatmap_url_expires_at": expires, "cup_to_disc_ratio": None}
    return {
        "id": a.id, "scan_id": a.scan_id, "status": a.status, "outcome": a.outcome,
        "model": {"name": a.model_name, "version": a.model_version} if a.model_version else None,
        "quality": a.quality, "result": result, "abstain_reason": a.abstain_reason,
        "error": {"code": a.error_code, "message": a.error_message} if a.status == "failed" else None,
        "queued_at": a.queued_at, "started_at": a.started_at, "completed_at": a.completed_at,
    }


def latest_analysis(db: Session, scan_id: str) -> Analysis | None:
    return db.scalar(select(Analysis).where(Analysis.scan_id == scan_id)
                     .order_by(Analysis.queued_at.desc(), Analysis.id.desc()).limit(1))


def scan_out(request: Request, db: Session, s: Scan) -> dict:
    url, expires = request.app.state.storage.signed_url(base_url(request), s.storage_key)
    newest = latest_analysis(db, s.id)
    report = db.scalar(select(Report).where(Report.scan_id == s.id))
    return {
        "id": s.id, "patient_id": s.patient_id, "eye": s.eye, "captured_at": s.captured_at,
        "uploaded_by": s.uploaded_by, "uploaded_at": s.uploaded_at, "image_url": url,
        "image_url_expires_at": expires, "width": s.width, "height": s.height,
        "latest_analysis": analysis_out(request, newest) if newest else None,
        "report": {"id": report.id, "status": report.status, "signed_at": report.signed_at} if report else None,
    }


def get_scan(db: Session, user: User, scan_id: uuid.UUID) -> Scan:
    scan = db.get(Scan, str(scan_id))
    if scan is None or scan.organisation_id != user.organisation_id:
        raise not_found()
    return scan


def read_image(upload: UploadFile, settings: Settings) -> tuple[bytes, str, int, int]:
    """Read and check the uploaded file. Returns (bytes, extension, width, height).

    The file is judged by its content, not by its name or declared type.
    """
    limit = settings.max_upload_mb * 1024 * 1024
    data = upload.file.read(limit + 1)
    if len(data) > limit:
        raise ApiError(413, "file_too_large", f"The image is larger than {settings.max_upload_mb} MB.")
    unsupported = ApiError(415, "unsupported_image_type", "Upload a JPEG or PNG image.")
    too_many = ApiError(422, "validation_error", "The request is not valid.",
                        [{"field": "file", "issue": "the image has too many pixels"}])
    Image.MAX_IMAGE_PIXELS = None            # the pixel limit is enforced below, before anything is decoded
    try:
        with Image.open(io.BytesIO(data)) as im:          # reads the header only
            kind, (width, height) = im.format, im.size
            if kind not in FORMATS:
                raise unsupported
            if width * height > settings.max_image_pixels:
                raise too_many
            with decode_slots(settings):
                im.load()                                 # decodes every pixel; raises if the file is cut short or damaged
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError):
        raise unsupported
    if min(width, height) < settings.min_image_side:
        raise ApiError(422, "validation_error", "The request is not valid.",
                       [{"field": "file", "issue": f"the shortest side must be at least {settings.min_image_side} px"}])
    return data, FORMATS[kind], width, height


@router.get("/models/current", response_model=ModelInfo, tags=["System"])
def current_model(request: Request, user: User = Depends(staff)):
    try:
        package = request.app.state.get_package()
    except ModelPackageError:
        raise ApiError(503, "model_unavailable", "No model is installed on this server.")
    low, high = package.band
    return {"name": package.name, "version": package.version, "task": package.meta["task"],
            "input_size": package.size, "threshold": package.threshold,
            "abstain_band": {"low": low, "high": high}, "loaded_at": package.loaded_at}


@router.post("/patients/{patient_id}/scans", response_model=ScanAccepted, status_code=202, tags=["Scans"])
def upload_scan(request: Request, patient_id: uuid.UUID, file: UploadFile = File(...), eye: Eye = Form(...),
                captured_at: datetime | None = Form(None), user: User = Depends(staff),
                db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    patient = get_patient(db, user, patient_id)
    if not has_active_consent(db, patient.id):
        raise ApiError(403, "consent_required", "The patient has no consent in force for AI screening.")
    now = utcnow()
    if captured_at is not None and as_utc(captured_at) > now + timedelta(days=1):
        raise ApiError(422, "validation_error", "The request is not valid.",
                       [{"field": "captured_at", "issue": "cannot be in the future"}])
    data, ext, width, height = read_image(file, settings)
    scan_id = new_id()
    key = f"scans/{patient.organisation_id}/{scan_id}.{ext}"
    request.app.state.storage.put(key, data)
    scan = Scan(id=scan_id, patient_id=patient.id, organisation_id=patient.organisation_id, eye=eye,
                captured_at=captured_at or now, uploaded_by=user.id, uploaded_at=now, storage_key=key,
                sha256=hashlib.sha256(data).hexdigest(), width=width, height=height)
    analysis = Analysis(scan_id=scan_id, requested_by=user.id)
    db.add(scan)
    db.flush()
    db.add(analysis)
    patient.updated_at = now
    audit.record(db, user, "scan.upload", "scan", scan.id, patient.id, {"eye": eye, "bytes": len(data)})
    db.commit()
    return {"scan": scan_out(request, db, scan), "analysis": analysis_out(request, analysis)}


@router.get("/patients/{patient_id}/scans", response_model=ScanPage, tags=["Scans"])
def list_scans(request: Request, patient_id: uuid.UUID, eye: Eye | None = None, page: int = Query(1, ge=1),
               page_size: int = Query(20, ge=1, le=100), user: User = Depends(staff), db: Session = Depends(get_db)):
    patient = get_patient(db, user, patient_id)
    where = [Scan.patient_id == patient.id]
    if eye:
        where.append(Scan.eye == eye)
    total = db.scalar(select(func.count()).select_from(Scan).where(*where))
    rows = db.scalars(select(Scan).where(*where).order_by(Scan.captured_at.desc(), Scan.id)
                      .offset((page - 1) * page_size).limit(page_size)).all()
    audit.record(db, user, "scan.read", "scan", None, patient.id, {"list": True, "returned": len(rows)})
    db.commit()
    return {"items": [scan_out(request, db, s) for s in rows], "page": page, "page_size": page_size, "total": total}


@router.get("/scans/{scan_id}", response_model=ScanOut, tags=["Scans"])
def read_scan(request: Request, scan_id: uuid.UUID, user: User = Depends(staff), db: Session = Depends(get_db)):
    scan = get_scan(db, user, scan_id)
    audit.record(db, user, "scan.read", "scan", scan.id, scan.patient_id)
    db.commit()
    return scan_out(request, db, scan)


@router.post("/scans/{scan_id}/analyses", response_model=AnalysisOut, status_code=202, tags=["Analyses"])
def rerun_analysis(request: Request, scan_id: uuid.UUID, user: User = Depends(staff), db: Session = Depends(get_db)):
    scan = get_scan(db, user, scan_id)
    if db.scalar(select(Report.id).where(Report.scan_id == scan.id, Report.status == "signed")):
        # A signed report is the record of what the doctor saw. A new analysis would not change it,
        # so the request is refused rather than quietly ignored.
        raise ApiError(409, "report_already_signed", "The report of this scan is signed. Upload a new scan instead.")
    if not has_active_consent(db, scan.patient_id):
        # Withdrawing consent stops new analyses of photographs that are already stored, not only new uploads.
        raise ApiError(403, "consent_required", "The patient has no consent in force for AI screening.")
    running = db.scalar(select(Analysis.id).where(Analysis.scan_id == scan.id,
                                                  Analysis.status.in_(("queued", "processing"))))
    if running:
        raise ApiError(409, "analysis_in_progress", "An analysis of this scan is still running.")
    analysis = Analysis(scan_id=scan.id, requested_by=user.id)
    db.add(analysis)
    db.commit()
    return analysis_out(request, analysis)


@router.get("/analyses/{analysis_id}", response_model=AnalysisOut, tags=["Analyses"])
def read_analysis(request: Request, response: Response, analysis_id: uuid.UUID, user: User = Depends(staff),
                  db: Session = Depends(get_db)):
    analysis = db.get(Analysis, str(analysis_id))
    scan = db.get(Scan, analysis.scan_id) if analysis else None
    if scan is None or scan.organisation_id != user.organisation_id:
        raise not_found()
    if analysis.status in ("queued", "processing"):
        response.headers["Retry-After"] = POLL_SECONDS
    else:
        # Polls while the job runs are not logged; reading a finished result is.
        audit.record(db, user, "analysis.read", "analysis", analysis.id, scan.patient_id)
        db.commit()
    return analysis_out(request, analysis)


@router.get("/files/{key:path}", include_in_schema=False)
def read_file(request: Request, key: str, exp: int = 0, sig: str = ""):
    """Serve one stored image to whoever holds a valid, unexpired signed link."""
    storage = request.app.state.storage
    if not storage.check(key, exp, sig):
        raise not_found()
    try:
        data = storage.get(key)
    except FileNotFoundError:
        raise not_found()
    return Response(data, media_type=MEDIA[key.rsplit(".", 1)[1]], headers={
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        "Content-Disposition": "inline"})
