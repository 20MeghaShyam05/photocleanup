"""Shared by the test modules."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from photoclean.config import ALL_DETECTORS, QUARANTINE_DIR_NAME, AppPaths, ScanOptions, Settings
from photoclean.db import repo
from photoclean.grouping.features import UnitFeatures
from photoclean.jobs.manager import Manager


def rel(path: str, root: Path) -> str:
    return os.path.relpath(path, os.path.realpath(root)).replace(os.sep, "/")


def tree(root: Path, quarantine: bool = True) -> dict[str, str]:
    """Every regular file and its SHA-256."""
    out = {}
    for folder, dirs, files in os.walk(root):
        if not quarantine and QUARANTINE_DIR_NAME in dirs:
            dirs.remove(QUARANTINE_DIR_NAME)
        for name in files:
            path = Path(folder) / name
            if not path.is_symlink() and name != "README.txt":
                out[rel(str(path), root)] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


class Scanned:
    """A finished scan with easy access to its results by relative path."""

    def __init__(self, manager: Manager, root: Path, scan_id: int) -> None:
        self.m, self.root, self.id = manager, root, scan_id

    def groups(self, kind: str) -> list[dict[str, Any]]:
        return repo.list_groups(self.m.db, self.id, kind, None, 0, 10**6)["groups"]

    def members(self, group: dict[str, Any]) -> dict[str, dict[str, Any]]:
        return {rel(m["photo"]["path"], self.root): m for m in group["members"]}

    def sets(self, kind: str) -> set[frozenset[str]]:
        return {frozenset(self.members(g)) for g in self.groups(kind)}

    def group_with(self, kind: str, name: str) -> dict[str, Any]:
        return next(g for g in self.groups(kind) if name in self.members(g))

    def keeper(self, group: dict[str, Any]) -> str:
        by_unit = {m["unit_id"]: p for p, m in self.members(group).items()}
        return by_unit[group["keeper"]]

    def photo(self, name: str) -> Any:
        path = os.path.join(os.path.realpath(self.root), *name.split("/"))
        return self.m.db.conn.execute("SELECT * FROM photos WHERE path=?", (path,)).fetchone()

    def standalone(self) -> dict[str, dict[str, Any]]:
        items = repo.list_standalone(self.m.db, self.id, None, None, 0, 10**6)["items"]
        return {rel(i["photo"]["path"], self.root): i for i in items}

    def apply(self, scope: str = "automatic", confirm: bool = False) -> dict[str, Any]:
        batch = self.m.apply(self.id, scope, confirm)
        self.m.wait()
        return self.m.batch_detail(batch)

    def undo(self, batch_id: int) -> dict[str, Any]:
        batch = self.m.undo(batch_id)
        self.m.wait()
        return self.m.batch_detail(batch)


def scan(
    manager: Manager, root: Path, settings: Settings | None = None, subfolders: bool = True,
    detectors: tuple[str, ...] = ALL_DETECTORS,
) -> Scanned:  # fmt: skip
    options = ScanOptions(include_subfolders=subfolders, detectors=list(detectors))  # type: ignore[arg-type]
    job = manager.start_scan(str(root), options, settings)
    manager.wait()
    assert job.progress.status == "done", job.progress.message
    return Scanned(manager, root, job.scan_id)


def make_manager(paths: AppPaths, embedder: str = "layout") -> Manager:
    manager = Manager(paths, embedder)
    manager.settings = Settings(workers=2)
    return manager


def unit(unit_id: int, path: str = "", **kw: Any) -> UnitFeatures:
    """A made-up photo for rule tests."""
    path = path or f"/r/{unit_id}.jpg"
    defaults: dict[str, Any] = {
        "size": 1000, "mtime_ns": 10**18, "width": 4000, "height": 3000, "format": "jpeg",
        "sharpness": 200.0, "textured_tiles": 16, "mean_luma": 118.0, "gray_std": 50.0,
        "has_camera": True, "total_bytes": 1000,
    }  # fmt: skip
    values = defaults | kw
    u = UnitFeatures(unit_id, unit_id, path, os.path.relpath(path, "/r"), values.pop("size"),
                     values.pop("mtime_ns"))  # fmt: skip
    for key, value in values.items():
        setattr(u, key, value)
    return u
