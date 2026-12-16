"""The real model package: loading, the quality gate, the heat map, and real photographs.

Tests that need real fundus photographs read them from the folder named by
GLAUCOCARE_TEST_PHOTOS (default: backend/data/test_photos, which git ignores). The folder
is searched for FundusImages/*.jpg, the layout of the PAPILA dataset.
They are skipped, and say so, when that folder does not exist: the photographs
are not in this repository because their licences do not allow copying them.
"""
import glob
import json
import os
import shutil

import cv2
import numpy as np
import pytest

from app.services import worker
from app.services.inference import cam
from app.services.inference.engine import ModelPackage, ModelPackageError
from app.services.inference.geometry import square_crop
from app.services.inference.quality import decide

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
PACKAGE = os.path.join(ROOT, "models", "efficientnet_b0_chaksu_disc-1.0.0")
PHOTOS = os.environ.get("GLAUCOCARE_TEST_PHOTOS", os.path.join(ROOT, "data", "test_photos"))
photos = sorted(glob.glob(os.path.join(PHOTOS, "**", "FundusImages", "*.jpg"), recursive=True))[:6]
needs_photos = pytest.mark.skipif(not photos, reason=f"no fundus photographs found under {PHOTOS}")
NO_MODEL = f"the model files are not in {PACKAGE}; they are not kept in git (see backend/README.md)"
needs_model = pytest.mark.skipif(not os.path.isfile(os.path.join(PACKAGE, "model.json")), reason=NO_MODEL)


@pytest.fixture(scope="module")
def package():
    if not os.path.isfile(os.path.join(PACKAGE, "model.json")):
        pytest.skip(NO_MODEL)
    return worker.get_package(PACKAGE)


@needs_model
def test_package_refuses_files_that_do_not_match_their_checksum(tmp_path):
    copy = tmp_path / "pkg"
    shutil.copytree(PACKAGE, copy)
    ModelPackage(str(copy))                                         # the untouched copy loads
    with open(copy / "head_weight.npy", "ab") as f:
        f.write(b"\x00")
    with pytest.raises(ModelPackageError, match="head_weight.npy"):
        ModelPackage(str(copy))


@needs_model
def test_package_needs_quality_limits(tmp_path):
    copy = tmp_path / "pkg"
    shutil.copytree(PACKAGE, copy)
    meta = json.load(open(copy / "model.json", encoding="utf-8"))
    del meta["quality"]
    json.dump(meta, open(copy / "model.json", "w", encoding="utf-8"))
    with pytest.raises(ModelPackageError, match="quality"):
        ModelPackage(str(copy))


def test_decision_numbers_come_from_model_json(package):
    meta = json.load(open(os.path.join(PACKAGE, "model.json"), encoding="utf-8"))
    assert package.temperature == meta["calibration"]["temperature"] > 0
    assert package.threshold == meta["threshold"]["value"]
    assert package.band == (meta["abstain_band"]["low"], meta["abstain_band"]["high"])
    assert package.band[0] < package.threshold < package.band[1]


@pytest.mark.parametrize("name,img", [
    ("black", np.zeros((900, 1200, 3), np.uint8)),
    ("white", np.full((900, 1200, 3), 255, np.uint8)),
    ("noise", np.random.default_rng(1).integers(0, 255, (900, 1200, 3), dtype=np.uint8)),
    ("blue", np.full((900, 1200, 3), (200, 80, 20), np.uint8)),            # BGR: strongly blue
    ("tiny", np.full((40, 40, 3), 120, np.uint8)),
    ("very wide", np.full((300, 3000, 3), (30, 60, 150), np.uint8)),
])
def test_images_that_are_not_fundus_photographs_are_refused_not_crashed_on(package, name, img):
    out = package.analyse(img)
    assert out.outcome == "ungradable" and out.quality["gradable"] is False and out.quality["flags"]
    assert out.prediction is None and out.probability is None and out.heatmap_png is None
    assert out.quality["score"] == 0.0


