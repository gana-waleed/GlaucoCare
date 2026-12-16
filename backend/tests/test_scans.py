"""Upload, the job queue, analysis results and signed file links.

These tests replace the model with a stand-in whose answers the test chooses,
so they check the server's own logic and run in milliseconds. The real model
is tested in test_inference.py.
"""
import io
import os
import time
from datetime import timedelta

import numpy as np
import pytest
from PIL import Image

from app.models import Analysis, utcnow
from app.services import worker
from app.services.inference.engine import Outcome

MISSING = "00000000-0000-4000-8000-000000000000"
GOOD_QUALITY = {"gradable": True, "score": 0.9, "flags": []}
PNG_1X1 = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
           b"\x00\x00\x00\rIDATx\x9cc\xf8\xcf\xc0\xf0\x1f\x00\x05\x00\x01\xff\x89\x99=\x1d\x00\x00\x00\x00IEND\xaeB`\x82")


def picture(width=640, height=640, kind="JPEG", noise=False):
    if noise:
        array = np.random.default_rng(0).integers(0, 255, (height, width, 3), dtype=np.uint8)
    else:
        array = np.full((height, width, 3), (150, 60, 30), np.uint8)
    out = io.BytesIO()
    Image.fromarray(array).save(out, kind)
    return out.getvalue()


class FakeModel:
    """Stands in for ModelPackage. Each analyse() call returns the next scripted answer."""
    name, version, size, threshold, band = "fake_model", "9.9.9", 320, 0.5, (0.4, 0.6)
    meta = {"task": "referable_glaucoma_screening"}

    def __init__(self):
        self.script, self.calls, self.loaded_at = [], 0, utcnow()

    def analyse(self, img):
        self.calls += 1
        answer = self.script.pop(0) if self.script else Outcome("screened", GOOD_QUALITY, "referable", 0.87, 0.5,
                                                                 heatmap_png=PNG_1X1)
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def model(app):
    fake = FakeModel()
    app.state.get_package = lambda: fake
    return fake


@pytest.fixture
def consented(doctor, patient):
    doctor.post(f"/patients/{patient['id']}/consents", json={"type": "ai_screening", "granted": True, "method": "paper"},
                expect=201)
    return patient


def upload(client, patient_id, data=None, eye="right", expect=202, name="eye.jpg", **form):
    data = picture() if data is None else data
    return client.post(f"/patients/{patient_id}/scans", files={"file": (name, data, "image/jpeg")},
                       data={"eye": eye, **form}, expect=expect)


# ---------- the main flow ----------
def test_upload_needs_consent_in_force(doctor, patient, model):
    assert upload(doctor, patient["id"], expect=403).json()["error"]["code"] == "consent_required"
    give = {"type": "ai_screening", "granted": True, "method": "paper"}
    doctor.post(f"/patients/{patient['id']}/consents", json=give, expect=201)
    upload(doctor, patient["id"])
    doctor.post(f"/patients/{patient['id']}/consents", json={**give, "granted": False}, expect=201)   # withdrawn
    assert upload(doctor, patient["id"], expect=403).json()["error"]["code"] == "consent_required"


def test_upload_answers_at_once_and_the_model_runs_later(app, doctor, consented, model):
    body = upload(doctor, consented["id"], eye="left", captured_at="2026-11-20T08:00:00Z").json()
    scan, analysis = body["scan"], body["analysis"]
    assert analysis["status"] == "queued" and analysis["outcome"] is None and analysis["model"] is None
    assert scan["eye"] == "left" and scan["captured_at"] == "2026-11-20T08:00:00Z"
    assert (scan["width"], scan["height"]) == (640, 640) and scan["report"] is None
    assert model.calls == 0                                         # nothing ran inside the request

    waiting = doctor.get(f"/analyses/{analysis['id']}", expect=200)
    assert waiting.json()["status"] == "queued" and waiting.headers["Retry-After"] == "2"

    assert worker.run_pending(app) == 1
    done = doctor.get(f"/analyses/{analysis['id']}", expect=200)
    result = done.json()
    assert "Retry-After" not in done.headers
    assert (result["status"], result["outcome"]) == ("completed", "screened")
    assert result["model"] == {"name": "fake_model", "version": "9.9.9"}
    assert result["result"]["prediction"] == "referable" and result["result"]["probability"] == 0.87
    assert result["result"]["cup_to_disc_ratio"] is None and result["abstain_reason"] is None
    assert result["started_at"] and result["completed_at"]
    assert doctor.get(f"/scans/{scan['id']}", expect=200).json()["latest_analysis"]["id"] == analysis["id"]
    assert doctor.get(f"/patients/{consented['id']}", expect=200).json()["last_scan_at"] == "2026-11-20T08:00:00Z"


