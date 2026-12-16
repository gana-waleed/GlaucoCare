"""Reports: drafts, clinician sign-off, what a patient may see, and the dashboard."""
import pytest
from test_scans import GOOD_QUALITY, PNG_1X1, consented, model, upload  # noqa: F401  (fixtures and helpers)

from app.models import Report
from app.services import worker
from app.services.inference.engine import Outcome
from app.services.reports import patient_result

MISSING = "00000000-0000-4000-8000-000000000000"
NEW = {"email": "omar.fathy@example.com", "password": "a-long-enough-password", "full_name": "Omar Fathy"}
FILLED = {"version": 1, "clinician_assessment": "agree", "recommendation": "refer_to_specialist",
          "clinician_notes": "Enlarged cup with inferior rim thinning."}


def analysed(app, doctor, patient_id, **form):
    """Upload a scan, run the worker, return (scan id, report)."""
    scan = upload(doctor, patient_id, **form).json()["scan"]
    worker.run_pending(app)
    summary = doctor.get(f"/scans/{scan['id']}", expect=200).json()["report"]
    return scan["id"], doctor.get(f"/reports/{summary['id']}", expect=200).json()


def link(api, doctor, patient_id, email=NEW["email"]):
    """Register a patient account, link it to the clinic record, return its access token."""
    token = api.post("/auth/register", json={**NEW, "email": email}, token=None, expect=201).json()["access_token"]
    code = doctor.post(f"/patients/{patient_id}/link-code", expect=201).json()["code"]
    api.post("/me/link", json={"code": code}, token=token, expect=200)
    return token


# ---------- drafts ----------
def test_a_completed_analysis_gets_a_draft(app, doctor, consented, model):
    scan_id, report = analysed(app, doctor, consented["id"], eye="left")
    assert (report["status"], report["version"], report["analysis_outcome"]) == ("draft", 1, "screened")
    assert (report["scan_id"], report["eye"], report["patient_name"]) == (scan_id, "left", "Omar Fathy")
    assert report["clinician_assessment"] is None and report["signed_by"] is None and report["signed_at"] is None
    text = report["draft_text"]
    assert "flagged this photograph for referral" in text and "probability 0.87" in text and "threshold 0.50" in text
    assert "fake_model 9.9.9" in text and "not a diagnosis" in text
    summary = doctor.get(f"/scans/{scan_id}", expect=200).json()["report"]
    assert summary == {"id": report["id"], "status": "draft", "signed_at": None}


def test_draft_text_says_what_the_analysis_says(app, doctor, consented, model):
    model.script += [
        Outcome("screened", GOOD_QUALITY, "non_referable", 0.12, 0.5, heatmap_png=PNG_1X1),
        Outcome("abstained", GOOD_QUALITY, "referable", 0.53, 0.5, "low_confidence", PNG_1X1),
        Outcome("ungradable", {"gradable": False, "score": 0.0, "flags": ["too_dark", "blurred"]}),
    ]
    texts = [analysed(app, doctor, consented["id"])[1] for _ in range(3)]
    assert "did not flag this photograph" in texts[0]["draft_text"] and "0.12" in texts[0]["draft_text"]
    assert "not confident enough" in texts[1]["draft_text"] and texts[1]["analysis_outcome"] == "abstained"
    assert "could not be graded (too dark, out of focus)" in texts[2]["draft_text"]
    assert "Retake" in texts[2]["draft_text"] and "probability" not in texts[2]["draft_text"]


def test_a_failed_analysis_gets_no_report(app, doctor, consented, model):
    model.script.append(RuntimeError("boom"))
    scan = upload(doctor, consented["id"]).json()["scan"]
    worker.run_pending(app)
    assert doctor.get(f"/scans/{scan['id']}", expect=200).json()["report"] is None
    assert doctor.get("/reports", expect=200).json()["total"] == 0


