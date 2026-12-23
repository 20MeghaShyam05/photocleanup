"""Folder browser, known folders, settings."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

import psutil
from fastapi import APIRouter, HTTPException

from photoclean.actions.safe_fs import long_path
from photoclean.api.deps import ManagerDep
from photoclean.config import Settings
from photoclean.db import repo

router = APIRouter(prefix="/api")
_WSL_DRIVES = "/mnt"


@router.get("/health")
def health(m: ManagerDep) -> dict[str, Any]:
    return {"ok": True, "notices": m.notices}


def _places() -> list[dict[str, str]]:
    """Starting points: the home folder, its usual subfolders, then drives and volumes."""
    home = Path.home()
    places = [{"name": "Home", "path": str(home)}]
    known = _windows_folders() if os.name == "nt" else {}
    for name in ("Pictures", "Photos", "Desktop", "Downloads"):
        folder = known.get(name) or home / name
        if folder.is_dir():
            places.append({"name": name, "path": str(folder)})
    if os.name == "nt":
        mounts = [p.mountpoint for p in psutil.disk_partitions(all=True)]
    else:
        mounts = ["/"]
        for parent in ("/Volumes", "/media", f"/media/{home.name}", f"/run/media/{home.name}"):
            mounts += [str(p) for p in _subfolders(parent)]
        mounts += [str(p) for p in _subfolders(_WSL_DRIVES) if len(p.name) == 1]
    for mount in dict.fromkeys(mounts):
        places.append({"name": mount, "path": mount})
    return places


# Where Windows keeps these folders; OneDrive often moves them out of the home folder.
_SHELL_FOLDERS = {
    "Pictures": "My Pictures",
    "Desktop": "Desktop",
    "Downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
}


def _windows_folders() -> dict[str, Path]:
    try:
        import winreg
    except ImportError:
        return {}
    out: dict[str, Path] = {}
    key_path = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:  # type: ignore[attr-defined]
            for name, value_name in _SHELL_FOLDERS.items():
                try:
                    value, _ = winreg.QueryValueEx(key, value_name)  # type: ignore[attr-defined]
                except OSError:
                    continue
                out[name] = Path(os.path.expandvars(str(value)))
    except OSError:
        pass
    return out


def _subfolders(path: str) -> list[Path]:
    try:
        return sorted(p for p in Path(path).iterdir() if p.is_dir())
    except OSError:
        return []


@router.get("/fs/list")
def list_folders(path: str = "") -> dict[str, Any]:
    """Folders only, never files."""
    if not path.strip():
        return {"path": "", "parent": None, "folders": _places()}
    path = os.path.abspath(os.path.expanduser(path.strip()))
    folders = []
    try:
        with os.scandir(long_path(path)) as entries:
            for entry in entries:
                try:
                    if entry.is_symlink() or not entry.is_dir() or _hidden(entry):
                        continue
                except OSError:
                    continue
                folders.append({"name": entry.name, "path": os.path.join(path, entry.name)})
    except OSError as err:
        raise HTTPException(400, f"{path}: {err.strerror or err}") from err
    folders.sort(key=lambda f: f["name"].casefold())
    parent = os.path.dirname(path)
    return {"path": path, "parent": parent if parent != path else "", "folders": folders}


def _hidden(entry: os.DirEntry[str]) -> bool:
    if entry.name.startswith((".", "$")):
        return True
    attributes = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
    return bool(attributes & stat.FILE_ATTRIBUTE_HIDDEN)


@router.get("/roots")
def roots(m: ManagerDep) -> list[dict[str, Any]]:
    return repo.roots_overview(m.db)


@router.get("/settings")
def get_settings(m: ManagerDep) -> dict[str, Any]:
    return {"settings": m.settings.model_dump(), "defaults": Settings().model_dump()}


@router.put("/settings")
def put_settings(settings: Settings, m: ManagerDep) -> dict[str, Any]:
    return {"settings": m.update_settings(settings).model_dump()}
