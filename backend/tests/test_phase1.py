"""Foundation: safety source scan, config, database, safe_fs, discovery and pairing."""

from __future__ import annotations

import ast
import errno
import os
import sqlite3
import unicodedata
from pathlib import Path

import pytest

import photoclean
from photoclean.actions import safe_fs
from photoclean.config import AppPaths, Settings, load_settings, save_settings
from photoclean.db.db import Database, migration_scripts
from photoclean.scanner import cloud_stubs, discovery, skip_rules
from photoclean.scanner.fsinfo import FsInfo
from photoclean.scanner.pairing import FileEntry, pair_folder

SOURCE = Path(photoclean.__file__).parent
FORBIDDEN = {
    "os": {"remove", "unlink", "rename", "renames", "replace", "rmdir", "removedirs"},
    "shutil": {"rmtree", "move"},
}
FORBIDDEN_METHODS = {"unlink", "rmdir", "rename"}


def forbidden_calls(tree: ast.AST) -> list[str]:
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in FORBIDDEN:
            found += [a.name for a in node.names if a.name in FORBIDDEN[node.module]]
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] + [getattr(node, "module", "") or ""]
            found += [n for n in names if n.split(".")[0] == "send2trash"]
        if isinstance(node, ast.Attribute):
            owner = node.value.id if isinstance(node.value, ast.Name) else ""
            if node.attr in FORBIDDEN.get(owner, set()) or node.attr in FORBIDDEN_METHODS:
                found.append(f"{owner}.{node.attr}")
    return found


def test_only_safe_fs_moves_or_removes_files() -> None:
    checked = 0
    for file in SOURCE.rglob("*.py"):
        if file == SOURCE / "actions" / "safe_fs.py":
            continue
        checked += 1
        assert forbidden_calls(ast.parse(file.read_text("utf-8"))) == [], file
    assert checked > 10


def test_the_source_scan_itself_catches_calls() -> None:
    code = (
        "import os, shutil\nfrom os import unlink\nos.remove('a')\nshutil.move('a','b')\np.unlink()"
    )
    assert len(forbidden_calls(ast.parse(code))) == 4


# ------------------------------------------------------------------ discovery
def discover(
    root: Path, settings: Settings, **kw: object
) -> tuple[dict[str, list[str]], dict[str, str]]:
    units: dict[str, list[str]] = {}
    skips: dict[str, str] = {}
    rel = lambda p: os.path.relpath(p, root).replace(os.sep, "/")  # noqa: E731
    for folder in discovery.walk(str(root), settings, **kw):  # type: ignore[arg-type]
        for unit in folder.units:
            units[rel(unit.primary.path)] = sorted(rel(c.path) for _, c in unit.companions)
        for skip in folder.skips:
            skips[rel(skip.path)] = skip.reason
    return units, skips


def test_discovery_matches_expected(photos: Path, expected: dict, settings: Settings) -> None:
    units, skips = discover(photos, settings)
    assert units == expected["units"]
    assert skips == expected["skips"]


def test_without_subfolders(photos: Path, settings: Settings) -> None:
    units, _ = discover(photos / "near", settings, include_subfolders=False)
    assert units == {}


