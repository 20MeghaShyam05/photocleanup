"""Brightness statistics."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from photoclean.config import CLIPPED_HIGH, CLIPPED_LOW, IDEAL_LUMA


@dataclass(frozen=True)
class ExposureStats:
    mean_luma: float
    gray_std: float
    clipped_frac: float


def measure(gray: np.ndarray) -> ExposureStats:
    clipped = np.count_nonzero((gray <= CLIPPED_LOW) | (gray >= CLIPPED_HIGH)) / gray.size
    return ExposureStats(float(gray.mean()), float(gray.std()), float(clipped))


def score(mean_luma: float, clipped_frac: float) -> float:
    value = 1.0 - clipped_frac - abs(mean_luma - IDEAL_LUMA) / IDEAL_LUMA
    return min(1.0, max(0.0, value))
