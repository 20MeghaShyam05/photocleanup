"""Byte-identical files."""

from __future__ import annotations

from collections.abc import Iterable

from photoclean.grouping.features import UnitFeatures


def exact_groups(units: Iterable[UnitFeatures]) -> list[list[UnitFeatures]]:
    by_hash: dict[tuple[int, str], list[UnitFeatures]] = {}
    for unit in units:
        if unit.sha256 and unit.size > 0:
            by_hash.setdefault((unit.size, unit.sha256), []).append(unit)
    return [g for g in by_hash.values() if len(g) > 1]
