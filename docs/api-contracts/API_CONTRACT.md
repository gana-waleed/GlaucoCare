# GlaucoCare API contract

Draft 0.1.4, 16 December 2026. Status: **proposed to the app team, waiting for their review.** The backend implements every operation in it (see the project README).

This is the agreement between the backend and the apps that talk to it (the mobile app and any web page). Once both sides accept it, the frontend can be built on the sample files in `mocks/` while the backend is built behind the same contract, and the two are joined at the end.

| File | What it is |
|---|---|
| `openapi.yaml` | The exact contract: every request, every response, every field. If this guide and the YAML disagree, the YAML wins. |
| `contract.html` | The same contract as a page you can open in a browser (needs internet to load its viewer). |
| `mocks/*.json` | One sample file for each request and response. All data in them is invented. |
| `API_CONTRACT.md` | This guide: the flows, the rules and the open questions. |

Seven points are **assumptions** the backend side made because the project documents do not settle them. They are marked A1 to A7 and listed in section 7. Please confirm or correct each one.

## 1. Basics

- Base address: `http://localhost:8000/api/v1` during development.
- Bodies are JSON, except the image upload, which is `multipart/form-data`.
- IDs are UUID strings. Times are ISO 8601 in UTC: `2026-11-27T09:30:00Z`. Dates are `YYYY-MM-DD`.
- Every call except `/health`, `/auth/register`, `/auth/login` and `/auth/refresh` needs the header `Authorization: Bearer <access_token>`.
- Lists take `page` (from 1) and `page_size` (default 20, at most 100) and return `{ items, page, page_size, total }`.
- A field that can be empty is sent as `null`. It is not left out.
- New fields may be added to responses later without a version change, so ignore fields you do not know.

## 2. Signing in

1. `POST /auth/login` with email and password returns `access_token` (valid 15 minutes), `refresh_token` and the `user`.
2. Send the access token with every call.
3. When a call answers `401` with code `token_expired`, call `POST /auth/refresh` with the refresh token, store the new pair and repeat the call once. Each refresh token works one time only.
4. If the refresh also answers `401`, send the user to the sign-in screen.
5. `POST /auth/logout` cancels the refresh token.

`user.role` decides which screens to show: `patient`, `doctor` or `admin` (A1).

If `user.must_change_password` is `true`, show the change-password screen before anything else. A staff account made by an admin starts that way: the admin's password is only for the first sign-in, and until `POST /me/password` succeeds every other call answers `403 password_change_required`. `POST /me/password` answers with a new token pair; store it in place of the old one.

Patients create their own account with `POST /auth/register`. Doctor and admin accounts are created by an admin with `POST /users` (A4).

A new patient account sees nothing until it is linked to the patient's record at a clinic. Staff create a one-time code with `POST /patients/{patient_id}/link-code` and give it to the patient in person; the patient types it into the app, which calls `POST /me/link`. The code works once and expires after 24 hours (A7). Until then `user.patient_id` is `null` and `/me/reports` is empty.

## 3. The main flow: from photograph to signed report

```
App                                   API                         Worker
 |  POST /patients/{id}/scans  ------> |  stores image, queues job   |
 |  <----- 202  scan + analysis        |                             |
 |         (status: queued)            |  -------- job ------------> |
 |                                     |                             | quality gate
 |  GET /analyses/{id}  -------------> |                             | disc crop
 |  <----- 200 status: processing      |                             | model + calibration
 |         Retry-After: 2              |                             | Grad-CAM++
 |  GET /analyses/{id}  -------------> |  <------- result ---------- |
 |  <----- 200 status: completed       |  creates a draft report     |
 |                                     |                             |
 |  GET /reports/{id}                  |                             |
 |  PATCH /reports/{id}                |                             |
 |  POST /reports/{id}/decision        |  signed -> patient can see  |
```

Step by step, for the doctor's screens:

