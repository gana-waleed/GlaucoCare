"""The migrations in backend/alembic must build exactly the tables the models describe.

The other tests create their tables straight from the models because that is fast. These tests are
what makes that safe: if someone changes a model and forgets the migration, the first one fails.
"""
import os
import subprocess
import sys

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import inspect

from app.core.config import Settings
from app.core.security import hash_password
from app.db.migrate import alembic_config, downgrade, upgrade
from app.db.session import make_engine
from app.main import create_app
from app.models import Base, Organisation, User
from conftest import PASSWORD, ROOT, TEST_DATABASE_URL, ContractClient, empty_database


def test_the_tests_run_on_the_database_they_were_pointed_at(app):
    assert app.state.engine.dialect.name == ("postgresql" if TEST_DATABASE_URL else "sqlite")


def test_migrations_build_exactly_the_tables_in_the_models(tmp_path):
    url = empty_database(tmp_path, "migrated.db")
    upgrade(url)
    engine = make_engine(url)
    with engine.connect() as connection:
        context = MigrationContext.configure(connection, opts={"compare_type": True})
        differences = compare_metadata(context, Base.metadata)
        tables = set(inspect(connection).get_table_names())
    engine.dispose()
    assert differences == [], "a model changed without a migration: run alembic revision --autogenerate"
    assert tables == set(Base.metadata.tables) | {"alembic_version"}


def test_every_migration_can_be_undone(tmp_path):
    url = empty_database(tmp_path, "migrated.db")
    upgrade(url)
    downgrade(url, "base")
    engine = make_engine(url)
    with engine.connect() as connection:
        tables = set(inspect(connection).get_table_names())
    engine.dispose()
    assert tables == {"alembic_version"}
    upgrade(url)                                     # and it builds again afterwards


def test_there_is_one_line_of_migrations(tmp_path):
    """Two people adding a migration at the same time gives two heads; that must be merged before it lands."""
    assert len(ScriptDirectory.from_config(alembic_config(empty_database(tmp_path, "migrated.db"))).get_heads()) == 1


def test_the_api_runs_on_a_database_built_by_the_migrations(tmp_path):
    url = empty_database(tmp_path, "migrated.db")
    upgrade(url)
    app = create_app(Settings(_env_file=None, database_url=url, jwt_secret="test-secret-test-secret-test-secret-0123",
                              storage_dir=str(tmp_path / "storage"), inline_worker=False))
    db = app.state.session_factory()
    org = Organisation(name="Clinic A", type="clinic")
    db.add(org)
    db.flush()
    db.add(User(email="doctor@example.com", password_hash=hash_password(PASSWORD), full_name="Doctor", role="doctor",
                organisation_id=org.id))
    db.commit()
    db.close()
    with TestClient(app) as client:
        doctor = ContractClient(client).as_user("doctor@example.com")
        patient = doctor.post("/patients", json={"full_name": "Omar Fathy", "date_of_birth": "1968-03-14", "sex": "male"},
                              expect=201).json()
        doctor.post(f"/patients/{patient['id']}/consents", json={"type": "ai_screening", "granted": True, "method": "paper"},
                    expect=201)
        assert doctor.get("/patients", expect=200).json()["total"] == 1
    app.state.engine.dispose()


def test_the_diagram_in_database_erd_matches_the_models():
    result = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "make_erd.py"), "--check"],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
