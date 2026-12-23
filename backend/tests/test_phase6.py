"""Phase 6: calibration, and edge cases that no other test covers."""

from __future__ import annotations

import os
import unicodedata
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from helpers import rel, scan, tree, unit
from typer.testing import CliRunner

from photoclean import calibrate, cli
from photoclean.actions.safe_fs import long_path
from photoclean.config import QUARANTINE_DIR_NAME, Settings
from photoclean.db import repo
from photoclean.jobs.manager import Manager
from photoclean.scanner import fsinfo
from photoclean.scanner.discovery import RootError, walk

runner = CliRunner()


# ---------------------------------------------------------------------------------- calibration
def test_recommended_blur_limit_never_removes_a_sharp_photo() -> None:
    units = [unit(i, sharpness=float(s)) for i, s in enumerate((4, 12, 28, 41, 60, 150))]
    units.append(unit(6, sharpness=3.0, mean_luma=20.0))  # dark, so exempt
    labels = calibrate.Labels(
        blur={
            0: "blurry",
            1: "blurry",
            2: "blurry",
            3: "sharp",
            4: "blurry",
            5: "sharp",
            6: "sharp",
        }
    )
    rows, hard, soft = calibrate.sweep_blur(units, labels, Settings())
    assert hard == 30  # the lowest limit with the best recall and nothing wrong
    assert soft == 65  # everything labelled blurry is at least shown
    at = {r.threshold: r for r in rows}
    assert at[30].wrong == 0 and at[30].recall == 0.75 and at[30].precision == 1
    assert at[45].wrong == 1


def test_calibrate_command(
    photos: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, expected: dict
) -> None:
    monkeypatch.setenv("PHOTOCLEAN_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PHOTOCLEAN_EMBEDDER", "layout")
    lines = ["path,label"]
    for name in os.listdir(photos / "blur"):
        if name.startswith(("s0", "s8")):
            lines.append(f"blur/{name},{'sharp' if name.startswith('s0') else 'blurry'}")
    for n, g in enumerate(expected["similar"]):
        lines += [f"{name},scene{n}" for name in g["members"]]
    lines.append("missing.jpg,sharp")
    labels, sheet = tmp_path / "labels.csv", tmp_path / "sheet.html"
    labels.write_text("\n".join(lines), "utf-8")
    before = tree(photos)
    args = ["calibrate", str(photos), "--labels", str(labels), "--sheet", str(sheet)]
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert "Not among the scanned photos: missing.jpg" in result.output
    assert "recommended" in result.output and "blur_hard:" in result.output
    page = sheet.read_text("utf-8")
    assert 50 <= page.count("<figure") <= 125 and "data:image/webp" in page
    assert tree(photos) == before

    labels.write_text("blur/s0_0.jpg\n", "utf-8")
    assert runner.invoke(cli.app, args).exit_code == 1


# ----------------------------------------------------------------------------------- edge cases
def test_root_in_quarantine_or_managed_library_is_refused(manager: Manager, photos: Path) -> None:
    from photoclean.config import ScanOptions

    inside = photos / QUARANTINE_DIR_NAME / "batch"
    inside.mkdir(parents=True, exist_ok=True)
    for bad in (inside, photos / "Photos Library.photoslibrary"):
        with pytest.raises(RootError):
            manager.start_scan(str(bad), ScanOptions())


def test_unusual_names_move_and_come_back(manager: Manager, tmp_path: Path) -> None:
    from conftest import fx
    from PIL import Image

    root = tmp_path / "Фото 📷 صور"
    root.mkdir()
    names = ["🏖️ beach.jpg", "صورة العائلة.jpg", unicodedata.normalize("NFD", "café été.jpg"),
             "a'b\"c #1 100%.jpg" if os.name != "nt" else "a'b c #1 100%.jpg"]  # fmt: skip
    for i, name in enumerate(names):
        Image.fromarray(fx.scene(70 + i)).save(root / name, quality=92)
        (root / f"copy {i}").mkdir()
        (root / f"copy {i}" / name).write_bytes((root / name).read_bytes())
    before = tree(root)
    s = scan(manager, root)
    assert len(s.groups("exact")) == len(names)
    batch = s.apply()
    assert batch["summary"]["moved"] == len(names)
    s.undo(batch["id"])
    assert tree(root, quarantine=False) == before