1. **Consent first.** A scan can be uploaded only if the patient's newest consent record has `granted: true`. Check `patient.has_active_consent`. If it is false, show the consent screen and call `POST /patients/{id}/consents`. Uploading without consent answers `403 consent_required`. Withdrawing consent later also stops new analyses of photographs that are already stored, and an analysis still waiting in the queue ends as `failed` with `error.code` `consent_withdrawn`.
2. **Upload.** `POST /patients/{id}/scans` with the fields `file`, `eye` (`right` or `left`) and optionally `captured_at`. JPEG or PNG, at most 15 MB, shortest side at least 512 px. The answer is `202` at once, with the `scan` and an `analysis` whose `status` is `queued`. The model has not run yet.
3. **Wait.** Call `GET /analyses/{analysis_id}` again after the number of seconds in the `Retry-After` header (use 2 seconds if the header is missing). Stop when `status` is `completed` or `failed`. If it takes longer than 60 seconds, stop polling, tell the user it is still being analysed, and let them leave the screen: the result is not lost and `GET /scans/{scan_id}` shows it later.
4. **Read the outcome.** When `status` is `completed`, `outcome` is one of three:

| `outcome` | Meaning | What to show |
|---|---|---|
| `screened` | The model produced a suggestion. | `result.prediction`, `result.probability`, the heat map from `result.heatmap_url`, and the model version. |
| `ungradable` | The image failed the quality gate. `result` is `null`. | "Image quality too low", the reasons from `quality.flags`, and a button to retake the photograph. |
| `abstained` | The model was not confident enough. | "Needs clinician review". The probability and heat map are there for the doctor, but do not present them as a finding. |

   When `status` is `failed`, show `error.message` and offer `POST /scans/{scan_id}/analyses` to run it again. `error.code` says why: `worker_error`, `worker_timeout`, `consent_withdrawn`, or `model_unavailable` when the server has no model installed (the photograph is kept; running it again only helps once a model is in place).
5. **Review.** Each scan has one report. A report in status `draft` is created when the scan's first analysis completes, including `ungradable` and `abstained`. A later analysis of the same scan rebuilds that draft: `version` goes up by one, `draft_text` and `analysis_id` change, and `clinician_assessment` and `recommendation` are cleared because they were about the previous analysis. A failed analysis creates and changes nothing. `GET /reports?status=draft` is the doctor's work list. `draft_text` is written by the system and cannot be edited. The doctor fills `clinician_assessment`, `recommendation` and `clinician_notes` with `PATCH /reports/{id}`. Every edit and every decision must carry the `version` of the report that is on the screen. If a new analysis has rebuilt the draft in the meantime, the answer is `409 report_changed`: load the report again and let the doctor review the new draft. This is what stops a doctor from signing a result they have not seen.
6. **Decide.** `POST /reports/{id}/decision`:
   - `approve` signs the report. It needs `clinician_assessment` and `recommendation` to be set, otherwise the answer is `409 report_incomplete`. While a new analysis of the scan is still running the answer is `409 analysis_in_progress`. Once signed, the scan cannot be analysed again (`409 report_already_signed`); upload a new scan instead. A signed report can never be changed again (`409 report_already_signed`), and from this moment the patient can see it.
   - `request_changes` needs a `comment`. The report moves to `changes_requested` and stays hidden from the patient. Editing it, or running a new analysis of the scan, moves it back to `draft` (A6).

### Status values

| Object | Values |
|---|---|
| Analysis `status` | `queued` → `processing` → `completed` or `failed` |
| Analysis `outcome` | `null` until completed, then `screened`, `ungradable` or `abstained` |
| Report `status` | `draft` → `signed`, or `draft` → `changes_requested` → `draft` |

### The words on screen matter

`prediction` is `referable` or `non_referable`. It is a screening suggestion for a clinician, not a diagnosis. Please do not show "You have glaucoma" or "Healthy" anywhere. Suggested wording: "Referral suggested" and "No referral suggested".

## 4. What each role may do

| | Patient | Doctor | Admin |
|---|---|---|---|
| Own account (`/me`) | yes | yes | yes |
| Own signed reports (`/me/reports`) | yes | no | no |
| Patients of the organisation: list, add, edit | no | yes | yes |
| Record consent, create a link code | no | yes | yes |
| Upload a scan, run an analysis again | no | yes | yes |
| See analyses, probabilities and heat maps | no | yes | yes |
| Edit a report, approve it, request changes | no | yes | no |
| Create staff accounts, read the audit log | no | no | yes |

Rules that hold everywhere:

- Staff see only the patients of their own organisation. Asking for an object of another organisation answers `404 not_found`, the same as an object that does not exist.
- `screening_result` follows the signing doctor, never the model alone: `inconclusive` when the assessment is `inconclusive` or the recommendation is `repeat_imaging`; otherwise `referral_advised` when the recommendation is `refer_to_specialist`; otherwise `no_signs_found`.
- **A patient sees only signed reports**, and only this much of them: which eye, the dates, the doctor's name, `screening_result` (`no_signs_found`, `referral_advised` or `inconclusive`), the recommendation and the doctor's notes. A patient never receives a probability, a heat map, a draft or an analysis (A5). This follows the project rule that no finding reaches a patient before a clinician has reviewed and signed it.
- Scans are uploaded by clinic staff, not by the patient (A3).
- Every read and every change of patient data is written to the audit log with who, what and when.