def test_ungradable_image_has_no_result(app, doctor, consented, model):
    model.script.append(Outcome("ungradable", {"gradable": False, "score": 0.0, "flags": ["too_dark", "blurred"]}))
    a = upload(doctor, consented["id"]).json()["analysis"]
    worker.run_pending(app)
    r = doctor.get(f"/analyses/{a['id']}", expect=200).json()
    assert (r["status"], r["outcome"], r["result"]) == ("completed", "ungradable", None)
    assert r["quality"] == {"gradable": False, "score": 0.0, "flags": ["too_dark", "blurred"]}


def test_abstained_keeps_the_numbers_for_the_doctor(app, doctor, consented, model):
    model.script.append(Outcome("abstained", GOOD_QUALITY, "referable", 0.53, 0.5, "low_confidence", PNG_1X1))
    a = upload(doctor, consented["id"]).json()["analysis"]
    worker.run_pending(app)
    r = doctor.get(f"/analyses/{a['id']}", expect=200).json()
    assert (r["outcome"], r["abstain_reason"], r["result"]["probability"]) == ("abstained", "low_confidence", 0.53)


def test_model_crash_becomes_a_failed_job_without_leaking_the_cause(app, doctor, consented, model):
    model.script.append(RuntimeError("secret internal path C:/models/x.onnx"))
    body = upload(doctor, consented["id"]).json()
    worker.run_pending(app)
    r = doctor.get(f"/analyses/{body['analysis']['id']}", expect=200).json()
    assert (r["status"], r["outcome"], r["result"]) == ("failed", None, None)
    assert r["error"] == {"code": "worker_error", "message": "The analysis could not be completed. Run it again."}
    assert "secret" not in str(r)
    # running it again works, and the failed run is kept
    again = doctor.post(f"/scans/{body['scan']['id']}/analyses", expect=202).json()
    worker.run_pending(app)
    assert doctor.get(f"/analyses/{again['id']}", expect=200).json()["outcome"] == "screened"
    assert doctor.get(f"/analyses/{body['analysis']['id']}", expect=200).json()["status"] == "failed"
    assert doctor.get(f"/scans/{body['scan']['id']}", expect=200).json()["latest_analysis"]["id"] == again["id"]


def test_second_run_is_refused_while_one_is_still_going(app, doctor, consented, model):
    body = upload(doctor, consented["id"]).json()
    r = doctor.post(f"/scans/{body['scan']['id']}/analyses", expect=409)
    assert r.json()["error"]["code"] == "analysis_in_progress"
    worker.run_pending(app)
    doctor.post(f"/scans/{body['scan']['id']}/analyses", expect=202)


