"""Exact duplicates, keeper rules, quarantine, undo, reconcile and the CLI."""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
from typing import Any

import pytest
from helpers import make_manager, scan, tree, unit
from typer.testing import CliRunner

from photoclean.actions import safe_fs
from photoclean.actions.quarantine import apply_problem, quarantine_base
from photoclean.config import QUARANTINE_DIR_NAME, AppPaths, Settings
from photoclean.decisions.bestpick import exact_keeper, has_copy_marker, in_low_priority_folder
from photoclean.jobs.manager import Busy, Manager, NeedsConfirmation, Refused

S = Settings()


# ------------------------------------------------------------------ criterion 1
def test_every_exact_copy_is_found_with_the_right_keeper(scanned: Any, expected: dict) -> None:
    assert scanned.sets("exact") == {frozenset(g["members"]) for g in expected["exact"]}
    keepers = {g["keeper"] for g in expected["exact"]}
    for group in scanned.groups("exact"):
        assert scanned.keeper(group) in keepers
        suggestions = [m["suggestion"] for m in group["members"]]
        assert suggestions.count("keep") == 1
        assert suggestions.count("delete") == len(suggestions) - 1


def test_hard_links_are_one_file(scanned: Any, expected: dict) -> None:
    for first, second in expected["hard_links"]:
        assert scanned.photo(first) is not None
        everywhere = [p for k in ("exact", "near", "similar") for s in scanned.sets(k) for p in s]
        assert second not in everywhere and first not in everywhere


# ------------------------------------------------------------------ keeper rules, one by one
def keeper_of(*units: Any, settings: Settings = S) -> int:
    return exact_keeper(list(units), settings).unit_id


def test_keeper_rules_in_order() -> None:
    preferred = Settings(preferred_folders=["/r/best"])
    assert keeper_of(unit(1, "/r/a.jpg"), unit(2, "/r/best/a (1).jpg"), settings=preferred) == 2
    assert keeper_of(unit(1, "/r/a (1).jpg", mtime_ns=1), unit(2, "/r/a.jpg")) == 2
    assert keeper_of(unit(1, "/r/backup/a.jpg", mtime_ns=1), unit(2, "/r/trip/a.jpg")) == 2
    assert keeper_of(unit(1, "/r/a/a.jpg", mtime_ns=1), unit(2, "/r/b/a.jpg", companions=1)) == 2
    assert keeper_of(unit(1, "/r/a/a.jpg", mtime_ns=9), unit(2, "/r/b/a.jpg", mtime_ns=5)) == 2
    assert keeper_of(unit(1, "/r/long/a.jpg"), unit(2, "/r/b/a.jpg")) == 2
    assert keeper_of(unit(1, "/r/b/a.jpg"), unit(2, "/r/a/a.jpg")) == 2


@pytest.mark.parametrize(
    ("stem", "marked"),
    [("IMG (1)", True), ("IMG (7)", True), ("IMG-copy", True), ("IMG copy 2", True),
     ("Copy of IMG", True), ("copy", False), ("IMG_1", True), ("IMG_0001", False),
     ("Photocopy", False), ("IMG", False)],
)  # fmt: skip
def test_copy_markers(stem: str, marked: bool) -> None:
    assert has_copy_marker(stem, {"img"}, S.copy_name_markers) is marked


@pytest.mark.parametrize(
    ("path", "low"),
    [("Backup/a.jpg", True), ("my_old_photos/a.jpg", True), ("Downloads/a.jpg", True),
     ("MyBackup2021/a.jpg", True), ("Golden Gate/a.jpg", False), ("Holder/a.jpg", False),
     ("trip/old.jpg", False)],
)  # fmt: skip
def test_low_priority_folder_words(path: str, low: bool) -> None:
    assert in_low_priority_folder(path, S.low_priority_folder_words) is low


