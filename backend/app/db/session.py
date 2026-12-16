"""The database engine and the per-request session.

The address comes from GLAUCOCARE_DATABASE_URL. SQLite is used for development and for the tests;
any other address (PostgreSQL in deployment) is opened as it is. The tables themselves are created
by the migrations in backend/alembic, not here.
"""
import os

from fastapi import Request
from sqlalchemy import create_engine, event


def make_engine(url: str):
    if not url.startswith("sqlite"):
        return create_engine(url, pool_pre_ping=True)
    if ":///" in url and ":memory:" not in url:
        os.makedirs(os.path.dirname(os.path.abspath(url.split(":///", 1)[1])) or ".", exist_ok=True)
    engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": 30})

    @event.listens_for(engine, "connect")
    def _pragmas(connection, _):
        # SQLite ignores foreign keys unless asked on every connection. WAL lets the
        # worker write while the API reads.
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=WAL")
    return engine


def get_db(request: Request):
    """One session per request, closed when the request ends."""
    db = request.app.state.session_factory()
    try:
        yield db
    finally:
        db.close()