def test_each_quality_flag_is_raised_by_its_own_measurement(package):
    limits, typical = package.limits, package.limits["typical"]
    good = {"brightness": typical["brightness"], "sharpness": typical["sharpness"], "black_fraction": 0.0,
            "red_minus_blue": 60.0}
    confidence = typical["localizer_confidence"]
    assert decide(good, confidence, limits) == {"gradable": True, "score": 1.0, "flags": []}
    cases = [({"brightness": limits["min_brightness"] - 1}, confidence, "too_dark"),
             ({"brightness": limits["max_brightness"] + 1}, confidence, "too_bright"),
             ({"sharpness": limits["min_sharpness"] * 0.9}, confidence, "blurred"),
             ({"sharpness": limits["max_sharpness"] * 1.1}, confidence, "not_a_fundus_image"),
             ({"red_minus_blue": -5.0}, confidence, "not_a_fundus_image"),
             ({"black_fraction": 0.7}, confidence, "disc_not_found"),
             ({}, limits["min_localizer_confidence"] * 0.9, "disc_not_found")]
    for change, conf, flag in cases:
        verdict = decide({**good, **change}, conf, limits)
        assert verdict["flags"] == [flag] and verdict["gradable"] is False and verdict["score"] == 0.0, (change, verdict)
    # just above a limit: gradable, with a low score
    edge = decide({**good, "brightness": limits["min_brightness"] + 1}, confidence, limits)
    assert edge["gradable"] is True and 0 < edge["score"] < 0.1


def test_heat_map_formula():
    rng = np.random.default_rng(0)
    features, weight = rng.random((8, 5, 5), dtype=np.float32), rng.normal(size=8).astype(np.float32)
    for_class, against = cam.grad_cam_pp(features, weight, 1.0), cam.grad_cam_pp(features, weight, -1.0)
    assert for_class.shape == (5, 5) and for_class.min() >= 0 and against.min() >= 0
    assert not np.allclose(for_class, against)
    # only channels whose weight has the explained sign can contribute
    only_negative = cam.grad_cam_pp(features, -np.abs(weight), 1.0)
    assert only_negative.max() == 0
    scaled = cam.scale_to(for_class, 64)
    assert scaled.shape == (64, 64) and 0 <= scaled.min() and scaled.max() <= 1.0 + 1e-6


def test_crop_far_outside_the_image_is_black_not_an_error():
    img = np.full((600, 800, 3), 200, np.uint8)
    assert square_crop(img, -9000, -9000, 300, 384).max() == 0
    assert square_crop(img, 400, 300, 300, 384).min() == 200
    half_out = square_crop(img, 0, 300, 300, 384)
    assert half_out[:, :180].max() == 0 and half_out[:, 200:].min() == 200


@needs_photos
def test_real_photographs_are_analysed(package):
    seen = set()
    for path in photos:
        out = package.analyse(cv2.imread(path))
        seen.add(out.outcome)
        if out.outcome == "ungradable":
            continue
        assert out.prediction in ("referable", "non_referable") and 0.0 <= out.probability <= 1.0
        assert (out.prediction == "referable") == (out.probability >= out.threshold)
        assert (out.outcome == "abstained") == (package.band[0] <= out.probability <= package.band[1])
        heat = cv2.imdecode(np.frombuffer(out.heatmap_png, np.uint8), cv2.IMREAD_COLOR)
        assert heat.shape == (384, 384, 3)
        d = out.details
        h, w = cv2.imread(path).shape[:2]
        assert 0 < d["disc_cx"] < w and 0 < d["disc_cy"] < h and 0.05 * w < d["disc_diameter_px"] < 0.4 * w
    assert seen - {"ungradable"}, "every real photograph was refused by the quality gate"


@needs_photos
def test_same_photograph_gives_the_same_answer_twice(package):
    img = cv2.imread(photos[0])
    a, b = package.analyse(img), package.analyse(img.copy())
    assert (a.outcome, a.probability, a.quality, a.details) == (b.outcome, b.probability, b.quality, b.details)
    assert a.heatmap_png == b.heatmap_png


@needs_model
@needs_photos
def test_real_photograph_through_the_whole_api(app, doctor, patient):
    """Real file, real model, real worker, checked against the contract by the test client."""
    doctor.post(f"/patients/{patient['id']}/consents", json={"type": "ai_screening", "granted": True, "method": "paper"},
                expect=201)
    with open(photos[0], "rb") as f:
        body = doctor.post(f"/patients/{patient['id']}/scans", files={"file": ("eye.jpg", f.read(), "image/jpeg")},
                           data={"eye": "right"}, expect=202).json()
    assert worker.run_pending(app) == 1
    result = doctor.get(f"/analyses/{body['analysis']['id']}", expect=200).json()
    assert result["status"] == "completed" and result["model"]["version"] == "1.0.0"
    assert result["outcome"] in ("screened", "abstained", "ungradable")
    if result["result"]:
        heat = doctor.client.get(result["result"]["heatmap_url"].replace("http://testserver", ""))
        assert heat.status_code == 200 and heat.content[:4] == b"\x89PNG"
    info = doctor.get("/models/current", expect=200).json()
    assert info["name"] == "efficientnet_b0_chaksu_disc" and info["threshold"] == result["result"]["threshold"]
