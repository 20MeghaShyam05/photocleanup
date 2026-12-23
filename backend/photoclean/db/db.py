"""SQLite access: one connection per thread, one writer at a time, migrations, backups."""

from __future__ import annotations

import logging
import re
import shutil
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from photoclean.actions import safe_fs
from photoclean.config import DB_BACKUPS, AppPaths

log = logging.getLogger(__name__)

_HERE = Path(__file__).parent
_BUSY_TIMEOUT_MS = 30_000


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def migration_scripts() -> list[tuple[int, str]]:
    scripts = [(1, (_HERE / "schema.sql").read_text("utf-8"))]
    for file in sorted((_HERE / "migrations").glob("*.sql")):
        match = re.match(r"(\d+)_", file.name)
        if match:
            scripts.append((int(match.group(1)), file.read_text("utf-8")))
    return scripts


class Database:
    """Open with Database(paths). `recovered` says whether the file had to be replaced."""

    def __init__(self, paths: AppPaths, backup: bool = True) -> None:
        self.paths = paths.ensure()
        self.recovered: Literal["backup", "fresh"] | None = None
        self._local = threading.local()
        self._write_lock = threading.RLock()
        self._connections: list[sqlite3.Connection] = []
        existed = paths.db.exists()
        if existed and not self._healthy(paths.db):
            self._recover()
        if existed and backup and self.recovered is None:
            self._backup()
        self._migrate()

    # ------------------------------------------------------------ connections
    @property
    def conn(self) -> sqlite3.Connection:
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(
                self.paths.db, isolation_level=None, check_same_thread=False,
                timeout=_BUSY_TIMEOUT_MS / 1000,
            )  # fmt: skip
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
            self._local.conn = conn
            with self._write_lock:
                self._connections.append(conn)
        return conn

    @contextmanager
    def write(self, durable: bool = False) -> Iterator[sqlite3.Connection]:
        """One write transaction. durable=True syncs to disk, for the write-ahead log."""
        conn = self.conn
        with self._write_lock:
            if conn.in_transaction:  # nested use joins the outer transaction
                yield conn
                return
            if durable:
                conn.execute("PRAGMA synchronous=FULL")
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    yield conn
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
                conn.execute("COMMIT")
            finally:
                if durable:
                    conn.execute("PRAGMA synchronous=NORMAL")

    def close(self) -> None:
        with self._write_lock:
            for conn in self._connections:
                conn.close()
            self._connections.clear()
        self._local = threading.local()

    # ------------------------------------------------------------ startup
    @staticmethod
    def _healthy(path: Path) -> bool:
        try:
            conn = sqlite3.connect(path)
            try:
                ok: bool = conn.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok"
                conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
                return ok
            finally:
                conn.close()
        except sqlite3.DatabaseError as err:
            log.error("Database check failed: %s", err)
            return False

    def _recover(self) -> None:
        data = self.paths.data
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        for suffix in ("", "-wal", "-shm"):
            broken = data / f"photoclean.db{suffix}"
            if broken.exists():
                safe_fs.replace_app_file(
                    broken, data / f"photoclean.corrupt-{stamp}.db{suffix}", data
                )
        for candidate in sorted(self.paths.backups.glob("photoclean-*.db"), reverse=True):
            if self._healthy(candidate):
                shutil.copy2(candidate, self.paths.db)
                self.recovered = "backup"
                log.warning("Database was corrupt; restored %s", candidate.name)
                return
        self.recovered = "fresh"
        log.warning("Database was corrupt and no backup was usable; starting fresh")

    def _backup(self) -> None:
        target = self.paths.backups / f"photoclean-{datetime.now():%Y%m%d-%H%M%S-%f}.db"
        try:
            src = sqlite3.connect(self.paths.db)
            dst = sqlite3.connect(target)
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
        except sqlite3.Error as err:
            log.error("Database backup failed: %s", err)
            safe_fs.remove_app_file(target, self.paths.backups)
            return
        for old in sorted(self.paths.backups.glob("photoclean-*.db"), reverse=True)[DB_BACKUPS:]:
            safe_fs.remove_app_file(old, self.paths.backups)

    def _migrate(self) -> None:
        conn = self.conn
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        scripts = migration_scripts()
        if version > scripts[-1][0]:
            raise RuntimeError(
                "The PhotoClean database was made by a newer version of the app. Please update."
            )
        for number, sql in scripts:
            if number > version:
                conn.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version={number};\nCOMMIT;")