## 5. Images

`image_url` and `heatmap_url` are signed links that stop working at the time in the matching `*_expires_at` field (about one hour). Do not store them. When one has expired, fetch the scan or the analysis again to get a new link.

## 6. Errors

Every error has the same shape:

```json
{
  "error": { "code": "consent_required", "message": "The patient has no consent in force for AI screening." },
  "request_id": "req_01JD9Z6Q7K"
}
```

Decide what to do from `error.code`. `message` is English text for developers; write your own text for users. Quote `request_id` when reporting a problem.

Any call can answer `422 validation_error` (for example a page size over 100 or an ID that is not a UUID), `413 request_too_large`, `429 rate_limited` or `500 internal_error`, also where `openapi.yaml` does not list that status under the operation.

| HTTP | `code` | When | What the app should do |
|---|---|---|---|
| 422 | `validation_error` | A field is missing or badly formed. `details` lists each field. | Mark the fields. |
| 401 | `invalid_credentials` | Wrong email or password. | Show a sign-in error. |
| 401 | `token_expired` | The access token is too old. | Refresh, then repeat the call once. |
| 401 | `unauthorized` | No token, or a bad one. | Go to sign-in. |
| 403 | `forbidden` | The role may not do this. | Hide the action. |
| 403 | `consent_required` | Upload without consent in force. | Open the consent screen. |
| 404 | `not_found` | No such object, or it belongs to another organisation. | Show "not found". |
| 409 | `email_taken` | The email already has an account. | Offer sign-in. |
| 400 | `invalid_link_code` | The link code is wrong, used or expired. | Ask the patient to get a new code from the clinic. |
| 409 | `already_linked` | The account or the record is already linked. | Hide the link screen. |
| 409 | `analysis_in_progress` | A new run was asked while one is still running. | Keep polling the running one. |
| 409 | `report_already_signed` | A change to a signed report. | Show it read-only. |
| 409 | `report_incomplete` | Approve without assessment and recommendation. | Ask for the missing fields. |
| 409 | `report_changed` | An edit or decision named an old `version`. | Load the report again and show the new draft. |
| 403 | `password_change_required` | A staff account still has its temporary password. | Open the change-password screen. |
| 413 | `request_too_large` | A request body over 256 KB. | A bug in the app; report it. |
| 413 | `file_too_large` | Image over 15 MB. | Ask for a smaller image. |
| 415 | `unsupported_image_type` | Not a JPEG or PNG. | Ask for JPEG or PNG. |
| 429 | `rate_limited` | Too many calls. | Wait for `Retry-After` seconds. |
| 503 | `model_unavailable` | `GET /models/current` when no model is installed on the server. | Show that screening is not available yet. |
| 500 | `internal_error` | A fault on the server. | Show a general error with the `request_id`. |

## 7. Assumptions to confirm

| | Assumption in this draft | Why it matters |
|---|---|---|
| A1 | Three roles: `patient`, `doctor`, `admin`. "Clinic" and "hospital" are two kinds of organisation, not two more roles. | The slides list four portals. If clinic and hospital need different screens or rights, the roles change. |
| A2 | A patient record holds: name, date of birth, sex, phone, email, medical record number, and four yes/no risk factors (family history, diabetes, hypertension, high myopia). Eye pressure is not stored. | Decides the "add patient" form. |
| A3 | Clinic staff upload the fundus photograph. A patient cannot upload from a phone. | Fundus cameras are in clinics. A patient upload path would need its own rules. |
| A4 | Sign-in is email and password. Patients register themselves; staff accounts are created by an admin. There is no password reset in this draft. | Decides the sign-in and sign-up screens. |
| A5 | A patient sees only signed reports, with a plain result and no probability or heat map. | Decides the whole patient side of the app. |
| A6 | "Request changes" sends the report back with a reason. It returns to draft when the doctor edits it or a new analysis is run. | The slides name the step but do not say who acts on it. |
| A7 | A patient account is tied to a clinic record by a one-time code that staff hand over in person. | Emails are not verified, so matching by email would show a patient's reports to anyone who registered with that email. If the team prefers email or SMS verification, this changes. |

