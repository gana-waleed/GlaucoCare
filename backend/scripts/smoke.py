"""Walk the main flow against a running development server and print what happened.

    python run_dev.py 8001          (in one terminal)
    python scripts/smoke.py 8001    (in another)

It signs in with the demo accounts from data/dev_credentials.txt, adds a
patient, records consent, links a new patient account with a one-time code and
reads the audit log. With photographs given, it also sends each one through the
model, then reviews and signs the last report and shows what the patient sees. No password is printed. Each run adds one test patient
and one test account to the development database.
"""
import os
import re
import secrets
import sys

import httpx

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
def local_port() -> int:
    """The port of the development server on this machine. A number and nothing else, so the
    address this script calls cannot be pointed at another host."""
    text = sys.argv[1] if len(sys.argv) > 1 else "8000"
    if not text.isdecimal() or not 1 <= int(text) <= 65535:
        raise SystemExit("the port must be a number between 1 and 65535")
    port = int(text)
    return port


c = httpx.Client(base_url=f"http://127.0.0.1:{local_port()}/api/v1", timeout=20)
creds = {}
for line in open(os.path.join(ROOT, "data", "dev_credentials.txt"), encoding="utf-8"):
    m = re.match(r"(\w+): (\S+)  password: (\S+)", line)
    if m:
        creds[m.group(1)] = (m.group(2), m.group(3))
failed = []


def show(label, got, want=None):
    ok = want is None or got == want
    if not ok:
        failed.append(label)
    print(f"{'ok  ' if ok else 'FAIL'} {label}: {got}" + ("" if ok else f"  (wanted {want})"))


def login(role):
    r = c.post("/auth/login", json={"email": creds[role][0], "password": creds[role][1]})
    show(f"sign in as {role}", r.status_code, 200)
    return {"Authorization": "Bearer " + r.json()["access_token"]}


show("health", c.get("/health").json()["status"], "ok")
doctor, admin = login("doctor"), login("admin")
show("doctor's organisation", c.get("/organisation", headers=doctor).json()["name"], "Demo Eye Clinic")
r = c.post("/patients", headers=doctor, json={"full_name": "Smoke Test Patient", "date_of_birth": "1970-05-05",
                                              "sex": "female", "risk_factors": {"diabetes": True}})
show("add patient", r.status_code, 201)
pid = r.json()["id"]
show("consent before recording", r.json()["has_active_consent"], False)
show("record consent", c.post(f"/patients/{pid}/consents", headers=doctor,
                              json={"type": "ai_screening", "granted": True, "method": "paper"}).status_code, 201)
show("consent after recording", c.get(f"/patients/{pid}", headers=doctor).json()["has_active_consent"], True)
code = c.post(f"/patients/{pid}/link-code", headers=doctor).json()["code"]
r = c.post("/auth/register", json={"email": f"smoke.{secrets.token_hex(3)}@example.com",
                                   "password": secrets.token_urlsafe(12), "full_name": "Smoke Patient"})
show("register a patient account", r.status_code, 201)
patient = {"Authorization": "Bearer " + r.json()["access_token"]}
show("new account is linked to", c.get("/me", headers=patient).json()["patient_id"], None)
show("link with the one-time code", c.post("/me/link", headers=patient, json={"code": code}).json()["patient_id"] == pid, True)
show("same code again", c.post("/me/link", headers=patient, json={"code": code}).json()["error"]["code"], "already_linked")
show("patient asks for the patient list", c.get("/patients", headers=patient).json()["error"]["code"], "forbidden")
show("patient list with no token", c.get("/patients").json()["error"]["code"], "unauthorized")
show("doctor asks for the audit log", c.get("/audit-logs", headers=doctor).json()["error"]["code"], "forbidden")
log = c.get(f"/audit-logs?patient_id={pid}", headers=admin).json()
show("audit entries for this patient", [e["action"] for e in log["items"]],
     # newest first: account linked, link code made, record read, consent recorded, record created
     ["patient.update", "patient.update", "patient.read", "consent.record", "patient.create"])
show("wrong password", c.post("/auth/login", json={"email": creds["doctor"][0], "password": "wrong-password-x"})
     .json()["error"]["code"], "invalid_credentials")
# ---------- optional: real photographs through the model ----------
# python scripts/smoke.py 8001 <photo.jpg> [<photo.jpg> ...]
import time  # noqa: E402

