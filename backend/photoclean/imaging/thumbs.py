"""WebP thumbnails in the app's cache folder, named by photo id."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image

from photoclean.actions import safe_fs
from photoclean.config import THUMB_QUALITY

_FOLDERS = 256


def thumb_path(thumbs: Path, photo_id: int) -> Path:
    return thumbs / f"{photo_id % _FOLDERS:02x}" / f"{photo_id}.webp"


def write_thumb(thumbs: Path, photo_id: int, rgb: np.ndarray, long_side: int) -> None:
    target = thumb_path(thumbs, photo_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    img = Image.fromarray(rgb)
    img.thumbnail((long_side, long_side), Image.Resampling.BICUBIC, reducing_gap=2.0)
    tmp = target.with_suffix(".tmp")
    img.save(tmp, "WEBP", quality=THUMB_QUALITY, method=2)
    safe_fs.replace_app_file(tmp, target, thumbs)
