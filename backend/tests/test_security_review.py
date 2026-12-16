"""One test (or more) for each finding of the independent security review of 27 November 2026.

Each test fails on the code as it was before the fix. The findings are numbered
as in docs/reports/backend-security-review.md.
"""
import io
import threading
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image
from test_reports import FILLED, analysed, link
from test_scans import GOOD_QUALITY, PNG_1X1, consented, model, picture, upload  # noqa: F401  (fixtures and helpers)

from app.core.config import API_PREFIX
from app.models import Report
from app.services import worker
from app.services.inference.engine import Outcome
from conftest import PASSWORD, ContractClient

NEW = {"email": "omar.fathy@example.com", "password": "a-long-enough-password", "full_name": "Omar Fathy"}
GIVE = {"type": "ai_screening", "granted": True, "method": "paper"}


def from_address(app, address):
    """A client whose requests arrive from another network address."""
    return ContractClient(TestClient(app, client=(address, 50000)))


# ---------- 1. report writes are tied to the version that was read ----------
def test_1_a_doctor_cannot_sign_a_draft_they_have_not_seen(app, doctor, admin, consented, model):
    """Scenario c of the finding, with no race: version 1 is on the doctor's screen, an admin
    runs the model again, and the doctor's edit and approval were being accepted against version 2."""
    scan_id, report = analysed(app, doctor, consented["id"])
    rid = report["id"]
    model.script.append(Outcome("screened", GOOD_QUALITY, "non_referable", 0.10, 0.5, heatmap_png=PNG_1X1))
    admin.post(f"/scans/{scan_id}/analyses", expect=202)
    worker.run_pending(app)
    assert doctor.patch(f"/reports/{rid}", json=FILLED, expect=409).json()["error"]["code"] == "report_changed"
    r = doctor.post(f"/reports/{rid}/decision", json={"decision": "approve", "version": 1}, expect=409)
    assert r.json()["error"]["code"] == "report_changed"
    now = doctor.get(f"/reports/{rid}", expect=200).json()
    assert (now["status"], now["version"], now["clinician_assessment"]) == ("draft", 2, None)
    doctor.patch(f"/reports/{rid}", json={"clinician_notes": "no version"}, expect=422)      # version is required
    doctor.post(f"/reports/{rid}/decision", json={"decision": "approve"}, expect=422)
    # Even once version 2 is complete, a decision that names version 1 is refused: it was made about another draft.
    doctor.patch(f"/reports/{rid}", json={**FILLED, "version": 2}, expect=200)
    for body in ({"decision": "approve", "version": 1}, {"decision": "request_changes", "version": 1, "comment": "x"}):
        assert doctor.post(f"/reports/{rid}/decision", json=body, expect=409).json()["error"]["code"] == "report_changed"
    assert doctor.get(f"/reports/{rid}", expect=200).json()["status"] == "draft"
    doctor.post(f"/reports/{rid}/decision", json={"decision": "approve", "version": 2}, expect=200)


def test_1_signing_while_the_worker_rebuilds_never_freezes_a_wrong_report(app, db, doctor, consented, model):
    """Scenarios a and b: clients keep sending "fill" and "approve" for version 1 while reruns complete.
    Whatever the timing, a signed report must hold an assessment and a recommendation, and the audit
    entry of the approval must describe the row that was signed."""
    scan_id, report = analysed(app, doctor, consented["id"])
    rid, stop = report["id"], threading.Event()
    token = doctor.token

    def hammer():
        mine = ContractClient(doctor.client)
        mine.token = token
        while not stop.is_set():
            current = mine.get(f"/reports/{rid}").json()
            if current["status"] == "signed":
                return
            mine.patch(f"/reports/{rid}", json={**FILLED, "version": current["version"]})
            mine.post(f"/reports/{rid}/decision", json={"decision": "approve", "version": current["version"]})

    with ThreadPoolExecutor(3) as pool:
        jobs = [pool.submit(hammer) for _ in range(3)]
        for _ in range(40):
            r = doctor.post(f"/scans/{scan_id}/analyses")
            if r.status_code == 409 and r.json()["error"]["code"] == "report_already_signed":
                break
            worker.run_pending(app)
        stop.set()
        for job in jobs:
            job.result()                         # re-raises a contract violation seen inside a thread

    db.expire_all()
    stored = db.get(Report, rid)
    if stored.status == "signed":
        assert stored.clinician_assessment == "agree" and stored.recommendation == "refer_to_specialist"
        assert stored.signed_by_name and stored.signed_at
        from app.models import AuditLog
        entry = db.query(AuditLog).filter_by(action="report.approve", resource_id=rid).one()
        assert entry.details["version"] == stored.version and entry.details["analysis_id"] == stored.analysis_id
    else:
        assert stored.status == "draft"


