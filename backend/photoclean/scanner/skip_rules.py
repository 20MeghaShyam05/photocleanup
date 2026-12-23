"""Which files and folders a scan leaves alone, and why."""

from __future__ import annotations

import os
from collections.abc import Iterable

from photoclean.config import (
    JUNK_FILE_NAMES,
    LIBRARY_DIR_NAMES,
    LIBRARY_DIR_SUFFIXES,
    LIGHTROOM_CATALOG_EXT,
    QUARANTINE_DIR_NAME,
)

# Skip reasons. The ones in NOTABLE are listed in the Problems tab; all are counted.
QUARANTINE = "quarantine"
HIDDEN = "hidden"
SYSTEM = "system"
SYMLINK = "symlink"
ONLINE_ONLY = "online_only"
APP_LIBRARY = "app_library"
NO_PERMISSION = "no_permission"
NOT_IMAGE = "not_image"
HARD_LINK = "hard_link"
NOTABLE = (APP_LIBRARY, ONLINE_ONLY, NO_PERMISSION, SYMLINK, HARD_LINK)

LIBRARY_WARNING = (
    "This folder is managed by a photo app. Changing files inside it would break the library, "
    "so it was skipped."
)


def is_library_dir_name(name: str) -> bool:
    low = name.lower()
    return low.endswith(LIBRARY_DIR_SUFFIXES) or low in LIBRARY_DIR_NAMES


def holds_lightroom_catalog(names: Iterable[str]) -> bool:
    return any(n.lower().endswith(LIGHTROOM_CATALOG_EXT) for n in names)


def skip_dir(name: str, skip_names: frozenset[str]) -> str | None:
    if name == QUARANTINE_DIR_NAME:
        return QUARANTINE
    if name.casefold() in skip_names:
        return SYSTEM
    if is_library_dir_name(name):
        return APP_LIBRARY
    if name.startswith("."):
        return HIDDEN
    return None


def skip_file(name: str) -> str | None:
    if name.lower() in JUNK_FILE_NAMES or name.startswith("._"):
        return SYSTEM
    if name.startswith("."):
        return HIDDEN
    return None


def managed_library_above(path: str) -> str | None:
    """The app library that contains (or is) this folder, if any."""
    current = os.path.abspath(path)
    while True:
        if is_library_dir_name(os.path.basename(current)):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            return None
        current = parent


def inside_quarantine(path: str) -> bool:
    return QUARANTINE_DIR_NAME in os.path.abspath(path).split(os.sep)
