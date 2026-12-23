"""Stages 2 to 4: record what is on disk and decide which stored results still hold."""

from __future__ import annotations

import os
import sqlite3
from typing import Any

from photoclean.actions import safe_fs
from photoclean.actions.quarantine import same_file_state
from photoclean.config import WRITE_BATCH_ROWS, ScanOptions, Settings
from photoclean.db.db import Database, now_iso
from photoclean.db.repo import nfc, status_for
from photoclean.jobs.progress import Progress
from photoclean.scanner.discovery import FolderResult, Skip
from photoclean.scanner.fsinfo import FsInfo
from photoclean.scanner.pairing import FileEntry, UnitFiles
from photoclean.scanner.skip_rules import HARD_LINK

# Everything derived from a file's content; cleared when the file changes.
CONTENT_FIELDS = (
    "partial_hash", "sha256", "format", "width", "height", "exif_datetime", "date_source",
    "camera_make", "camera_model", "software", "phash", "dhash", "rot_hashes", "sharpness",
    "blur_global", "tenengrad", "textured_tiles", "mean_luma", "gray_std", "clipped_frac",
    "is_screenshot", "is_animated", "is_edit", "blur_class", "blur_exempt_reason", "embedding",
    "embedding_model", "blur_tiles", "anisotropy", "top_colors_frac", "exposure_time", "problem",
    "problem_detail",
)  # fmt: skip
_RESET = ", ".join(f"{f}=NULL" for f in CONTENT_FIELDS) + ", analyzer_versions='{}'"
_RETRY = ("in_use", "no_permission")  # problems worth another look on every scan