# ---------- sign-off ----------
def test_fill_approve_and_then_nothing_can_change(app, doctor, consented, model):
    scan_id, report = analysed(app, doctor, consented["id"])
    rid = report["id"]
    filled = doctor.patch(f"/reports/{rid}", json=FILLED, expect=200).json()
    assert filled["clinician_assessment"] == "agree" and filled["status"] == "draft"
    signed = doctor.post(f"/reports/{rid}/decision", json={"decision": "approve", "version": 1}, expect=200).json()
    me = doctor.get("/me").json()
    assert (signed["status"], signed["signed_by"], signed["signed_by_name"]) == ("signed", me["id"], me["full_name"])
    assert signed["signed_at"] and signed["draft_text"] == report["draft_text"]

    for call in (lambda: doctor.patch(f"/reports/{rid}", json={"version": 1, "clinician_notes": "changed"}, expect=409),
                 lambda: doctor.post(f"/reports/{rid}/decision", json={"decision": "approve", "version": 1}, expect=409),
                 lambda: doctor.post(f"/reports/{rid}/decision", json={"decision": "request_changes", "version": 1, "comment": "x"}, expect=409),
                 lambda: doctor.post(f"/scans/{scan_id}/analyses", expect=409)):
        assert call().json()["error"]["code"] == "report_already_signed"
    after = doctor.get(f"/reports/{rid}", expect=200).json()
    assert {k: v for k, v in after.items()} == signed                      # byte for byte what was signed
    assert model.calls == 1                                                # and the model was not run again


def test_approve_needs_an_assessment_and_a_recommendation(app, doctor, consented, model):
    _, report = analysed(app, doctor, consented["id"])
    rid = report["id"]
    for partial in ({}, {"clinician_assessment": "agree"}, {"recommendation": "routine_follow_up"}):
        doctor.patch(f"/reports/{rid}", json={"version": 1, "clinician_assessment": None, "recommendation": None, **partial}, expect=200)
        r = doctor.post(f"/reports/{rid}/decision", json={"decision": "approve", "version": 1}, expect=409)
        assert r.json()["error"]["code"] == "report_incomplete"
    assert doctor.get(f"/reports/{rid}", expect=200).json()["status"] == "draft"
    doctor.patch(f"/reports/{rid}", json={"version": 1, "clinician_assessment": "bad"}, expect=422)
    doctor.patch(f"/reports/{rid}", json={"version": 1, "status": "signed"}, expect=422)             # status is not editable
    doctor.patch(f"/reports/{rid}", json={"version": 1, "draft_text": "rewritten"}, expect=422)      # nor the system's text


def test_request_changes_then_edit_returns_to_draft(app, doctor, consented, model):
    _, report = analysed(app, doctor, consented["id"])
    rid = report["id"]
    for body in ({"decision": "request_changes", "version": 1}, {"decision": "request_changes", "version": 1, "comment": "   "}):
        r = doctor.post(f"/reports/{rid}/decision", json=body, expect=422)
        assert r.json()["error"]["details"][0]["field"] == "comment"
    sent_back = doctor.post(f"/reports/{rid}/decision", expect=200,
                            json={"decision": "request_changes", "version": 1, "comment": "Image is off-centre."}).json()
    assert (sent_back["status"], sent_back["decision_comment"]) == ("changes_requested", "Image is off-centre.")
    edited = doctor.patch(f"/reports/{rid}", json=FILLED, expect=200).json()
    assert edited["status"] == "draft" and edited["decision_comment"] == "Image is off-centre."
    doctor.post(f"/reports/{rid}/decision", json={"decision": "maybe", "version": 1}, expect=422)


