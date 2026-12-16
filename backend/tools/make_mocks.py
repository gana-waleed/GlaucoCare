"""Write the sample requests and responses in docs/api-contracts/mocks/.

    python tools/make_mocks.py

Everything here is invented sample data for building screens: the people,
the clinic, the probabilities and the model version are not real results.
One patient ("Omar Fathy") is followed through the whole flow so the files
agree with each other.
"""
import json
import os
import uuid

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
OUT = os.path.abspath(os.path.join(ROOT, "..", "docs", "api-contracts", "mocks"))
os.makedirs(OUT, exist_ok=True)
NS = uuid.UUID("6f1d2c3a-0000-4000-8000-000000000000")


def uid(name):
    return str(uuid.uuid5(NS, name))


def save(name, obj):
    with open(os.path.join(OUT, name), "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, indent=2, ensure_ascii=False)
        f.write("\n")


def page(items, total=None):
    return {"items": items, "page": 1, "page_size": 20, "total": len(items) if total is None else total}


def err(code, message, details=None):
    e = {"code": code, "message": message}
    if details:
        e["details"] = details
    return {"error": e, "request_id": "req_01JD9Z6Q7K"}


ORG = uid("org")
DOCTOR, ADMIN, PATIENT_USER = uid("doctor"), uid("admin"), uid("patient-user")
P1, P2, P3 = uid("patient-1"), uid("patient-2"), uid("patient-3")
SCAN_R, SCAN_L, SCAN_OLD = uid("scan-right"), uid("scan-left"), uid("scan-old")
AN_R, AN_L, AN_OLD = uid("analysis-right"), uid("analysis-left"), uid("analysis-old")
REP_R, REP_L, REP_OLD = uid("report-right"), uid("report-left"), uid("report-old")
STORE = "https://storage.example.com/glaucocare"
MODEL = {"name": "efficientnet_b0", "version": "0.1.0-placeholder"}

organisation = {"id": ORG, "name": "Demo Eye Clinic", "type": "clinic"}
doctor = {
    "id": DOCTOR, "email": "salma.hassan@example.com", "full_name": "Dr. Salma Hassan",
    "phone": "+20 100 000 0001", "role": "doctor", "organisation_id": ORG, "patient_id": None,
    "must_change_password": False,
    "created_at": "2026-11-01T08:00:00Z",
}
admin = {
    "id": ADMIN, "email": "admin@example.com", "full_name": "Clinic Admin", "phone": None,
    "role": "admin", "organisation_id": ORG, "patient_id": None, "must_change_password": False,
    "created_at": "2026-11-01T07:30:00Z",
}
patient_user = {
    "id": PATIENT_USER, "email": "omar.fathy@example.com", "full_name": "Omar Fathy",
    "phone": "+20 100 000 0002", "role": "patient", "organisation_id": None, "patient_id": P1,
    "must_change_password": False,
    "created_at": "2026-11-20T10:00:00Z",
}
patient_user_new = {**patient_user, "patient_id": None}


def tokens(user):
    return {
        "access_token": "eyJhbGciOi...example-access-token",
        "refresh_token": "example-refresh-token-2f9c1b",
        "token_type": "bearer", "expires_in": 900, "user": user,
    }


def patient(pid, name, dob, sex, mrn, consent, last_scan, user_id=None, email=None, risk=None):
    return {
        "id": pid, "organisation_id": ORG, "user_id": user_id, "full_name": name,
        "date_of_birth": dob, "sex": sex, "phone": "+20 100 000 0002" if user_id else None,
        "email": email, "medical_record_number": mrn,
        "risk_factors": risk or {"family_history_glaucoma": None, "diabetes": None,
                                 "hypertension": None, "high_myopia": None},
        "has_active_consent": consent, "last_scan_at": last_scan,
        "created_at": "2026-11-20T09:40:00Z", "updated_at": "2026-11-27T09:30:05Z",
    }


omar = patient(P1, "Omar Fathy", "1968-03-14", "male", "MRN-000123", True, "2026-11-27T09:30:00Z",
               user_id=PATIENT_USER, email="omar.fathy@example.com",
               risk={"family_history_glaucoma": True, "diabetes": False, "hypertension": True, "high_myopia": None})
mona = patient(P2, "Mona Adel", "1975-09-02", "female", "MRN-000124", True, "2026-11-25T11:10:00Z")
karim = patient(P3, "Karim Nabil", "1990-01-21", "male", None, False, None)

consent = {
    "id": uid("consent-1"), "patient_id": P1, "type": "ai_screening", "granted": True,
    "method": "paper", "note": "Signed form kept in the patient's file.",
    "recorded_by": DOCTOR, "recorded_at": "2026-11-20T09:45:00Z",
}


def analysis(aid, scan, status, outcome=None, prob=None, quality=None, started=None, done=None,
             queued="2026-11-27T09:30:05Z", abstain=None, error=None, model=MODEL):
    result = None
    if prob is not None:
        result = {
            "prediction": "referable" if prob >= 0.5 else "non_referable",
            "probability": prob, "threshold": 0.5,
            "heatmap_url": f"{STORE}/heatmaps/{aid}.png?token=example",
            "heatmap_url_expires_at": "2026-11-27T10:30:00Z",
            "cup_to_disc_ratio": None,
        }
    return {
        "id": aid, "scan_id": scan, "status": status, "outcome": outcome,
        "model": model if status != "queued" else None,
        "quality": quality, "result": result, "abstain_reason": abstain, "error": error,
        "queued_at": queued, "started_at": started, "completed_at": done,
    }


GOOD = {"gradable": True, "score": 0.91, "flags": []}
an_queued = analysis(AN_R, SCAN_R, "queued")
an_processing = analysis(AN_R, SCAN_R, "processing", started="2026-11-27T09:30:07Z")
an_screened = analysis(AN_R, SCAN_R, "completed", "screened", 0.87, GOOD,
                       "2026-11-27T09:30:07Z", "2026-11-27T09:30:12Z")
an_ungradable = analysis(AN_R, SCAN_R, "completed", "ungradable", None,
                         {"gradable": False, "score": 0.18, "flags": ["too_dark", "blurred"]},
                         "2026-11-27T09:30:07Z", "2026-11-27T09:30:08Z")
an_abstained = analysis(AN_R, SCAN_R, "completed", "abstained", 0.53,
                        {"gradable": True, "score": 0.64, "flags": []},
                        "2026-11-27T09:30:07Z", "2026-11-27T09:30:12Z", abstain="low_confidence")
an_failed = analysis(AN_R, SCAN_R, "failed", started="2026-11-27T09:30:07Z", done="2026-11-27T09:30:09Z",
                     error={"code": "worker_error", "message": "The analysis could not be completed. Run it again."})
an_left = analysis(AN_L, SCAN_L, "completed", "screened", 0.12, {"gradable": True, "score": 0.88, "flags": []},
                   "2026-11-27T09:32:02Z", "2026-11-27T09:32:07Z", queued="2026-11-27T09:32:00Z")
an_old = analysis(AN_OLD, SCAN_OLD, "completed", "screened", 0.71, {"gradable": True, "score": 0.83, "flags": []},
                  "2026-05-18T10:02:03Z", "2026-05-18T10:02:09Z", queued="2026-05-18T10:02:00Z")


def scan(sid, eye, captured, latest, report):
    return {
        "id": sid, "patient_id": P1, "eye": eye, "captured_at": captured, "uploaded_by": DOCTOR,
        "uploaded_at": captured.replace(":00Z", ":05Z"),
        "image_url": f"{STORE}/scans/{sid}.jpg?token=example",
        "image_url_expires_at": "2026-11-27T10:30:00Z", "width": 2576, "height": 1934,
        "latest_analysis": latest, "report": report,
    }


def report(rid, sid, aid, eye, captured, status, outcome="screened", assessment=None, rec=None,
           notes=None, comment=None, signed_at=None, version=1,
           text="AI screening flagged this photograph for referral (possible glaucoma) (calibrated probability 0.87, "
                "threshold 0.50). Image quality score 0.91. Model efficientnet_b0 0.1.0-placeholder. "
                "This is a screening suggestion, not a diagnosis, and needs clinician review."):
    return {
        "id": rid, "patient_id": P1, "patient_name": "Omar Fathy", "scan_id": sid, "eye": eye,
        "captured_at": captured, "analysis_id": aid, "analysis_outcome": outcome, "status": status,
        "version": version, "draft_text": text, "clinician_assessment": assessment,
        "recommendation": rec, "clinician_notes": notes, "decision_comment": comment,
        "signed_by": DOCTOR if signed_at else None,
        "signed_by_name": "Dr. Salma Hassan" if signed_at else None, "signed_at": signed_at,
        "created_at": captured.replace(":00Z", ":12Z"), "updated_at": signed_at or captured.replace(":00Z", ":12Z"),
    }


NOTES = "Enlarged cup with inferior rim thinning. Refer for OCT and visual field testing."
rep_draft = report(REP_R, SCAN_R, AN_R, "right", "2026-11-27T09:30:00Z", "draft")
rep_changes = report(REP_R, SCAN_R, AN_R, "right", "2026-11-27T09:30:00Z", "changes_requested",
                     comment="Image is off-centre. Please retake and run the analysis again.")
rep_signed = report(REP_R, SCAN_R, AN_R, "right", "2026-11-27T09:30:00Z", "signed", assessment="agree",
                    rec="refer_to_specialist", notes=NOTES, signed_at="2026-11-27T09:41:30Z")
rep_left = report(REP_L, SCAN_L, AN_L, "left", "2026-11-27T09:32:00Z", "draft",
                  text="AI screening did not flag this photograph for referral (calibrated probability 0.12, "
                       "threshold 0.50). Image quality score 0.88. Model efficientnet_b0 0.1.0-placeholder. "
                       "This is a screening suggestion, not a diagnosis, and needs clinician review.")
rep_old = report(REP_OLD, SCAN_OLD, AN_OLD, "right", "2026-05-18T10:02:00Z", "signed", assessment="agree",
                 rec="repeat_imaging", notes="Suspicious disc. Repeat imaging in six months.",
                 signed_at="2026-05-18T10:20:00Z",
                 text="AI screening flagged this photograph for referral (possible glaucoma) (calibrated probability 0.71, "
                      "threshold 0.50). Image quality score 0.83. Model efficientnet_b0 0.1.0-placeholder. "
                      "This is a screening suggestion, not a diagnosis, and needs clinician review.")


def summary(r):
    return {"id": r["id"], "status": r["status"], "signed_at": r["signed_at"]}


scan_new = scan(SCAN_R, "right", "2026-11-27T09:30:00Z", an_queued, None)
scan_right = scan(SCAN_R, "right", "2026-11-27T09:30:00Z", an_screened, summary(rep_draft))
scan_left = scan(SCAN_L, "left", "2026-11-27T09:32:00Z", an_left, summary(rep_left))
scan_old = scan(SCAN_OLD, "right", "2026-05-18T10:02:00Z", an_old, summary(rep_old))


def patient_report(r, result):
    return {
        "id": r["id"], "eye": r["eye"], "captured_at": r["captured_at"], "signed_at": r["signed_at"],
        "doctor_name": "Dr. Salma Hassan", "organisation_name": "Demo Eye Clinic",
        "screening_result": result, "recommendation": r["recommendation"],
        "clinician_notes": r["clinician_notes"],
    }


def audit(n, when, action, rtype, rid, actor=doctor, pid=P1, details=None):
    return {
        "id": uid(f"audit-{n}"), "occurred_at": when, "actor_id": actor["id"], "actor_name": actor["full_name"],
        "actor_role": actor["role"], "action": action, "resource_type": rtype, "resource_id": rid,
        "patient_id": pid, "details": details or {},
    }


FILES = {
    # system
    "health.json": {"status": "ok", "api_version": "0.1.4", "time": "2026-11-27T09:30:00Z"},
    "model_current.json": {**MODEL, "task": "referable_glaucoma_screening", "input_size": 320, "threshold": 0.5,
                           "abstain_band": {"low": 0.4, "high": 0.6}, "loaded_at": "2026-11-27T07:00:00Z"},
    "dashboard.json": {"patients_total": 3, "scans_today": 2, "analyses_in_progress": 0, "reports_pending_review": 2},
    # auth and users
    "req_register.json": {"email": "omar.fathy@example.com", "password": "example-Passw0rd!",
                          "full_name": "Omar Fathy", "phone": "+20 100 000 0002"},
    "req_login.json": {"email": "salma.hassan@example.com", "password": "example-Passw0rd!"},
    "req_refresh.json": {"refresh_token": "example-refresh-token-2f9c1b"},
    "req_password_change.json": {"current_password": "example-Passw0rd!", "new_password": "a-New-example-Passw0rd"},
    "req_me_update.json": {"full_name": "Dr. Salma Hassan", "phone": "+20 100 000 0001"},
    "auth_register_patient.json": tokens(patient_user_new),
    "auth_login_doctor.json": tokens(doctor),
    "me_doctor.json": doctor,
    "me_patient.json": patient_user,
    "me_patient_unlinked.json": patient_user_new,
    "link_code.json": {"code": "K7QM-2XRP", "expires_at": "2026-11-28T09:45:00Z"},
    "req_me_link.json": {"code": "K7QM-2XRP"},
    "organisation.json": organisation,
    "users_list.json": page([admin, doctor]),
    "req_user_create.json": {"email": "salma.hassan@example.com", "full_name": "Dr. Salma Hassan",
                             "role": "doctor", "temporary_password": "example-Passw0rd!"},
    # patients and consent
    "req_patient_create.json": {"full_name": "Omar Fathy", "date_of_birth": "1968-03-14", "sex": "male",
                                "phone": "+20 100 000 0002", "email": "omar.fathy@example.com",
                                "medical_record_number": "MRN-000123",
                                "risk_factors": {"family_history_glaucoma": True, "diabetes": False,
                                                 "hypertension": True}},
    "req_patient_update.json": {"phone": "+20 100 000 0009", "risk_factors": {"diabetes": True}},
    "patient.json": omar,
    "patients_list.json": page([omar, mona, karim]),
    "req_consent_create.json": {"type": "ai_screening", "granted": True, "method": "paper",
                                "note": "Signed form kept in the patient's file."},
    "consent.json": consent,
    "consents_list.json": {"items": [consent]},
    # scans and analyses
    "scan_upload_accepted.json": {"scan": scan_new, "analysis": an_queued},
    "scan.json": scan_right,
    "scans_list.json": page([scan_left, scan_right, scan_old]),
    "analysis_queued.json": an_queued,
    "analysis_processing.json": an_processing,
    "analysis_completed_screened.json": an_screened,
    "analysis_completed_ungradable.json": an_ungradable,
    "analysis_completed_abstained.json": an_abstained,
    "analysis_failed.json": an_failed,
    # reports
    "report_draft.json": rep_draft,
    "report_changes_requested.json": rep_changes,
    "report_signed.json": rep_signed,
    "reports_list.json": page([rep_draft, rep_left]),
    "req_report_update.json": {"version": 1, "clinician_assessment": "agree", "recommendation": "refer_to_specialist",
                               "clinician_notes": NOTES},
    "req_report_decision.json": {"decision": "approve", "version": 1, "comment": None},
    "req_report_decision_changes.json": {"decision": "request_changes", "version": 1,
                                         "comment": "Image is off-centre. Please retake and run the analysis again."},
    "me_reports.json": page([patient_report(rep_signed, "referral_advised"),
                             patient_report(rep_old, "inconclusive")]),      # repeat_imaging -> inconclusive
    # audit
    "audit_logs.json": page([
        audit(5, "2026-11-27T09:41:30Z", "report.approve", "report", REP_R),
        audit(4, "2026-11-27T09:40:10Z", "report.update", "report", REP_R),
        audit(3, "2026-11-27T09:30:12Z", "analysis.run", "analysis", AN_R, details={"model_version": MODEL["version"]}),
        audit(2, "2026-11-27T09:30:05Z", "scan.upload", "scan", SCAN_R, details={"eye": "right"}),
        audit(1, "2026-11-27T09:29:40Z", "patient.read", "patient", P1),
    ]),
    # errors
    "error_validation.json": err("validation_error", "The request body is not valid.",
                                 [{"field": "date_of_birth", "issue": "must be a date in the form YYYY-MM-DD"}]),
    "error_invalid_credentials.json": err("invalid_credentials", "Email or password is wrong."),
    "error_token_expired.json": err("token_expired", "The access token has expired. Call /auth/refresh."),
    "error_forbidden.json": err("forbidden", "Your role may not do this."),
    "error_consent_required.json": err("consent_required", "The patient has no consent in force for AI screening."),
    "error_not_found.json": err("not_found", "No such object."),
    "error_model_unavailable.json": err("model_unavailable", "No model is installed on this server."),
    "error_email_taken.json": err("email_taken", "An account with this email already exists."),
    "error_invalid_link_code.json": err("invalid_link_code", "The link code is wrong, used or expired."),
    "error_already_linked.json": err("already_linked", "This account is already linked to a clinic record."),
    "error_analysis_in_progress.json": err("analysis_in_progress", "An analysis of this scan is still running."),
    "error_report_already_signed.json": err("report_already_signed", "A signed report cannot be changed."),
    "error_report_changed.json": err("report_changed",
                                     "The report was rebuilt from a new analysis. Load it again and review it."),
    "error_password_change_required.json": err("password_change_required",
                                               "Change the temporary password first: POST /me/password."),
    "error_request_too_large.json": err("request_too_large", "The request body is too large."),
    "error_report_incomplete.json": err("report_incomplete",
                                        "Set clinician_assessment and recommendation before approving."),
    "error_file_too_large.json": err("file_too_large", "The image is larger than 15 MB."),
    "error_unsupported_image_type.json": err("unsupported_image_type", "Upload a JPEG or PNG image."),
}

for old in os.listdir(OUT):
    if old.endswith(".json") and old not in FILES:
        os.remove(os.path.join(OUT, old))
for name, obj in FILES.items():
    save(name, obj)
print(len(FILES), "files written to", OUT)
