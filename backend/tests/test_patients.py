"""Patients, consent, link codes, the audit log and the wall between organisations."""
from datetime import timedelta

from conftest import PATIENT

MISSING = "00000000-0000-4000-8000-000000000000"
NEW = {"email": "omar.fathy@example.com", "password": "a-long-enough-password", "full_name": "Omar Fathy"}


def test_create_and_read_a_patient(doctor, patient, seeded):
    assert patient["organisation_id"] == seeded["org_a"] and patient["user_id"] is None
    assert patient["risk_factors"] == {"family_history_glaucoma": True, "diabetes": False,
                                       "hypertension": None, "high_myopia": None}
    assert patient["has_active_consent"] is False and patient["last_scan_at"] is None
    assert doctor.get(f"/patients/{patient['id']}", expect=200).json() == patient


def test_bad_patient_data_is_refused(doctor):
    for change in ({"date_of_birth": "14/03/1968"}, {"date_of_birth": "2999-01-01"}, {"sex": "other"},
                   {"full_name": ""}, {"nickname": "x"}, {"risk_factors": {"smoker": True}}):
        r = doctor.post("/patients", json={**PATIENT, **change}, expect=422)
        assert r.json()["error"]["details"], change
    doctor.post("/patients", json={"full_name": "No Birth Date", "sex": "male"}, expect=422)


def test_update_changes_only_what_was_sent(doctor, patient):
    body = doctor.patch(f"/patients/{patient['id']}", json={"phone": "+20 100 000 0009",
                                                            "risk_factors": {"diabetes": True}}, expect=200).json()
    assert body["phone"] == "+20 100 000 0009" and body["full_name"] == "Omar Fathy"
    assert body["risk_factors"] == {"family_history_glaucoma": True, "diabetes": True,
                                    "hypertension": None, "high_myopia": None}
    assert doctor.patch(f"/patients/{patient['id']}", json={"phone": None}, expect=200).json()["phone"] is None
    doctor.patch(f"/patients/{patient['id']}", json={"full_name": None}, expect=422)     # name cannot be emptied
    doctor.patch(f"/patients/{patient['id']}", json={"organisation_id": MISSING}, expect=422)


def test_list_search_and_pages(doctor):
    for name, mrn in (("Omar Fathy", "MRN-1"), ("Omar Nabil", "MRN-2"), ("Mona Adel", "X-9"), ("100% Test", None)):
        doctor.post("/patients", json={**PATIENT, "full_name": name, "medical_record_number": mrn}, expect=201)
    assert doctor.get("/patients", expect=200).json()["total"] == 4
    assert {p["full_name"] for p in doctor.get("/patients?search=omar", expect=200).json()["items"]} == {"Omar Fathy", "Omar Nabil"}
    assert [p["full_name"] for p in doctor.get("/patients?search=x-9", expect=200).json()["items"]] == ["Mona Adel"]
    # a % typed by the user is a plain character, not a wildcard that matches everyone
    assert doctor.get("/patients?search=%25", expect=200).json()["total"] == 0
    assert [p["full_name"] for p in doctor.get("/patients?search=100%25", expect=200).json()["items"]] == ["100% Test"]
    first = doctor.get("/patients?page=1&page_size=3", expect=200).json()
    second = doctor.get("/patients?page=2&page_size=3", expect=200).json()
    assert len(first["items"]) == 3 and len(second["items"]) == 1 and first["total"] == second["total"] == 4
    assert not {p["id"] for p in first["items"]} & {p["id"] for p in second["items"]}
    doctor.get("/patients?page_size=101", expect=422)
    doctor.get("/patients?page=0", expect=422)


def test_another_organisation_cannot_see_or_touch_a_patient(api, doctor, patient, seeded):
    other = api.as_user(seeded["doctor_b"])
    pid = patient["id"]
    assert other.get("/patients", expect=200).json()["total"] == 0
    for r in (other.get(f"/patients/{pid}", expect=404),
              other.patch(f"/patients/{pid}", json={"full_name": "Changed"}, expect=404),
              other.get(f"/patients/{pid}/consents", expect=404),
              other.post(f"/patients/{pid}/consents", json={"type": "ai_screening", "granted": True, "method": "paper"}, expect=404),
              other.post(f"/patients/{pid}/link-code", expect=404)):
        # exactly the answer given for a patient that does not exist
        assert r.json()["error"] == doctor.get(f"/patients/{MISSING}", expect=404).json()["error"]
    assert doctor.get(f"/patients/{pid}", expect=200).json()["full_name"] == "Omar Fathy"
    doctor.get("/patients/not-a-uuid", expect=422)


def test_consent_is_append_only_and_the_newest_row_counts(doctor, patient):
    path = f"/patients/{patient['id']}/consents"
    give = {"type": "ai_screening", "granted": True, "method": "paper", "note": "Signed form on file."}
    first = doctor.post(path, json=give, expect=201).json()
    assert first["granted"] is True and first["recorded_by"] == doctor.get("/me").json()["id"]
    assert doctor.get(f"/patients/{patient['id']}", expect=200).json()["has_active_consent"] is True
    doctor.post(path, json={"type": "ai_screening", "granted": False, "method": "verbal"}, expect=201)
    assert doctor.get(f"/patients/{patient['id']}", expect=200).json()["has_active_consent"] is False
    history = doctor.get(path, expect=200).json()["items"]
    assert [c["granted"] for c in history] == [False, True]         # newest first, nothing overwritten
    doctor.post(path, json={**give, "type": "marketing"}, expect=422)