def test_a_new_analysis_rebuilds_the_draft_and_clears_the_assessment(app, doctor, consented, model):
    scan_id, report = analysed(app, doctor, consented["id"])
    rid = report["id"]
    doctor.patch(f"/reports/{rid}", json=FILLED, expect=200)
    doctor.post(f"/reports/{rid}/decision", json={"decision": "request_changes", "version": 1, "comment": "Run it again."}, expect=200)
    model.script.append(Outcome("screened", GOOD_QUALITY, "non_referable", 0.20, 0.5, heatmap_png=PNG_1X1))
    again = doctor.post(f"/scans/{scan_id}/analyses", expect=202).json()

    # while the new analysis runs, the old draft cannot be signed
    doctor.patch(f"/reports/{rid}", json=FILLED, expect=200)
    r = doctor.post(f"/reports/{rid}/decision", json={"decision": "approve", "version": 1}, expect=409)
    assert r.json()["error"]["code"] == "analysis_in_progress"

    worker.run_pending(app)
    rebuilt = doctor.get(f"/reports/{rid}", expect=200).json()
    assert (rebuilt["id"], rebuilt["version"], rebuilt["status"]) == (rid, 2, "draft")
    assert rebuilt["analysis_id"] == again["id"] and "did not flag this photograph" in rebuilt["draft_text"]
    assert rebuilt["clinician_assessment"] is None and rebuilt["recommendation"] is None
    assert rebuilt["clinician_notes"] == FILLED["clinician_notes"] and rebuilt["decision_comment"] == "Run it again."
    assert doctor.get("/reports", expect=200).json()["total"] == 1            # still one report for the scan
    # what the doctor prepared against version 1 no longer applies
    for stale in (doctor.patch(f"/reports/{rid}", json=FILLED, expect=409),
                  doctor.post(f"/reports/{rid}/decision", json={"decision": "approve", "version": 1}, expect=409),
                  doctor.post(f"/reports/{rid}/decision", expect=409,
                              json={"decision": "request_changes", "version": 1, "comment": "x"})):
        assert stale.json()["error"]["code"] == "report_changed"
    assert doctor.get(f"/reports/{rid}", expect=200).json() == rebuilt
    doctor.patch(f"/reports/{rid}", json={**FILLED, "version": 2}, expect=200)
    signed = doctor.post(f"/reports/{rid}/decision", json={"decision": "approve", "version": 2}, expect=200).json()
    assert (signed["status"], signed["version"], signed["analysis_id"]) == ("signed", 2, again["id"])


def test_a_signed_report_survives_a_late_analysis(app, db, doctor, consented, model):
    """Belt and braces: even if an analysis row finishes after signing, the signed report is untouched."""
    scan_id, report = analysed(app, doctor, consented["id"])
    doctor.patch(f"/reports/{report['id']}", json=FILLED, expect=200)
    signed = doctor.post(f"/reports/{report['id']}/decision", json={"decision": "approve", "version": 1}, expect=200).json()
    from app.models import Analysis
    db.add(Analysis(scan_id=scan_id))                  # put a job in the queue behind the API's back
    db.commit()
    model.script.append(Outcome("screened", GOOD_QUALITY, "non_referable", 0.05, 0.5, heatmap_png=PNG_1X1))
    assert worker.run_pending(app) == 1
    assert doctor.get(f"/reports/{report['id']}", expect=200).json() == signed


# ---------- who may do what ----------
def test_admin_reads_but_only_a_doctor_edits_and_signs(app, doctor, admin, consented, model):
    _, report = analysed(app, doctor, consented["id"])
    rid = report["id"]
    assert admin.get(f"/reports/{rid}", expect=200).json()["id"] == rid
    assert admin.get("/reports", expect=200).json()["total"] == 1
    admin.patch(f"/reports/{rid}", json=FILLED, expect=403)
    admin.post(f"/reports/{rid}/decision", json={"decision": "approve", "version": 1}, expect=403)
    assert doctor.get(f"/reports/{rid}", expect=200).json()["clinician_assessment"] is None


def test_another_organisation_cannot_reach_a_report(app, api, doctor, consented, model, seeded):
    _, report = analysed(app, doctor, consented["id"])
    other, rid = api.as_user(seeded["doctor_b"]), report["id"]
    other.get(f"/reports/{rid}", expect=404)
    other.patch(f"/reports/{rid}", json=FILLED, expect=404)
    other.post(f"/reports/{rid}/decision", json={"decision": "approve", "version": 1}, expect=404)
    assert other.get("/reports", expect=200).json()["total"] == 0
    assert other.get(f"/reports?patient_id={consented['id']}", expect=200).json()["total"] == 0
    doctor.get(f"/reports/{MISSING}", expect=404)
    assert doctor.get(f"/reports/{rid}", expect=200).json()["status"] == "draft"


