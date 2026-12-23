"""Similar photos: different shots of the same scene, by embedding similarity."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Any

import numpy as np

from photoclean.actions import safe_fs
from photoclean.config import (
    COPY_SIMILARITY_SLACK,
    FAISS_FLAT_MAX,
    HNSW_M,
    NEIGHBOUR_CACHE_FILES,
    NEIGHBOURS_PER_PHOTO,
    NUMPY_SEARCH_CHUNK,
    SEARCH_CHUNK,
    Settings,
)
from photoclean.grouping.features import UnitFeatures
from photoclean.grouping.split import Moments, split_component
from photoclean.grouping.unionfind import array_components

log = logging.getLogger(__name__)


def stack_vectors(units: list[UnitFeatures]) -> np.ndarray:
    raw = b"".join(u.embedding or b"" for u in units)
    return np.frombuffer(raw, np.float16).reshape(len(units), -1)


def nearest(vectors: np.ndarray, k: int) -> tuple[np.ndarray, np.ndarray]:
    """(similarities, indexes) of the k nearest photos for each photo, itself included."""
    k = min(k, len(vectors))
    try:
        import faiss
    except ImportError:
        return _nearest_numpy(vectors.astype(np.float32), k)
    if len(vectors) <= FAISS_FLAT_MAX:
        index: Any = faiss.IndexFlatIP(vectors.shape[1])
    else:
        index = faiss.IndexHNSWFlat(vectors.shape[1], HNSW_M, faiss.METRIC_INNER_PRODUCT)
    # In parts, so the index holds the only full-size 32-bit copy.
    parts = range(0, len(vectors), SEARCH_CHUNK)
    for begin in parts:
        index.add(vectors[begin : begin + SEARCH_CHUNK].astype(np.float32))
    found = [index.search(vectors[b : b + SEARCH_CHUNK].astype(np.float32), k) for b in parts]
    return np.concatenate([s for s, _ in found]), np.concatenate([i for _, i in found])


def _nearest_numpy(data: np.ndarray, k: int) -> tuple[np.ndarray, np.ndarray]:
    sims = np.empty((len(data), k), np.float32)
    ids = np.empty((len(data), k), np.int64)
    for begin in range(0, len(data), NUMPY_SEARCH_CHUNK):
        scores = data[begin : begin + NUMPY_SEARCH_CHUNK] @ data.T
        top = np.argpartition(-scores, k - 1, axis=1)[:, :k]
        sims[begin : begin + len(scores)] = np.take_along_axis(scores, top, 1)
        ids[begin : begin + len(scores)] = top
    return sims, ids


def cached_nearest(
    vectors: np.ndarray, k: int, cache_dir: Path | None
) -> tuple[np.ndarray, np.ndarray]:
    """Neighbours depend only on the embeddings, so a threshold change can reuse them."""
    if cache_dir is None:
        return nearest(vectors, k)
    key = hashlib.blake2b(vectors.tobytes(), digest_size=16).hexdigest()
    file = cache_dir / f"{key}-{k}.npz"
    try:
        with np.load(file) as saved:
            return saved["sims"], saved["ids"]
    except (OSError, ValueError, KeyError):
        pass
    sims, ids = nearest(vectors, k)
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        np.savez(file, sims=sims, ids=ids.astype(np.int32))
        files = sorted(cache_dir.glob("*.npz"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[NEIGHBOUR_CACHE_FILES:]:
            safe_fs.remove_app_file(old, cache_dir)
    except OSError as err:
        log.warning("Neighbour cache not written: %s", err)
    return sims, ids


def similar_groups(
    candidates: list[UnitFeatures], stands_for: dict[int, int], settings: Settings,
    cache_dir: Path | None = None,
) -> list[list[UnitFeatures]]:  # fmt: skip
    """Group photos by similarity.

    `stands_for` maps each near-duplicate to its group's keeper: only keepers take part, but a
    link found through any copy counts as a link to its keeper, checked on the keeper itself.
    """
    if len(candidates) < 2:
        return []
    vectors = stack_vectors(candidates)
    position = {u.unit_id: i for i, u in enumerate(candidates)}
    n = len(candidates)
    keeper = np.array([position.get(stands_for.get(u.unit_id, u.unit_id), -1) for u in candidates])
    sims, ids = cached_nearest(vectors, NEIGHBOURS_PER_PHOTO + 1, cache_dir)
    a = np.repeat(np.arange(n), ids.shape[1])
    b = ids.ravel().astype(np.int64)
    found = b >= 0
    a, b, sim = a[found], b[found], sims.ravel()[found]
    # A pair found through a near-duplicate copy is checked again on the keepers. Only such a
    # pair can be below every threshold here and still link.
    copy = keeper != np.arange(n)
    via_copy = copy[a] | copy[b]
    valid = sim >= loosest_threshold(settings) - COPY_SIMILARITY_SLACK * via_copy
    a, b, sim, via_copy = keeper[a[valid]], keeper[b[valid]], sim[valid], via_copy[valid]
    valid = (a >= 0) & (b >= 0) & (a != b)
    a, b = np.minimum(a[valid], b[valid]), np.maximum(a[valid], b[valid])
    sim, via_copy = sim[valid], via_copy[valid]
    if len(a) == 0:
        return []
    codes = a.astype(np.int64) * n + b
    order = np.lexsort((via_copy, codes))  # for each pair, a direct finding comes first
    codes, sim, via_copy = codes[order], sim[order], via_copy[order]
    first = np.r_[True, codes[1:] != codes[:-1]]
    codes, known = codes[first], np.where(via_copy[first], np.nan, sim[first])
    pairs = np.stack(np.divmod(codes, n), axis=1)
    linked = pairs[_linked(candidates, vectors, pairs, settings, known)]
    out = []
    for members in array_components(linked[:, 0], linked[:, 1]):
        times = [candidates[i].capture_ts for i in members]
        cameras = [candidates[i].camera_model for i in members]
        for part in split_component(vectors[members], times, settings, cameras):
            out.append([candidates[members[i]] for i in part])
    return out


def loosest_threshold(settings: Settings) -> float:
    return min(
        settings.similar_threshold, settings.similar_threshold_time,
        settings.similar_threshold_screens,
    )  # fmt: skip


def _linked(
    units: list[UnitFeatures], vectors: np.ndarray, pairs: np.ndarray, settings: Settings,
    known: np.ndarray | None = None,
) -> np.ndarray:  # fmt: skip
    """Which pairs link. known: similarities already measured, NaN where still to compute."""
    a, b = pairs[:, 0], pairs[:, 1]
    similarity = (
        np.full(len(pairs), np.nan, np.float32) if known is None else known.astype(np.float32)
    )
    todo = np.flatnonzero(np.isnan(similarity))
    for begin in range(0, len(todo), 65536):
        at = todo[begin : begin + 65536]
        left, right = vectors[a[at]].astype(np.float32), vectors[b[at]].astype(np.float32)
        similarity[at] = np.einsum("ij,ij->i", left, right)
    moments = Moments([u.capture_ts for u in units], [u.camera_model for u in units], settings)
    burst = moments.same(a, b)
    screen = np.array([u.is_screenshot for u in units])
    threshold = np.full(len(pairs), settings.similar_threshold)
    threshold[burst] = min(settings.similar_threshold, settings.similar_threshold_time)
    threshold[screen[a] | screen[b]] = settings.similar_threshold_screens
    result: np.ndarray = similarity >= threshold
    return result
