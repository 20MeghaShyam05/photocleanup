"""Which photo of a group to keep."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from functools import lru_cache
from typing import Any

from photoclean.analyzers import exposure
from photoclean.config import (
    ORIGINAL_CAMERA_EXIF,
    ORIGINAL_LARGEST_FILE,
    ORIGINAL_NOT_EDITED,
    QUALITY_TIE_DIGITS,
    QUALITY_WEIGHTS,
    Settings,
)
from photoclean.grouping.features import UnitFeatures

_NUMBERED_MARKER = re.compile(r"^\s*\(\d+\)$")
_NUMBERED_NAME = re.compile(r"^.+?\s*\(\d+\)$")
_SUFFIXED = re.compile(r"^(?P<plain>.+)_\d{1,2}$")
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")


def _stem(unit: UnitFeatures) -> str:
    return os.path.splitext(os.path.basename(unit.path))[0]


def has_copy_marker(stem: str, plain_stems: set[str], markers: list[str]) -> bool:
    """Markers ending in a space are prefixes ("Copy of "); the others are suffixes.

    " (1)" stands for any number, and word markers also match when numbered ("name copy 2").
    `_1` endings count only when the plain name is in the same group.
    """
    low = stem.casefold()
    prefixes, numbered, suffixes = _marker_tests(tuple(markers))
    if low.startswith(prefixes) or (numbered and _NUMBERED_NAME.match(low)):
        return True
    if suffixes is not None and suffixes.search(low):
        return True
    suffixed = _SUFFIXED.match(low)
    return bool(suffixed and suffixed["plain"] in plain_stems)


@lru_cache(maxsize=32)
def _marker_tests(markers: tuple[str, ...]) -> tuple[tuple[str, ...], bool, re.Pattern[str] | None]:
    """Prefix markers, whether " (n)" is a marker, and one pattern for the suffix markers."""
    prefixes, numbered, suffixes = [], False, []
    for marker in (m.casefold() for m in markers if m.strip()):
        if marker.endswith(" "):
            prefixes.append(marker)
        elif _NUMBERED_MARKER.match(marker):
            numbered = True
        else:
            suffixes.append(re.escape(marker))
    pattern = (
        re.compile(r".+(?:" + "|".join(suffixes) + r")(?:\s*\(?\d+\)?)?$") if suffixes else None
    )
    return tuple(prefixes), numbered, pattern


def in_low_priority_folder(rel: str, words: Iterable[str]) -> bool:
    """Whole words only, so "old" does not match "Gold" or "Holder"."""
    return _low_priority(os.path.dirname(rel), tuple(words))


@lru_cache(maxsize=65_536)  # one entry per folder; photos of a folder share the answer
def _low_priority(folder: str, words: tuple[str, ...]) -> bool:
    pattern = _word_pattern(words)
    return bool(pattern and pattern.search(_CAMEL.sub(" ", folder).casefold()))


@lru_cache(maxsize=32)
def _word_pattern(words: tuple[str, ...]) -> re.Pattern[str] | None:
    alternatives = "|".join(re.escape(w.casefold()) for w in words if w)
    if not alternatives:
        return None
    return re.compile(rf"(?<![^\W\d_])(?:{alternatives})(?:s|ed)?(?![^\W\d_])")


def _preferred_rank(path: str, preferred: list[str]) -> int:
    if not preferred:
        return 0
    folded = os.path.normcase(os.path.abspath(path))
    for rank, top in enumerate(_preferred_tops(tuple(preferred))):
        if folded.startswith(top):
            return rank
    return len(preferred)


@lru_cache(maxsize=32)
def _preferred_tops(preferred: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(os.path.normcase(os.path.abspath(f)).rstrip(os.sep) + os.sep for f in preferred)


def location_key(unit: UnitFeatures, plain_stems: set[str], settings: Settings) -> tuple[Any, ...]:
    """Smallest wins: the keeper rules for identical files, in order."""
    return (
        _preferred_rank(unit.path, settings.preferred_folders),
        has_copy_marker(_stem(unit), plain_stems, settings.copy_name_markers),
        in_low_priority_folder(unit.rel, settings.low_priority_folder_words),
        -unit.companions,
        unit.mtime_ns,
        len(unit.path),
        unit.path,
    )


def exact_keeper(group: list[UnitFeatures], settings: Settings) -> UnitFeatures:
    stems = {_stem(u).casefold() for u in group}
    return min(group, key=lambda u: location_key(u, stems, settings))


def _format_score(unit: UnitFeatures, preference: list[str]) -> float:
    kind = "raw_pair" if unit.has_raw else (unit.format or "")
    if kind not in preference:
        kind = unit.format or ""
    return 1 - preference.index(kind) / len(preference) if kind in preference else 0.0


def quality(
    group: list[UnitFeatures], kind: str, settings: Settings
) -> dict[int, dict[str, float]]:
    """Per unit: each factor from 0 to 1 (share of the group's best) and the weighted total."""
    weights = QUALITY_WEIGHTS[kind]
    largest: dict[int, int] = {}
    for u in group:
        largest[u.pixels] = max(largest.get(u.pixels, 0), u.size)
    raw = {
        u.unit_id: {
            "sharpness": u.sharpness or 0.0,
            "resolution": float(u.pixels),
            "exposure": exposure.score(u.mean_luma, u.clipped_frac),
            "originalness": ORIGINAL_CAMERA_EXIF * u.has_camera
            + ORIGINAL_LARGEST_FILE * (u.size == largest[u.pixels])
            + ORIGINAL_NOT_EDITED * (not u.is_edit),
            "format": _format_score(u, settings.format_preference),
        }
        for u in group
    }
    best = {f: max(r[f] for r in raw.values()) for f in weights}
    out = {}
    for unit_id, factors in raw.items():
        scaled = {f: (factors[f] / best[f] if best[f] > 0 else 0.0) for f in weights}
        scaled["total"] = sum(weights[f] * scaled[f] for f in weights)
        out[unit_id] = {k: round(v, 4) if k != "total" else v for k, v in scaled.items()}
    return out


def best_pick(
    group: list[UnitFeatures], kind: str, settings: Settings
) -> tuple[UnitFeatures, dict[int, dict[str, float]]]:
    scores = quality(group, kind, settings)
    stems = {_stem(u).casefold() for u in group}
    keeper = min(
        group,
        key=lambda u: (
            -round(scores[u.unit_id]["total"], QUALITY_TIE_DIGITS),
            *location_key(u, stems, settings),
        ),
    )
    return keeper, scores