def test_link_code_ties_a_patient_account_to_the_record(api, doctor, patient):
    code = doctor.post(f"/patients/{patient['id']}/link-code", expect=201).json()["code"]
    assert len(code) == 9 and code[4] == "-"
    token = api.post("/auth/register", json=NEW, token=None, expect=201).json()["access_token"]
    assert api.get("/me", token=token, expect=200).json()["patient_id"] is None
    linked = api.post("/me/link", json={"code": code.lower().replace("-", "")}, token=token, expect=200).json()
    assert linked["patient_id"] == patient["id"]
    assert doctor.get(f"/patients/{patient['id']}", expect=200).json()["user_id"] == linked["id"]
    # the account and the record are both taken now
    assert api.post("/me/link", json={"code": code}, token=token, expect=409).json()["error"]["code"] == "already_linked"
    assert doctor.post(f"/patients/{patient['id']}/link-code", expect=409).json()["error"]["code"] == "already_linked"


def test_registering_with_a_patients_email_links_nothing(api, doctor):
    """The 0.1.0 draft linked by matching email; emails are not verified, so that leaked records."""
    record = doctor.post("/patients", json={**PATIENT, "email": NEW["email"]}, expect=201).json()
    user = api.post("/auth/register", json=NEW, token=None, expect=201).json()["user"]
    assert user["patient_id"] is None
    assert doctor.get(f"/patients/{record['id']}", expect=200).json()["user_id"] is None


def test_link_code_works_once_and_a_new_code_cancels_the_old(api, doctor, patient):
    old = doctor.post(f"/patients/{patient['id']}/link-code", expect=201).json()["code"]
    new = doctor.post(f"/patients/{patient['id']}/link-code", expect=201).json()["code"]
    one = api.post("/auth/register", json=NEW, token=None, expect=201).json()["access_token"]
    two = api.post("/auth/register", json={**NEW, "email": "second@example.com"}, token=None, expect=201).json()["access_token"]
    assert api.post("/me/link", json={"code": old}, token=one, expect=400).json()["error"]["code"] == "invalid_link_code"
    api.post("/me/link", json={"code": new}, token=one, expect=200)
    api.post("/me/link", json={"code": new}, token=two, expect=400)           # already used by someone else


def test_expired_link_code_is_refused(api, db, doctor, patient):
    from app.models import LinkCode, utcnow
    code = doctor.post(f"/patients/{patient['id']}/link-code", expect=201).json()["code"]
    db.query(LinkCode).update({"expires_at": utcnow() - timedelta(minutes=1)})
    db.commit()
    token = api.post("/auth/register", json=NEW, token=None, expect=201).json()["access_token"]
    api.post("/me/link", json={"code": code}, token=token, expect=400)


def test_guessing_link_codes_is_cut_off(api, doctor, patient):
    code = doctor.post(f"/patients/{patient['id']}/link-code", expect=201).json()["code"]
    token = api.post("/auth/register", json=NEW, token=None, expect=201).json()["access_token"]
    for _ in range(5):
        api.post("/me/link", json={"code": "AAAA-AAAA"}, token=token, expect=400)
    assert api.post("/me/link", json={"code": code}, token=token, expect=429).json()["error"]["code"] == "rate_limited"


def test_staff_cannot_use_the_patient_link_route(doctor):
    doctor.post("/me/link", json={"code": "AAAA-AAAA"}, expect=403)


def test_audit_log_records_who_did_what(api, doctor, admin, patient, seeded):
    pid = patient["id"]
    doctor.get(f"/patients/{pid}", expect=200)
    doctor.patch(f"/patients/{pid}", json={"phone": "+20 100 000 0009"}, expect=200)
    doctor.post(f"/patients/{pid}/consents", json={"type": "ai_screening", "granted": True, "method": "paper"}, expect=201)
    api.post("/auth/login", json={"email": seeded["doctor_a"], "password": "wrong-password"}, token=None, expect=401)

    doctor.get("/audit-logs", expect=403)                              # admins only
    logs = admin.get(f"/audit-logs?patient_id={pid}&page_size=100", expect=200).json()["items"]
    assert [e["action"] for e in logs] == ["consent.record", "patient.update", "patient.read", "patient.create"]
    doctor_id = doctor.get("/me").json()["id"]
    assert {e["actor_id"] for e in logs} == {doctor_id} and {e["actor_role"] for e in logs} == {"doctor"}
    assert logs[1]["details"] == {"fields": ["phone"]}                 # which fields, never the values
    failed = admin.get("/audit-logs?action=auth.login_failed", expect=200).json()
    assert failed["total"] == 1 and failed["items"][0]["actor_id"] == doctor_id
    assert admin.get(f"/audit-logs?actor_id={doctor_id}&action=patient.create", expect=200).json()["total"] == 1
    admin.get("/audit-logs?action=made.up", expect=422)
    # the other organisation's admin sees none of it
    other = api.as_user(seeded["admin_b"]).get("/audit-logs?page_size=100", expect=200).json()["items"]
    assert all(e["patient_id"] != pid and e["actor_id"] != doctor_id for e in other)


def test_audit_log_cannot_be_written_or_deleted_through_the_api(app):
    methods = set()
    for path, item in app.openapi()["paths"].items():
        if "audit" in path:
            methods |= set(item)
    assert methods == {"get"}


def test_unknown_route_uses_the_contract_error_shape(api):
    r = api.client.get("/api/v1/nothing-here")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found" and r.json()["request_id"].startswith("req_")
    assert r.headers["X-Request-ID"] == r.json()["request_id"]
