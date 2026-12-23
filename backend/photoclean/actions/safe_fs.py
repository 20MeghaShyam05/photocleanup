"""The only module allowed to move or remove files.

User files are only ever moved (to quarantine, or back) or handed to the OS trash. The single
place where a user file's original is removed is the end of a cross-drive move, after the copy
has been flushed and its SHA-256 compared with the source.
"""

from __future__ import annotations

import errno
import hashlib
import logging
import os
import shutil
import stat
import tempfile
from pathlib import Path

from photoclean.config import FULL_HASH_CHUNK_BYTES, QUARANTINE_DIR_NAME

log = logging.getLogger(__name__)

PARTIAL_SUFFIX = ".photoclean-partial"
_WIN_NOT_SAME_DEVICE = 17
_WIN_MAX_PATH_SAFE = 240


class MoveError(OSError):
    """A move that did not happen. The source file is still in place."""


class TrashUnavailable(OSError):
    """The OS trash refused the file. The file is still in place."""


def long_path(path: str) -> str:
    """Add the \\\\?\\ prefix on Windows so paths over 260 characters work."""
    if os.name != "nt":
        return path
    return to_extended_path(path)


def to_extended_path(path: str) -> str:
    if path.startswith("\\\\?\\") or len(path) < _WIN_MAX_PATH_SAFE:
        return path
    path = path.replace("/", "\\")
    if path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(long_path(path), "rb") as f:
        while chunk := f.read(FULL_HASH_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def exists(path: str) -> bool:
    return os.path.lexists(long_path(path))


def stat_file(path: str) -> os.stat_result:
    return os.stat(long_path(path), follow_symlinks=False)


def make_dirs(path: str) -> None:
    os.makedirs(long_path(path), exist_ok=True)


def _is_cross_device(err: OSError) -> bool:
    return err.errno == errno.EXDEV or getattr(err, "winerror", None) == _WIN_NOT_SAME_DEVICE


def move_file(src: str, dst: str) -> None:
    """Move one file without ever overwriting. Raises MoveError with the source intact."""
    real_src, real_dst = long_path(src), long_path(dst)
    if not stat.S_ISREG(os.lstat(real_src).st_mode):
        raise MoveError(errno.EINVAL, "Not a regular file", src)
    if os.path.lexists(real_dst):
        raise MoveError(errno.EEXIST, "Destination already exists", dst)
    os.makedirs(os.path.dirname(real_dst), exist_ok=True)
    try:
        os.rename(real_src, real_dst)
    except OSError as err:
        if not _is_cross_device(err):
            raise
        _copy_verify_remove(src, dst)


def _copy_verify_remove(src: str, dst: str) -> None:
    partial = long_path(dst + PARTIAL_SUFFIX)
    real_src, real_dst = long_path(src), long_path(dst)
    try:
        shutil.copy2(real_src, partial)
        with open(partial, "rb+") as f:
            os.fsync(f.fileno())
        if sha256_file(src) != sha256_file(dst + PARTIAL_SUFFIX):
            raise MoveError(errno.EIO, "The copy did not match the original", dst)
        if os.path.lexists(real_dst):
            raise MoveError(errno.EEXIST, "Destination already exists", dst)
        os.rename(partial, real_dst)
    except BaseException:
        _remove_quietly(partial)
        raise
    try:
        os.remove(real_src)
    except OSError:
        # The source cannot be removed, so this is not a move: drop our copy, keep the source.
        _remove_quietly(real_dst)
        raise


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as err:
        log.warning("Could not remove incomplete copy %s: %s", path, err)


def drop_interrupted_copy(src: str, dst: str) -> bool:
    """After a crash during a cross-drive move: remove our copy at dst if src still has it.

    Returns True if a copy was removed. Never touches src.
    """
    if not exists(src):
        return False
    removed = False
    if exists(dst + PARTIAL_SUFFIX):
        _remove_quietly(long_path(dst + PARTIAL_SUFFIX))
        removed = True
    if (
        exists(dst)
        and not os.path.samefile(long_path(src), long_path(dst))
        and sha256_file(src) == sha256_file(dst)
    ):
        _remove_quietly(long_path(dst))
        removed = True
    return removed


def send_to_trash(path: str) -> None:
    """Hand a quarantined file to the OS trash. Never falls back to deletion."""
    if QUARANTINE_DIR_NAME not in Path(path).parts:
        raise TrashUnavailable(errno.EPERM, "Only quarantined files can be sent to the trash", path)
    try:
        from send2trash import send2trash

        send2trash(path)
    except Exception as err:  # send2trash raises several unrelated types
        raise TrashUnavailable(
            errno.EIO, f"The system trash is not available: {err}", path
        ) from err
    if exists(path):
        raise TrashUnavailable(errno.EIO, "The system trash did not take the file", path)


def prune_empty_dirs(top: str, keep: str) -> None:
    """Remove empty folders under top, then top and its empty parents up to (not including) keep."""
    for folder, _, _ in os.walk(long_path(top), topdown=False):
        try:
            os.rmdir(folder)
        except OSError:
            pass
    current = os.path.dirname(top)
    while current.startswith(keep) and current != keep:
        try:
            os.rmdir(long_path(current))
        except OSError:
            break
        current = os.path.dirname(current)


def is_writable_dir(path: str) -> bool:
    if not os.access(path, os.W_OK | os.X_OK):
        return False
    if hasattr(os, "statvfs"):
        try:
            return not os.statvfs(path).f_flag & os.ST_RDONLY
        except OSError:
            return False
    try:  # Windows: os.access ignores ACLs and locked volumes, so try a file of our own.
        with tempfile.TemporaryFile(dir=path, prefix=".photoclean-probe"):
            return True
    except OSError:
        return False


# ------------------------------------------------------- the app's own files, never user files
def _require_inside(path: Path, app_dir: Path) -> None:
    if not path.absolute().is_relative_to(app_dir.absolute()):
        raise PermissionError(f"{path} is not inside the app folder {app_dir}")


def remove_app_file(path: Path, app_dir: Path) -> None:
    _require_inside(path, app_dir)
    path.unlink(missing_ok=True)


def replace_app_file(src: Path, dst: Path, app_dir: Path) -> None:
    _require_inside(src, app_dir)
    _require_inside(dst, app_dir)
    os.replace(src, dst)
