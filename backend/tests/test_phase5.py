"""Phase 5: similar photos, chain splitting, burst rule, best pick, regroup, model problems."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from helpers import make_manager, scan, unit

from photoclean.analyzers import embeddings
from photoclean.config import CLIP_DIM, AppPaths, ScanOptions, Settings
from photoclean.db import repo
from photoclean.grouping import similar
from photoclean.grouping.features import UnitFeatures
from photoclean.grouping.split import split_at_time_gaps
from photoclean.jobs import runner
from photoclean.jobs.manager import Busy, Manager


def at_angles(*degrees: float, **kw: Any) -> list[UnitFeatures]:
    """Photos whose similarity is the cosine of the angle between them."""
    out = []
    for i, deg in enumerate(degrees):
        v = np.zeros((1, CLIP_DIM), np.float32)
        v[0, 0], v[0, 1] = np.cos(np.radians(deg)), np.sin(np.radians(deg))
        out.append(unit(i, embedding=embeddings.normalize(v).tobytes(), **kw))
    return out


def ids(groups: list[list[UnitFeatures]]) -> list[list[int]]:
    return sorted(sorted(u.unit_id for u in g) for g in groups)


def group(units: list[UnitFeatures], **settings: Any) -> list[list[int]]:
    return ids(similar.similar_groups(units, {}, Settings(**settings)))


# ------------------------------------------------------------------ criterion 5, on the fixtures
def test_bursts_brackets_and_crops_are_grouped(scanned: Any, expected: dict) -> None:
    found = scanned.sets("similar")
    for want in expected["similar"]:
        assert frozenset(want["members"]) in found
        if "keeper" in want:
            g = scanned.group_with("similar", want["keeper"])
            assert scanned.keeper(g) == want["keeper"]


def test_the_chain_is_split_and_groups_stay_small(scanned: Any, expected: dict) -> None:
    chain = set(expected["chain"])
    assert not any(chain <= g for g in scanned.sets("similar"))
    limit = scanned.m.settings.max_group_size
    assert all(len(g) <= limit for g in scanned.sets("similar"))


def test_similar_photos_are_never_automatic(scanned: Any) -> None:
    for g in scanned.groups("similar"):
        assert {m["suggestion"] for m in g["members"]} <= {"keep", "none"}
    assert set(scanned.m.preview_apply(scanned.id, "automatic")["categories"]) <= {"exact", "hard"}


# ------------------------------------------------------------------------------- grouping rules
def test_threshold_and_chain_split() -> None:
    # cos 20 deg = 0.94, cos 40 deg = 0.77: each links to the next, but the ends do not match.
    assert group(at_angles(0, 20)) == [[0, 1]]
    assert group(at_angles(0, 25)) == []
    assert group(at_angles(0, 20, 40)) != [[0, 1, 2]]
    assert group(at_angles(0, 5, 10)) == [[0, 1, 2]]


def test_photos_of_one_moment_use_the_looser_threshold() -> None:
    apart = at_angles(0, 26)  # 0.899
    for u, ts in zip(apart, (1000.0, 1060.0), strict=True):
        u.capture_ts, u.camera_model = ts, "X100"
    assert group(apart) == [[0, 1]]
    apart[1].capture_ts = 1200.0
    assert group(apart) == []
    apart[1].capture_ts, apart[1].camera_model = 1060.0, "Other"
    assert group(apart) == []
    for u in apart:  # estimated times carry no capture time, so the rule does not apply
        u.capture_ts, u.camera_model = None, "X100"
    assert group(apart) == []


def test_a_bracket_stays_together_inside_a_chain() -> None:
    # 0, 1, 2 were taken together; 3 looks like 2 but is from another day, and not like 0.
    units = at_angles(0, 14, 28, 44)
    for u in units[:3]:
        u.capture_ts, u.camera_model = 1000.0 + u.unit_id, "X100"
    assert group(units) == [[0, 1, 2]]


def test_screenshots_need_a_closer_match() -> None:
    assert group(at_angles(0, 18)) == [[0, 1]]  # 0.951
    assert group(at_angles(0, 18, is_screenshot=True)) == []
    assert group(at_angles(0, 10, is_screenshot=True)) == [[0, 1]]


def test_group_size_limit_cuts_at_the_longest_pause() -> None:
    units = at_angles(*[i / 10 for i in range(30)])
    for i, u in enumerate(units):
        u.capture_ts, u.camera_model = 1000.0 + i + (500 if i >= 12 else 0), "X100"
    groups = group(units, max_group_size=20)
    assert max(len(g) for g in groups) <= 20
    assert groups == [list(range(12)), list(range(12, 30))]
    parts = split_at_time_gaps(list(range(100)), [None] * 100, 9)  # no times at all
    assert max(map(len, parts)) <= 9
    assert sorted(i for p in parts for i in p) == list(range(100))


def test_links_through_near_duplicates_count_for_the_keeper() -> None:
    units = at_angles(0, 12, 24)  # 1 is a near-duplicate copy of 0
    found = similar.similar_groups(units, {0: 0, 1: 0}, Settings(similar_threshold=0.9))
    assert ids(found) == [[0, 2]]


def test_large_index_agrees_with_exact_search(monkeypatch: pytest.MonkeyPatch) -> None:
    rng = np.random.default_rng(5)
    centres = np.repeat(rng.normal(size=(300, CLIP_DIM)), 4, axis=0)
    vectors = embeddings.normalize(centres + rng.normal(scale=0.2, size=centres.shape))
    flat, flat_ids = similar.nearest(vectors, 4)
    plain, plain_ids = similar._nearest_numpy(vectors.astype(np.float32), 4)
    monkeypatch.setattr(similar, "FAISS_FLAT_MAX", 10)
    graph, graph_ids = similar.nearest(vectors, 4)
    want = [set(r) for r in flat_ids.tolist()]
    assert [set(r) for r in plain_ids.tolist()] == want
    agree = np.mean([set(r) == w for r, w in zip(graph_ids.tolist(), want, strict=True)])
    assert agree > 0.98
    assert np.allclose(np.sort(flat, 1), np.sort(plain, 1), atol=1e-3)
    assert graph.shape == flat.shape


# -------------------------------------------------------------------------------------- regroup
def test_regroup_opens_no_image_and_keeps_decisions(manager: Manager, photos: Path) -> None:
    s = scan(manager, photos)
    near, crop = s.groups("near")[0], s.group_with("similar", "similar/view.jpg")
    for g in (near, crop):
        repo.set_group_decisions(
            manager.db, g["id"], {m["unit_id"]: "delete" for m in g["members"][1:]}, False, True
        )
    for name in os.listdir(photos):  # with the photos gone, any read would fail
        if name in ("similar", "near", "modes"):
            os.rename(photos / name, photos.parent / f"hidden-{name}")

    stricter = manager.settings.model_copy(
        update={"similar_threshold": 0.999, "similar_threshold_time": 0.9}
    )
    before = s.sets("similar")
    preview = manager.regroup(s.id, stricter, dry_run=True)
    assert s.sets("similar") == before  # a preview changes nothing
    assert preview["counts"]["similar_groups"] < len(before)
    done = manager.regroup(s.id, stricter, dry_run=False)
    assert len(s.sets("similar")) == preview["counts"]["similar_groups"]

    kept = s.group_with("near", next(iter(s.members(near))))
    assert kept["reviewed"]
    assert {m["decision"] for m in kept["members"][1:]} == {"delete"}
    assert done["reset_decisions"] >= 1  # the crop pair no longer matches
    assert "reset" in done["notice"] or "cleared" in done["notice"]


def test_regroup_waits_for_the_scan(manager: Manager, photos: Path) -> None:
    job = manager.start_scan(str(photos), ScanOptions())
    job.pause()
    try:
        with pytest.raises(Busy):
            manager.regroup(job.scan_id, manager.settings, dry_run=True)
    finally:
        job.cancel()
        manager.wait()


# --------------------------------------------------------------------------- criterion 11, model
def test_scan_finishes_without_the_model(paths: AppPaths, photos: Path) -> None:
    m = make_manager(paths, embedder="broken")
    try:
        s = scan(m, photos)
        assert s.groups("exact") and s.groups("near") and s.standalone()
        assert s.groups("similar") == []
        summary = repo.summary(m.db, s.id)
        assert any("Similar-photo detection is off" in b for b in summary["banners"])
    finally:
        m.close()
    m = make_manager(paths)  # online again: only the embeddings are still to do
    try:
        assert scan(m, photos).groups("similar")
    finally:
        m.close()


def test_large_libraries_are_analyzed_in_parts(
    scanned: Any, manager: Manager, photos: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Workers and the model restart between parts; the results match one scan in one go."""
    starts: list[bool] = []
    model_at_grouping: list[object] = []
    start, group_ = runner.ScanJob._start_model, runner.ScanJob._group

    def counting_start(job: runner.ScanJob, quiet: bool = False) -> bool:
        starts.append(quiet)
        return start(job, quiet)

    def checking_group(job: runner.ScanJob) -> Any:
        model_at_grouping.append(job._clip)
        return group_(job)

    monkeypatch.setattr(runner, "ANALYZE_PART", 7)
    monkeypatch.setattr(runner.ScanJob, "_start_model", counting_start)
    monkeypatch.setattr(runner.ScanJob, "_group", checking_group)
    s = scan(manager, photos)
    assert len(starts) >= 3 and starts[0] is False and all(starts[1:])
    assert model_at_grouping == [None]  # the model is closed before grouping
    for kind in ("exact", "near", "similar"):
        assert s.sets(kind) == scanned.sets(kind)
    assert s.standalone().keys() == scanned.standalone().keys()
    assert runner.EMBEDDING_STOPPED not in repo.summary(manager.db, s.id)["banners"]