def test_deep_folders_are_walked_folder_by_folder(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "deep"
    for i in range(120):
        folder = folder / f"d{i}"
    long = Path(long_path(str(folder)))  # past the 260-character limit of Windows
    long.mkdir(parents=True)
    (long / "x.jpg").write_bytes(b"\xff\xd8\xff" + b"0" * 20_000)
    steps = walk(str(tmp_path / "deep"), settings)
    first = next(steps)  # results arrive while the walk is still going
    assert first.units == []
    assert sum(len(r.units) for r in steps) == 1


def test_network_drives_are_recognized(monkeypatch: pytest.MonkeyPatch) -> None:
    if os.name == "nt":  # a mapped drive, as psutil reports it
        part = SimpleNamespace(mountpoint="Z:\\", fstype="NTFS", opts="rw,remote")
        root = SimpleNamespace(mountpoint="C:\\", fstype="NTFS", opts="rw,fixed")
        nas, other = "Z:\\photos", "C:\\photos"
        assert fsinfo.describe("\\\\server\\share\\photos").is_network
    else:
        part = SimpleNamespace(mountpoint="/mnt/nas", fstype="cifs", opts="rw")
        root = SimpleNamespace(mountpoint="/", fstype="ext4", opts="rw")
        nas, other = "/mnt/nas/photos", "/mnt/nas2/photos"
    monkeypatch.setattr(fsinfo.psutil, "disk_partitions", lambda all: [root, part])
    assert fsinfo.describe(nas).is_network
    assert not fsinfo.describe(other).is_network


def test_photo_in_exact_and_similar_rules_is_shown_once(scanned: Any) -> None:
    extra = {
        rel(m["photo"]["path"], scanned.root)
        for g in scanned.groups("exact") for m in g["members"] if m["unit_id"] != g["keeper"]
    }  # fmt: skip
    for kind in ("near", "similar"):
        assert not any(extra & g for g in scanned.sets(kind))


def test_decisions_survive_a_restart(paths: Any, photos: Path) -> None:
    from helpers import make_manager

    m = make_manager(paths)
    s = scan(m, photos)
    g = s.groups("near")[0]
    repo.set_group_decisions(m.db, g["id"], {g["members"][1]["unit_id"]: "delete"}, True)
    m.close()
    m = make_manager(paths)
    try:
        assert repo.get_group(m.db, g["id"])["members"][1]["decision"] == "delete"
    finally:
        m.close()


def test_case_only_renames_on_case_insensitive_drives(manager: Manager, tmp_path: Path) -> None:
    from conftest import fx
    from PIL import Image

    root = tmp_path / "Album"
    root.mkdir()
    (tmp_path / "probe").write_text("x")
    if not (tmp_path / "PROBE").exists():
        pytest.skip("this drive tells upper and lower case apart")
    Image.fromarray(fx.scene(3)).save(root / "Photo.jpg")
    first = scan(manager, root)
    os.rename(root / "Photo.jpg", root / "PHOTO.JPG")
    second = scan(manager, tmp_path / "ALBUM")  # the same folder, typed differently
    rows = manager.db.conn.execute("SELECT path, status FROM photos").fetchall()
    assert [(os.path.basename(r["path"]), r["status"]) for r in rows] == [("PHOTO.JPG", "active")]
    assert second.m.db.conn.execute("SELECT count(*) FROM roots").fetchone()[0] == 1
    assert first.sets("exact") == second.sets("exact") == set()


def test_two_tabs_the_last_decision_wins(manager: Manager, photos: Path) -> None:
    from fastapi.testclient import TestClient

    from photoclean.main import create_app

    app = create_app(manager, "t", 8765)
    tabs = [
        TestClient(app, base_url="http://127.0.0.1:8765", headers={"X-Token": "t"})
        for _ in range(2)
    ]
    g = scan(manager, photos).groups("near")[0]
    unit_id = g["members"][0]["unit_id"]
    for tab, decision in zip(tabs, ("delete", "keep"), strict=True):
        body = {str(unit_id): decision}
        assert tab.put(f"/api/groups/{g['id']}/decisions", json=body).status_code == 200
    shown = tabs[0].get(f"/api/groups/{g['id']}").json()["members"][0]
    assert shown["decision"] == "keep"


def test_many_copies_of_one_picture_stay_cheap() -> None:
    """Thousands of look-alikes must not make a link for every pair."""
    from photoclean.grouping.near import near_groups

    units = [unit(i, phash=0xABCD, dhash=0x1234, turned="[]") for i in range(3000)]
    groups = near_groups(units, Settings(detect_rotated_copies=False))
    assert [len(g) for g in groups] == [3000]
