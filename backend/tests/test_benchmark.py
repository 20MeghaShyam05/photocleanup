"""The performance targets of SPEC.md. Run with: pytest -m benchmark -s

BENCH_PHOTOS sets the library size (default 100000) and BENCH_DIR where it is built; the library
takes about 2 GB. The targets are goals for an 8-core laptop with an SSD.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path
from typing import Any

import numpy as np
import psutil
import pytest
from helpers import Scanned, make_manager, scan
from PIL import Image

from photoclean.config import AppPaths, Settings
from photoclean.db import repo
from photoclean.scanner.discovery import walk

pytestmark = pytest.mark.benchmark

COUNT = int(os.environ.get("BENCH_PHOTOS", "100000"))
SCALE = COUNT / 100_000
EMBEDDER = os.environ.get("BENCH_EMBEDDER", "layout")  # "clip" takes about an hour
PER_FOLDER = 500
CORES = 8
LARGE = 480  # photos of about 4 MB; enough that starting the processes hardly counts


class PeakMemory:
    """Highest memory of this process and all its workers together, sampled."""

    def __enter__(self) -> PeakMemory:
        self.peak, self.parts = 0, ""
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._watch, daemon=True)
        self._thread.start()
        return self

    def _watch(self) -> None:
        me = psutil.Process()
        while not self._stop.wait(0.5):
            sizes = []
            for p in [me, *me.children(recursive=True)]:
                try:
                    sizes.append(p.memory_full_info().pss)  # shared pages are counted once
                except (psutil.Error, AttributeError):
                    continue
            if sum(sizes) > self.peak:
                self.peak = sum(sizes)
                own, *others = sizes
                self.parts = f"server {own / 1e9:.2f} GB, {len(others)} workers, largest " + (
                    f"{max(others, default=0) / 1e9:.2f} GB"
                )

    def __exit__(self, *_: Any) -> None:
        self._stop.set()
        self._thread.join()


def report(name: str, value: float, unit: str, target: str) -> None:
    print(f"\nBENCH {name}: {value:.1f} {unit} (target {target})", flush=True)


def _small(job: tuple[str, int]) -> None:
    """Small photos. One in ten is a smaller copy of the one before it."""
    folder, start = job
    os.makedirs(folder, exist_ok=True)
    for i in range(start, min(start + PER_FOLDER, COUNT)):
        copy = i % 10 == 9
        rng = np.random.default_rng(i - copy)
        layout = Image.fromarray(rng.integers(0, 255, (9, 12, 3), np.uint8))
        size = (320, 240) if copy else (400, 300)
        img = layout.resize((400, 300), Image.Resampling.BICUBIC)
        noise = rng.normal(0, 9, (300, 400, 1))
        img = Image.fromarray((np.asarray(img) + noise).clip(0, 255).astype(np.uint8))
        img.resize(size).save(f"{folder}/IMG_{i:06}.jpg", quality=85)


def _large(job: tuple[str, int]) -> None:
    path, seed = job
    rng = np.random.default_rng(seed)
    base = Image.fromarray(rng.integers(0, 255, (30, 40, 3), np.uint8))
    pixels = np.asarray(base.resize((4000, 3000), Image.Resampling.BICUBIC)).astype(np.float32)
    pixels += rng.normal(0, 9, (3000, 4000, 1)).astype(np.float32)
    Image.fromarray(pixels.clip(0, 255).astype(np.uint8)).save(path, quality=90)


@pytest.fixture(scope="module")
def pool() -> Iterator[ProcessPoolExecutor]:
    with ProcessPoolExecutor(mp_context=get_context("spawn")) as p:
        yield p


@pytest.fixture(scope="module")
def home(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = os.environ.get("BENCH_DIR")
    return Path(base) if base else tmp_path_factory.mktemp("bench")


# The speed tests come first: after a long scan a laptop runs hot and slow.
@pytest.fixture(scope="module")
def large(home: Path, pool: ProcessPoolExecutor) -> Path:
    root = home / "large"
    if not root.exists():
        root.mkdir(parents=True)
        list(pool.map(_large, [(f"{root}/DSC_{i:04}.jpg", i) for i in range(LARGE)]))
    return root


def test_analysis_rate(large: Path, paths: AppPaths) -> None:
    size = sum(f.stat().st_size for f in large.iterdir()) / LARGE / 1e6
    m = make_manager(paths)
    m.settings = Settings(workers=CORES)
    try:
        start = time.perf_counter()
        scan(m, large, m.settings, detectors=("exact", "near", "blur"))
        rate = LARGE / (time.perf_counter() - start)
    finally:
        m.close()
    report(f"analysis without CLIP ({size:.1f} MB photos)", rate, "photos/s", "at least 40")
    assert rate >= 40


def test_clip_rate() -> None:
    from photoclean.analyzers import embeddings

    model = embeddings.ClipEmbedder(str(AppPaths.default().ensure().models), "cpu")
    batch = np.random.default_rng(0).integers(0, 255, (64, 224, 224, 3), np.uint8)
    model.embed(batch)
    start = time.perf_counter()
    for _ in range(4):
        model.embed(batch)
    rate = 4 * 64 / (time.perf_counter() - start)
    report("CLIP on the processor", rate, "photos/s", "at least 15")
    assert rate >= 15


@pytest.fixture(scope="module")
def library(home: Path, pool: ProcessPoolExecutor) -> Path:
    root = home / f"library-{COUNT}"
    if not root.exists():
        jobs = [(f"{root}/{n:04}", s) for n, s in enumerate(range(0, COUNT, PER_FOLDER))]
        list(pool.map(_small, jobs))
    return root


@pytest.fixture(scope="module")
def scanned_library(library: Path, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Scanned]:
    data = tmp_path_factory.mktemp("bench-home")
    m = make_manager(AppPaths(data / "data", data / "cache", data / "logs"), EMBEDDER)
    m.settings = Settings(workers=CORES)
    with PeakMemory() as memory:
        start = time.perf_counter()
        s = scan(m, library)
        took = time.perf_counter() - start
    report("first scan of the library", took, "s", "no target")
    report("first scan, small photos", COUNT / took, "photos/s", "no target")
    report(f"peak memory ({memory.parts})", memory.peak / 1e9, "GB", "under 2.5")
    s.peak = memory.peak  # type: ignore[attr-defined]
    yield s
    m.close()


def test_discovery(library: Path) -> None:
    start = time.perf_counter()
    found = sum(len(r.units) for r in walk(str(library), Settings()))
    took = time.perf_counter() - start
    report("discovery", took, "s", "under 30")
    assert found == COUNT
    assert took < 30 * SCALE


def test_peak_memory(scanned_library: Scanned) -> None:
    assert scanned_library.peak < 2.5e9  # type: ignore[attr-defined]


def test_unchanged_rescan(scanned_library: Scanned) -> None:
    start = time.perf_counter()
    job = scan(scanned_library.m, scanned_library.root, scanned_library.m.settings)
    took = time.perf_counter() - start
    report("unchanged rescan", took, "s", "under 20")
    scanned_library.id = job.id
    assert took < 20 * max(SCALE, 0.2)


def test_regroup(scanned_library: Scanned) -> None:
    s = scanned_library
    changed = s.m.settings.model_copy(update={"similar_threshold": 0.95, "blur_hard": 30})
    for dry_run in (True, False):
        start = time.perf_counter()
        s.m.regroup(s.id, changed, dry_run)
        took = time.perf_counter() - start
        report(f"regroup{' preview' if dry_run else ''}", took, "s", "under 10")
        assert took < 10 * max(SCALE, 0.2)


def test_next_group(scanned_library: Scanned) -> None:
    s = scanned_library
    total = repo.list_groups(s.m.db, s.id, "near", None, 0, 1)["total"]
    assert total > 0
    times = []
    for offset in np.linspace(0, max(0, total - 50), 20).astype(int).tolist():
        start = time.perf_counter()
        repo.list_groups(s.m.db, s.id, "near", None, offset, 50)
        times.append(time.perf_counter() - start)
    report("next page of 50 groups", float(np.max(times)) * 1000, "ms", "under 150")
    assert max(times) < 0.15
