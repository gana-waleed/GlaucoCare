"""Grad-CAM++ heat map without a deep-learning framework.

Grad-CAM++ needs the gradient of the score with respect to the last feature
maps A (K maps of H x W). In this network the head on top of A is an average
over the map followed by one linear layer:

    score = sign * (sum_k w_k * mean(A_k) + b)

so the gradient is the same at every position of map k:

    d score / d A_k(i, j) = sign * w_k / (H * W)

With that, the Grad-CAM++ weights (Chattopadhay et al., 2018, as implemented
in the pytorch-grad-cam library) follow from A and w alone. tools/verify_export.py
checks this against pytorch-grad-cam running on the original PyTorch model.
"""
import cv2
import numpy as np


def grad_cam_pp(features: np.ndarray, head_weight: np.ndarray, sign: float = 1.0) -> np.ndarray:
    """features: (K, H, W) float array. Returns the raw (H, W) map, not yet scaled.

    sign +1 explains "referable", -1 explains "non-referable".
    """
    k, h, w = features.shape
    g = (sign * head_weight / (h * w)).astype(np.float64)
    total = features.reshape(k, -1).sum(1).astype(np.float64)
    g2, g3 = g * g, g * g * g
    alpha = np.where(g != 0, g2 / (2 * g2 + total * g3 + 1e-6), 0.0)
    weights = np.maximum(g, 0) * alpha * (h * w)
    return np.maximum((weights[:, None, None] * features).sum(0), 0).astype(np.float32)


def scale_to(cam: np.ndarray, size: int) -> np.ndarray:
    """Stretch the map to 0..1 and resize it to size x size."""
    cam = cam - cam.min()
    cam = cam / (cam.max() + 1e-7)
    return cv2.resize(cam, (size, size))


def overlay(crop_bgr: np.ndarray, cam01: np.ndarray) -> np.ndarray:
    """Blend the heat map (0..1, same size as the crop) over the image: 60% image, 40% colour."""
    colour = cv2.applyColorMap((cam01 * 255).astype(np.uint8), cv2.COLORMAP_JET)
    return (0.6 * crop_bgr + 0.4 * colour).astype(np.uint8)