# ---------- 2. withdrawing consent stops analysis of stored scans ----------
def test_2_no_new_analysis_after_consent_is_withdrawn(app, doctor, consented, model):
    scan = upload(doctor, consented["id"]).json()["scan"]
    worker.run_pending(app)
    doctor.post(f"/patients/{consented['id']}/consents", json={**GIVE, "granted": False}, expect=201)
    r = doctor.post(f"/scans/{scan['id']}/analyses", expect=403)
    assert r.json()["error"]["code"] == "consent_required" and model.calls == 1


def test_2_a_queued_job_does_not_run_after_consent_is_withdrawn(app, doctor, admin, consented, model):
    body = upload(doctor, consented["id"]).json()
    doctor.post(f"/patients/{consented['id']}/consents", json={**GIVE, "granted": False}, expect=201)
    assert worker.run_pending(app) == 1
    result = doctor.get(f"/analyses/{body['analysis']['id']}", expect=200).json()
    assert (result["status"], result["result"], result["error"]["code"]) == ("failed", None, "consent_withdrawn")
    assert model.calls == 0                                              # the model never saw the photograph
    assert doctor.get(f"/scans/{body['scan']['id']}", expect=200).json()["report"] is None
    logs = admin.get("/audit-logs?action=analysis.run", expect=200).json()["items"]
    assert logs[0]["details"]["reason"] == "consent_withdrawn"


# ---------- 3. an oversized body is refused before it is stored ----------
def test_3_oversized_upload_is_refused_before_sign_in_is_even_checked(app, api):
    big = b"\0" * (20 * 1024 * 1024)
    path = f"{API_PREFIX}/patients/00000000-0000-4000-8000-000000000000/scans"
    r = api.client.post(path, files={"file": ("x.jpg", big, "image/jpeg")}, data={"eye": "right"})
    assert r.status_code == 413 and r.json()["error"]["code"] == "file_too_large"       # not 401: nothing was read

    def chunks():                                   # no Content-Length: the body is counted as it arrives
        yield b'--x\r\nContent-Disposition: form-data; name="file"; filename="x.jpg"\r\nContent-Type: image/jpeg\r\n\r\n'
        for _ in range(20):
            yield b"\0" * (1024 * 1024)
        yield b"\r\n--x--\r\n"

    r = api.client.post(path, content=chunks(), headers={"Content-Type": "multipart/form-data; boundary=x"})
    assert r.status_code == 413 and r.json()["error"]["code"] == "file_too_large"


def test_3_oversized_json_is_refused_on_any_route(api):
    r = api.client.post(f"{API_PREFIX}/auth/login", content=b'{"email": "' + b"a" * 400_000 + b'"}',
                        headers={"Content-Type": "application/json"})
    assert r.status_code == 413 and r.json()["error"]["code"] == "request_too_large"
    assert r.json()["request_id"].startswith("req_")
    api.post("/auth/login", json={"email": "nobody@example.com", "password": "x" * 20}, token=None, expect=401)


