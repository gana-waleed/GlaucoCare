# Database (Track 4)

What is here today, and where the rest lives.

| What | Where | Notes |
|---|---|---|
| The diagram (ERD) | [`erd/ERD.md`](erd/ERD.md) | Generated from the models. GitHub draws it as a picture. |
| The table definitions | `backend/app/models/tables.py` | The one place a table is described. |
| The migrations | `backend/alembic/versions/` | Alembic keeps them next to the code they belong to, so `database/migrations/` stays empty. |
| Demo data for development | `backend/scripts/init_dev.py` | One demo clinic with an admin and a doctor. Random passwords, written to a git-ignored file. |

## Changing a table

Run these from `backend/`:

```
1. edit app/models/tables.py
2. alembic revision --autogenerate -m "what changed"
3. read the new file in alembic/versions/ and correct it if needed
4. alembic upgrade head
5. python tools/make_erd.py
6. python -m pytest tests/test_migrations.py
```

Step 6 fails if a model was changed without a migration, if a migration cannot be undone, or if the diagram is out of date.

## Where it stands

- **Done:** 10 tables, one migration (`0001`), the diagram, and tests that keep the three in agreement.
- **Checked on SQLite and on PostgreSQL 16.** CI runs the migration up and down on both, compares the result with the models, and runs the whole test suite on both.
- **Not started:** a PostgreSQL server for development and deployment (Docker Compose), MinIO for the image files (they are in a local folder for now), Redis, the vector database, and the backup and recovery policy.
