"""Decoding, blur classes, near-duplicates, edit pairs, problems and the cache."""

from __future__ import annotations

import itertools
import json
import os
import random
import sqlite3
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
from conftest import fx
from helpers import make_manager, scan, unit
from PIL import Image, ImageCms

from photoclean.analyzers import blur, exposure, hashing, pipeline, screenshot
from photoclean.config import AppPaths, Settings
from photoclean.decisions.bestpick import best_pick
from photoclean.decisions.rules import classify_blur, edit_original_stem, edit_pairs, looks_edited
from photoclean.grouping import near
from photoclean.imaging import decode
from photoclean.jobs.manager import Manager

S = Settings()


def distance(a: str, b: str) -> int:
    return (int(a, 16) ^ int(b, 16)).bit_count()


def gray_of(path: Path) -> np.ndarray:
    rgb = decode.decode(str(path), path.name, S.analysis_long_side_px).rgb
    assert rgb is not None
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)


# ------------------------------------------------------------------ criteria 2, 3, 4, 6
def test_near_duplicates_match_expected(scanned: Any, expected: dict) -> None:
    assert scanned.sets("near") == {frozenset(g["members"]) for g in expected["near"]}
    for wanted in expected["near"]:
        if "keeper" in wanted:
            group = scanned.group_with("near", wanted["keeper"])
            assert scanned.keeper(group) == wanted["keeper"]
            for name, m in scanned.members(group).items():
                assert m["suggestion"] == ("keep" if name == wanted["keeper"] else "delete")
                assert set(m["score"]) >= {"sharpness", "resolution", "exposure", "total"}


def test_blur_classes_match_expected(scanned: Any, expected: dict) -> None:
    wrong = {
        name: scanned.photo(name)["blur_class"]
        for name, allowed in expected["blur"].items()
        if scanned.photo(name)["blur_class"] not in allowed
    }
    assert wrong == {}


def test_nothing_exempt_is_hard_blurry(scanned: Any) -> None:
    for row in scanned.m.db.conn.execute("SELECT * FROM photos WHERE blur_class='hard'"):
        name = os.path.basename(row["path"])
        assert name.startswith(("s2", "s4", "s8", "IMG_2001")), name


def test_only_hard_blurry_photos_get_automatic_deletes(scanned: Any) -> None:
    items = scanned.standalone()
    assert {i["category"] for i in items.values()} == {"hard", "borderline", "blank"}
    for item in items.values():
        assert item["suggestion"] == ("none" if item["category"] == "borderline" else "delete")
    blank = {p for p, i in items.items() if i["category"] == "blank"}
    assert blank == {"blur/black_0.jpg", "blur/black_1.jpg"}
    from photoclean.db import repo

    plan = repo.plan_apply(scanned.m.db, scanned.id, "automatic")
    assert set(plan["categories"]) == {"exact", "hard"}


def test_problems_have_the_right_reason(scanned: Any, expected: dict) -> None:
    from photoclean.db import repo

    found = repo.list_problems(scanned.m.db, scanned.id)
    root = os.path.realpath(scanned.root)
    rel = lambda p: os.path.relpath(p, root).replace(os.sep, "/")  # noqa: E731
    want = dict(expected["problems"])
    if not decode.raw_support():  # without rawpy a RAW file is kept without a preview instead
        want.pop("raw/solo.nef")
    assert {rel(f["path"]): f["reason"] for f in found["files"]} == want
    selectable = {rel(f["path"]) for f in found["files"] if f["can_quarantine"]}
    assert selectable == {"problems/truncated.jpg", "problems/empty.jpg"}
    units = set(repo.plan_apply(scanned.m.db, scanned.id, "automatic")["units"])
    assert not units & {f["unit_id"] for f in found["files"]}
    notable = {rel(s["path"]): s["reason"] for s in found["skipped"]}
    for path, reason in expected["skips"].items():
        if reason in ("app_library", "online_only", "symlink"):
            assert notable[path] == reason
    assert found["skip_counts"]["system"] == 4


def test_edit_pairs_keep_both(scanned: Any, expected: dict) -> None:
    for original, edited in expected["edit_pairs"]:
        members = scanned.members(scanned.group_with("near", original))
        assert {m["suggestion"] for m in members.values()} == {"keep"}
        assert members[edited]["edit_of"] == members[original]["unit_id"]


def test_each_photo_is_listed_once(scanned: Any) -> None:
    near_members = {p for s in scanned.sets("near") for p in s}
    similar = {p for s in scanned.sets("similar") for p in s}
    alone = set(scanned.standalone())
    assert not alone & (near_members | similar | {p for s in scanned.sets("exact") for p in s})
    near_keepers = {scanned.keeper(g) for g in scanned.groups("near")}
    assert near_members & similar <= near_keepers


