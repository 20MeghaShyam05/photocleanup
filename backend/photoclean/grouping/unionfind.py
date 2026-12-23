from __future__ import annotations

from collections.abc import Hashable, Iterable
from typing import Generic, TypeVar

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

T = TypeVar("T", bound=Hashable)


class UnionFind(Generic[T]):  # noqa: UP046
    def __init__(self) -> None:
        self.parent: dict[T, T] = {}

    def find(self, x: T) -> T:
        parent = self.parent
        root = parent.setdefault(x, x)
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:
            parent[x], x = root, parent[x]
        return root

    def union(self, a: T, b: T) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra

    def groups(self) -> list[list[T]]:
        out: dict[T, list[T]] = {}
        for x in list(self.parent):
            out.setdefault(self.find(x), []).append(x)
        return [g for g in out.values() if len(g) > 1]


def components(  # noqa: UP047
    pairs: Iterable[tuple[T, T]],
) -> list[list[T]]:
    uf: UnionFind[T] = UnionFind()
    for a, b in pairs:
        uf.union(a, b)
    return uf.groups()


def array_components(a: np.ndarray, b: np.ndarray) -> list[list[int]]:
    """components() for integer links held in arrays, for very many links. Each group sorted."""
    if len(a) == 0:
        return []
    items, position = np.unique(np.concatenate([a, b]), return_inverse=True)
    n = len(items)
    ones = np.ones(len(a), dtype=np.int8)
    graph = coo_matrix((ones, (position[: len(a)], position[len(a) :])), shape=(n, n))
    count, label = connected_components(graph, directed=False)
    order = np.argsort(label, kind="stable")
    bounds = np.flatnonzero(np.diff(label[order])) + 1
    return [items[part].tolist() for part in np.split(order, bounds)]


def spanning_links(a: np.ndarray, b: np.ndarray) -> list[tuple[int, int]]:
    """The fewest links that join the same items. Keeps a folder with thousands of copies of one
    picture from producing millions of links."""
    if len(a) == 0:
        return []
    items, position = np.unique(np.concatenate([a, b]), return_inverse=True)
    n = len(items)
    ones = np.ones(len(a), dtype=np.int8)
    graph = coo_matrix((ones, (position[: len(a)], position[len(a) :])), shape=(n, n))
    _, label = connected_components(graph, directed=False)
    _, first = np.unique(label, return_index=True)
    head = first[label]
    rest = head != np.arange(n)
    return list(zip(items[head[rest]].tolist(), items[rest].tolist(), strict=True))