# ---------- the patient's side ----------
def test_a_patient_sees_a_report_only_after_it_is_signed(app, api, doctor, consented, model):
    token = link(api, doctor, consented["id"])
    assert api.get("/me/reports", token=token, expect=200).json()["total"] == 0
    _, report = analysed(app, doctor, consented["id"], eye="left", captured_at="2026-11-20T08:00:00Z")
    rid = report["id"]
    doctor.patch(f"/reports/{rid}", json=FILLED, expect=200)
    assert api.get("/me/reports", token=token, expect=200).json()["total"] == 0          # a filled draft is still hidden
    doctor.post(f"/reports/{rid}/decision", json={"decision": "request_changes", "version": 1, "comment": "Check again."}, expect=200)
    assert api.get("/me/reports", token=token, expect=200).json()["total"] == 0          # so is one sent back
    doctor.patch(f"/reports/{rid}", json=FILLED, expect=200)
    doctor.post(f"/reports/{rid}/decision", json={"decision": "approve", "version": 1}, expect=200)

    mine = api.get("/me/reports", token=token, expect=200).json()
    assert mine["total"] == 1
    item = mine["items"][0]
    assert item == {"id": rid, "eye": "left", "captured_at": "2026-11-20T08:00:00Z", "signed_at": item["signed_at"],
                    "doctor_name": doctor.get("/me").json()["full_name"], "organisation_name": "Clinic A",
                    "screening_result": "referral_advised", "recommendation": "refer_to_specialist",
                    "clinician_notes": FILLED["clinician_notes"]}
    # nothing the model produced is in what the patient receives
    assert not {"probability", "heatmap_url", "draft_text", "prediction", "analysis_id"} & set(item)
    assert "0.87" not in str(mine)
    for path in (f"/reports/{rid}", "/reports", f"/scans/{report['scan_id']}", f"/analyses/{report['analysis_id']}"):
        api.get(path, token=token, expect=403)                                           # the staff routes stay closed


def test_patients_see_only_their_own_reports(app, api, doctor, consented, model):
    other = doctor.post("/patients", json={"full_name": "Mona Adel", "date_of_birth": "1975-09-02", "sex": "female"},
                        expect=201).json()
    doctor.post(f"/patients/{other['id']}/consents", json={"type": "ai_screening", "granted": True, "method": "paper"},
                expect=201)
    omar, mona = link(api, doctor, consented["id"]), link(api, doctor, other["id"], "mona@example.com")
    unlinked = api.post("/auth/register", json={**NEW, "email": "nobody@example.com"}, token=None, expect=201).json()
    for pid in (consented["id"], other["id"], other["id"]):
        _, report = analysed(app, doctor, pid)
        doctor.patch(f"/reports/{report['id']}", json=FILLED, expect=200)
        doctor.post(f"/reports/{report['id']}/decision", json={"decision": "approve", "version": 1}, expect=200)
    assert api.get("/me/reports", token=omar, expect=200).json()["total"] == 1
    assert api.get("/me/reports", token=mona, expect=200).json()["total"] == 2
    assert api.get("/me/reports", token=unlinked["access_token"], expect=200).json() == {
        "items": [], "page": 1, "page_size": 20, "total": 0}
    doctor.get("/me/reports", expect=403)                                                 # staff have no "own reports"


@pytest.mark.parametrize("assessment,recommendation,told", [
    ("agree", "refer_to_specialist", "referral_advised"),
    ("disagree", "refer_to_specialist", "referral_advised"),       # the doctor overrules a "no referral" from the model
    ("agree", "routine_follow_up", "no_signs_found"),
    ("disagree", "routine_follow_up", "no_signs_found"),           # the doctor overrules a "referable" from the model
    ("agree", "repeat_imaging", "inconclusive"),
    ("inconclusive", "routine_follow_up", "inconclusive"),
    ("inconclusive", "refer_to_specialist", "inconclusive"),
])
def test_what_the_patient_is_told_follows_the_doctor(assessment, recommendation, told):
    assert patient_result(Report(clinician_assessment=assessment, recommendation=recommendation)) == told


