"""Near-duplicates: the same picture with a different encoding, size, rotation or metadata."""

from __future__ import annotations

import json
from collections.abc import Iterator
from itertools import combinations, pairwise

import numpy as np

from photoclean.config import (
    BK_TREE_MAX_ITEMS,
    BLOCK_INDEX_CHUNK_PAIRS,
    NEAR_ASPECT_TOLERANCE,
    Settings,
)
from photoclean.grouping.features import UnitFeatures
from photoclean.grouping.unionfind import components, spanning_links

HASH_BITS = 64
_SWAPS_SIDES = (False, True, False, True, False)  # as stored: upright, 90, 180, 270, mirrored


class BKTree:
    """Metric tree over Hamming distance."""

    def __init__(self) -> None:
        self.root: tuple[int, list[int], dict[int, tuple]] | None = None  # type: ignore[type-arg]

    def add(self, value: int, item: int) -> None:
        if self.root is None:
            self.root = (value, [item], {})
            return
        node = self.root
        while True:
            distance = (node[0] ^ value).bit_count()
            if distance == 0:
                node[1].append(item)
                return
            child = node[2].get(distance)
            if child is None:
                node[2][distance] = (value, [item], {})
                return
            node = child

    def search(self, value: int, radius: int) -> list[int]:
        found: list[int] = []
        stack = [self.root] if self.root else []
        while stack:
            node = stack.pop()
            distance = (node[0] ^ value).bit_count()
            if distance <= radius:
                found.extend(node[1])
            for edge, child in node[2].items():
                if distance - radius <= edge <= distance + radius:
                    stack.append(child)
        return found


def _pairs_bktree(base: np.ndarray, query: np.ndarray, radius: int) -> Iterator[np.ndarray]:
    tree = BKTree()
    for i, value in enumerate(base.tolist()):
        tree.add(value, i)
    out = [(q, i) for q, value in enumerate(query.tolist()) for i in tree.search(value, radius)]
    if out:
        yield np.array(out, dtype=np.int64)


def _pairs_blocks(base: np.ndarray, query: np.ndarray, radius: int) -> Iterator[np.ndarray]:
    """Same result as the BK-tree, vectorized. Each pair comes out once.

    Cut 64 bits into radius + 2 blocks. Two hashes at most `radius` bits apart must agree
    completely on at least two blocks, so only photos that share two blocks are compared.
    """
    count_blocks = radius + 2
    edges = np.linspace(0, HASH_BITS, count_blocks + 1, dtype=int).tolist()
    masks = [np.uint64((1 << hi) - (1 << lo)) for lo, hi in pairwise(edges)]
    for first, second in combinations(range(count_blocks), 2):
        mask = masks[first] | masks[second]
        keys = base & mask
        order = np.argsort(keys)
        sorted_keys = keys[order]
        # Looking the keys up in sorted order is several times faster.
        wanted = query & mask
        query_order = np.argsort(wanted)
        wanted = wanted[query_order]
        start = np.searchsorted(sorted_keys, wanted, "left")
        count = np.searchsorted(sorted_keys, wanted, "right") - start
        total = np.cumsum(count)
        begin = 0
        while begin < len(query):
            floor = total[begin - 1] if begin else 0
            end = int(np.searchsorted(total, floor + BLOCK_INDEX_CHUNK_PAIRS, "right"))
            end = max(end, begin + 1)
            n = count[begin:end]
            q = np.repeat(query_order[begin:end], n)
            if len(q):
                offsets = np.arange(len(q)) - np.repeat(np.cumsum(n) - n, n)
                i = order[np.repeat(start[begin:end], n) + offsets]
                differs = query[q] ^ base[i]
                close = np.bitwise_count(differs) <= radius
                q, i, differs = q[close], i[close], differs[close]
                # Report a pair only at the first two blocks it agrees on.
                fresh = np.ones(len(q), dtype=bool)
                for earlier in range(second):
                    if earlier != first:
                        fresh &= (differs & masks[earlier]) != 0
                if fresh.any():
                    yield np.stack([q[fresh], i[fresh]], axis=1)
            begin = end


def close_pairs(base: np.ndarray, query: np.ndarray, radius: int) -> Iterator[np.ndarray]:
    """Arrays of (query index, base index) whose hashes are at most `radius` bits apart."""
    search = _pairs_bktree if len(base) <= BK_TREE_MAX_ITEMS else _pairs_blocks
    return search(base, query, radius)


def near_groups(units: list[UnitFeatures], settings: Settings) -> list[list[UnitFeatures]]:
    units = [u for u in units if _can_match(u, settings)]
    if len(units) < 2:
        return []
    phash = np.array([u.phash for u in units], dtype=np.uint64)
    dhash = np.array([u.dhash for u in units], dtype=np.uint64)
    aspect = np.array([u.width / u.height for u in units])
    variants = [(phash, dhash)]
    if settings.detect_rotated_copies:
        turned = np.array([_turned(u) for u in units], dtype=np.uint64)
        variants += [(turned[:, k, 0], turned[:, k, 1]) for k in range(turned.shape[1])]

    pairs: list[tuple[int, int]] = []
    for (p, d), swapped in zip(variants, _SWAPS_SIDES, strict=False):
        shape = 1 / aspect if swapped else aspect
        for found in close_pairs(phash, p, settings.near_phash_max):
            q, i = found[:, 0], found[:, 1]
            ok = (
                (q != i)
                & (np.bitwise_count(d[q] ^ dhash[i]) <= settings.near_dhash_max)
                & (np.abs(shape[q] / aspect[i] - 1) < NEAR_ASPECT_TOLERANCE)
            )
            pairs.extend(spanning_links(q[ok], i[ok]))
    return [[units[i] for i in sorted(group)] for group in components(pairs)]


def _can_match(u: UnitFeatures, settings: Settings) -> bool:
    return (
        u.phash is not None
        and u.dhash is not None
        and u.long_side >= settings.min_dimension_px
        and u.height > 0
        and not is_blank(u, settings)
    )


def is_blank(u: UnitFeatures, settings: Settings) -> bool:
    return u.gray_std is not None and u.gray_std < settings.blank_gray_std


def _turned(u: UnitFeatures) -> list[tuple[int, int]]:
    return [(int(p, 16), int(d, 16)) for p, d in json.loads(u.turned or "[]")]
