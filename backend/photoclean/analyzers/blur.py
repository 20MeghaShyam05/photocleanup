"""Sharpness measured per tile, so one sharp region is enough to call a photo sharp."""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from photoclean.config import BLUR_GAUSSIAN_KERNEL, BLUR_PERCENTILE


@dataclass(frozen=True)
class BlurScores:
    tiles: np.ndarray  # float32, one row per tile: (gray std, Laplacian variance)
    blur_global: float
    tenengrad: float
    anisotropy: float  # 0 = gradients in every direction, 1 = all in one (motion blur)


def measure(gray: np.ndarray, grid: int) -> BlurScores:
    k = BLUR_GAUSSIAN_KERNEL
    smooth = cv2.GaussianBlur(gray, (k, k), 0)
    h, w = smooth.shape
    ys = np.linspace(0, h, grid + 1, dtype=int)
    xs = np.linspace(0, w, grid + 1, dtype=int)
    rows = []
    for y0, y1 in zip(ys[:-1], ys[1:], strict=True):
        for x0, x1 in zip(xs[:-1], xs[1:], strict=True):
            tile = smooth[y0:y1, x0:x1]
            if tile.size == 0:
                rows.append((0.0, 0.0))
                continue
            rows.append((float(tile.std()), float(cv2.Laplacian(tile, cv2.CV_64F).var())))
    gx = cv2.Sobel(smooth, cv2.CV_32F, 1, 0)
    gy = cv2.Sobel(smooth, cv2.CV_32F, 0, 1)
    xx, yy, xy = float((gx * gx).mean()), float((gy * gy).mean()), float((gx * gy).mean())
    energy = xx + yy
    anisotropy = float(np.hypot(xx - yy, 2 * xy) / energy) if energy > 0 else 0.0
    return BlurScores(
        np.array(rows, dtype=np.float32),
        float(cv2.Laplacian(smooth, cv2.CV_64F).var()),
        energy,
        anisotropy,
    )


def sharpness(tiles: np.ndarray, flat_std: float) -> tuple[float, int]:
    """(90th percentile of the textured tiles' scores, number of textured tiles)."""
    textured = tiles[tiles[:, 0] >= flat_std, 1]
    if len(textured) == 0:
        return 0.0, 0
    return float(np.percentile(textured, BLUR_PERCENTILE)), len(textured)
