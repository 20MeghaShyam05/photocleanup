"""What one worker process does for one photo: read once, decode once, run every analyzer."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from photoclean.actions.safe_fs import long_path, sha256_file, stat_file
from photoclean.analyzers import blur, embeddings, exposure, hashing, screenshot
from photoclean.config import (
    BLUR_VERSION,
    CLIP_VERSION,
    HASH_VERSION,
    MAX_IN_MEMORY_READ_BYTES,
    Settings,
)
from photoclean.imaging import decode, thumbs


def analyzer_versions(settings: Settings) -> dict[str, str]:
    px = settings.analysis_long_side_px
    return {
        "hash": f"{HASH_VERSION}:{px}",
        "blur": f"{BLUR_VERSION}:{px}:{settings.blur_grid}",
        "clip": f"{CLIP_VERSION}",
    }


@dataclass
class Task:
    photo_id: int
    path: str
    size: int
    mtime_ns: int
    analyzers: frozenset[str]
    versions: dict[str, Any] = field(default_factory=dict)  # already stored
    retried: bool = False


@dataclass
class Outcome:
    photo_id: int
    fields: dict[str, Any]
    clip_input: bytes | None = None
    unreadable: bool = False  # the file could not be opened; the root may be gone


class _Changed(Exception):
    pass


_settings = Settings()
_thumbs = Path()


def init_worker(settings_json: str, thumbs_dir: str) -> None:
    global _settings, _thumbs
    _settings = Settings.model_validate_json(settings_json)
    _thumbs = Path(thumbs_dir)
    cv2.setNumThreads(1)
    decode.set_pixel_limit(_settings.max_image_megapixels)


def analyze(task: Task) -> Outcome:
    """Never raises: every failure becomes a problem on that one photo."""
    problem: dict[str, Any]
    try:
        for attempt in range(2):
            try:
                return _analyze(task, retry=attempt > 0)
            except _Changed:
                continue
        problem = {"problem": "in_use", "problem_detail": "The file kept changing during the scan"}
    except FileNotFoundError as err:
        return Outcome(
            task.photo_id,
            {"status": "missing", "problem": None, "problem_detail": str(err)},
            unreadable=True,
        )
    except OSError as err:
        detail = err.strerror or str(err)
        why = "no_permission" if isinstance(err, PermissionError) else "in_use"
        return Outcome(
            task.photo_id,
            {"status": "problem", "problem": why, "problem_detail": detail},
            unreadable=True,
        )
    except Exception as err:
        problem = {
            "problem": "decode_error",
            "problem_detail": f"{type(err).__name__}: {err}",
            "analyzer_versions": json.dumps({"tried": 1}),
        }
    return Outcome(task.photo_id, {"status": "problem", **problem})


def _analyze(task: Task, retry: bool) -> Outcome:
    before = stat_file(task.path)
    unchanged = (before.st_size, before.st_mtime_ns) == (task.size, task.mtime_ns)
    if not unchanged and not retry:
        raise _Changed
    if before.st_size == 0:
        return Outcome(
            task.photo_id, {"status": "problem", "problem": "zero_bytes", "size_bytes": 0}
        )
    if before.st_size <= MAX_IN_MEMORY_READ_BYTES:
        with open(long_path(task.path), "rb") as f:
            source: decode.Source = f.read()
        digest = hashlib.sha256(source).hexdigest()  # type: ignore[arg-type]
    else:
        source, digest = task.path, sha256_file(task.path)
    fields: dict[str, Any] = {
        "sha256": digest, "size_bytes": before.st_size, "mtime_ns": before.st_mtime_ns,
        "status": "active", "problem": None, "problem_detail": None,
    }  # fmt: skip
    clip_input = None
    try:
        info = decode.decode(source, os.path.basename(task.path), _settings.analysis_long_side_px)
    except decode.DecodeProblem as err:
        fields |= {"problem": err.problem, "problem_detail": err.detail, **err.known}
        fields["status"] = "active" if err.problem == "too_large" else "problem"
        fields["analyzer_versions"] = json.dumps({"tried": 1})
    else:
        clip_input = _measure(task, info, fields)
    after = stat_file(task.path)
    if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
        raise _Changed
    return Outcome(task.photo_id, fields, clip_input)


def _measure(task: Task, info: decode.Decoded, fields: dict[str, Any]) -> bytes | None:
    fields |= {
        "format": info.format, "width": info.width, "height": info.height,
        "is_animated": int(info.animated), "exif_datetime": info.exif_datetime,
        "date_source": info.date_source, "camera_make": info.camera_make,
        "camera_model": info.camera_model, "software": info.software,
        "exposure_time": info.exposure_time,
    }  # fmt: skip
    if info.wrong_extension:
        fields["problem"] = "wrong_extension"
        fields["problem_detail"] = f"The content is {info.format.upper()}"
    if info.rgb is None:
        fields["analyzer_versions"] = json.dumps({"no_preview": decode.raw_support()})
        return None
    rgb = info.rgb
    thumbs.write_thumb(_thumbs, task.photo_id, rgb, _settings.thumb_long_side_px)
    if max(info.width, info.height) < _settings.min_dimension_px:
        fields["analyzer_versions"] = json.dumps({"tiny": 1})
        return None

    current = analyzer_versions(_settings)
    versions = {k: v for k, v in task.versions.items() if k in current}
    gray = cv2.cvtColor(np.ascontiguousarray(rgb), cv2.COLOR_RGB2GRAY)
    if "hash" in task.analyzers:
        (phash, dhash), *turned = hashing.perceptual_hashes(gray)
        fields |= {"phash": phash, "dhash": dhash, "rot_hashes": json.dumps(turned)}
        versions["hash"] = current["hash"]
    if "blur" in task.analyzers:
        scores = blur.measure(gray, _settings.blur_grid)
        sharp, textured = blur.sharpness(scores.tiles, _settings.blur_flat_tile_std)
        light = exposure.measure(gray)
        fields |= {
            "blur_tiles": scores.tiles.tobytes(), "sharpness": sharp, "textured_tiles": textured,
            "blur_global": scores.blur_global, "tenengrad": scores.tenengrad,
            "anisotropy": scores.anisotropy, "mean_luma": light.mean_luma,
            "gray_std": light.gray_std, "clipped_frac": light.clipped_frac,
            "top_colors_frac": screenshot.top_colors_fraction(rgb),
        }  # fmt: skip
        versions["blur"] = current["blur"]
    fields["analyzer_versions"] = json.dumps(versions)
    if "clip" in task.analyzers and not info.animated:
        return embeddings.to_clip_input(rgb)
    return None
