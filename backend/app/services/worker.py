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
from app.services.inference.engine import ModelPackage, ModelPackageError

log = logging.getLogger("glaucocare.worker")
_packages: dict[str, ModelPackage] = {}
_lock = threading.Lock()


def get_package(folder: str) -> ModelPackage:
    """Load a model package once per process and reuse it."""
    with _lock:
        if folder not in _packages:
            try:
                package = ModelPackage(folder)
            except ModelPackageError:
                raise
            except Exception as problem:
                # A damaged file or a failing runtime: to a caller it is the same as no model at all.
                raise ModelPackageError(f"the model package in {folder} could not be loaded") from problem
            package.loaded_at = utcnow()
            _packages[folder] = package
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
    """Run one claimed job. `package` is None when no model could be loaded."""
    row = db.get(Analysis, job_id)
    scan = db.get(Scan, row.scan_id)
    if package is not None:
        row.model_name, row.model_version = package.name, package.version
    refusal = None
    if not has_active_consent(db, scan.patient_id):
        # Consent was withdrawn while the job waited in the queue: the model is not run. Checked first,
        # because running it again later cannot help and the client must be told the real reason.
        refusal = ("consent_withdrawn", "Consent for AI screening was withdrawn before the analysis ran.")
    elif package is None:
        # The job fails at once with a reason the client can show, instead of waiting in `processing`
        # until the timeout. The photograph is kept, and the analysis can be asked for again later.
        refusal = ("model_unavailable", "No model is installed on this server. Run the analysis again later.")
    if refusal:
        row.status, row.completed_at = "failed", utcnow()
        row.error_code, row.error_message = refusal
        audit.record(db, None, "analysis.run", "analysis", row.id, scan.patient_id,
                     {"model_version": row.model_version, "status": "failed", "outcome": None, "reason": refusal[0]},
                     organisation_id=scan.organisation_id)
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
    package, looked = None, False
    with app.state.session_factory() as db:
        requeue_stale(db, settings)
        while done < limit:
            job_id = claim(db)
            if job_id is None:
                break
            if not looked:
                # Looked for only when there is a job, so a worker with no model and nothing to do stays quiet.
                looked = True
                try:
                    package = app.state.get_package()
                except ModelPackageError:
                    log.exception("no usable model package: queued analyses fail with model_unavailable")
            process(db, app.state.storage, package, job_id)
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
    try:
        log.info("worker started, model %s", application.state.get_package().version)
    except ModelPackageError as problem:
        log.error("worker started without a model: %s", problem)
    try:
        run_forever(application, threading.Event())
    except KeyboardInterrupt:
        pass
