"""Blur classes, edit pairs, and the default suggestion for every photo."""

from __future__ import annotations

import os
import re
from pathlib import Path

from photoclean.config import (
    BLUR_MIN_TEXTURED_TILES,
    EDIT_NAME_PATTERNS,
    EDITOR_SOFTWARE,
    LONG_EXPOSURE_SECONDS,
    LOW_CONTRAST_GRAY_STD,
    MOTION_ANISOTROPY_MIN,
    ScanOptions,
    Settings,
)
from photoclean.decisions.bestpick import best_pick, exact_keeper, quality
from photoclean.grouping.exact import exact_groups
from photoclean.grouping.features import (
    Group,
    GroupingResult,
    Member,
    Standalone,
    UnitFeatures,
)
from photoclean.grouping.near import is_blank, near_groups
from photoclean.grouping.similar import similar_groups

_EDIT_NAMES = [re.compile(p, re.IGNORECASE) for p in EDIT_NAME_PATTERNS]


# -------------------------------------------------------------------------------- blur
def exempt_reason(u: UnitFeatures, is_edit_pair: bool, settings: Settings) -> str | None:
    """Why a photo must not be deleted automatically, however blurry it looks."""
    if u.is_animated:
        return "animated"
    if u.long_side < settings.min_dimension_px:
        return "small_image"
    if is_edit_pair:
        return "edit_pair"
    if u.is_screenshot:
        return "screenshot"
    if u.mean_luma < settings.low_light_luma:
        return "low_light"
    if u.textured_tiles < BLUR_MIN_TEXTURED_TILES:
        return "low_detail"
    if (u.gray_std or 0.0) < LOW_CONTRAST_GRAY_STD:
        return "low_contrast"
    if (u.exposure_time or 0.0) >= LONG_EXPOSURE_SECONDS:
        return "long_exposure"
    if u.anisotropy >= MOTION_ANISOTROPY_MIN:
        return "motion_blur"
    return None


def classify_blur(
    u: UnitFeatures, is_edit_pair: bool, settings: Settings
) -> tuple[str, str | None] | None:
    """(class, exempt reason), or None when the photo was not measured."""
    if u.sharpness is None or u.gray_std is None:
        return None
    if is_blank(u, settings):
        return ("borderline", "animated") if u.is_animated else ("blank", None)
    if u.sharpness >= settings.blur_soft:
        return "sharp", None
    if u.sharpness >= settings.blur_hard:
        return "borderline", None
    reason = exempt_reason(u, is_edit_pair, settings)
    return ("borderline", reason) if reason else ("hard", None)


# -------------------------------------------------------------------------- edit pairs
def edit_original_stem(stem: str) -> str | None:
    """'IMG_E1234' -> 'img_1234', 'party-edited' -> 'party'; None if not an edit name."""
    for pattern in _EDIT_NAMES:
        match = pattern.match(stem)
        if match:
            return "".join(match.groups()).casefold()
    return None


def looks_edited(path: str, software: str | None) -> bool:
    stem = os.path.splitext(os.path.basename(path))[0]
    if edit_original_stem(stem) is not None:
        return True
    low = (software or "").casefold()
    return any(name in low for name in EDITOR_SOFTWARE)


def edit_pairs(group: list[UnitFeatures]) -> dict[int, int]:
    """Edited unit -> original unit, inside one near-duplicate or similar group."""
    edited = [u for u in group if u.is_edit]
    originals = [u for u in group if not u.is_edit]
    if not edited or not originals:
        return {}
    by_stem = {os.path.splitext(os.path.basename(u.path))[0].casefold(): u for u in originals}
    links = {}
    for u in edited:
        wanted = edit_original_stem(os.path.splitext(os.path.basename(u.path))[0])
        original = by_stem.get(wanted) if wanted else None
        if original is None:
            original = max(originals, key=lambda o: (o.has_camera, o.pixels, o.size, o.path))
        links[u.unit_id] = original.unit_id
    return links


# ------------------------------------------------------------------- stages 7 and 8
def group_and_classify(
    units: list[UnitFeatures], settings: Settings, options: ScanOptions,
    cache_dir: Path | None = None,
) -> GroupingResult:  # fmt: skip
    """Pure function of stored features: no file is opened. Used by scans and by regroup."""
    result = GroupingResult()
    run = set(options.detectors)
    represented: set[int] = set()  # exact copies that another unit stands for
    grouped: set[int] = set()

    if "exact" in run:
        for group in exact_groups(units):
            keeper = exact_keeper(group, settings)
            members = [
                Member(u.unit_id, None, None, "keep" if u is keeper else "delete") for u in group
            ]
            represented.update(u.unit_id for u in group if u is not keeper)
            result.groups.append(Group("exact", keeper.unit_id, members))
            grouped.update(u.unit_id for u in group)
    singles = [u for u in units if u.unit_id not in represented]

    stands_for: dict[int, int] = {}
    if "near" in run:
        for group in near_groups(singles, settings):
            best = _add_group(result, group, "near", settings)
            grouped.update(u.unit_id for u in group)
            stands_for.update({u.unit_id: best for u in group})
    if "similar" in run and settings.clip_enabled:
        candidates = [
            u
            for u in singles
            if u.embedding
            and not u.is_animated
            and u.long_side >= settings.min_dimension_px
            and not is_blank(u, settings)
        ]
        for group in similar_groups(candidates, stands_for, settings, cache_dir):
            _add_group(result, group, "similar", settings)
            grouped.update(u.unit_id for u in group)

    paired = set(result.edit_of) | set(result.edit_of.values())
    for u in units:
        verdict = classify_blur(u, u.unit_id in paired, settings)
        if verdict is None:
            continue
        result.blur[u.unit_id] = verdict
        # A photo in any group is handled there, with a blur badge, so a group can never lose
        # its last photo to an automatic action.
        if "blur" not in run or u.unit_id in grouped:
            continue
        category = verdict[0]
        if category != "sharp":
            suggestion = "none" if category == "borderline" else "delete"
            result.standalone.append(Standalone(u.unit_id, category, suggestion))
    return result


def _add_group(
    result: GroupingResult, group: list[UnitFeatures], kind: str, settings: Settings
) -> int:
    links = edit_pairs(group)
    result.edit_of.update(links)
    protected = set(links) | set(links.values())
    keeper, _ = best_pick(group, kind, settings)
    scores = quality(group, kind, settings)
    rest = "delete" if kind == "near" or settings.similar_preselect_delete else "none"
    members = [
        Member(
            u.unit_id,
            scores[u.unit_id]["total"],
            scores[u.unit_id],
            "keep" if u is keeper or u.unit_id in protected else rest,
        )
        for u in group
    ]
    members.sort(key=lambda m: (m.unit_id != keeper.unit_id, -(m.quality or 0.0)))
    result.groups.append(Group(kind, keeper.unit_id, members))
    return keeper.unit_id
