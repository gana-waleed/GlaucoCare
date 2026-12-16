"""Load a model package and analyse one fundus photograph.

    package = ModelPackage("models/efficientnet_b0_chaksu_disc-1.0.0")
    outcome = package.analyse(image_bgr)

Steps: find the optic disc -> cut a square of two disc diameters around it ->
measure image quality -> if it passes, run the classifier (image and its mirror,
averaged) -> calibrate the score -> decide referable / non-referable or abstain
-> draw the Grad-CAM++ heat map.

Only onnxruntime, OpenCV and NumPy are needed. The numbers that drive every
decision (sizes, temperature, threshold, abstain band, quality limits) come
from the package's model.json, never from this file.
"""
import hashlib
import json
import os
from dataclasses import dataclass, field

import cv2
import numpy as np
import onnxruntime as ort
from PIL import Image

from app.services.inference import cam as camlib
from app.services.inference.geometry import fov_box, fov_crop, square_crop
from app.services.inference.quality import measure

QUALITY_CROP = 512        # quality is measured on a 512 px disc crop, as in the dataset builder


class ModelPackageError(Exception):
    pass


@dataclass
class Outcome:
    outcome: str                              # screened | ungradable | abstained
    quality: dict                             # {"gradable", "score", "flags"}
    prediction: str | None = None             # referable | non_referable
    probability: float | None = None          # calibrated
    threshold: float | None = None
    abstain_reason: str | None = None
    heatmap_png: bytes | None = None
    details: dict = field(default_factory=dict)   # disc position, raw measurements; for logs and tests


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class ModelPackage:
    def __init__(self, folder: str, threads: int = 2, require_quality: bool = True):
        self.folder = os.path.abspath(folder)
        meta_path = os.path.join(self.folder, "model.json")
        if not os.path.exists(meta_path):
            raise ModelPackageError(f"no model.json in {self.folder}")
        with open(meta_path, encoding="utf-8") as f:
            self.meta = json.load(f)
        # Refuse to run files that are not the ones the package was exported with.
        for name, digest in self.meta["files"].items():
            path = os.path.join(self.folder, name)
            if not os.path.exists(path) or _sha256(path) != digest:
                raise ModelPackageError(f"{name} is missing or does not match the checksum in model.json")
        if require_quality and "quality" not in self.meta:
            raise ModelPackageError("model.json has no quality limits; run tools/calibrate_quality.py")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads       # leave the rest of the machine free
        opts.inter_op_num_threads = 1
        providers = ["CPUExecutionProvider"]
        self._classifier = ort.InferenceSession(os.path.join(self.folder, "classifier.onnx"), opts, providers=providers)
        self._localizer = ort.InferenceSession(os.path.join(self.folder, "localizer.onnx"), opts, providers=providers)
        self._head = np.load(os.path.join(self.folder, "head_weight.npy"))
        i = self.meta["input"]
        self.size, self.crop_size, self.ratio = i["size"], i["crop_size"], i["crop_side_in_disc_diameters"]
        self._mean = np.array(i["mean"], np.float32)
        self._std = np.array(i["std"], np.float32)
        self.temperature = float(self.meta["calibration"]["temperature"])
        self.threshold = float(self.meta["threshold"]["value"])
        self.band = (float(self.meta["abstain_band"]["low"]), float(self.meta["abstain_band"]["high"]))
        self.limits = self.meta.get("quality", {}).get("limits")

    @property
    def name(self):
        return self.meta["name"]

    @property
    def version(self):
        return self.meta["version"]

    def _tensor(self, bgr):
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB).astype(np.float32) / 255
        return ((rgb - self._mean) / self._std).transpose(2, 0, 1)

    def locate(self, img):
        """Return (cx, cy, disc_diameter, confidence) in pixels of the original image."""
        s, stride = self.meta["localizer"]["input_size"], self.meta["localizer"]["stride"]
        x0, y0, x1, y1 = fov_box(img)
        side = max(x1 - x0, y1 - y0)
        ox, oy = x0 - (side - (x1 - x0)) / 2, y0 - (side - (y1 - y0)) / 2
        scale = side / s
        sq = fov_crop(img, s)
        batch = np.stack([self._tensor(sq), self._tensor(sq[:, ::-1])]).astype(np.float32)
        hm, size = self._localizer.run(None, {"image": batch})
        hm = (hm[0] + hm[1][:, ::-1]) / 2                 # average with the mirrored view
        n = hm.shape[0]
        iy, ix = np.unravel_index(int(hm.argmax()), hm.shape)
        ya, yb, xa, xb = max(iy - 1, 0), min(iy + 2, n), max(ix - 1, 0), min(ix + 2, n)
        w = np.clip(hm[ya:yb, xa:xb], 0, None) + 1e-6
        gy, gx = np.mgrid[ya:yb, xa:xb]
        px = ((gx * w).sum() / w.sum() + 0.5) * stride
        py = ((gy * w).sum() / w.sum() + 0.5) * stride
        return ox + px * scale, oy + py * scale, float(size.mean()) * side, float(hm.max())

    def classify(self, crop):
        """crop: BGR disc crop of crop_size. Returns (logit, feature maps of the unmirrored view)."""
        # Pillow's bilinear resize, not OpenCV's: it is the one that reproduces the antialiased resize
        # the model was trained and tested with. OpenCV's methods shift the logit by up to 1.0
        # on the same photograph (measured in tools/verify_export.py).
        small = np.asarray(Image.fromarray(crop).resize((self.size, self.size), Image.BILINEAR))
        x = self._tensor(small)
        batch = np.stack([x, x[:, :, ::-1]]).astype(np.float32)
        logit, features = self._classifier.run(None, {"image": batch})
        return float(logit.mean()), features[0]

    def analyse(self, img: np.ndarray, with_heatmap: bool = True) -> Outcome:
        cx, cy, diameter, confidence = self.locate(img)
        side = self.ratio * diameter
        details = {"disc_cx": round(float(cx), 1), "disc_cy": round(float(cy), 1),
                   "disc_diameter_px": round(float(diameter), 1), "localizer_confidence": round(confidence, 4)}
        quality, raw = measure(img, cx, cy, side, confidence, self.limits, QUALITY_CROP)
        details.update(raw)
        if not quality["gradable"]:
            return Outcome("ungradable", quality, details=details)

        crop = square_crop(img, cx, cy, side, self.crop_size)
        logit, features = self.classify(crop)
        probability = float(1 / (1 + np.exp(-logit / self.temperature)))
        prediction = "referable" if probability >= self.threshold else "non_referable"
        details["logit"] = round(logit, 4)
        heatmap = None
        if with_heatmap:
            raw_cam = camlib.grad_cam_pp(features, self._head, 1.0 if prediction == "referable" else -1.0)
            ok, png = cv2.imencode(".png", camlib.overlay(crop, camlib.scale_to(raw_cam, self.crop_size)))
            heatmap = png.tobytes() if ok else None
        low, high = self.band
        abstain = low <= probability <= high
        return Outcome("abstained" if abstain else "screened", quality, prediction, round(probability, 4),
                       self.threshold, "low_confidence" if abstain else None, heatmap, details)
