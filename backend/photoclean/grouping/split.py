"""Keep similar groups tight: break chains and cap the size."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import numpy as np
from scipy.cluster.hierarchy import linkage

from photoclean.config import CHAIN_SPLIT_MARGIN, LINKAGE_MAX_ITEMS, SPLIT_THREADS, Settings


def split_component(
    vectors: np.ndarray, times: list[float | None], settings: Settings,
    cameras: list[str | None] | None = None,
) -> list[list[int]]:  # fmt: skip
    """Split one linked component. Returns lists of positions; single photos are dropped."""
    moments = Moments(times, cameras or [None] * len(times), settings)
    everyone = list(range(len(vectors)))
    parts = split_at_time_gaps(everyone, times, LINKAGE_MAX_ITEMS)

    def cluster(part: list[int]) -> list[list[int]]:
        return _cluster(vectors, part, moments, settings)

    if len(parts) > 1:  # a very long chain: its parts are independent, and NumPy works in parallel
        with ThreadPoolExecutor(min(len(parts), SPLIT_THREADS)) as pool:
            clustered = list(pool.map(cluster, parts))
    else:
        clustered = [cluster(p) for p in parts]
    out: list[list[int]] = []
    for clusters in clustered:
        for c in clusters:
            out.extend(split_at_time_gaps(c, times, settings.max_group_size))
    return [sorted(g) for g in out if len(g) > 1]


class Moments:
    """Which photos were taken at the same moment: close in time, with the same camera."""

    def __init__(
        self, times: list[float | None], cameras: list[str | None], settings: Settings
    ) -> None:
        codes: dict[str, int] = {}
        self.times = np.array([np.nan if t is None else t for t in times], np.float64)
        self.camera = np.array([codes.setdefault(c, len(codes)) if c else -1 for c in cameras])
        self.window = settings.burst_window_seconds

    def same(self, a: np.ndarray, b: np.ndarray) -> np.ndarray:
        with np.errstate(invalid="ignore"):
            close: np.ndarray = np.abs(self.times[a] - self.times[b]) <= self.window
        result: np.ndarray = close & (self.camera[a] == self.camera[b]) & (self.camera[a] >= 0)
        return result

    def matrix(self, at: np.ndarray) -> np.ndarray:
        """same() for every pair of the photos at these positions, as a square matrix."""
        times, camera = self.times[at], self.camera[at]
        with np.errstate(invalid="ignore"):
            result: np.ndarray = np.abs(times[:, None] - times[None, :]) <= self.window
        result &= camera[:, None] == camera[None, :]
        result &= (camera >= 0)[:, None]
        return result


def _cluster(
    vectors: np.ndarray, part: list[int], moments: Moments, settings: Settings
) -> list[list[int]]:
    if len(part) < 2:
        return [part]
    v = vectors[part].astype(np.float32)
    similarity = v @ v.T
    loosest = settings.similar_threshold - CHAIN_SPLIT_MARGIN
    if len(part) <= settings.max_group_size and float(np.min(similarity)) >= loosest:
        return [part]
    # Photos of one moment link at a looser threshold. The same allowance applies here, or an HDR
    # bracket would fall apart as soon as one of its photos also resembles something else.
    at = np.array(part)
    allowance = max(0.0, settings.similar_threshold - settings.similar_threshold_time)
    if allowance:
        similarity = similarity + allowance * moments.matrix(at)
    distance = np.subtract(1.0, similarity, out=similarity)
    np.clip(distance, 0.0, 2.0, out=distance)
    np.fill_diagonal(distance, 0.0)
    upper = np.triu_indices(len(part), 1)
    # The mean of both halves, so a rounding difference between them cannot matter.
    condensed = (distance[upper].astype(np.float64) + distance.T[upper]) / 2
    tree = linkage(condensed, method="average")
    labels = _cut(tree, 1.0 - settings.similar_threshold)
    clusters: dict[int, list[int]] = {}
    for position, label in zip(part, labels, strict=True):
        clusters.setdefault(label, []).append(position)
    return list(clusters.values())


def _cut(tree: np.ndarray, height: float) -> list[int]:
    """fcluster(tree, height, criterion="distance") for a tree from linkage(), without the
    validity check that takes most of its time. Average linkage only merges at rising heights,
    so the flat clusters are the merges at or below the height."""
    n = len(tree) + 1
    parent = list(range(2 * n - 1))

    def root(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for row, (a, b, h) in enumerate(tree[:, :3].tolist()):
        if h <= height:
            parent[root(int(a))] = parent[root(int(b))] = n + row
    return [root(i) for i in range(n)]


def split_at_time_gaps(items: list[int], times: list[float | None], limit: int) -> list[list[int]]:
    """Cut at the largest gaps in capture time until every part fits the limit."""
    ordered = sorted(items, key=lambda i: (times[i] is None, times[i] or 0.0, i))
    done: list[list[int]] = []
    stack = [ordered]
    while stack:
        part = stack.pop()
        if len(part) <= limit:
            done.append(part)
            continue
        stamps = [times[i] for i in part]
        gaps = [
            (b - a if a is not None and b is not None else 0.0)
            for a, b in zip(stamps[:-1], stamps[1:], strict=True)
        ]
        cut = int(np.argmax(gaps)) + 1 if max(gaps) > 0 else len(part) // 2
        stack += [part[cut:], part[:cut]]
    return done