for n, photo in enumerate(sys.argv[2:]):
    with open(photo, "rb") as f:
        original = f.read()
    r = c.post(f"/patients/{pid}/scans", headers=doctor, files={"file": (os.path.basename(photo), original)},
               data={"eye": "right" if n % 2 == 0 else "left"})
    show(f"upload {os.path.basename(photo)}", r.status_code, 202)
    show("  answered before the model ran, status", r.json()["analysis"]["status"], "queued")
    aid, started = r.json()["analysis"]["id"], time.time()
    while True:
        a = c.get(f"/analyses/{aid}", headers=doctor)
        if a.json()["status"] in ("completed", "failed") or time.time() - started > 60:
            break
        time.sleep(float(a.headers.get("Retry-After", 2)))
    a = a.json()
    show(f"  finished after {time.time() - started:.1f} s, status", a["status"], "completed")
    print(f"       outcome {a['outcome']}, model {a['model']}, quality {a['quality']}")
    if a["result"]:
        res = a["result"]
        print(f"       prediction {res['prediction']}, probability {res['probability']}, threshold {res['threshold']}")
        heat = httpx.get(res["heatmap_url"])
        show("  heat map fetched through its signed link", (heat.status_code, heat.content[:4]), (200, b"\x89PNG"))
        out = os.path.join(ROOT, "data", f"smoke_heatmap_{n + 1}.png")
        with open(out, "wb") as f:
            f.write(heat.content)
        print("       saved", out)
        show("  same link with a changed signature", httpx.get(res["heatmap_url"][:-3] + "000").status_code, 404)
    img = httpx.get(c.get(f"/scans/{a['scan_id']}", headers=doctor).json()["image_url"])
    show("  stored photograph equals the uploaded file", img.content == original, True)


# ---------- the report of the last photograph: review, sign, and what the patient then sees ----------
if len(sys.argv) > 2:
    summary = c.get(f"/scans/{a['scan_id']}", headers=doctor).json()["report"]
    show("a draft report was created for the scan", summary["status"], "draft")
    rid = summary["id"]
    print("       draft text:", c.get(f"/reports/{rid}", headers=doctor).json()["draft_text"])
    show("patient's reports before signing", c.get("/me/reports", headers=patient).json()["total"], 0)
    show("approve an empty report", c.post(f"/reports/{rid}/decision", headers=doctor, json={"decision": "approve", "version": 1})
         .json()["error"]["code"], "report_incomplete")
    show("admin tries to sign", c.post(f"/reports/{rid}/decision", headers=admin, json={"decision": "approve", "version": 1})
         .json()["error"]["code"], "forbidden")
    r = c.patch(f"/reports/{rid}", headers=doctor, json={
        "version": 1, "clinician_assessment": "inconclusive", "recommendation": "repeat_imaging",
        "clinician_notes": "Smoke test note: repeat imaging and examine in clinic."})
    show("doctor fills the report", r.status_code, 200)
    show("sign with an out-of-date version", c.post(f"/reports/{rid}/decision", headers=doctor,
         json={"decision": "approve", "version": 7}).json()["error"]["code"], "report_changed")
    r = c.post(f"/reports/{rid}/decision", headers=doctor, json={"decision": "approve", "version": 1})
    show("doctor signs", r.json()["status"], "signed")
    show("edit after signing", c.patch(f"/reports/{rid}", headers=doctor, json={"version": 1, "clinician_notes": "x"})
         .json()["error"]["code"], "report_already_signed")
    show("analyse the signed scan again", c.post(f"/scans/{a['scan_id']}/analyses", headers=doctor)
         .json()["error"]["code"], "report_already_signed")
    mine = c.get("/me/reports", headers=patient).json()
    show("patient's reports after signing", mine["total"], 1)
    print("       the patient receives:", mine["items"][0])
    show("  no model output in it", any(k in mine["items"][0] for k in ("probability", "heatmap_url", "draft_text")), False)
    show("patient opens the staff report", c.get(f"/reports/{rid}", headers=patient).json()["error"]["code"], "forbidden")
    print("       dashboard:", c.get("/dashboard", headers=doctor).json())


print("\nALL OK" if not failed else f"\n{len(failed)} FAILED: {failed}")
sys.exit(1 if failed else 0)