def test_small_memory_uses_smaller_batches() -> None:
    gb = 1024**3
    assert embeddings.choose_batch_size(64, "cpu", 7 * gb) == 16
    assert embeddings.choose_batch_size(64, "cpu", 32 * gb) == 64
    assert embeddings.choose_batch_size(64, "cuda", 8 * gb) == 64


def test_embeddings_are_half_precision_unit_vectors() -> None:
    v = embeddings.normalize(np.random.default_rng(1).normal(size=(5, CLIP_DIM)))
    assert v.dtype == np.float16
    assert np.allclose(np.linalg.norm(v.astype(np.float32), axis=1), 1, atol=1e-2)
    pixels = embeddings.to_clip_input(np.zeros((50, 3000, 3), np.uint8))
    assert len(pixels) == 224 * 224 * 3


@pytest.mark.clip
def test_the_real_model(paths: AppPaths, photos: Path, expected: dict) -> None:
    """Downloads the model once. Run with: pytest -m clip"""
    m = make_manager(paths, embedder="clip")
    try:
        s = scan(m, photos)
        assert not any("detection is off" in b for b in repo.summary(m.db, s.id)["banners"])
        found = s.sets("similar")
        for want in expected["similar"]:
            assert any(set(want["members"]) <= g for g in found), want
    finally:
        m.close()