# ---------- 4. the sign-in limiter ----------
def test_4_parallel_guesses_cannot_outrun_the_limit(api, seeded):
    bad = {"email": seeded["doctor_a"], "password": "wrong-password"}
    with ThreadPoolExecutor(12) as pool:
        codes = list(pool.map(lambda _: api.client.post(f"{API_PREFIX}/auth/login", json=bad).status_code, range(24)))
    assert codes.count(401) == 5 and codes.count(429) == 19, codes


def test_4_a_guesser_does_not_lock_the_owner_out_from_elsewhere(app, api, seeded):
    with TestClient(app, client=("203.0.113.9", 50000)) as raw:
        attacker = ContractClient(raw)
        for _ in range(5):
            attacker.post("/auth/login", json={"email": seeded["doctor_a"], "password": "wrong-password"}, token=None, expect=401)
        attacker.post("/auth/login", json={"email": seeded["doctor_a"], "password": PASSWORD}, token=None, expect=429)
    api.post("/auth/login", json={"email": seeded["doctor_a"], "password": PASSWORD}, token=None, expect=200)


def test_4_changing_address_does_not_give_unlimited_guesses(app, seeded):
    statuses = []
    for n in range(6):                              # 6 addresses x 5 guesses = 30, over the per-email cap of 20
        with TestClient(app, client=(f"203.0.113.{n}", 50000)) as raw:
            for _ in range(5):
                statuses.append(raw.post(f"{API_PREFIX}/auth/login",
                                         json={"email": seeded["doctor_a"], "password": "wrong-password"}).status_code)
    assert statuses.count(401) == 20 and statuses.count(429) == 10


# ---------- 5. the admin's temporary password ----------
def test_5_an_admin_made_account_cannot_act_until_its_owner_sets_a_password(app, api, admin, doctor, consented, model):
    _, report = analysed(app, doctor, consented["id"])
    doctor.patch(f"/reports/{report['id']}", json=FILLED, expect=200)
    admin.post("/users", expect=201, json={"email": "shadow@example.com", "full_name": "Dr. Shadow", "role": "doctor",
                                           "temporary_password": PASSWORD})
    shadow = api.as_user("shadow@example.com")
    for call in (lambda: shadow.post(f"/reports/{report['id']}/decision", json={"decision": "approve", "version": 1}, expect=403),
                 lambda: shadow.get(f"/reports/{report['id']}", expect=403),
                 lambda: shadow.get("/patients", expect=403)):
        assert call().json()["error"]["code"] == "password_change_required"
    assert doctor.get(f"/reports/{report['id']}", expect=200).json()["status"] == "draft"


def test_5_changing_a_password(api, admin, seeded):
    me = api.as_user(seeded["doctor_a"])
    first = api.login(seeded["doctor_a"])
    wrong = me.post("/me/password", json={"current_password": "not-my-password", "new_password": "a-brand-new-password"}, expect=401)
    assert wrong.json()["error"]["code"] == "invalid_credentials"
    me.post("/me/password", json={"current_password": PASSWORD, "new_password": "short"}, expect=422)
    me.post("/me/password", json={"current_password": PASSWORD, "new_password": PASSWORD}, expect=422)
    pair = me.post("/me/password", json={"current_password": PASSWORD, "new_password": "a-brand-new-password"}, expect=200).json()
    api.post("/auth/login", json={"email": seeded["doctor_a"], "password": PASSWORD}, token=None, expect=401)
    api.post("/auth/login", json={"email": seeded["doctor_a"], "password": "a-brand-new-password"}, token=None, expect=200)
    # every other session of the account is signed out; the new pair works
    api.post("/auth/refresh", json={"refresh_token": first["refresh_token"]}, token=None, expect=401)
    api.post("/auth/refresh", json={"refresh_token": pair["refresh_token"]}, token=None, expect=200)
    assert admin.get("/audit-logs?action=auth.password_change", expect=200).json()["total"] == 1
    api.post("/me/password", json={"current_password": PASSWORD, "new_password": "x" * 12}, token=None, expect=401)


