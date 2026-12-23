"""Walk a folder tree, one folder at a time, without following links."""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Iterator
from dataclasses import dataclass, field

from photoclean.actions.safe_fs import long_path
from photoclean.config import IMAGE_EXTS, SIDECAR_EXTS, VIDEO_EXTS, Settings
from photoclean.scanner import skip_rules
from photoclean.scanner.cloud_stubs import icloud_stub_name, is_online_only
from photoclean.scanner.fsinfo import FsInfo, describe
from photoclean.scanner.pairing import FileEntry, UnitFiles, ext_of, pair_folder

_REPARSE_TAG_MOUNT_POINT = 0xA0000003


@dataclass(slots=True)
class Skip:
    path: str
    reason: str
    detail: str | None = None


@dataclass(slots=True)
class FolderResult:
    path: str
    units: list[UnitFiles] = field(default_factory=list)
    skips: list[Skip] = field(default_factory=list)


class RootError(Exception):
    """The folder cannot be scanned at all. The message is shown to the user."""


class RootUnreachable(Exception):
    """The root disappeared while scanning (drive unplugged, network dropped)."""


def check_root(path: str) -> str:
    """Validate a root before a scan and return its canonical absolute path."""
    path = os.path.expanduser(path.strip())
    if not path or not os.path.isabs(path):
        raise RootError(f"Please give a full folder path. Got: {path or '(empty)'}")
    try:
        st = os.stat(long_path(path))
        if not stat.S_ISDIR(st.st_mode):
            raise RootError(f"{path}: not a folder")
        with os.scandir(long_path(path)) as it:
            next(it, None)
    except OSError as err:
        raise RootError(f"{path}: {err.strerror or err}") from err
    real = os.path.realpath(path)
    if skip_rules.inside_quarantine(real):
        raise RootError(f"{path} is inside a PhotoClean quarantine folder and cannot be scanned.")
    library = skip_rules.managed_library_above(real)
    if library:
        raise RootError(f"{library}: {skip_rules.LIBRARY_WARNING}")
    return real


def root_reachable(root: str) -> bool:
    try:
        with os.scandir(long_path(root)) as it:
            next(it, None)
        return True
    except OSError:
        return False


def is_junction(entry: os.DirEntry[str]) -> bool:
    checker = getattr(entry, "is_junction", None)
    if checker is not None:
        return bool(checker())
    try:
        tag = getattr(entry.stat(follow_symlinks=False), "st_reparse_tag", 0)
    except OSError:
        return False
    return tag == _REPARSE_TAG_MOUNT_POINT


def _file_id(st: os.stat_result, fs: FsInfo) -> str | None:
    if fs.is_fat or st.st_ino == 0:
        return None
    return f"{st.st_dev}:{st.st_ino}"


def walk(
    root: str, settings: Settings, include_subfolders: bool = True, fs: FsInfo | None = None
) -> Iterator[FolderResult]:
    """Yield one FolderResult per folder. Memory use does not grow with the size of the tree."""
    fs = fs or describe(root)
    skip_names = frozenset(n.casefold() for n in settings.skip_folder_names)
    stack = [root]
    while stack:
        folder = stack.pop()
        result = FolderResult(folder)
        try:
            with os.scandir(long_path(folder)) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError as err:
            if not root_reachable(root):
                raise RootUnreachable(root) from err
            if err.errno != errno.ENOENT:
                result.skips.append(Skip(folder, skip_rules.NO_PERMISSION, err.strerror))
            yield result
            continue
        if skip_rules.holds_lightroom_catalog(e.name for e in entries):
            result.skips.append(Skip(folder, skip_rules.APP_LIBRARY, skip_rules.LIBRARY_WARNING))
            yield result
            continue
        files: list[FileEntry] = []
        subfolders: list[str] = []
        for entry in entries:
            path = os.path.join(folder, entry.name)
            try:
                _visit(entry, path, fs, skip_names, include_subfolders, files, subfolders, result)
            except OSError as err:
                if not root_reachable(root):
                    raise RootUnreachable(root) from err
                if err.errno != errno.ENOENT:
                    result.skips.append(Skip(path, skip_rules.NO_PERMISSION, err.strerror))
        result.units, leftovers = pair_folder(files)
        for left in leftovers:
            reason = skip_rules.ONLINE_ONLY if left.online_only else skip_rules.NOT_IMAGE
            result.skips.append(Skip(left.path, reason))
        stack.extend(reversed(subfolders))
        yield result


def _visit(
    entry: os.DirEntry[str], path: str, fs: FsInfo, skip_names: frozenset[str],
    include_subfolders: bool, files: list[FileEntry], subfolders: list[str], result: FolderResult,
) -> None:  # fmt: skip
    name = entry.name
    if entry.is_symlink() or is_junction(entry):
        result.skips.append(Skip(path, skip_rules.SYMLINK, "Links are not followed"))
        return
    if entry.is_dir(follow_symlinks=False):
        reason = skip_rules.skip_dir(name, skip_names)
        if reason:
            detail = skip_rules.LIBRARY_WARNING if reason == skip_rules.APP_LIBRARY else None
            result.skips.append(Skip(path, reason, detail))
        elif include_subfolders:
            subfolders.append(path)
        return
    stub = icloud_stub_name(name)
    if stub is not None and ext_of(stub) in IMAGE_EXTS | VIDEO_EXTS:
        result.skips.append(Skip(path, skip_rules.ONLINE_ONLY))
        return
    reason = skip_rules.skip_file(name)
    if reason:
        result.skips.append(Skip(path, reason))
        return
    if ext_of(name) not in IMAGE_EXTS | VIDEO_EXTS | SIDECAR_EXTS:
        result.skips.append(Skip(path, skip_rules.NOT_IMAGE))
        return
    # On Windows DirEntry.stat() lacks the file id and link count.
    st = (
        os.stat(long_path(path), follow_symlinks=False)
        if os.name == "nt"
        else entry.stat(follow_symlinks=False)
    )
    if not stat.S_ISREG(st.st_mode):
        result.skips.append(Skip(path, skip_rules.NOT_IMAGE, "Not a regular file"))
        return
    files.append(
        FileEntry(
            path, st.st_size, st.st_mtime_ns, _file_id(st, fs), st.st_nlink,
            is_online_only(st, fs.is_wsl_windows),
        )
    )  # fmt: skip