class Indexer:
    def __init__(
        self, db: Database, scan_id: int, root_id: int, root: str, settings: Settings,
        options: ScanOptions, fs: FsInfo, progress: Progress,
    ) -> None:  # fmt: skip
        self.db, self.scan_id, self.root_id, self.root = db, scan_id, root_id, root
        self.settings, self.options, self.fs, self.progress = settings, options, fs, progress
        self.seen: set[int] = set()
        self.links: dict[str, str] = {}
        self._folders: list[FolderResult] = []
        self._pending = 0
        self._load()

    def _load(self) -> None:
        prefix = self.root.rstrip(os.sep) + os.sep
        self.rows: dict[str, sqlite3.Row] = {}
        self.by_file_id: dict[str, sqlite3.Row] = {}
        for r in self.db.conn.execute(
            "SELECT id, path, size_bytes, mtime_ns, file_id, unit_id, role, status, problem, "
            "root_id FROM photos WHERE status NOT IN ('quarantined','trashed') "
            "AND substr(path, 1, ?)=?",
            (len(prefix), prefix),
        ):
            self.rows[r["path"]] = r
            if r["file_id"]:
                self.by_file_id[r["file_id"]] = r
        self.primary_of = dict(
            self.db.conn.execute(
                "SELECT u.id, u.primary_photo_id FROM units u JOIN photos p "
                "ON p.id=u.primary_photo_id WHERE substr(p.path, 1, ?)=?",
                (len(prefix), prefix),
            ).fetchall()
        )

    def add(self, folder: FolderResult) -> None:
        self._folders.append(folder)
        self._pending += len(folder.units) + len(folder.skips)
        if self._pending >= WRITE_BATCH_ROWS:
            self.flush()

    def flush(self) -> None:
        with self.db.write() as c:
            for folder in self._folders:
                units, problems = 0, 0
                for unit in folder.units:
                    if self._is_second_link(unit, folder):
                        continue
                    units += 1
                    problems += self._index_unit(c, unit)
                c.executemany(
                    "INSERT INTO scan_skips(scan_id, path, reason, detail) VALUES(?,?,?,?)",
                    [(self.scan_id, s.path, s.reason, s.detail) for s in folder.skips],
                )
                self.progress.advance(
                    units, photos=units, skipped=len(folder.skips), problems=problems
                )
        self._folders, self._pending = [], 0

    def _is_second_link(self, unit: UnitFiles, folder: FolderResult) -> bool:
        """Hard links are one file on disk: keep the first, list the others."""
        f = unit.primary
        if f.nlink < 2 or not f.file_id:
            return False
        first = self.links.setdefault(f.file_id, f.path)
        if first == f.path:
            return False
        folder.skips.append(Skip(f.path, HARD_LINK, f"The same file as {first}"))
        return True

    def _index_unit(self, c: sqlite3.Connection, unit: UnitFiles) -> int:
        photo_id, old_unit = self._index_file(c, unit.primary, "primary")
        if old_unit is not None and self.primary_of.get(old_unit) == photo_id:
            unit_id = old_unit
        else:
            unit_id = int(
                c.execute("INSERT INTO units(primary_photo_id) VALUES(?)", (photo_id,)).lastrowid
                or 0
            )
            c.execute("UPDATE photos SET unit_id=? WHERE id=?", (unit_id, photo_id))
        for role, f in unit.companions:
            companion_id, its_unit = self._index_file(c, f, role)
            if its_unit != unit_id:
                c.execute("UPDATE photos SET unit_id=? WHERE id=?", (unit_id, companion_id))
        c.execute(
            "INSERT OR IGNORE INTO scan_units(scan_id, unit_id) VALUES(?,?)",
            (self.scan_id, unit_id),
        )
        return int(unit.primary.size == 0)

    def _index_file(self, c: sqlite3.Connection, f: FileEntry, role: str) -> tuple[int, int | None]:
        row = self.rows.get(f.path) or self._renamed(c, f)
        empty = role == "primary" and f.size == 0
        if row is None:
            cur = c.execute(
                "INSERT INTO photos(root_id, path, path_nfc, role, size_bytes, mtime_ns, file_id, "
                "analyzer_versions, status, problem, updated_at) VALUES(?,?,?,?,?,?,?,'{}',?,?,?) "
                # A row can exist outside the rows loaded above, e.g. a trashed file's old path.
                "ON CONFLICT(path) DO UPDATE SET path=path || '#old-' || id RETURNING id, path",
                (self.root_id, f.path, nfc(f.path), role, f.size, f.mtime_ns, f.file_id,
                 "problem" if empty else "active", "zero_bytes" if empty else None, now_iso()),
            ).fetchone()  # fmt: skip
            if cur["path"] != f.path:
                return self._index_file(c, f, role)
            self.seen.add(cur["id"])
            return int(cur["id"]), None
        photo_id = int(row["id"])
        self.seen.add(photo_id)
        same = same_file_state(
            row["size_bytes"], row["mtime_ns"], f.size, f.mtime_ns, self.fs.is_fat
        )
        changes: dict[str, Any] = {}
        if row["role"] != role:
            changes["role"] = role
        if row["root_id"] != self.root_id:
            changes["root_id"] = self.root_id
        if row["file_id"] != f.file_id:
            changes["file_id"] = f.file_id
        reset = not same or row["problem"] in _RETRY
        if reset:
            changes |= {"size_bytes": f.size, "mtime_ns": f.mtime_ns}
            changes["status"] = "problem" if empty else "active"
        elif row["status"] in ("missing", "skipped"):
            changes["status"] = status_for(row["problem"])
        if reset:
            c.execute(f"UPDATE photos SET {_RESET} WHERE id=?", (photo_id,))
            if empty:
                changes["problem"] = "zero_bytes"
        if changes:
            changes["updated_at"] = now_iso()
            names = ", ".join(f"{k}=?" for k in changes)
            c.execute(f"UPDATE photos SET {names} WHERE id=?", (*changes.values(), photo_id))
        return photo_id, row["unit_id"]

    def _renamed(self, c: sqlite3.Connection, f: FileEntry) -> sqlite3.Row | None:
        """The same file under a new name or in another folder: keep its row and results."""
        row = self.by_file_id.get(f.file_id) if f.file_id and f.nlink < 2 else None
        if row is None or row["id"] in self.seen:
            return None
        if (row["size_bytes"], row["mtime_ns"]) != (f.size, f.mtime_ns):
            return None
        if safe_fs.exists(row["path"]):
            try:  # still there under the old name, unless only the case changed
                if not os.path.samefile(row["path"], f.path):
                    return None
            except OSError:
                return None
        clash = c.execute("SELECT 1 FROM photos WHERE path=?", (f.path,)).fetchone()
        if clash:
            return None
        c.execute(
            "UPDATE photos SET path=?, path_nfc=? WHERE id=?", (f.path, nfc(f.path), row["id"])
        )
        self.rows.pop(row["path"], None)
        return row

    def finish(self) -> None:
        """Mark files that were not found this time. They drop out of groups."""
        self.flush()
        gone = []
        for path, row in self.rows.items():
            if row["id"] in self.seen or row["status"] == "missing":
                continue
            direct = os.path.dirname(path) == self.root
            if self.options.include_subfolders or direct:
                gone.append((now_iso(), row["id"]))
        with self.db.write() as c:
            c.executemany("UPDATE photos SET status='missing', updated_at=? WHERE id=?", gone)
