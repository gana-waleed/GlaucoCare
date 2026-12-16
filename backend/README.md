# GlaucoCare backend (Track 3)

The API of the GlaucoCare platform, in FastAPI. It implements the contract in [`docs/api-contracts/`](../docs/api-contracts/): 32 operations, REST over JSON.

**Where it stands (16 December 2026).** Fundus only. A photograph can be uploaded, queued, checked for quality, analysed and explained with a heat map; a doctor reviews and signs the report; only then can the patient see it. There are 118 tests. With the model files all of them run; in CI, where the model files are absent, 105 pass and 13 are skipped, on SQLite and again on PostgreSQL. What is not built is listed under [Not built yet](#not-built-yet).

**The model is a stand-in, not the project's model.** It is an EfficientNet-B0 used to prove the pipeline end to end. At its threshold it finds 47% of the glaucoma photographs in its own test set. Do not show its results as the project's results. It is replaced when the Fundus track delivers a model.

## Run it

From `backend/`, with Python 3.12. On Windows:

```
python -m venv .venv
.venv\Scripts\python.exe -m pip install --only-binary :all: --require-hashes -r requirements.lock
.venv\Scripts\python.exe scripts\init_dev.py
.venv\Scripts\python.exe run_dev.py
```

Then open http://localhost:8000/api/v1/docs. That page lists every route and lets you call it: press **Authorize** and paste an access token from `POST /auth/login`.

`init_dev.py` writes `.env` with a fresh secret, builds the tables with the migrations, and creates a demo clinic with one admin and one doctor. Their sign-in details are in `data/dev_credentials.txt`. Nothing in `data/` or `.env` is committed.

### The model

The model files (27 MB) are not kept in git. Without them the API starts and everything except the model works: accounts, patients, consent, reports, the audit log. The model does not: `GET /models/current` answers `503 model_unavailable`, and an uploaded photograph is accepted and kept but its analysis fails at once with `model_unavailable`; run it again once a model is installed. To analyse photographs, put a model package in `backend/models/` and name its folder in `GLAUCOCARE_MODEL_DIR`. A package is a folder with `classifier.onnx`, `localizer.onnx`, `head_weight.npy` and a `model.json` that carries the threshold, the calibration temperature, the abstain band and the quality limits. The server reads every number from `model.json`, never from the code.

## Check it

```
python -m pytest                  118 tests
ruff check .                      lint
python tools/check_contract.py    the contract and its 60 sample files
alembic check                     the models and the migrations agree
python tools/make_erd.py --check  the diagram in database/erd is up to date
python tools/make_lock.py --check requirements.lock matches what is installed
python scripts/smoke.py 8000      the main flow against a running server
```

Thirteen of the tests need the model files, and three of those also need real fundus photographs (set `GLAUCOCARE_TEST_PHOTOS` to a folder that holds them; they are not in the repository because their licences do not allow copying). When either is absent those tests are skipped and say why; the other 105 always run.

The tests use a new SQLite file each. To run them on PostgreSQL instead, set `GLAUCOCARE_TEST_DATABASE_URL`, for example `postgresql+psycopg://postgres@localhost:5432/glaucocare_test`. Everything in that database's `public` schema is deleted before each test, so its name must end in `_test` or the tests refuse to start. CI runs the tests both ways.

The same checks run on GitHub for every push and pull request: `.github/workflows/backend-ci.yml`.

Every response in every test is also validated against the contract, and one test calls each route as each role and compares the answer with the roles the contract lists.

## Layout

| Path | What it holds |
|---|---|
| `app/main.py` | Builds the application and joins the routes. |
| `app/api/` | The routes: `auth`, `users`, `patients` (with consent and link codes), `scans` (upload, analyses, files), `reports` (work list, sign-off, the patient's reports, dashboard), `system` (health, audit log). |
| `app/core/` | `config` (settings from `GLAUCOCARE_*` variables or `.env`), `security` (passwords, tokens, role checks, attempt limits), `errors` (one error shape), `limits` (request-size limits). |
| `app/db/` | `session` (the engine and the per-request session), `migrate` (run the migrations from Python). |
| `app/models/` | The database tables. `analyses` is also the job queue. |
| `app/schemas/` | Request and response bodies, matching the contract. |
| `app/services/` | `audit`, `consent`, `reports` (report rules), `storage` (image files and signed links), `worker` (takes queued analyses and runs the model), `inference/` (the model pipeline). |
| `alembic/` | The migrations. See [`database/README.md`](../database/README.md). |
| `tests/` | The tests. |
| `tools/` | `check_contract`, `make_mocks`, `build_contract_html`, `make_erd`, `make_lock`. |
| `scripts/` | `init_dev`, `smoke`, `live_limits`. |

## What happens to an uploaded photograph

1. `POST /patients/{id}/scans` checks consent, checks the file by its content (JPEG or PNG, at most 15 MB, shortest side at least 512 px, fully decodable), stores it, adds a row to the queue and answers `202` at once.
2. The worker claims the row, finds the optic disc and measures quality. A photograph that is too dark, too bright, blurred, without a visible disc, or not a fundus photograph ends as `ungradable`, with the reasons.
3. Otherwise it runs the classifier and calibrates the score.
4. A probability inside the abstain band ends as `abstained`; otherwise as `screened`, `referable` at or above the threshold. The Grad-CAM++ heat map is saved either way.
5. The worker writes a draft report from a fixed template. The text says what the model did ("flagged this photograph for referral" or "did not flag"), never that an eye is healthy.
6. A doctor adds an assessment and a recommendation, then approves or sends it back. A signed report cannot be edited, and its scan cannot be analysed again.
7. The patient's account lists signed reports only, with no probability, heat map or draft text.

## How the rules are enforced

- **Roles.** Each route names the roles it accepts. The role is read from the database on every call.
- **One organisation cannot see another's data.** An object of another organisation answers `404`, the same as a missing one.
- **Consent.** A scan cannot be uploaded or analysed unless the patient's newest consent record grants it, and the worker checks again before the model runs.
- **Passwords** are hashed with Argon2id. Access tokens are JWTs that last 15 minutes. Refresh tokens are stored only as a hash and work once.
- **Guessing is limited** per email and per caller address.
- **Uploads** are judged by content, never by file name, and a body over the size limit is refused before it is stored.
- **Nothing from the model reaches a patient unsigned,** and only a doctor signs.
- **The audit log** records who did what and when. The API has no route that edits or deletes it.

The security review, its ten findings and what remains open are in [`docs/reports/backend-security-review.md`](../docs/reports/backend-security-review.md).

## Not built yet

Compared with the implementation plan:

| The plan | Here today |
|---|---|
| PostgreSQL | SQLite on a developer's machine. In CI the migrations and all the tests also pass on PostgreSQL 16, but no PostgreSQL server is set up for development or deployment yet. |
| MinIO for images | A local folder, behind one class (`app/services/storage.py`). |
| Redis + Celery for the queue | The `analyses` table is the queue; the worker is a thread, or `python -m app.services.worker` as its own process. |
| Each model as its own service | The model runs inside the backend's worker (`app/services/inference/`). It moves to `ai-services/fundus-service` when that service exists. |
| Roles: admin, clinician, assistant, researcher, patient | admin, doctor, patient. |
| Docker Compose | None. |
| MFA, rate limiting with slowapi, Vault | The attempt limiter is in memory; secrets come from `.env`. |
| OCT, fusion, segmentation, RAG, agents | Nothing: these are other tracks, and the API has no routes for them yet. |

Other limits: audit entries written by two processes in the same microsecond come back in an arbitrary order (within one process the order is kept), no password reset, no email verification, cup-to-disc ratio is always `null` (no segmentation model), the abstain band is a placeholder, and the heat maps have not been reviewed by a clinician.