def test_unreadable_subfolder_is_listed_and_scan_continues(
    tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a", "locked", "z"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "x.jpg").write_bytes(b"x")
    real = os.scandir

    def scandir(path: str):  # type: ignore[no-untyped-def]
        if str(path).endswith("locked"):
            raise PermissionError(errno.EACCES, "Permission denied", path)
        return real(path)

    monkeypatch.setattr(discovery.os, "scandir", scandir)
    units, skips = discover(tmp_path, settings)
    assert set(units) == {"a/x.jpg", "z/x.jpg"}
    assert skips == {"locked": "no_permission"}


def test_root_errors_name_the_path(tmp_path: Path) -> None:
    with pytest.raises(discovery.RootError, match="missing.*No such file|missing.*cannot find"):
        discovery.check_root(str(tmp_path / "missing"))
    with pytest.raises(discovery.RootError, match="full folder path"):
        discovery.check_root("relative/path")
    inside = tmp_path / ".photoclean-quarantine" / "1"
    inside.mkdir(parents=True)
    with pytest.raises(discovery.RootError, match="quarantine"):
        discovery.check_root(str(inside))
    library = tmp_path / "My.photoslibrary" / "originals"
    library.mkdir(parents=True)
    with pytest.raises(discovery.RootError, match="managed by a photo app"):
        discovery.check_root(str(library))


def test_root_vanishing_mid_walk_is_reported(tmp_path: Path, settings: Settings) -> None:
    root = tmp_path / "usb"
    for name in "abc":
        (root / name).mkdir(parents=True)
    walker = discovery.walk(str(root), settings)
    next(walker)
    root.rename(tmp_path / "unplugged")
    with pytest.raises(discovery.RootUnreachable):
        list(walker)


# ------------------------------------------------------------------ cloud files
class FakeStat:
    def __init__(self, **kw: int) -> None:
        self.st_size = 10**6
        self.__dict__.update(kw)


def test_cloud_placeholders_are_detected_without_reading() -> None:
    online = cloud_stubs.is_online_only
    assert online(FakeStat(st_file_attributes=0x400000))  # type: ignore[arg-type]
    assert online(FakeStat(st_file_attributes=0x1000))  # type: ignore[arg-type]
    assert online(FakeStat(st_flags=0x40000000))  # type: ignore[arg-type]
    assert online(FakeStat(st_blocks=0), wsl_windows_drive=True)  # type: ignore[arg-type]
    assert not online(FakeStat(st_file_attributes=0x20, st_blocks=8))  # type: ignore[arg-type]
    assert cloud_stubs.icloud_stub_name(".IMG_1.heic.icloud") == "IMG_1.heic"


def test_online_only_photo_is_skipped(
    tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "cloud.jpg").write_bytes(b"x")
    (tmp_path / "local.jpg").write_bytes(b"xx")
    monkeypatch.setattr(discovery, "is_online_only", lambda st, wsl: st.st_size == 1)
    units, skips = discover(tmp_path, settings)
    assert set(units) == {"local.jpg"}
    assert skips == {"cloud.jpg": "online_only"}


# ------------------------------------------------------------------ pairing
def pair(*names: str) -> dict[str, list[str]]:
    units, _ = pair_folder([FileEntry(f"/d/{n}", 1, 1) for n in names])
    return {u.primary.name: sorted(c.name for _, c in u.companions) for u in units}


def test_pairing_rules() -> None:
    assert pair("a.JPG", "A.cr2", "a.xmp") == {"a.JPG": ["A.cr2", "a.xmp"]}
    assert pair("a.heic", "a.mov", "a.jpg", "a.dng") == {"a.jpg": ["a.dng"], "a.heic": ["a.mov"]}
    assert pair("a.nef", "a.xmp") == {"a.nef": ["a.xmp"]}
    assert pair("a.jpg", "a.jpg.json", "b.png.json") == {"a.jpg": ["a.jpg.json"]}
    assert pair("a.jpg", "a.jpg.supplemental-meta.json") == {
        "a.jpg": ["a.jpg.supplemental-meta.json"]
    }
    assert pair("a.jpg", "a.NEF", "a.NEF.xmp") == {"a.jpg": ["a.NEF", "a.NEF.xmp"]}
    assert pair("a.png", "a.mov") == {"a.png": []}


# ------------------------------------------------------------------ safe_fs
def test_move_never_overwrites(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_text("a")
    b.write_text("b")
    with pytest.raises(safe_fs.MoveError):
        safe_fs.move_file(str(a), str(b))
    assert (a.read_text(), b.read_text()) == ("a", "b")


def force_cross_device(monkeypatch: pytest.MonkeyPatch) -> None:
    real = os.rename

    def rename(src: str, dst: str) -> None:
        if not str(src).endswith(safe_fs.PARTIAL_SUFFIX):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real(src, dst)

    monkeypatch.setattr(safe_fs.os, "rename", rename)


def test_cross_drive_move_copies_checks_then_removes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dst = tmp_path / "a.jpg", tmp_path / "q" / "a.jpg"
    src.write_bytes(b"photo" * 1000)
    os.utime(src, (1_600_000_000, 1_600_000_000))
    force_cross_device(monkeypatch)
    safe_fs.move_file(str(src), str(dst))
    assert not src.exists()
    assert dst.read_bytes() == b"photo" * 1000
    assert dst.stat().st_mtime == 1_600_000_000


def test_disk_full_keeps_source_and_removes_partial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dst = tmp_path / "a.jpg", tmp_path / "q" / "a.jpg"
    src.write_bytes(b"photo")
    force_cross_device(monkeypatch)

    def full(_: str, target: str) -> None:
        Path(target).write_bytes(b"ph")
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(safe_fs.shutil, "copy2", full)
    with pytest.raises(OSError, match="No space"):
        safe_fs.move_file(str(src), str(dst))
    assert src.read_bytes() == b"photo"
    assert list((tmp_path / "q").iterdir()) == []


def test_bad_copy_is_dropped_and_source_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dst = tmp_path / "a.jpg", tmp_path / "q" / "a.jpg"
    src.write_bytes(b"photo")
    force_cross_device(monkeypatch)
    monkeypatch.setattr(safe_fs.shutil, "copy2", lambda s, t: Path(t).write_bytes(b"phot0"))
    with pytest.raises(safe_fs.MoveError, match="did not match"):
        safe_fs.move_file(str(src), str(dst))
    assert src.read_bytes() == b"photo" and not dst.exists()


def test_windows_long_paths() -> None:
    long = "C:\\photos\\" + "x" * 300 + ".jpg"
    assert safe_fs.to_extended_path(long) == "\\\\?\\" + long
    assert safe_fs.to_extended_path("\\\\nas\\" + "x" * 300).startswith("\\\\?\\UNC\\nas\\")
    assert safe_fs.to_extended_path("C:\\a.jpg") == "C:\\a.jpg"


def test_trash_refuses_files_outside_quarantine(tmp_path: Path) -> None:
    file = tmp_path / "a.jpg"
    file.write_bytes(b"x")
    with pytest.raises(safe_fs.TrashUnavailable):
        safe_fs.send_to_trash(str(file))
    assert file.exists()


def test_app_file_helpers_refuse_outside_paths(tmp_path: Path) -> None:
    file = tmp_path / "user.jpg"
    file.write_bytes(b"x")
    with pytest.raises(PermissionError):
        safe_fs.remove_app_file(file, tmp_path / "app")
    assert file.exists()


# ------------------------------------------------------------------ database and settings
def test_migrations_and_version(paths: AppPaths) -> None:
    db = Database(paths)
    assert db.conn.execute("PRAGMA user_version").fetchone()[0] == migration_scripts()[-1][0]
    assert db.conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    db.close()


def test_upgrade_from_version_1_keeps_rows(paths: AppPaths) -> None:
    conn = sqlite3.connect(paths.db)
    conn.executescript(migration_scripts()[0][1] + "PRAGMA user_version=1;")
    conn.execute("INSERT INTO roots(path, added_at) VALUES('/x', 'now')")
    conn.commit()
    conn.close()
    db = Database(paths)
    assert db.conn.execute("SELECT path FROM roots").fetchone()[0] == "/x"
    assert db.conn.execute("SELECT count(*) FROM scan_units").fetchone()[0] == 0
    db.close()


def test_three_backups_are_kept(paths: AppPaths) -> None:
    for _ in range(6):
        Database(paths).close()
    assert len(list(paths.backups.glob("*.db"))) == 3


def test_corrupt_database_restores_backup_or_starts_fresh(paths: AppPaths) -> None:
    db = Database(paths)
    with db.write() as c:
        c.execute("INSERT INTO roots(path, added_at) VALUES('/x', 'now')")
    db.close()
    Database(paths).close()  # makes a backup holding /x
    paths.db.write_bytes(b"garbage" * 5000)
    db = Database(paths)
    assert db.recovered == "backup"
    assert db.conn.execute("SELECT path FROM roots").fetchone()[0] == "/x"
    db.close()
    assert list(paths.data.glob("photoclean.corrupt-*.db"))
    for backup in paths.backups.glob("*.db"):
        backup.unlink()
    paths.db.write_bytes(b"garbage" * 5000)
    db = Database(paths)
    assert db.recovered == "fresh"
    db.close()


def test_failed_write_rolls_back(paths: AppPaths) -> None:
    db = Database(paths)
    with pytest.raises(ValueError), db.write() as c:
        c.execute("INSERT INTO roots(path, added_at) VALUES('/x', 'now')")
        raise ValueError
    assert db.conn.execute("SELECT count(*) FROM roots").fetchone()[0] == 0
    db.close()


def test_settings_round_trip_and_bad_values(paths: AppPaths) -> None:
    save_settings(paths, Settings(blur_hard=20, preferred_folders=["/a"]))
    loaded = load_settings(paths)
    assert (loaded.blur_hard, loaded.preferred_folders) == (20, ["/a"])
    paths.settings.write_text('{"blur_hard": "nope", "max_group_size": 12}')
    loaded = load_settings(paths)
    assert (loaded.blur_hard, loaded.max_group_size) == (35, 12)
    with pytest.raises(ValueError):
        Settings(blur_hard=100, blur_soft=50)


def test_fat_drives_have_no_file_ids(tmp_path: Path, settings: Settings) -> None:
    (tmp_path / "a.jpg").write_bytes(b"x")
    folder = next(iter(discovery.walk(str(tmp_path), settings, fs=FsInfo(is_fat=True))))
    assert folder.units[0].primary.file_id is None


def test_nfd_names_survive(photos: Path, settings: Settings) -> None:
    units, _ = discover(photos / "names", settings)
    assert any(unicodedata.normalize("NFC", n) != n for n in units)
    assert skip_rules.skip_file("normal.jpg") is None