# ------------------------------------------------------------------ criterion 9 and the cache
def test_rescan_decodes_nothing(manager: Manager, photos: Path, monkeypatch: Any) -> None:
    first = scan(manager, photos)
    assert manager.scans[first.id].decoded > 50
    again = scan(manager, photos)
    assert manager.scans[again.id].decoded == 0
    for kind in ("exact", "near", "similar"):
        assert again.sets(kind) == first.sets(kind) or not first.sets(kind)
    assert again.photo("camera/IMG_0001.jpg")["phash"]


def test_copies_are_decoded_once(manager: Manager, photos: Path) -> None:
    result = scan(manager, photos / "camera")
    assert manager.scans[result.id].decoded == 1
    assert result.photo("IMG_0001 (1).jpg")["phash"] == result.photo("IMG_0001.jpg")["phash"]


def test_renamed_and_moved_files_keep_their_results(manager: Manager, photos: Path) -> None:
    root = photos / "near"
    scan(manager, root)
    (root / "0/P0.jpg").rename(root / "0/renamed.jpg")  # same file id
    data = (root / "1/P1.jpg").read_bytes()
    (root / "1/P1.jpg").unlink()
    (root / "copied.jpg").write_bytes(data)  # only the content is the same
    again = scan(manager, root)
    assert manager.scans[again.id].decoded == 0
    assert again.photo("0/renamed.jpg")["phash"] and again.photo("copied.jpg")["phash"]
    assert "0/renamed.jpg" in {p for s in again.sets("near") for p in s}


def test_changed_file_is_analyzed_again(manager: Manager, photos: Path) -> None:
    first = scan(manager, photos / "near/0")
    old = first.photo("P0.jpg")["phash"]
    Image.fromarray(fx.scene(999)).save(photos / "near/0/P0.jpg")
    again = scan(manager, photos / "near/0")
    assert manager.scans[again.id].decoded == 1
    assert again.photo("P0.jpg")["phash"] != old


