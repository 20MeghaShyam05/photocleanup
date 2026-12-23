"""Group the files of one folder into photo units: a primary image plus its companions."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from photoclean.config import (
    HEIF_EXTS,
    IMAGE_EXTS,
    JPEG_EXTS,
    RAW_EXTS,
    SIDECAR_EXTS,
    VIDEO_EXTS,
)


@dataclass(slots=True)
class FileEntry:
    path: str
    size: int
    mtime_ns: int
    file_id: str | None = None
    nlink: int = 1
    online_only: bool = False

    @property
    def name(self) -> str:
        return os.path.basename(self.path)


@dataclass(slots=True)
class UnitFiles:
    primary: FileEntry
    companions: list[tuple[str, FileEntry]] = field(default_factory=list)  # (role, file)


def ext_of(name: str) -> str:
    return os.path.splitext(name)[1].lower()


def stem_of(name: str) -> str:
    return os.path.splitext(name)[0].casefold()


def _photo_rank(entry: FileEntry) -> tuple[int, str]:
    """JPEG first, then HEIC, then others; RAW last. Decides who owns shared companions."""
    ext = ext_of(entry.name)
    rank = 0 if ext in JPEG_EXTS else 1 if ext in HEIF_EXTS else 3 if ext in RAW_EXTS else 2
    return rank, entry.name


def pair_folder(entries: list[FileEntry]) -> tuple[list[UnitFiles], list[FileEntry]]:
    """Return (units, files that belong to no photo). All entries share one folder."""
    photos: list[FileEntry] = []
    raws: list[FileEntry] = []
    videos: list[FileEntry] = []
    sidecars: list[FileEntry] = []
    leftovers: list[FileEntry] = []
    for entry in sorted(entries, key=lambda e: e.name):
        ext = ext_of(entry.name)
        if ext in RAW_EXTS:
            raws.append(entry)
        elif ext in IMAGE_EXTS:
            photos.append(entry)
        elif ext in VIDEO_EXTS:
            videos.append(entry)
        elif ext in SIDECAR_EXTS:
            sidecars.append(entry)
        else:
            leftovers.append(entry)

    by_stem: dict[str, list[UnitFiles]] = {}
    by_name: dict[str, UnitFiles] = {}
    units: list[UnitFiles] = []

    def add_unit(entry: FileEntry) -> None:
        unit = UnitFiles(entry)
        units.append(unit)
        by_stem.setdefault(stem_of(entry.name), []).append(unit)
        by_name[entry.name.casefold()] = unit

    for entry in photos:
        # An online-only photo is not scanned, so it cannot lead a unit.
        if entry.online_only:
            leftovers.append(entry)
        else:
            add_unit(entry)
    for siblings in by_stem.values():
        siblings.sort(key=lambda u: _photo_rank(u.primary))

    def owner(stem: str, allowed: frozenset[str], heic_first: bool = False) -> UnitFiles | None:
        fits = [u for u in by_stem.get(stem, []) if ext_of(u.primary.name) in allowed]
        if heic_first:
            fits.sort(key=lambda u: ext_of(u.primary.name) not in HEIF_EXTS)
        return fits[0] if fits else None

    for entry in raws:
        unit = owner(stem_of(entry.name), JPEG_EXTS | HEIF_EXTS)
        if unit:
            unit.companions.append(("raw", entry))
            by_name[entry.name.casefold()] = unit
        elif entry.online_only:
            leftovers.append(entry)
        else:
            add_unit(entry)
    for entry in videos:
        unit = owner(stem_of(entry.name), JPEG_EXTS | HEIF_EXTS, heic_first=True)
        if unit:
            unit.companions.append(("live_video", entry))
        else:
            leftovers.append(entry)
    for entry in sidecars:
        inner = os.path.splitext(entry.name)[0].casefold()  # IMG_1.jpg.json -> img_1.jpg
        unit = by_name.get(inner) or by_name.get(_takeout_photo_name(inner))
        if unit is None:
            unit = owner(inner, IMAGE_EXTS, heic_first=ext_of(entry.name) == ".aae")
        if unit:
            unit.companions.append(("sidecar", entry))
        else:
            leftovers.append(entry)
    return units, leftovers


def _takeout_photo_name(inner: str) -> str:
    """Newer Google Takeout: 'img_1.jpg.supplemental-metadata' (possibly cut short)."""
    head, sep, tail = inner.rpartition(".")
    if sep and len(tail) > 1 and "supplemental-metadata".startswith(tail):
        return head
    return ""