# ------------------------------------------------------------------ criterion 7
def test_apply_and_undo_restores_everything(manager: Manager, photos: Path) -> None:
    before = tree(photos)
    times = {p: (photos / p).stat().st_mtime_ns for p in before}
    result = scan(manager, photos)
    assert tree(photos) == before, "scanning must not change anything"

    batch = result.apply()
    assert batch["status"] == "done"
    moved = {a["src"] for a in batch["actions"]}
    root = os.path.realpath(photos)
    for companion in ("live/IMG_2001.mov", "live/IMG_2001.json", "live/IMG_2001.jpg"):
        assert os.path.join(root, *companion.split("/")) in moved
        assert not (photos / companion).exists()
    after = tree(photos)
    assert len(after) == len(before)
    assert sorted(after.values()) == sorted(before.values())
    assert (photos / QUARANTINE_DIR_NAME / "README.txt").exists()

    undone = result.undo(batch["id"])
    assert undone["status"] == "done" and undone["kind"] == "restore"
    assert tree(photos) == before
    assert {p: (photos / p).stat().st_mtime_ns for p in before} == times
    assert not (photos / QUARANTINE_DIR_NAME / str(batch["id"])).exists()


def test_an_undo_can_be_undone(manager: Manager, photos: Path) -> None:
    result = scan(manager, photos / "camera")
    start = tree(photos / "camera")
    batch = result.apply()
    applied = tree(photos / "camera", quarantine=False)
    back = result.undo(batch["id"])
    again = result.undo(back["id"])
    assert again["kind"] == "quarantine" and again["status"] == "done"
    assert tree(photos / "camera", quarantine=False) == applied
    result.undo(again["id"])
    assert tree(photos / "camera") == start


def test_undo_single_photo_with_companions(manager: Manager, photos: Path) -> None:
    result = scan(manager, photos / "live")
    batch = result.apply()
    video = next(a for a in batch["actions"] if a["role"] == "live_video")
    new = manager.undo(action_id=video["id"])
    manager.wait()
    assert manager.batch_detail(new)["summary"]["moved"] == 3
    assert (photos / "live/IMG_2001.jpg").exists() and (photos / "live/IMG_2001.mov").exists()


def test_rescan_after_apply_ignores_quarantine(manager: Manager, photos: Path) -> None:
    result = scan(manager, photos)
    result.apply()
    again = scan(manager, photos)
    assert again.sets("exact") == set()
    assert not any(i["category"] == "hard" for i in again.standalone().values())


# ------------------------------------------------------------------ things going wrong
def test_changed_and_missing_files_are_skipped(manager: Manager, photos: Path) -> None:
    result = scan(manager, photos / "camera")
    changed, gone = photos / "camera/IMG_0001 (1).jpg", photos / "camera/IMG_0001_1.jpg"
    changed.write_bytes(changed.read_bytes() + b"edited")
    gone.unlink()
    batch = result.apply()
    assert batch["status"] == "partial"
    states = {os.path.basename(a["src"]): (a["state"], a["error"]) for a in batch["actions"]}
    assert states["IMG_0001 (1).jpg"] == ("skipped", "The file changed after the scan")
    assert states["IMG_0001_1.jpg"] == ("skipped", "The file is no longer there")
    assert states["Copy of IMG_0001.jpg"][0] == "done"
    assert changed.exists()


def test_changed_companion_skips_the_whole_unit(manager: Manager, photos: Path) -> None:
    result = scan(manager, photos / "live")
    (photos / "live/IMG_2001.json").write_text('{"new": 1}')
    batch = result.apply()
    assert {a["state"] for a in batch["actions"]} == {"skipped"}
    assert (photos / "live/IMG_2001.jpg").exists()


def failing_move(monkeypatch: pytest.MonkeyPatch, ending: str) -> None:
    real = safe_fs.move_file

    def move(src: str, dst: str) -> None:
        if src.endswith(ending):
            raise PermissionError(errno.EACCES, "The file is in use by another program")
        real(src, dst)

    monkeypatch.setattr(safe_fs, "move_file", move)