def test_bumping_one_analyzer_recomputes_only_that(
    manager: Manager, photos: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = scan(manager, photos / "near/0")
    with manager.db.write() as c:  # pretend the blur analyzer was older, and mark the hash
        c.execute("UPDATE photos SET phash='0123456789abcdef', sharpness=-1, analyzer_versions="
                  "json_set(analyzer_versions, '$.blur', 'old')")  # fmt: skip
    again = scan(manager, photos / "near/0")
    row = again.photo("P0.jpg")
    assert manager.scans[again.id].decoded == 9
    assert row["phash"] == "0123456789abcdef" and row["sharpness"] > 0
    assert row["embedding"] is not None
    assert result.root == again.root


def test_deleted_files_become_missing_and_are_purged_later(manager: Manager, photos: Path) -> None:
    root = photos / "near/0"
    scan(manager, root)
    (root / "P0_q60.jpg").unlink()
    again = scan(manager, root)
    assert again.photo("P0_q60.jpg")["status"] == "missing"
    assert not any("P0_q60.jpg" in s for s in again.sets("near"))
    with manager.db.write() as c:
        c.execute("UPDATE photos SET updated_at='2001-01-01T00:00:00+00:00' WHERE status='missing'")
    assert scan(manager, root).photo("P0_q60.jpg") is None


def test_fat_times_compare_at_two_seconds(manager: Manager, photos: Path, monkeypatch: Any) -> None:
    from photoclean.jobs import runner
    from photoclean.scanner.fsinfo import FsInfo

    monkeypatch.setattr(runner, "describe", lambda p: FsInfo(is_fat=True))
    scan(manager, photos / "camera")
    for file in (photos / "camera").iterdir():
        t = file.stat().st_mtime
        os.utime(file, (t + 1.5, t + 1.5))
    again = scan(manager, photos / "camera")
    assert manager.scans[again.id].decoded == 0
    assert again.photo("IMG_0001.jpg")["file_id"] is None


def test_nested_roots_share_results(manager: Manager, photos: Path) -> None:
    scan(manager, photos / "near")
    whole = scan(manager, photos / "near/0")
    assert manager.scans[whole.id].decoded == 0
    outer = scan(manager, photos)
    assert outer.photo("near/0/P0.jpg")["root_id"] == 3


def test_resume_after_restart_uses_finished_work(paths: AppPaths, photos: Path) -> None:
    from photoclean.config import ScanOptions

    m = make_manager(paths)
    job = m.start_scan(str(photos), ScanOptions())
    while job.decoded < 10 and job.progress.status == "running":
        pass
    m.close()
    m = make_manager(paths)
    assert m.scan_status(job.scan_id)["status"] == "paused"
    m.scan_control(job.scan_id, "resume")
    m.wait()
    assert m.scan_status(job.scan_id)["status"] == "done"
    m.close()


def test_lost_folder_pauses_the_scan(manager: Manager, photos: Path, monkeypatch: Any) -> None:
    import time

    from photoclean.config import ScanOptions
    from photoclean.jobs import runner

    root = photos / "near"
    away = photos / "unplugged"
    real = runner.ScanJob._hash_duplicates

    def unplug(self: Any) -> None:
        real(self)
        root.rename(away)

    monkeypatch.setattr(runner.ScanJob, "_hash_duplicates", unplug)
    job = manager.start_scan(str(root), ScanOptions())
    deadline = time.time() + 60
    while job.progress.status == "running" and time.time() < deadline:
        time.sleep(0.05)
    assert (job.progress.status, job.progress.message) == ("paused", "Folder not reachable")
    manager.scan_control(job.scan_id, "resume")  # still gone
    time.sleep(0.6)
    assert job.progress.status == "paused"
    away.rename(root)
    manager.scan_control(job.scan_id, "resume")
    manager.wait()
    assert job.progress.status == "done"
    statuses = {r[0] for r in manager.db.conn.execute("SELECT DISTINCT status FROM photos")}
    assert statuses == {"active"}


# ------------------------------------------------------------------ decoding
def test_color_modes_hash_like_rgb(photos: Path) -> None:
    (base, dbase), *_ = hashing.perceptual_hashes(gray_of(photos / "modes/m_rgb.jpg"))
    for file in (photos / "modes").iterdir():
        (p, d), *_ = hashing.perceptual_hashes(gray_of(file))
        assert distance(p, base) <= 4 and distance(d, dbase) <= 6, file.name


def test_cmyk_with_icc_profile_and_alpha_on_white(tmp_path: Path) -> None:
    rgba = np.zeros((300, 400, 4), np.uint8)
    Image.fromarray(rgba).save(tmp_path / "clear.png")
    rgb = decode.decode(str(tmp_path / "clear.png"), "clear.png", 1024).rgb
    assert rgb is not None and rgb.min() == 255
    cmyk = Image.fromarray(fx.scene(5)).convert("CMYK")
    broken = {"icc_profile": ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()}
    cmyk.save(tmp_path / "c.jpg", **broken)  # a profile that does not fit must not stop it
    assert decode.decode(str(tmp_path / "c.jpg"), "c.jpg", 1024).rgb is not None


def test_orientation_is_applied_before_analysis(photos: Path) -> None:
    info = decode.decode(str(photos / "near/0/P0_exifrot.jpg"), "a.jpg", 1024)
    assert info.rgb is not None
    assert (info.width, info.height) == (1600, 1200)
    assert info.rgb.shape[1] > info.rgb.shape[0]


def test_dates_fall_back(tmp_path: Path) -> None:
    def save(name: str, original: str | None, other: str | None) -> decode.Decoded:
        exif = Image.Exif()
        if original:
            exif.get_ifd(0x8769)[36867] = original
        if other:
            exif[306] = other
        Image.new("RGB", (300, 300)).save(tmp_path / name, exif=exif)
        return decode.decode(str(tmp_path / name), name, 1024)

    good, other = "2020:01:02 03:04:05", "2021:01:02 03:04:05"
    assert save("a.jpg", good, other).date_source == "exif"
    fallback = save("b.jpg", "0000:00:00 00:00:00", other)
    assert (fallback.exif_datetime, fallback.date_source) == (
        "2021-01-02T03:04:05", "exif_fallback",
    )  # fmt: skip
    assert save("c.jpg", "garbage", None).date_source is None


def test_animated_images_use_the_first_frame_only(scanned: Any) -> None:
    row = scanned.photo("misc/animated.gif")
    assert row["is_animated"] == 1 and row["embedding"] is None
    assert (row["blur_class"], row["blur_exempt_reason"]) == ("borderline", "animated")


def test_raw_preview_is_used(tmp_path: Path, photos: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "x.nef").write_bytes(b"raw" * 100)
    jpeg = (photos / "near/0/P0.jpg").read_bytes()
    monkeypatch.setattr(decode, "raw_preview", lambda s: (jpeg, 6000, 4000))
    info = decode.decode(str(tmp_path / "x.nef"), "x.nef", 1024)
    assert (info.format, info.width, info.height, info.camera_model) == ("raw", 6000, 4000, "X1")
    monkeypatch.setattr(decode, "raw_preview", lambda s: (None, 6000, 4000))
    assert decode.decode(str(tmp_path / "x.nef"), "x.nef", 1024).rgb is None


def test_file_that_keeps_changing_is_in_use(
    photos: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = photos / "misc/plain.jpg"
    st = path.stat()
    pipeline.init_worker(S.model_dump_json(), str(tmp_path))
    task = pipeline.Task(1, str(path), st.st_size, st.st_mtime_ns, frozenset({"hash", "blur"}))
    assert pipeline.analyze(task).fields["problem"] is None
    ticks = itertools.count(1)
    real = decode.decode

    def writing(*args: Any) -> Any:
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 10**6 * next(ticks)))  # NTFS: 100 ns
        return real(*args)

    monkeypatch.setattr(decode, "decode", writing)
    assert pipeline.analyze(task).fields["problem"] == "in_use"


