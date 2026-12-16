"""Shared test setup: a fresh database per test, two organisations, and a
client whose every response is checked against docs/api-contracts/openapi.yaml.

The tests run on SQLite unless GLAUCOCARE_TEST_DATABASE_URL names another database, for example
    postgresql+psycopg://postgres@localhost:5432/glaucocare_test
Everything in that database's public schema is deleted before each test. To make that hard to do
by accident, the database's name must end in "_test". CI runs the tests both ways.
"""
import os
import re
import sys

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import contractlib  # noqa: E402
from app.core.config import API_PREFIX, Settings  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import Base, Organisation, User  # noqa: E402

SPEC = contractlib.load()
MODEL_DIR = os.path.join(ROOT, "models", "efficientnet_b0_chaksu_disc-1.0.0")
HAS_MODEL = os.path.isfile(os.path.join(MODEL_DIR, "model.json"))
TEST_DATABASE_URL = os.environ.get("GLAUCOCARE_TEST_DATABASE_URL") or None
PASSWORD = "test-Passw0rd-for-tests"
# Contract routes as regular expressions, longest first so /me/reports is tried before /me.
ROUTES = sorted(((re.compile("^" + re.sub(r"\{\w+\}", "[^/]+", r) + "$"), r) for r in SPEC["paths"]),
                key=lambda x: -len(x[1]))


class ContractClient:
    """Calls the API and fails the test when a response is not what the contract allows."""

    def __init__(self, client: TestClient):
        self.client = client
        self.token = None

    def request(self, method, path, expect=None, token="default", **kw):
        token = self.token if token == "default" else token
        headers = kw.pop("headers", {})
        if token:
            headers["Authorization"] = f"Bearer {token}"
        r = self.client.request(method, API_PREFIX + path, headers=headers, **kw)
        route = next((name for rx, name in ROUTES if rx.match(path.split("?")[0])), None)
        assert route, f"{path} is not a route in the contract"
        try:
            schema = contractlib.response_schema(SPEC, method, route, r.status_code)
        except KeyError:
            schema = False
        if schema is False and r.status_code in (422, 429):      # contract-wide answers, see the conventions
            schema = {"$ref": "#/components/schemas/Error"}
        assert schema is not False, f"{method} {route} answered {r.status_code}, which the contract does not list: {r.text}"
        if schema is None:
            assert r.content == b"", f"{method} {route} {r.status_code} must have no body"
        else:
            problems = contractlib.validate(SPEC, r.json(), schema)
            assert not problems, f"{method} {route} {r.status_code} breaks the contract: {problems}"
        if expect is not None:
            assert r.status_code == expect, f"{method} {path}: expected {expect}, got {r.status_code}: {r.text}"
        return r

    def get(self, path, **kw):
        return self.request("get", path, **kw)

    def post(self, path, **kw):
        return self.request("post", path, **kw)

    def patch(self, path, **kw):
        return self.request("patch", path, **kw)

    def login(self, email, password=PASSWORD):
        r = self.post("/auth/login", json={"email": email, "password": password}, token=None, expect=200)
        self.token = r.json()["access_token"]
        return r.json()

    def as_user(self, email):
        other = ContractClient(self.client)
        other.login(email)
        return other


def empty_database(tmp_path, name: str = "test.db") -> str:
    """The address of a database with nothing in it: a new SQLite file, or the test server wiped clean."""
    if TEST_DATABASE_URL is None:
        return f"sqlite:///{tmp_path / name}"
    address = make_url(TEST_DATABASE_URL)
    if not address.drivername.startswith("postgresql"):
        raise RuntimeError("GLAUCOCARE_TEST_DATABASE_URL must be a PostgreSQL address")
    if not (address.database or "").endswith("_test"):
        # The next lines delete everything in the database. Refuse one that does not say it is for tests.
        raise RuntimeError("GLAUCOCARE_TEST_DATABASE_URL must name a database ending in _test; "
                           f"{address.database!r} is not wiped")
    engine = create_engine(TEST_DATABASE_URL)
    with engine.begin() as connection:
        connection.execute(text("SET lock_timeout = '20s'"))        # fail, rather than hang, if a test left a connection open
        connection.execute(text("DROP SCHEMA public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))
    engine.dispose()
    return TEST_DATABASE_URL


@pytest.fixture
def app(tmp_path):
    # inline_worker off: tests run the queue themselves with worker.run_pending(app), so nothing is timing-dependent
    settings = Settings(_env_file=None, database_url=empty_database(tmp_path),
                        jwt_secret="test-secret-test-secret-test-secret-0123",
                        storage_dir=str(tmp_path / "storage"), inline_worker=False,
                        model_dir=MODEL_DIR)
    app = create_app(settings)
    # The tests build the tables straight from the models, which is fast. test_migrations.py proves
    # that the migrations in backend/alembic build exactly the same tables.
    Base.metadata.create_all(app.state.engine)
    yield app
    app.state.engine.dispose()


@pytest.fixture
def db(app):
    session = app.state.session_factory()
    yield session
    session.close()


@pytest.fixture
def seeded(app, db):
    """Two organisations, each with an admin and a doctor. Returns their emails."""
    pw = hash_password(PASSWORD)
    out = {}
    for tag, name, kind in (("a", "Clinic A", "clinic"), ("b", "Hospital B", "hospital")):
        org = Organisation(name=name, type=kind)
        db.add(org)
        db.flush()
        for role in ("admin", "doctor"):
            email = f"{role}.{tag}@example.com"
            db.add(User(email=email, password_hash=pw, full_name=f"{role.title()} {tag.upper()}", role=role,
                        organisation_id=org.id))
            out[f"{role}_{tag}"] = email
        out[f"org_{tag}"] = org.id
    db.commit()
    return out


@pytest.fixture
def api(app):
    with TestClient(app) as client:
        yield ContractClient(client)


@pytest.fixture
def doctor(api, seeded):
    return api.as_user(seeded["doctor_a"])


@pytest.fixture
def admin(api, seeded):
    return api.as_user(seeded["admin_a"])


PATIENT = {"full_name": "Omar Fathy", "date_of_birth": "1968-03-14", "sex": "male",
           "phone": "+20 100 000 0002", "medical_record_number": "MRN-000123",
           "risk_factors": {"family_history_glaucoma": True, "diabetes": False}}


@pytest.fixture
def patient(doctor):
    return doctor.post("/patients", json=PATIENT, expect=201).json()
