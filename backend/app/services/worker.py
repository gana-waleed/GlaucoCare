"""The inference worker: takes queued analyses and runs the model on them.

    python -m app.services.worker            # its own process (production)

or, in development, a thread inside the API process (settings.inline_worker).

The queue is the `analyses` table. A worker claims a job with one UPDATE that
only succeeds while the row is still 'queued', so two workers can never run
the same job. A job left in 'processing' for too long (its worker died) is put
back in the queue, up to settings.job_max_attempts times.
"""
import logging
import threading
from datetime import timedelta

import cv2
import numpy as np
from sqlalchemy import select, update

from app.models import Analysis, Scan, utcnow
from app.services import audit, reports
from app.services.consent import has_active_consent
from app.services.inference.engine import ModelPackage

log = logging.getLogger("glaucocare.worker")
_packages: dict[str, ModelPackage] = {}
_lock = threading.Lock()


def get_package(folder: str) -> ModelPackage:
    """Load a model package once per process and reuse it."""
    with _lock:
        if folder not in _packages:
            _packages[folder] = ModelPackage(folder)
            _packages[folder].loaded_at = utcnow()
        return _packages[folder]


def requeue_stale(db, settings) -> None:
    cutoff = utcnow() - timedelta(seconds=settings.job_stale_seconds)
    stale = db.scalars(select(Analysis).where(Analysis.status == "processing", Analysis.started_at < cutoff)).all()
    for row in stale:
        if row.attempts >= settings.job_max_attempts:
            row.status, row.completed_at = "failed", utcnow()
            row.error_code, row.error_message = "worker_timeout", "The analysis did not finish. Run it again."
        else:
            row.status, row.started_at = "queued", None
    if stale:
        db.commit()


def claim(db) -> str | None:
    """Take the oldest queued job. Returns its id, or None when the queue is empty or another worker won."""
    job_id = db.scalar(select(Analysis.id).where(Analysis.status == "queued").order_by(Analysis.queued_at).limit(1))
    if job_id is None:
        return None
    won = db.execute(update(Analysis).where(Analysis.id == job_id, Analysis.status == "queued")
                     .values(status="processing", started_at=utcnow(), attempts=Analysis.attempts + 1))
    db.commit()
    return job_id if won.rowcount == 1 else None


def process(db, storage, package, job_id: str) -> None:
    row = db.get(Analysis, job_id)
    scan = db.get(Scan, row.scan_id)
    row.model_name, row.model_version = package.name, package.version
    if not has_active_consent(db, scan.patient_id):
        # Consent was withdrawn while the job waited in the queue: the model is not run.
        row.status, row.completed_at = "failed", utcnow()
        row.error_code = "consent_withdrawn"
        row.error_message = "Consent for AI screening was withdrawn before the analysis ran."
        audit.record(db, None, "analysis.run", "analysis", row.id, scan.patient_id,
                     {"model_version": package.version, "status": "failed", "outcome": None,
                      "reason": "consent_withdrawn"}, organisation_id=scan.organisation_id)
        db.commit()
        return
    try:
        img = cv2.imdecode(np.frombuffer(storage.get(scan.storage_key), np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError("the stored image could not be decoded")
        out = package.analyse(img)
        if out.heatmap_png:
            row.heatmap_key = f"heatmaps/{row.id}.png"
            storage.put(row.heatmap_key, out.heatmap_png)
        row.outcome, row.quality, row.details = out.outcome, out.quality, out.details
        row.prediction, row.probability, row.threshold = out.prediction, out.probability, out.threshold
        row.abstain_reason = out.abstain_reason
        row.status = "completed"
        reports.rebuild_for(db, scan, row)          # every completed analysis gets a draft for the doctor
    except Exception:
        # The cause goes to the server log. The client gets a fixed, safe message.
        log.exception("analysis %s failed", job_id)
        db.rollback()
        row = db.get(Analysis, job_id)
        row.model_name, row.model_version = package.name, package.version
        row.status, row.error_code = "failed", "worker_error"
        row.error_message = "The analysis could not be completed. Run it again."
    row.completed_at = utcnow()
    audit.record(db, None, "analysis.run", "analysis", row.id, scan.patient_id,
                 {"model_version": package.version, "status": row.status, "outcome": row.outcome},
                 organisation_id=scan.organisation_id)
    db.commit()


def run_pending(app, limit: int = 100) -> int:
    """Process queued jobs until the queue is empty. Returns how many were processed."""
    settings = app.state.settings
    done = 0
    with app.state.session_factory() as db:
        requeue_stale(db, settings)
        while done < limit:
            job_id = claim(db)
            if job_id is None:
                break
            process(db, app.state.storage, app.state.get_package(), job_id)
            done += 1
    return done


def run_forever(app, stop: threading.Event) -> None:
    poll = app.state.settings.worker_poll_seconds
    while not stop.is_set():
        try:
            if run_pending(app) == 0:
                stop.wait(poll)
        except Exception:
            log.exception("worker loop error")
            stop.wait(5)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    from app.core.config import Settings
    from app.main import create_app

    application = create_app(Settings(inline_worker=False))
    log.info("worker started, model %s", application.state.get_package().version)
    try:
        run_forever(application, threading.Event())
    except KeyboardInterrupt:
        pass