def test_changed_once_is_read_again(photos: Path, tmp_path: Path) -> None:
    path = photos / "misc/plain.jpg"
    pipeline.init_worker(S.model_dump_json(), str(tmp_path))
    stale = pipeline.Task(1, str(path), 1, 1, frozenset({"hash", "blur"}))
    fields = pipeline.analyze(stale).fields
    assert fields["problem"] is None and fields["size_bytes"] == path.stat().st_size


def test_a_crashing_decoder_is_isolated(manager: Manager, photos: Path, monkeypatch: Any) -> None:
    """One file that kills the worker process must not stop the scan."""
    from photoclean.jobs import runner

    monkeypatch.setattr(runner, "analyze", _crash_on_marker)
    (photos / "near/0/killer.jpg").write_bytes((photos / "near/1/P1.jpg").read_bytes() + b"!")
    result = scan(manager, photos / "near/0")
    assert result.photo("killer.jpg")["problem"] == "decode_error"
    assert result.photo("P0.jpg")["phash"]


def _crash_on_marker(task: pipeline.Task) -> pipeline.Outcome:
    if task.path.endswith("killer.jpg"):
        os._exit(1)
    return pipeline.analyze(task)


# ------------------------------------------------------------------ analyzers
def test_turned_hashes_match_hashing_the_turned_image() -> None:
    gray = cv2.cvtColor(fx.scene(77), cv2.COLOR_RGB2GRAY)
    variants = hashing.perceptual_hashes(gray)
    turned = [gray, *(np.rot90(gray, k) for k in (1, 2, 3)), gray[:, ::-1]]
    for (p, d), image in zip(variants, turned, strict=True):
        real_p, real_d = hashing.perceptual_hashes(np.ascontiguousarray(image))[0]
        assert distance(p, real_p) <= 2 and distance(d, real_d) <= 2


def test_sharpness_ignores_flat_tiles_and_noise() -> None:
    flat = np.full((400, 400), 120, np.uint8)
    assert blur.sharpness(blur.measure(flat, 4).tiles, 8) == (0.0, 0)
    noise = np.clip(np.random.default_rng(1).normal(120, 6, (400, 400)), 0, 255).astype(np.uint8)
    raw = cv2.Laplacian(noise, cv2.CV_64F).var()
    assert blur.measure(noise, 4).blur_global < raw / 4


def test_exposure_score() -> None:
    good = exposure.measure(np.full((50, 50), 118, np.uint8))
    blown = exposure.measure(np.full((50, 50), 255, np.uint8))
    assert exposure.score(good.mean_luma, good.clipped_frac) == 1.0
    assert exposure.score(blown.mean_luma, blown.clipped_frac) == 0.0


def test_screenshot_signals() -> None:
    def check(name: str, fmt: str, size: tuple[int, int], camera: bool, top: float) -> bool:
        return screenshot.is_screenshot(name, fmt, *size, camera, top, S.screenshot_name_patterns)

    assert check("a.png", "png", (1920, 1080), False, 0.9)
    assert check("لقطة شاشة 1.jpg", "jpeg", (900, 500), False, 0.1)
    assert check("Capture d'écran.jpg", "jpeg", (900, 500), False, 0.1)
    assert not check("IMG_1.jpg", "jpeg", (4000, 3000), True, 0.1)
    assert not check("IMG_1.jpg", "jpeg", (4000, 3000), False, 0.1)


