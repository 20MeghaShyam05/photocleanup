"""Move photo units to quarantine and back. A unit is never split."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Sequence

from photoclean.actions import safe_fs
from photoclean.actions.ledger import Ledger, Move
from photoclean.config import FAT_MTIME_GRANULARITY_NS, QUARANTINE_DIR_NAME, Settings
from photoclean.db.repo import chunks, marks
from photoclean.scanner.discovery import root_reachable
from photoclean.scanner.fsinfo import describe

log = logging.getLogger(__name__)
Progress = Callable[[int, int], None]

README = """This folder belongs to PhotoClean.

Photos you chose to remove are kept here. Nothing in this folder has been deleted.

To put photos back, open PhotoClean, go to History and choose Undo. You can also move files back
by hand: each numbered folder is one batch, and inside it every file has the same folder path it
had before.

To free the space, use "Empty quarantine" in History. That moves these files to your system trash.
"""


class ApplyDisabled(Exception):
    """The folder cannot be changed at all. The message is shown to the user."""


def quarantine_base(root: str, settings: Settings) -> str:
    """Always a folder called .photoclean-quarantine, so every later scan recognizes it."""
    return os.path.join(settings.quarantine_dir or root, QUARANTINE_DIR_NAME)


def apply_problem(root: str, settings: Settings) -> str | None:
    """Why Apply is not possible for this root, or None if it is."""
    if not root_reachable(root):
        return f"Folder not reachable: {root}"
    if not safe_fs.is_writable_dir(root):
        return (
            f"{root} is read-only (a locked card or a read-only share), so photos cannot be moved. "
            "You can still review them."
        )
    if settings.quarantine_dir:
        parent = settings.quarantine_dir
        while not os.path.isdir(parent) and os.path.dirname(parent) != parent:
            parent = os.path.dirname(parent)
        if not safe_fs.is_writable_dir(parent):
            return f"The quarantine folder {settings.quarantine_dir} cannot be written to."
    return None


def same_file_state(
    size: int, mtime_ns: int, stat_size: int, stat_mtime: int, is_fat: bool
) -> bool:
    if size != stat_size:
        return False
    if is_fat:
        return abs(mtime_ns - stat_mtime) <= FAT_MTIME_GRANULARITY_NS
    return mtime_ns == stat_mtime


def free_targets(moves: Sequence[Move], targets: dict[int, str], suffixes: Sequence[str]) -> str:
    """Give the whole unit the first suffix that makes every target name free.

    'a.jpg' and 'a.jpg.json' become 'a (2).jpg' and 'a (2).jpg.json', so they stay a pair.
    Returns the suffix used.
    """
    primary = next((m for m in moves if m.role == "primary"), moves[0])
    stem = os.path.splitext(os.path.basename(targets[primary.photo_id]))[0]
    n = 0
    while True:
        suffix = (
            suffixes[n] if n < len(suffixes) else _numbered(suffixes[-1], n - len(suffixes) + 2)
        )
        names = {}
        for m in moves:
            folder, name = os.path.split(targets[m.photo_id])
            if name.casefold().startswith(stem.casefold()):
                name = name[: len(stem)] + suffix + name[len(stem) :]
            else:
                base, ext = os.path.splitext(name)
                name = base + suffix + ext
            names[m.photo_id] = os.path.join(folder, name)
        if not any(safe_fs.exists(t) for t in names.values()):
            for m in moves:
                m.dst = names[m.photo_id]
            return suffix
        n += 1


def _numbered(suffix: str, n: int) -> str:
    """' (2)' then ' (3)'; ' (restored)' then ' (restored 2)'."""
    inner = suffix.strip(" ()")
    return f" ({int(inner) + n - 1})" if inner.isdigit() else f" ({inner} {n})"


class Mover:
    def __init__(self, ledger: Ledger) -> None:
        self.ledger, self.db = ledger, ledger.db

    # ------------------------------------------------------------ to quarantine
    def quarantine(
        self, batch_id: int, root: str, unit_ids: Sequence[int], settings: Settings,
        progress: Progress | None = None,
    ) -> None:  # fmt: skip
        base = quarantine_base(root, settings)
        is_fat = describe(root).is_fat
        try:
            self._prepare(base)
        except OSError as err:
            raise ApplyDisabled(
                f"The quarantine folder {base} could not be created: {err.strerror or err}"
            ) from err
        for n, unit_id in enumerate(unit_ids):
            moves = self._unit_moves(unit_id, ("active", "problem"))
            if moves:
                targets = {
                    m.photo_id: os.path.join(base, str(batch_id), os.path.relpath(m.src, root))
                    for m in moves
                }
                self._move_unit(batch_id, "quarantine", root, moves, targets, (" (2)",), is_fat)
            if progress:
                progress(n + 1, len(unit_ids))

    def _prepare(self, base: str) -> None:
        safe_fs.make_dirs(base)
        readme = os.path.join(base, "README.txt")
        if not safe_fs.exists(readme):
            with open(safe_fs.long_path(readme), "w", encoding="utf-8") as f:
                f.write(README)

    def _unit_moves(self, unit_id: int, statuses: tuple[str, ...]) -> list[Move]:
        """Primary first, then companions."""
        rows = self.db.conn.execute(
            f"SELECT * FROM photos WHERE unit_id=? AND status IN ({marks(statuses)}) "
            "ORDER BY role!='primary', path",
            (unit_id, *statuses),
        )
        return [_move(r) for r in rows]

    # ------------------------------------------------------------ back to the original place
    def restore(
        self, batch_id: int, root: str, targets: dict[int, str], progress: Progress | None = None
    ) -> list[str]:
        """`targets`: photo id -> original path. Returns notes about renamed files."""
        is_fat = describe(root).is_fat
        rows = []
        for part in chunks(list(targets)):
            rows += self.db.conn.execute(
                f"SELECT * FROM photos WHERE id IN ({marks(part)}) AND status='quarantined' "
                "ORDER BY unit_id, role!='primary', path",
                tuple(part),
            ).fetchall()
        units: dict[int, list[Move]] = {}
        for r in rows:
            units.setdefault(r["unit_id"], []).append(_move(r))
        notes = []
        for n, moves in enumerate(units.values()):
            suffix = self._move_unit(
                batch_id, "restore", root, moves, {m.photo_id: targets[m.photo_id] for m in moves},
                (" (restored)",), is_fat,
            )  # fmt: skip
            if suffix:
                notes += [
                    f"{targets[m.photo_id]} already exists, so the photo was restored as "
                    f"{os.path.basename(m.dst or '')}"
                    for m in moves
                ]
            if progress:
                progress(n + 1, len(units))
        return notes

    # ------------------------------------------------------------ one unit
    def _move_unit(
        self, batch_id: int, op: str, root: str, moves: list[Move], targets: dict[int, str],
        suffixes: tuple[str, ...], is_fat: bool,
    ) -> str:  # fmt: skip
        """Verify every file, log, move, log. Returns the name suffix used, if any."""
        bad = self._verify(moves, root, is_fat)
        if bad:
            state, errors = bad
            self.ledger.reject(batch_id, op, moves, state, errors)
            return ""
        suffix = free_targets(moves, targets, ("", *suffixes))
        self.ledger.begin(batch_id, op, moves)
        moved: list[Move] = []
        for m in moves:
            try:
                self._verify_one(m, is_fat)
                safe_fs.move_file(m.src, m.dst or "")
                moved.append(m)
            except OSError as err:
                message = _message(err) if root_reachable(root) else f"Folder not reachable: {root}"
                log.warning("Could not move %s: %s", m.src, message)
                self._put_back(batch_id, op, moves, moved, m, message)
                return ""
        self.ledger.finish(batch_id, op, moves, "done")
        return suffix

    def _put_back(
        self, batch_id: int, op: str, moves: list[Move], moved: list[Move], failed: Move, why: str
    ) -> None:
        name = os.path.basename(failed.src)
        errors = {m.photo_id: f"Not moved, because {name} could not be moved" for m in moves}
        errors[failed.photo_id] = why
        stuck = []
        for m in reversed(moved):
            try:
                safe_fs.move_file(m.dst or "", m.src)
                errors[m.photo_id] = f"Moved back, because {name} could not be moved"
            except OSError as err:
                # Still safe: the file is where the log says, and Undo can restore it.
                errors[m.photo_id] = f"Could not be moved back: {_message(err)}"
                stuck.append(m)
        rest = [m for m in moves if m not in stuck]
        self.ledger.finish(batch_id, op, rest, "failed", errors)
        if stuck:
            self.ledger.finish(batch_id, op, stuck, "done", errors)

    def _verify(
        self, moves: list[Move], root: str, is_fat: bool
    ) -> tuple[str, dict[int, str]] | None:
        for m in moves:
            try:
                self._verify_one(m, is_fat)
            except safe_fs.MoveError as err:
                return "skipped", self._blame(moves, m, err.strerror or str(err))
            except FileNotFoundError:
                if not root_reachable(root):
                    why = f"Folder not reachable: {root}"
                    return "failed", {x.photo_id: why for x in moves}
                return "skipped", self._blame(moves, m, "The file is no longer there")
            except OSError as err:
                return "failed", self._blame(moves, m, _message(err))
        return None

    @staticmethod
    def _blame(moves: list[Move], culprit: Move, why: str) -> dict[int, str]:
        name = os.path.basename(culprit.src)
        return {
            m.photo_id: why if m is culprit else f"Not moved, because of {name}: {why}"
            for m in moves
        }

    @staticmethod
    def _verify_one(m: Move, is_fat: bool) -> None:
        st = safe_fs.stat_file(m.src)
        if not same_file_state(m.size, m.mtime_ns, st.st_size, st.st_mtime_ns, is_fat):
            raise safe_fs.MoveError(0, "The file changed after the scan")


def _move(r) -> Move:  # type: ignore[no-untyped-def]
    return Move(
        r["id"], r["path"], None, r["size_bytes"], r["mtime_ns"], r["sha256"], r["role"],
        r["unit_id"], r["problem"],
    )  # fmt: skip


def _message(err: OSError) -> str:
    return err.strerror or str(err)