def test_locked_file_fails_and_others_continue(
    manager: Manager, photos: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = scan(manager, photos / "camera")
    failing_move(monkeypatch, "Copy of IMG_0001.jpg")
    batch = result.apply()
    assert batch["status"] == "partial"
    assert (batch["summary"]["moved"], batch["summary"]["failed"]) == (2, 1)
    bad = next(a for a in batch["actions"] if a["state"] == "failed")
    assert "in use" in bad["error"]


def test_failed_companion_moves_the_photo_back(
    manager: Manager, photos: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = tree(photos / "live")
    result = scan(manager, photos / "live")
    failing_move(monkeypatch, "IMG_2001.mov")
    batch = result.apply()
    assert batch["status"] == "failed"
    assert {a["state"] for a in batch["actions"]} == {"failed"}
    assert tree(photos / "live") == before


def test_drive_unplugged_during_apply(
    manager: Manager, photos: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = photos / "camera"
    result = scan(manager, root)
    real = safe_fs.move_file
    away = photos.parent / "away"

    def move(src: str, dst: str) -> None:
        real(src, dst)
        if not away.exists():
            root.rename(away)

    monkeypatch.setattr(safe_fs, "move_file", move)
    batch = result.apply()
    assert batch["status"] == "partial"
    failed = [a for a in batch["actions"] if a["state"] == "failed"]
    assert failed and all("not reachable" in a["error"] for a in failed)


def test_name_taken_in_quarantine_and_on_restore(manager: Manager, photos: Path) -> None:
    root = photos / "live"
    result = scan(manager, root)
    clash = root / QUARANTINE_DIR_NAME / "1" / "IMG_2001.mov"
    clash.parent.mkdir(parents=True)
    clash.write_bytes(b"already here")
    batch = result.apply()
    assert {os.path.basename(a["dst"]) for a in batch["actions"]} == {
        "IMG_2001 (2).jpg", "IMG_2001 (2).mov", "IMG_2001 (2).json",
    }  # fmt: skip
    (root / "IMG_2001.jpg").write_bytes(b"a new file took the name")
    undone = result.undo(batch["id"])
    assert (root / "IMG_2001.jpg").read_bytes() == b"a new file took the name"
    for name in ("IMG_2001 (restored).jpg", "IMG_2001 (restored).mov"):
        assert (root / name).exists()
    assert any("restored as" in note for note in undone["summary"]["notes"])


def test_undo_recreates_a_deleted_folder(manager: Manager, photos: Path) -> None:
    result = scan(manager, photos)
    batch = result.apply()
    folder = photos / "trips/2022"
    assert list(folder.iterdir()) == []
    folder.rmdir()
    result.undo(batch["id"])
    assert (folder / "beach.jpg").exists()


def test_read_only_folder_can_be_scanned_but_not_applied(
    manager: Manager, photos: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = scan(manager, photos / "camera")
    monkeypatch.setattr(safe_fs, "is_writable_dir", lambda p: False)
    assert "read-only" in (apply_problem(str(photos / "camera"), S) or "")
    with pytest.raises(Refused, match="read-only"):
        result.apply()


def test_custom_quarantine_folder_is_recognized(manager: Manager, photos: Path) -> None:
    custom = photos / "my quarantine"
    manager.settings = Settings(workers=2, quarantine_dir=str(custom))
    result = scan(manager, photos / "camera")
    result.apply()
    assert (custom / QUARANTINE_DIR_NAME / "1" / "IMG_0001 (1).jpg").exists()
    assert quarantine_base("/r", manager.settings).startswith(str(custom))
    whole = scan(manager, photos)
    assert not any("my quarantine" in p for s in whole.sets("exact") for p in s)


def test_group_with_every_photo_marked_needs_confirmation(manager: Manager, photos: Path) -> None:
    from photoclean.db import repo

    result = scan(manager, photos / "trips")
    group = result.groups("exact")[0]
    everyone = {m["unit_id"]: "delete" for m in group["members"]}
    repo.set_group_decisions(manager.db, group["id"], everyone, propagate=True)
    for scope in ("decisions", "automatic"):
        with pytest.raises(NeedsConfirmation) as caught:
            manager.apply(result.id, scope)
        assert len(caught.value.groups) == 1
    assert result.apply("decisions", confirm=True)["summary"]["moved"] == 2


# ------------------------------------------------------------------ criterion 8
class Crash(BaseException):
    """Like a power cut: nothing after it runs."""


@pytest.mark.parametrize("after", [0, 1, 2, 3, 5, 7])
@pytest.mark.parametrize("when", ["before", "after"])
def test_crash_mid_apply_loses_nothing(
    paths: AppPaths, photos: Path, monkeypatch: pytest.MonkeyPatch, after: int, when: str
) -> None:
    before = tree(photos)
    manager = make_manager(paths)
    result = scan(manager, photos, detectors=("exact", "blur"))
    real, count = safe_fs.move_file, 0

    def move(src: str, dst: str) -> None:
        nonlocal count
        if count == after and when == "before":
            raise Crash
        real(src, dst)
        count += 1
        if count > after:
            raise Crash

    plan = manager.preview_apply(result.id, "automatic")
    assert plan["files"] > 8
    from photoclean.actions.quarantine import Mover
    from photoclean.db import repo

    units = repo.plan_apply(manager.db, result.id, "automatic")["units"]
    batch = manager.ledger.open_batch("quarantine", result.id, 1)
    with monkeypatch.context() as patch, pytest.raises(Crash):
        patch.setattr(safe_fs, "move_file", move)
        Mover(manager.ledger).quarantine(batch, str(photos.resolve()), units, manager.settings)
    manager.db.close()

    manager = make_manager(paths)  # the next start reconciles
    after_crash = tree(photos)
    assert sorted(after_crash.values()) == sorted(before.values())
    pending = manager.db.conn.execute("SELECT count(*) FROM actions WHERE state='pending'")
    assert pending.fetchone()[0] == 0
    for action in manager.batch_detail(batch)["actions"]:
        place = action["dst"] if action["state"] == "done" else action["src"]
        assert os.path.exists(place)
    states: dict[int, set[str]] = {}
    for action in manager.batch_detail(batch)["actions"]:
        states.setdefault(action["unit_id"], set()).add(action["state"])
    assert all(len(s) == 1 for s in states.values()), "a photo was split from its companions"
    if manager.batch_detail(batch)["undoable"]:
        manager.undo(batch)
        manager.wait()
    assert tree(photos) == before
    manager.close()


def test_interrupted_cross_drive_copy(manager: Manager, photos: Path) -> None:
    """The file is at both places: drop our copy, never the original."""
    from photoclean.actions.ledger import Move
    from photoclean.actions.reconcile import reconcile

    result = scan(manager, photos / "camera")
    row = result.photo("IMG_0001 (1).jpg")
    dst = str(photos / "camera" / QUARANTINE_DIR_NAME / "1" / "IMG_0001 (1).jpg")
    batch = manager.ledger.open_batch("quarantine", result.id, 1)
    move = Move(row["id"], row["path"], dst, row["size_bytes"], row["mtime_ns"], row["sha256"],
                "primary", row["unit_id"])  # fmt: skip
    manager.ledger.begin(batch, "quarantine", [move])
    Path(dst).parent.mkdir(parents=True)
    Path(dst).write_bytes(Path(row["path"]).read_bytes())
    Path(dst + safe_fs.PARTIAL_SUFFIX).write_bytes(b"half")
    reconcile(manager.ledger)
    assert Path(row["path"]).exists() and not Path(dst).exists()
    assert not Path(dst + safe_fs.PARTIAL_SUFFIX).exists()
    assert manager.batch_detail(batch)["actions"][0]["state"] == "failed"


def test_pending_actions_wait_for_an_unplugged_drive(paths: AppPaths, photos: Path) -> None:
    from photoclean.actions.ledger import Move
    from photoclean.actions.reconcile import reconcile

    manager = make_manager(paths)
    root = photos / "camera"
    result = scan(manager, root)
    row = result.photo("IMG_0001 (1).jpg")
    batch = manager.ledger.open_batch("quarantine", result.id, 1)
    dst = str(root / QUARANTINE_DIR_NAME / "1" / "x.jpg")
    manager.ledger.begin(batch, "quarantine", [
        Move(row["id"], row["path"], dst, row["size_bytes"], row["mtime_ns"], None, "primary",
             row["unit_id"])])  # fmt: skip
    away = photos.parent / "away"
    root.rename(away)
    assert reconcile(manager.ledger) == 0
    assert manager.batch_detail(batch)["summary"]["pending"] == 1
    away.rename(root)
    assert reconcile(manager.ledger) == 1
    assert manager.batch_detail(batch)["actions"][0]["state"] == "failed"
    manager.close()


def test_restore_works_after_the_database_is_lost(paths: AppPaths, photos: Path) -> None:
    before = tree(photos)
    manager = make_manager(paths)
    batch = scan(manager, photos).apply()
    manager.close()
    for backup in paths.backups.glob("*"):
        backup.unlink()
    paths.db.write_bytes(b"not a database" * 1000)
    for extra in paths.data.glob("photoclean.db-*"):
        extra.unlink()

    manager = make_manager(paths)
    assert manager.db.recovered == "fresh" and "damaged" in manager.notices[0]
    listed = manager.batches()["batches"]
    assert [b["summary"]["moved"] for b in listed] == [batch["summary"]["moved"]]
    manager.undo(listed[0]["id"])
    manager.wait()
    assert tree(photos) == before
    manager.close()


def test_restore_works_after_falling_back_to_an_old_backup(paths: AppPaths, photos: Path) -> None:
    before = tree(photos)
    manager = make_manager(paths)
    scan(manager, photos)
    manager.close()
    manager = make_manager(paths)  # makes a backup that knows the scan, not the batch
    manager.apply(1, "automatic")
    manager.wait()
    manager.close()
    paths.db.write_bytes(b"not a database" * 1000)
    for extra in paths.data.glob("photoclean.db-*"):
        extra.unlink()
    manager = make_manager(paths)
    assert manager.db.recovered == "backup"
    manager.undo(manager.batches()["batches"][0]["id"])
    manager.wait()
    assert tree(photos) == before
    manager.close()


# ------------------------------------------------------------------ empty quarantine
def fake_trash(monkeypatch: pytest.MonkeyPatch, trash: Path, fail_after: int = 10**6) -> None:
    import send2trash

    trash.mkdir()
    count = 0

    def send(path: str) -> None:
        nonlocal count
        if count >= fail_after:
            raise OSError("no trash on this drive")
        os.rename(path, trash / f"{count}-{os.path.basename(path)}")
        count += 1

    monkeypatch.setattr(send2trash, "send2trash", send)


def test_empty_quarantine_uses_the_trash(
    manager: Manager, photos: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_trash(monkeypatch, tmp_path / "trash")
    batch = scan(manager, photos).apply()
    emptied = manager.empty(1)
    manager.wait()
    detail = manager.batch_detail(emptied)
    assert detail["status"] == "done"
    assert len(list((tmp_path / "trash").iterdir())) == batch["summary"]["moved"]
    assert manager.batch_detail(batch["id"])["undoable"] == 0
    with pytest.raises(Refused):
        manager.empty(1)


def test_empty_quarantine_stops_when_there_is_no_trash(
    manager: Manager, photos: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_trash(monkeypatch, tmp_path / "trash", fail_after=2)
    total = scan(manager, photos).apply()["summary"]["moved"]
    emptied = manager.empty(1)
    manager.wait()
    detail = manager.batch_detail(emptied)
    assert detail["status"] == "partial" and "no trash" in detail["summary"]["stopped"]
    left = tree(photos)
    assert sum(QUARANTINE_DIR_NAME + "/1/" in p for p in left) == total - 2


def test_overlapping_scans_are_blocked(manager: Manager, photos: Path) -> None:
    from photoclean.config import ScanOptions

    job = manager.start_scan(str(photos), ScanOptions())
    with pytest.raises(Busy):
        manager.start_scan(str(photos / "near"), ScanOptions())
    job.cancel()
    manager.wait()
    assert job.progress.status == "cancelled"


# ------------------------------------------------------------------ CLI
def test_cli_scan_report_apply_undo(
    paths: AppPaths, photos: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from photoclean.cli import app

    monkeypatch.setenv("PHOTOCLEAN_EMBEDDER", "layout")
    before = tree(photos)
    run = CliRunner().invoke
    report = photos.parent / "report.html"
    out = run(app, ["scan", str(photos), "--report", str(report)])
    assert out.exit_code == 0, out.output
    assert "Exact copies" in out.output and "IMG_0001 (1).jpg" in report.read_text("utf-8")
    out = run(app, ["apply", "1", "--yes"])
    assert out.exit_code == 0 and "Batch 1 done" in out.output
    assert tree(photos) != before
    assert "quarantine" in run(app, ["history"]).output
    assert "done" in run(app, ["undo", "1"]).output
    assert tree(photos) == before
    missing = run(app, ["scan", str(photos / "nope")])
    assert missing.exit_code == 1


def test_action_log_is_mirrored(manager: Manager, photos: Path, paths: AppPaths) -> None:
    batch = scan(manager, photos / "camera").apply()
    lines = [json.loads(x) for x in paths.actions_log.read_text("utf-8").splitlines()]
    assert sum(x["state"] == "pending" for x in lines) == batch["summary"]["moved"]
    assert sum(x["state"] == "done" for x in lines) == batch["summary"]["moved"]