def test_blur_rules() -> None:
    def cls(**kw: Any) -> Any:
        return classify_blur(unit(1, **kw), kw.pop("pair", False), S)

    assert cls(sharpness=200) == ("sharp", None)
    assert cls(sharpness=60) == ("borderline", None)
    assert cls(sharpness=10) == ("hard", None)
    assert cls(sharpness=10, gray_std=2) == ("blank", None)
    assert cls(sharpness=10, mean_luma=20) == ("borderline", "low_light")
    assert cls(sharpness=10, textured_tiles=2) == ("borderline", "low_detail")
    assert cls(sharpness=10, is_screenshot=True) == ("borderline", "screenshot")
    assert cls(sharpness=10, is_animated=True) == ("borderline", "animated")
    assert cls(sharpness=10, width=100, height=80) == ("borderline", "small_image")
    assert cls(sharpness=10, gray_std=12) == ("borderline", "low_contrast")
    assert cls(sharpness=10, exposure_time=2.0) == ("borderline", "long_exposure")
    assert cls(sharpness=10, anisotropy=0.8) == ("borderline", "motion_blur")
    assert classify_blur(unit(1, sharpness=10), True, S) == ("borderline", "edit_pair")
    assert cls(sharpness=None) is None


def test_edit_names() -> None:
    assert edit_original_stem("IMG_E1234") == "img_1234"
    assert edit_original_stem("party-edited") == "party"
    assert edit_original_stem("party_edited") == "party"
    assert edit_original_stem("party (edited)") == "party"
    assert edit_original_stem("credited") is None and edit_original_stem("IMG_1234") is None
    assert looks_edited("/a/b.jpg", "Adobe Photoshop 25.0")
    assert not looks_edited("/a/b.jpg", "17.4.1")
    a = unit(1, "/r/x.jpg")
    b = unit(2, "/r/y.jpg", is_edit=True)
    assert edit_pairs([a, b]) == {2: 1}
    assert edit_pairs([b]) == {}


def test_best_pick_prefers_resolution_for_near_and_sharpness_for_similar() -> None:
    big_soft = unit(1, sharpness=60, size=100)
    small_sharp = unit(2, sharpness=300, width=2400, height=1800, size=90)
    assert best_pick([big_soft, small_sharp], "near", S)[0].unit_id == 1
    assert best_pick([big_soft, small_sharp], "similar", S)[0].unit_id == 2
    raw = unit(3, "/r/z.jpg", has_raw=True, companions=1)
    assert best_pick([unit(1), raw], "similar", S)[0].unit_id == 3
    tie = best_pick([unit(1, "/r/backup/a.jpg"), unit(2, "/r/b/a.jpg")], "near", S)
    assert tie[0].unit_id == 2


# ------------------------------------------------------------------ near-duplicate search
def test_bktree_and_block_index_agree_with_brute_force() -> None:
    rng = random.Random(4)
    centres = [rng.getrandbits(64) for _ in range(60)]
    values = []
    for _ in range(800):
        v = rng.choice(centres)
        for bit in rng.sample(range(64), rng.randint(0, 9)):
            v ^= 1 << bit
        values.append(v)
    data = np.array(values, np.uint64)
    for radius in (0, 3, 6, 12):
        brute = {
            (i, j) for i in range(len(values)) for j in range(len(values))
            if (values[i] ^ values[j]).bit_count() <= radius
        }  # fmt: skip
        for search in (near._pairs_bktree, near._pairs_blocks):
            found = {tuple(p) for part in search(data, data, radius) for p in part.tolist()}
            assert found == brute


def test_near_rules() -> None:
    def u(i: int, **kw: Any) -> Any:
        kw = {"phash": 0xABCDEF, "dhash": 0x1234, "turned": "[]"} | kw
        return unit(i, **kw)

    off = Settings(detect_rotated_copies=False)
    ids = lambda units, s=off: [[x.unit_id for x in g] for g in near.near_groups(units, s)]  # noqa: E731
    assert ids([u(1), u(2, width=2000, height=1500)]) == [[1, 2]]
    assert ids([u(1), u(2, width=4000, height=2000)]) == []  # another shape
    assert ids([u(1), u(2, dhash=0xFFFFFF)]) == []
    assert ids([u(1), u(2, gray_std=2.0)]) == []  # blank
    assert ids([u(1), u(2, width=200, height=150)]) == []  # tiny
    turned = json.dumps([["abcdef", "1234"]] + [["0", "0"]] * 3)
    a = u(1, width=3000, height=4000, phash=0xFFFFFFFFFF, turned=turned)
    b = u(2, turned=json.dumps([["0", "0"]] * 4))
    assert ids([a, b], Settings()) == [[1, 2]]
    assert ids([a, b], off) == []


def test_tiny_images_get_the_exact_check_only(scanned: Any) -> None:
    row: sqlite3.Row = scanned.photo("icons/tiny_blurred.png")
    assert row["phash"] is None and row["blur_class"] is None and row["problem"] is None