# ---------- what may be uploaded ----------
def test_files_are_judged_by_content_not_by_name(doctor, consented, model):
    pid = consented["id"]
    whole = picture(noise=True)
    cut_short = whole[:len(whole) // 2]
    for data in (b"this is not an image", b"", picture(kind="GIF"), picture(kind="BMP"), cut_short):
        assert upload(doctor, pid, data, expect=415).json()["error"]["code"] == "unsupported_image_type", data[:12]
    upload(doctor, pid, picture(kind="PNG"), name="scan.png")
    upload(doctor, pid, picture(kind="PNG"), name="really-a-png.jpg")      # the name is ignored


def test_size_limits(app, doctor, consented, model):
    pid = consented["id"]
    small = upload(doctor, pid, picture(400, 800), expect=422).json()["error"]
    assert small["details"][0]["field"] == "file" and "512" in small["details"][0]["issue"]
    app.state.settings.max_upload_mb = 1
    big = picture(1400, 1400, noise=True)
    assert len(big) > 1024 * 1024
    assert upload(doctor, pid, big, expect=413).json()["error"]["code"] == "file_too_large"
    app.state.settings.max_upload_mb = 15
    app.state.settings.max_image_pixels = 1_000_000                       # 1400 x 1400 is now "too many pixels"
    assert "pixels" in upload(doctor, pid, big, expect=422).json()["error"]["details"][0]["issue"]


def test_bad_form_fields(doctor, consented, model):
    pid = consented["id"]
    upload(doctor, pid, eye="middle", expect=422)
    upload(doctor, pid, captured_at="2999-01-01T00:00:00Z", expect=422)
    doctor.post(f"/patients/{pid}/scans", data={"eye": "right"}, expect=422)                  # no file
    doctor.post(f"/patients/{MISSING}/scans", files={"file": ("a.jpg", picture(), "image/jpeg")},
                data={"eye": "right"}, expect=404)


def test_scan_history_newest_first_and_by_eye(app, doctor, consented, model):
    pid = consented["id"]
    for eye, when in (("right", "2026-05-18T10:00:00Z"), ("left", "2026-11-27T09:32:00Z"), ("right", "2026-11-27T09:30:00Z")):
        upload(doctor, pid, eye=eye, captured_at=when)
    worker.run_pending(app)
    all_scans = doctor.get(f"/patients/{pid}/scans", expect=200).json()
    assert [s["captured_at"][:10] for s in all_scans["items"]] == ["2026-11-27", "2026-11-27", "2026-05-18"]
    right = doctor.get(f"/patients/{pid}/scans?eye=right", expect=200).json()
    assert right["total"] == 2 and {s["eye"] for s in right["items"]} == {"right"}
    assert len(doctor.get(f"/patients/{pid}/scans?page_size=2&page=2", expect=200).json()["items"]) == 1
    doctor.get(f"/patients/{pid}/scans?eye=both", expect=422)


# ---------- who may see what ----------
def test_another_organisation_cannot_reach_scans_or_analyses(app, api, doctor, consented, model, seeded):
    body = upload(doctor, consented["id"]).json()
    worker.run_pending(app)
    other = api.as_user(seeded["doctor_b"])
    sid, aid, pid = body["scan"]["id"], body["analysis"]["id"], consented["id"]
    other.get(f"/scans/{sid}", expect=404)
    other.get(f"/analyses/{aid}", expect=404)
    other.get(f"/patients/{pid}/scans", expect=404)
    other.post(f"/scans/{sid}/analyses", expect=404)
    upload(other, pid, expect=404)
    doctor.get(f"/analyses/{MISSING}", expect=404)
    doctor.get(f"/scans/{MISSING}", expect=404)


def test_signed_links_work_without_a_token_and_cannot_be_forged(app, api, doctor, consented, model):
    body = upload(doctor, consented["id"]).json()
    worker.run_pending(app)
    image_url = body["scan"]["image_url"]
    heatmap_url = doctor.get(f"/analyses/{body['analysis']['id']}", expect=200).json()["result"]["heatmap_url"]

    def fetch(url):
        return api.client.get(url.replace("http://testserver", ""))

    image = fetch(image_url)
    assert image.status_code == 200 and image.headers["content-type"] == "image/jpeg" and image.content == picture()
    assert image.headers["x-content-type-options"] == "nosniff"
    heat = fetch(heatmap_url)
    assert heat.status_code == 200 and heat.content == PNG_1X1

    base, query = image_url.split("?")
    key = base.split("/files/")[1]
    storage = app.state.storage
    forged = [
        base,                                                             # no signature at all
        base + "?" + query[:-4] + "0000",                                 # signature changed
        heatmap_url.split("?")[0] + "?" + query,                          # a valid signature moved to another file
        f"{base}?exp={int(time.time()) - 10}&sig={storage._sign(key, int(time.time()) - 10)}",      # expired
        base.replace(key, "scans/../../.env") + "?" + query,              # path outside the storage folder
        f"{base.replace(key, '../.env')}?exp=9999999999&sig={'0' * 64}",
    ]
    for url in forged:
        r = fetch(url)
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found", url


def test_storage_refuses_keys_outside_its_folder(app):
    for key in ("../.env", "scans/../../x.jpg", "C:/Windows/win.ini", "scans/a.jpg", "heatmaps/" + MISSING + ".exe"):
        with pytest.raises(ValueError):
            app.state.storage.put(key, b"x")
    assert os.listdir(app.state.storage.root) == []


# ---------- the queue ----------
def test_a_job_can_be_claimed_only_once(app, db, doctor, consented, model):
    upload(doctor, consented["id"])
    first = worker.claim(db)
    assert first is not None and worker.claim(db) is None
    assert db.get(Analysis, first).status == "processing" and db.get(Analysis, first).attempts == 1


def test_jobs_run_oldest_first(app, db, doctor, consented, model):
    ids = [upload(doctor, consented["id"]).json()["analysis"]["id"] for _ in range(3)]
    assert [worker.claim(db) for _ in range(3)] == ids


def test_a_job_whose_worker_died_is_taken_back_then_given_up(app, db, doctor, consented, model):
    aid = upload(doctor, consented["id"]).json()["analysis"]["id"]
    long_ago = utcnow() - timedelta(seconds=app.state.settings.job_stale_seconds + 5)

    worker.claim(db)                                                   # a worker takes it and dies
    db.query(Analysis).update({"started_at": long_ago})
    db.commit()
    assert worker.run_pending(app) == 1                                # taken back and finished
    db.expire_all()
    assert db.get(Analysis, aid).status == "completed" and db.get(Analysis, aid).attempts == 2

    aid = upload(doctor, consented["id"]).json()["analysis"]["id"]
    worker.claim(db)
    db.query(Analysis).filter_by(id=aid).update({"started_at": long_ago, "attempts": 3})
    db.commit()
    assert worker.run_pending(app) == 0                                # too many attempts: not run again
    r = doctor.get(f"/analyses/{aid}", expect=200).json()
    assert r["status"] == "failed" and r["error"]["code"] == "worker_timeout"


def test_audit_trail_of_a_scan(app, doctor, admin, consented, model):
    body = upload(doctor, consented["id"]).json()
    doctor.get(f"/analyses/{body['analysis']['id']}", expect=200)          # a poll while queued: not logged
    worker.run_pending(app)
    doctor.get(f"/analyses/{body['analysis']['id']}", expect=200)
    doctor.get(f"/scans/{body['scan']['id']}", expect=200)
    logs = admin.get(f"/audit-logs?patient_id={consented['id']}&page_size=100", expect=200).json()["items"]
    actions = [e["action"] for e in logs]
    assert actions[:4] == ["scan.read", "analysis.read", "analysis.run", "scan.upload"]
    run = logs[2]
    assert run["actor_id"] is None and run["details"] == {"model_version": "9.9.9", "status": "completed", "outcome": "screened"}
    assert logs[3]["details"]["eye"] == "right"


def test_model_info(doctor, model):
    info = doctor.get("/models/current", expect=200).json()
    assert info["name"] == "fake_model" and info["abstain_band"] == {"low": 0.4, "high": 0.6}


# ---------- a server with no model installed ----------
@pytest.fixture
def no_model(app, tmp_path):
    app.state.get_package = lambda: worker.get_package(str(tmp_path / "no-model-here"))


def test_without_a_model_the_api_says_so(doctor, no_model):
    assert doctor.get("/models/current", expect=503).json()["error"]["code"] == "model_unavailable"


def test_without_a_model_an_analysis_fails_at_once_and_can_be_run_again(app, doctor, admin, consented, no_model):
    body = upload(doctor, consented["id"]).json()                   # the photograph is still accepted and kept
    assert worker.run_pending(app) == 1
    failed = doctor.get(f"/analyses/{body['analysis']['id']}", expect=200)
    result = failed.json()
    assert "Retry-After" not in failed.headers                      # finished: the app stops polling
    assert result["status"] == "failed" and result["model"] is None and result["completed_at"]
    assert result["error"]["code"] == "model_unavailable"
    assert doctor.get(f"/scans/{body['scan']['id']}", expect=200).json()["report"] is None     # no draft from a run that never happened
    logs = admin.get(f"/audit-logs?patient_id={consented['id']}&page_size=100", expect=200).json()["items"]
    run = next(e for e in logs if e["action"] == "analysis.run")
    assert run["details"] == {"model_version": None, "status": "failed", "outcome": None, "reason": "model_unavailable"}

    fake = FakeModel()                                              # a model is installed later
    app.state.get_package = lambda: fake
    again = doctor.post(f"/scans/{body['scan']['id']}/analyses", expect=202).json()
    assert worker.run_pending(app) == 1
    assert doctor.get(f"/analyses/{again['id']}", expect=200).json()["status"] == "completed"


def test_withdrawn_consent_is_the_reason_given_even_without_a_model(app, doctor, consented, no_model):
    body = upload(doctor, consented["id"]).json()
    doctor.post(f"/patients/{consented['id']}/consents", json={"type": "ai_screening", "granted": False, "method": "paper"},
                expect=201)
    worker.run_pending(app)
    assert doctor.get(f"/analyses/{body['analysis']['id']}", expect=200).json()["error"]["code"] == "consent_withdrawn"


def test_a_damaged_model_package_counts_as_no_model(app, doctor, consented, tmp_path):
    folder = tmp_path / "damaged-model"
    folder.mkdir()
    (folder / "model.json").write_text("{ this is not JSON", encoding="utf-8")
    app.state.get_package = lambda: worker.get_package(str(folder))
    assert doctor.get("/models/current", expect=503).json()["error"]["code"] == "model_unavailable"
    body = upload(doctor, consented["id"]).json()
    assert worker.run_pending(app) == 1
    assert doctor.get(f"/analyses/{body['analysis']['id']}", expect=200).json()["error"]["code"] == "model_unavailable"


def test_a_worker_with_no_model_and_nothing_to_do_logs_nothing(app, no_model, caplog):
    with caplog.at_level("INFO"):
        assert worker.run_pending(app) == 0
        assert worker.run_pending(app) == 0
    assert [r for r in caplog.records if r.name == worker.log.name] == []