On the doctor home screen, `scans_today` counts uploads since midnight UTC and `reports_pending_review` counts reports in status `draft`.

Also placeholders, not decisions: the threshold `0.5`, the abstain band `0.40` to `0.60`, the input size and the model name and version in `mocks/model_current.json`. The real values come from the team's trained and calibrated model. Read them from `GET /models/current`; do not hard-code them.

## 8. Not in this version

These are in the project design but not in this version of the contract. Each needs its own addition later.

- OCT upload and fundus + OCT fusion.
- Cup-to-disc ratio. The field `result.cup_to_disc_ratio` is already there and is always `null` for now.
- Report text written with retrieval (RAG). `draft_text` is built from a fixed template in this version.
- Federated learning. It happens between servers and does not touch the apps.
- Push notifications, password reset, and Arabic text from the server.

## 9. Sample files by screen

| Screen | Sample files |
|---|---|
| Sign in, sign up | `req_login`, `auth_login_doctor`, `req_register`, `auth_register_patient`, `error_invalid_credentials`, `error_email_taken` |
| Doctor home | `dashboard`, `me_doctor`, `organisation` |
| Patient list, add patient | `patients_list`, `req_patient_create`, `patient`, `error_validation` |
| Consent | `req_consent_create`, `consent`, `consents_list`, `error_consent_required` |
| Upload | `scan_upload_accepted`, `error_file_too_large`, `error_unsupported_image_type` |
| Waiting and result | `analysis_queued`, `analysis_processing`, `analysis_completed_screened`, `analysis_completed_ungradable`, `analysis_completed_abstained`, `analysis_failed` |
| Patient history | `scans_list`, `scan` |
| Review and sign | `reports_list`, `report_draft`, `req_report_update`, `req_report_decision`, `req_report_decision_changes`, `report_changes_requested`, `report_signed`, `error_report_incomplete`, `error_report_already_signed` |
| Link account to clinic record | `link_code`, `req_me_link`, `me_patient_unlinked`, `error_invalid_link_code`, `error_already_linked` |
| Patient's own reports | `me_patient`, `me_reports` |
| Admin | `users_list`, `req_user_create`, `audit_logs` |
| Profile and edit forms | `req_me_update`, `req_patient_update` |
| Change password | `req_password_change`, `error_password_change_required`, `error_invalid_credentials` |
| Any screen | `req_refresh`, `error_token_expired`, `error_forbidden`, `error_not_found`, `error_analysis_in_progress`, `health`, `model_current` |

## 10. Changing the contract

Ask for a change by naming the endpoint and the field. The backend side edits `openapi.yaml`, bumps the version, regenerates the samples and lists the change here.

To rebuild and check after an edit:

```
python tools/make_mocks.py
python tools/check_contract.py
python tools/build_contract_html.py
```

`check_contract.py` confirms that every reference in the YAML resolves and that every sample file obeys its schema. It must print `OK` before a new version is shared.

### History

| Version | Date | Change |
|---|---|---|
| 0.1.0 | 2026-11-27 | First draft: 29 operations, built from slides 7 and 12 to 14 of the project presentation and section 3.4 of the manuscript. |
| 0.1.4 | 2026-12-16 | A server with no model installed now says so. `GET /models/current` answers the new `503 model_unavailable` instead of `500`, and an analysis fails at once with `error.code` `model_unavailable` instead of waiting for the timeout. The values of an analysis `error.code` are now listed. No other field or route changed. |
| 0.1.3 | 2026-11-27 | From the security review. `version` is now required in `PATCH /reports/{id}` and in `POST /reports/{id}/decision`, with the new error `report_changed`. New `POST /me/password`, new field `user.must_change_password`, new error `password_change_required`. New contract-wide `413 request_too_large`. Consent is also required to run an analysis again. 32 operations. |
| 0.1.2 | 2026-11-27 | No field or route changed. Written down: one report per scan and how a new analysis rebuilds its draft; `analysis_in_progress` on approve; how `screening_result` is derived; what the two dashboard counters count. Sample `me_reports` corrected to follow the `screening_result` rule. |
| 0.1.1 | 2026-11-27 | Security fix. Removed linking a new patient account to a clinic record by matching email. Added `POST /patients/{patient_id}/link-code` and `POST /me/link`, and the error codes `invalid_link_code` and `already_linked`. 31 operations. |
