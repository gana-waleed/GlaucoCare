"""The image-quality gate: decide whether a photograph can be graded at all.

Measurements are taken on a disc-centred crop, the same way the dataset
builder measured its 12,000 images:
    brightness      mean grey level of the lit pixels (0..255)
    sharpness       variance of the Laplacian of the lit pixels (higher = sharper)
    black_fraction  share of the crop that is unlit
and on the whole photograph:
    red_minus_blue  mean red minus mean blue inside the field of view; a retina is strongly red
and from the disc localiser:
    confidence      height of the peak of its heat map; low when it sees nothing like an optic disc

The limits each measurement is compared with are not written here. They are
read from the model package (model.json -> quality.limits), where
tools/calibrate_quality.py derived them from real photographs.
"""
import cv2
import numpy as np

from app.services.inference.geometry import fov_box, square_crop

FLAGS = ("too_dark", "too_bright", "blurred", "disc_not_found", "not_a_fundus_image")


def raw_measurements(img, cx, cy, side, crop_px):
    """Numbers only, no decisions. Used here and by the calibration tool."""
    out = {"brightness": 0.0, "sharpness": 0.0, "black_fraction": 1.0, "red_minus_blue": 0.0}
    x0, y0, x1, y1 = fov_box(img)
    fov = img[y0:y1, x0:x1]
    lit = fov[:, :, 2] > 20
    if lit.any():
        out["red_minus_blue"] = float(fov[:, :, 2][lit].mean() - fov[:, :, 0][lit].mean())
    if not np.isfinite(side) or side < 16:           # no usable disc size: nothing to crop
        return out
    grey = cv2.cvtColor(square_crop(img, cx, cy, side, crop_px), cv2.COLOR_BGR2GRAY)
    inside = grey > 10
    out["black_fraction"] = float(1 - inside.mean())
    if inside.any():
        out["brightness"] = float(grey[inside].mean())
        out["sharpness"] = float(cv2.Laplacian(cv2.GaussianBlur(grey, (3, 3), 0), cv2.CV_64F)[inside].var())
    return out


def decide(raw: dict, confidence: float, limits: dict) -> dict:
    """Apply the limits. Returns {"gradable", "score", "flags"} as the API contract defines it."""
    flags = []
    # Ordinary pictures are far more detailed than any retina photograph, or bluer than they are red.
    if raw["red_minus_blue"] < limits["min_red_minus_blue"] or raw["sharpness"] > limits["max_sharpness"]:
        flags.append("not_a_fundus_image")
    if confidence < limits["min_localizer_confidence"] or raw["black_fraction"] > limits["max_black_fraction"]:
        flags.append("disc_not_found")
    if raw["brightness"] < limits["min_brightness"]:
        flags.append("too_dark")
    if raw["brightness"] > limits["max_brightness"]:
        flags.append("too_bright")
    if raw["sharpness"] < limits["min_sharpness"]:
        flags.append("blurred")
    # Score: how far each measurement is above its limit, relative to a typical good image.
    # 0 at the limit, 1 at or beyond the typical value; the weakest measurement sets the score.
    typical = limits["typical"]

    def part(value, limit, good):
        return float(np.clip((value - limit) / (good - limit), 0, 1)) if good != limit else 1.0

    score = min(
        part(raw["brightness"], limits["min_brightness"], typical["brightness"]),
        part(raw["sharpness"], limits["min_sharpness"], typical["sharpness"]),
        part(confidence, limits["min_localizer_confidence"], typical["localizer_confidence"]),
        part(limits["max_brightness"] - raw["brightness"], 0, limits["max_brightness"] - typical["brightness"]),
    )
    return {"gradable": not flags, "score": 0.0 if flags else round(score, 2), "flags": flags}


def measure(img, cx, cy, side, confidence, limits, crop_px=512):
    raw = raw_measurements(img, cx, cy, side, crop_px)
    return decide(raw, confidence, limits), {k: round(v, 3) for k, v in raw.items()}