# ---------- 6. link-code guessing and free accounts ----------
def test_6_more_accounts_do_not_buy_more_guesses(api, doctor, patient):
    code = doctor.post(f"/patients/{patient['id']}/link-code", expect=201).json()["code"]
    statuses = []
    for n in range(5):                              # 5 accounts x 5 guesses = 25, over the per-address cap of 20
        token = api.post("/auth/register", json={**NEW, "email": f"guess{n}@example.com"}, token=None, expect=201).json()["access_token"]
        for _ in range(5):
            statuses.append(api.post("/me/link", json={"code": "AAAA-AAAA"}, token=token).status_code)
    assert statuses.count(400) == 20 and statuses.count(429) == 5
    fresh = api.post("/auth/register", json={**NEW, "email": "last@example.com"}, token=None, expect=201).json()["access_token"]
    api.post("/me/link", json={"code": code}, token=fresh, expect=429)       # even the right code, from this address


def test_6_registrations_from_one_address_are_capped(api):
    statuses = [api.post("/auth/register", json={**NEW, "email": f"u{n}@example.com"}, token=None).status_code
                for n in range(12)]
    assert statuses == [201] * 10 + [429] * 2


# ---------- 7. a refresh token is spent once, even by two requests at the same moment ----------
def test_7_one_refresh_token_cannot_be_spent_twice_in_parallel(api, seeded):
    for _ in range(5):
        token = api.login(seeded["doctor_a"])["refresh_token"]
        with ThreadPoolExecutor(8) as pool:
            codes = list(pool.map(lambda _: api.client.post(f"{API_PREFIX}/auth/refresh",
                                                            json={"refresh_token": token}).status_code, range(8)))
        assert codes.count(200) == 1 and codes.count(401) == 7, codes


# ---------- 8. a malformed signature is a 404, not a server error ----------
def test_8_odd_signatures_on_file_links_are_refused_cleanly(api):
    base = f"{API_PREFIX}/files/heatmaps/00000000-0000-0000-0000-000000000000.png?exp=9999999999&sig="
    for sig in ("é", "%C3%A9" * 32, "", "0" * 63, "0" * 65, "G" * 64, "../" * 20):
        r = api.client.get(base + sig)
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found", sig


# ---------- 9. the signer's name is frozen with the report ----------
def test_9_renaming_after_signing_does_not_change_a_signed_report(app, api, doctor, consented, model):
    token = link(api, doctor, consented["id"])
    name = doctor.get("/me").json()["full_name"]
    _, report = analysed(app, doctor, consented["id"])
    doctor.patch(f"/reports/{report['id']}", json=FILLED, expect=200)
    doctor.post(f"/reports/{report['id']}/decision", json={"decision": "approve", "version": 1}, expect=200)
    doctor.patch("/me", json={"full_name": "Prof. Somebody Else"}, expect=200)
    assert doctor.get(f"/reports/{report['id']}", expect=200).json()["signed_by_name"] == name
    assert api.get("/me/reports", token=token, expect=200).json()["items"][0]["doctor_name"] == name


# ---------- 10. a small file that unpacks to a huge image ----------
def test_10_a_small_file_with_sixty_megapixels_is_refused(doctor, consented, model):
    out = io.BytesIO()
    Image.fromarray(np.zeros((7745, 7745, 3), np.uint8)).save(out, "PNG")
    assert len(out.getvalue()) < 300_000                                  # a small file ...
    r = upload(doctor, consented["id"], out.getvalue(), expect=422)       # ... that would decode to 180 MB
    assert "pixels" in r.json()["error"]["details"][0]["issue"]
    upload(doctor, consented["id"], picture(5000, 5000))                  # an honest 25-megapixel photograph is fine
