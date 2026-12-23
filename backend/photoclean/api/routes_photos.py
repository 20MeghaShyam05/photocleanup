"""Photos, addressed by database id only."""

from __future__ import annotations

import io
import os
import platform
import shutil
import sqlite3
import subprocess
import sys
from typing import Any

import numpy as np
from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import FileResponse
from PIL import Image

from photoclean.actions.safe_fs import long_path
from photoclean.api.deps import ManagerDep
from photoclean.config import FULL_JPEG_QUALITY, RAW_EXTS
from photoclean.db import repo
from photoclean.imaging import decode, thumbs
from photoclean.jobs.manager import Manager
from photoclean.scanner.pairing import ext_of
from photoclean.scanner.skip_rules import inside_quarantine

router = APIRouter(prefix="/api/photos")
skipped_router = APIRouter(prefix="/api/scans/{scan_id}/skipped")
# Formats every browser shows as they are.
_AS_IS = {
    "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp", "gif": "image/gif",
    "bmp": "image/bmp",
}  # fmt: skip
_THUMB_CACHE = "private, max-age=86400"


def _row(m: Manager, photo_id: int) -> sqlite3.Row:
    row: sqlite3.Row | None = m.db.conn.execute(
        "SELECT p.*, r.path AS root_path FROM photos p JOIN roots r ON r.id=p.root_id WHERE p.id=?",
        (photo_id,),
    ).fetchone()
    if row is None:
        raise repo.NotFound("Photo not found")
    return row


def _file(m: Manager, photo_id: int) -> tuple[sqlite3.Row, str]:
    """The photo's path, only if it is still inside its root or a quarantine folder."""
    row = _row(m, photo_id)
    path, root = os.path.realpath(row["path"]), os.path.realpath(row["root_path"])
    if not path.startswith(root.rstrip(os.sep) + os.sep) and not (
        row["status"] == "quarantined" and inside_quarantine(path)
    ):
        raise HTTPException(403, "This file is outside the scanned folder")
    if not os.path.isfile(long_path(path)):
        raise HTTPException(404, "The file is no longer there")
    return row, path


@router.get("/{photo_id}")
def metadata(photo_id: int, m: ManagerDep) -> dict[str, Any]:
    row = _row(m, photo_id)
    data = repo.photo_json(row, row["root_path"])
    data["companions"] = repo.companions_for(m.db, [row["unit_id"]]).get(row["unit_id"], [])
    return data


@router.get("/{photo_id}/thumb")
def thumb(photo_id: int, m: ManagerDep) -> Response:
    target = thumbs.thumb_path(m.paths.thumbs, photo_id)
    if not target.exists():
        row, path = _file(m, photo_id)
        twin = _twin_thumb(m, row)
        if twin is not None:
            target = twin
        else:
            rgb = _pixels(path, m.settings.analysis_long_side_px, m)
            thumbs.write_thumb(m.paths.thumbs, photo_id, rgb, m.settings.thumb_long_side_px)
    return FileResponse(target, media_type="image/webp", headers={"Cache-Control": _THUMB_CACHE})


def _twin_thumb(m: Manager, row: sqlite3.Row) -> Any:
    """An identical copy's thumbnail will do."""
    if not row["sha256"]:
        return None
    for r in m.db.conn.execute("SELECT id FROM photos WHERE sha256=?", (row["sha256"],)):
        path = thumbs.thumb_path(m.paths.thumbs, r["id"])
        if path.exists():
            return path
    return None


def _pixels(path: str, long_side: int, m: Manager) -> np.ndarray:
    decode.set_pixel_limit(m.settings.max_image_megapixels)
    try:
        rgb = decode.decode(path, os.path.basename(path), long_side).rgb
    except decode.DecodeProblem as err:
        raise HTTPException(415, f"This image cannot be shown: {err}") from err
    except OSError as err:
        raise HTTPException(404, err.strerror or str(err)) from err
    if rgb is None:
        raise HTTPException(415, "This RAW file has no preview")
    return rgb


@router.get("/{photo_id}/full")
def full(photo_id: int, m: ManagerDep) -> Response:
    """The original when a browser can show it upright, otherwise a JPEG made on the fly."""
    row, path = _file(m, photo_id)
    headers = {"Cache-Control": _THUMB_CACHE}
    media = _AS_IS.get(row["format"] or "")
    if media and _shows_upright(path, row["format"]):
        return FileResponse(long_path(path), media_type=media, headers=headers)
    rgb = _pixels(path, max(Image.MAX_IMAGE_PIXELS or 1, 1), m)
    buffer = io.BytesIO()
    Image.fromarray(rgb).save(buffer, "JPEG", quality=FULL_JPEG_QUALITY)
    return Response(buffer.getvalue(), media_type="image/jpeg", headers=headers)


def _shows_upright(path: str, fmt: str) -> bool:
    if ext_of(path) in RAW_EXTS:
        return False
    if fmt == "jpeg":
        return True  # browsers apply the EXIF orientation of JPEGs
    try:
        with Image.open(long_path(path)) as img:
            return decode._orientation(img) == 1 and not img.mode.startswith("I")
    except Exception:
        return True


@router.post("/{photo_id}/reveal")
def reveal(photo_id: int, m: ManagerDep) -> dict[str, bool]:
    """Show the file in Finder, Explorer or the Linux file manager."""
    _, path = _file(m, photo_id)
    try:
        _reveal(path)
    except OSError as err:
        raise HTTPException(501, f"No file manager could be opened. The file is at {path}") from err
    return {"ok": True}


@skipped_router.post("/{skip_id}/reveal")
def reveal_skipped(scan_id: int, skip_id: int, m: ManagerDep) -> dict[str, bool]:
    row = m.db.conn.execute(
        "SELECT path FROM scan_skips WHERE scan_id=? AND id=?", (scan_id, skip_id)
    ).fetchone()
    if row is None:
        raise HTTPException(404, "This entry is no longer in the list.")
    try:
        _reveal(row["path"])
    except OSError as err:
        raise HTTPException(501, f"No file manager could be opened. See {row['path']}") from err
    return {"ok": True}


def is_wsl() -> bool:
    return sys.platform == "linux" and "microsoft" in platform.release().lower()


def _reveal(path: str) -> None:
    quiet: dict[str, Any] = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path], **quiet)
    elif os.name == "nt":
        subprocess.Popen(f'explorer /select,"{path}"', **quiet)
    elif is_wsl() and shutil.which("explorer.exe"):
        windows = subprocess.run(
            ["wslpath", "-w", path], capture_output=True, text=True, check=False
        ).stdout.strip()
        subprocess.Popen(["explorer.exe", f"/select,{windows}"], **quiet)
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(path)], **quiet)
