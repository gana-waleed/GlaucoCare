"""Field-of-view box and square crops.

Ported unchanged from the dataset builder (glaucoma-dataset/builder/disc.py and
localize.py), because the models were trained on images prepared by exactly
these functions. Images are OpenCV arrays in BGR order.
"""
import cv2
import numpy as np


def fov_box(img):
    """Bounding box (x0, y0, x1, y1) of the illuminated field of view."""
    red = img[:, :, 2]
    small = cv2.resize(red, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA)
    _, m = cv2.threshold(cv2.GaussianBlur(small, (5, 5), 0), 20, 255, cv2.THRESH_BINARY)
    n, _, stats, _ = cv2.connectedComponentsWithStats(m)
    if n < 2:
        h, w = red.shape
        return 0, 0, w, h
    i = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    x, y, w, h = stats[i, :4] * 4
    return int(x), int(y), int(x + w), int(y + h)


def fov_crop(img, out):
    """Full field of view, squared with black padding and resized to out x out."""
    x0, y0, x1, y1 = fov_box(img)
    f = img[y0:y1, x0:x1]
    h, w = f.shape[:2]
    side = max(h, w)
    sq = np.zeros((side, side, 3), img.dtype)
    sq[(side - h) // 2:(side - h) // 2 + h, (side - w) // 2:(side - w) // 2 + w] = f
    return cv2.resize(sq, (out, out), interpolation=cv2.INTER_AREA)


def square_crop(img, cx, cy, side, out):
    """Square crop centred on (cx, cy), padded with black, resized to out x out.

    Gives the same pixels as the dataset builder's square_crop when the centre
    is inside the image. Unlike the builder's, it also works when the square
    lies partly or wholly outside the image (a wrong disc position on a bad
    photograph): the missing part is black.
    """
    s = max(int(round(side)), 1)
    x0, y0 = int(round(cx - side / 2)), int(round(cy - side / 2))
    h, w = img.shape[:2]
    canvas = np.zeros((s, s, 3), img.dtype)
    ax, ay, bx, by = max(x0, 0), max(y0, 0), min(x0 + s, w), min(y0 + s, h)
    if bx > ax and by > ay:
        canvas[ay - y0:by - y0, ax - x0:bx - x0] = img[ay:by, ax:bx]
    interp = cv2.INTER_AREA if s > out else cv2.INTER_CUBIC
    return cv2.resize(canvas, (out, out), interpolation=interp)
