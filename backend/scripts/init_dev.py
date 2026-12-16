"""Prepare a development copy: a .env with a fresh secret, the tables (built by the migrations), and demo accounts.

    python scripts/init_dev.py

Safe to run again: it keeps an existing .env and existing accounts.
The demo sign-in details are written to data/dev_credentials.txt, which git
ignores. They are random, for this machine only, and are not printed.
"""
import os
import secrets
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.chdir(ROOT)
sys.path.insert(0, ROOT)

ENV = os.path.join(ROOT, ".env")
if not os.path.exists(ENV):
    with open(ENV, "w", encoding="utf-8", newline="\n") as f:
        f.write("# Development settings for this machine. Never commit this file.\n"
                f"GLAUCOCARE_JWT_SECRET={secrets.token_urlsafe(48)}\n"
                "GLAUCOCARE_DATABASE_URL=sqlite:///./data/dev.db\n")
    print("wrote .env with a new secret")

from sqlalchemy import select  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.db.migrate import upgrade  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import Organisation, User  # noqa: E402

upgrade(Settings().database_url)          # same as: alembic upgrade head
app = create_app()
db = app.state.session_factory()
org = db.scalar(select(Organisation).where(Organisation.name == "Demo Eye Clinic"))
if org is None:
    org = Organisation(name="Demo Eye Clinic", type="clinic")
    db.add(org)
    db.flush()
lines = []
for role, email, name in (("admin", "admin@example.com", "Demo Admin"),
                          ("doctor", "doctor@example.com", "Dr. Demo Doctor")):
    if db.scalar(select(User).where(User.email == email)) is None:
        password = secrets.token_urlsafe(12)
        db.add(User(email=email, password_hash=hash_password(password), full_name=name, role=role,
                    organisation_id=org.id))
        lines.append(f"{role}: {email}  password: {password}")
db.commit()
db.close()
if lines:
    path = os.path.join(ROOT, "data", "dev_credentials.txt")
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    print(f"created {len(lines)} demo account(s); sign-in details are in data/dev_credentials.txt")
else:
    print("demo accounts already exist")
