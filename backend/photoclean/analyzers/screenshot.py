"""Screenshot and document heuristics."""

from __future__ import annotations

import unicodedata
from functools import lru_cache

import numpy as np
from PIL import Image

from photoclean.config import (
    SCREEN_RESOLUTIONS,
    SCREENSHOT_MIN_SIGNALS,
    SCREENSHOT_QUANTIZE_COLORS,
    SCREENSHOT_SAMPLE_PX,
    SCREENSHOT_TOP_COLORS,
    SCREENSHOT_TOP_COLORS_FRACTION,
)


def top_colors_fraction(rgb: np.ndarray) -> float:
    """Share of pixels in the most common colours after quantizing."""
    img = Image.fromarray(rgb)
    img.thumbnail((SCREENSHOT_SAMPLE_PX, SCREENSHOT_SAMPLE_PX), Image.Resampling.NEAREST)
    counts = img.quantize(SCREENSHOT_QUANTIZE_COLORS).histogram()
    return float(sum(sorted(counts, reverse=True)[:SCREENSHOT_TOP_COLORS]) / sum(counts))


@lru_cache(maxsize=8)
def _patterns(names: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(_fold(p) for p in names if p)


def _fold(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold().replace("’", "'")


def is_screenshot(
    name: str, fmt: str | None, width: int, height: int, has_camera: bool,
    top_colors_frac: float, name_patterns: list[str],
) -> bool:  # fmt: skip
    size = (max(width, height), min(width, height))
    folded = _fold(name)
    signals = (
        fmt == "png",
        not has_camera,
        size in SCREEN_RESOLUTIONS or any(p in folded for p in _patterns(tuple(name_patterns))),
        top_colors_frac > SCREENSHOT_TOP_COLORS_FRACTION,
    )
    return sum(signals) >= SCREENSHOT_MIN_SIGNALS