# ---------- lists and counters ----------
def test_work_list_order_and_filters(app, doctor, consented, model):
    ids = [analysed(app, doctor, consented["id"])[1]["id"] for _ in range(3)]
    doctor.patch(f"/reports/{ids[0]}", json=FILLED, expect=200)
    doctor.post(f"/reports/{ids[0]}/decision", json={"decision": "approve", "version": 1}, expect=200)
    doctor.post(f"/reports/{ids[1]}/decision", json={"decision": "request_changes", "version": 1, "comment": "Retake."}, expect=200)
    listed = doctor.get("/reports", expect=200).json()
    assert [r["id"] for r in listed["items"]] == [ids[1], ids[2], ids[0]]        # unsigned oldest first, signed last
    for status, want in (("draft", [ids[2]]), ("changes_requested", [ids[1]]), ("signed", [ids[0]])):
        assert [r["id"] for r in doctor.get(f"/reports?status={status}", expect=200).json()["items"]] == want
    assert doctor.get(f"/reports?patient_id={consented['id']}", expect=200).json()["total"] == 3
    assert doctor.get(f"/reports?patient_id={MISSING}", expect=200).json()["total"] == 0
    assert len(doctor.get("/reports?page_size=2&page=2", expect=200).json()["items"]) == 1
    doctor.get("/reports?status=archived", expect=422)


def test_dashboard_counts_the_callers_organisation_only(app, api, doctor, consented, model, seeded):
    empty = {"patients_total": 0, "scans_today": 0, "analyses_in_progress": 0, "reports_pending_review": 0}
    assert api.as_user(seeded["doctor_b"]).get("/dashboard", expect=200).json() == empty
    assert doctor.get("/dashboard", expect=200).json() == {**empty, "patients_total": 1}
    upload(doctor, consented["id"])
    upload(doctor, consented["id"])
    assert doctor.get("/dashboard", expect=200).json() == {**empty, "patients_total": 1, "scans_today": 2,
                                                           "analyses_in_progress": 2}
    worker.run_pending(app)
    counts = doctor.get("/dashboard", expect=200).json()
    assert counts == {"patients_total": 1, "scans_today": 2, "analyses_in_progress": 0, "reports_pending_review": 2}
    first = doctor.get("/reports", expect=200).json()["items"][0]["id"]
    doctor.patch(f"/reports/{first}", json=FILLED, expect=200)
    doctor.post(f"/reports/{first}/decision", json={"decision": "approve", "version": 1}, expect=200)
    assert doctor.get("/dashboard", expect=200).json()["reports_pending_review"] == 1
    assert api.as_user(seeded["doctor_b"]).get("/dashboard", expect=200).json() == empty


def test_audit_trail_of_a_report(app, api, doctor, admin, consented, model):
    token = link(api, doctor, consented["id"])
    _, report = analysed(app, doctor, consented["id"])
    rid = report["id"]
    doctor.patch(f"/reports/{rid}", json=FILLED, expect=200)
    doctor.post(f"/reports/{rid}/decision", json={"decision": "request_changes", "version": 1, "comment": "Check."}, expect=200)
    doctor.patch(f"/reports/{rid}", json={"version": 1, "clinician_notes": "Checked."}, expect=200)
    doctor.post(f"/reports/{rid}/decision", json={"decision": "approve", "version": 1}, expect=200)
    api.get("/me/reports", token=token, expect=200)
    logs = admin.get(f"/audit-logs?patient_id={consented['id']}&page_size=100", expect=200).json()["items"]
    report_logs = [e for e in logs if e["action"].startswith("report.")]
    assert [e["action"] for e in report_logs] == ["report.read", "report.approve", "report.update",
                                                  "report.request_changes", "report.update", "report.read"]
    assert report_logs[0]["actor_role"] == "patient"                       # the clinic can see the patient looked
    approve = report_logs[1]["details"]
    assert approve == {"version": 1, "analysis_id": report["analysis_id"], "assessment": "agree",
                       "recommendation": "refer_to_specialist"}
    assert report_logs[2]["details"] == {"fields": ["clinician_notes"]}    # field names, never the text itself
    assert "Checked." not in str(logs) and FILLED["clinician_notes"] not in str(logs)
