"""Build the GlaucoCare API application.

    python run_dev.py                     # development server
    http://localhost:8000/api/v1/docs     # try-it page

One process, several modules (a modular monolith): each module in app/api owns one area
and they share the database session, the security checks and the audit log.
The model does not run inside a request: uploads are queued and the worker
(app/services/worker.py) processes them.
"""
import os
import threading
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from sqlalchemy.orm import sessionmaker

from app.api import auth, patients, reports, scans, system, users
from app.core import errors
from app.core.config import API_PREFIX, API_VERSION, Settings
from app.core.limits import BodyLimit
from app.core.security import AttemptLimiter
from app.db.session import make_engine
from app.services import worker
from app.services.storage import Storage


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        stop = threading.Event()
        thread = None
        if settings.inline_worker:
            thread = threading.Thread(target=worker.run_forever, args=(app, stop), name="inference-worker", daemon=True)
            thread.start()
        yield
        stop.set()
        if thread:
            thread.join(timeout=10)

    app = FastAPI(
        title="GlaucoCare API", version=API_VERSION, lifespan=lifespan,
        description="Implementation of docs/api-contracts/openapi.yaml: accounts, roles, patients, consent, audit log, "
                    "image upload and analysis, reports and clinician sign-off.",
        docs_url=f"{API_PREFIX}/docs", openapi_url=f"{API_PREFIX}/openapi.json", redoc_url=None,
    )
    engine = make_engine(settings.database_url)
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = sessionmaker(engine, expire_on_commit=False)
    app.state.limiter = AttemptLimiter(settings.failure_window_seconds)
    app.state.storage = Storage(settings.storage_dir, settings.jwt_secret, settings.file_url_ttl_seconds)
    # The model is loaded on first use, not at start-up, so the API starts fast.
    app.state.get_package = lambda: worker.get_package(os.path.abspath(settings.model_dir))

    errors.install(app)
    # One megabyte of slack over the image limit for the multipart wrapping around the file.
    app.add_middleware(BodyLimit, json_limit=settings.max_json_kb * 1024,
                       upload_limit=(settings.max_upload_mb + 1) * 1024 * 1024)
    api = APIRouter(prefix=API_PREFIX)
    for module in (system, auth, users, patients, scans, reports):
        api.include_router(module.router)
    app.include_router(api)
    return app


def app() -> FastAPI:
    """Factory for uvicorn (see run_dev.py)."""
    return create_app()
