"""Detect cloud files that are not downloaded. Reading them would start a download."""

from __future__ import annotations

import os
import re

from photoclean.config import WSL_PLACEHOLDER_MIN_BYTES

FILE_ATTRIBUTE_OFFLINE = 0x1000
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x40000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x400000
SF_DATALESS = 0x40000000  # macOS: file contents are not on this disk

_WINDOWS_STUB = (
    FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_RECALL_ON_OPEN | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
)
_ICLOUD_STUB = re.compile(r"^\.(.+)\.icloud$", re.IGNORECASE)


def icloud_stub_name(name: str) -> str | None:
    """'.IMG_1.heic.icloud' -> 'IMG_1.heic'."""
    match = _ICLOUD_STUB.match(name)
    return match.group(1) if match else None


def is_online_only(st: os.stat_result, wsl_windows_drive: bool = False) -> bool:
    if getattr(st, "st_file_attributes", 0) & _WINDOWS_STUB:
        return True
    if getattr(st, "st_flags", 0) & SF_DATALESS:
        return True
    # WSL hides Windows attributes, but a placeholder there takes no space on disk.
    return (
        wsl_windows_drive
        and getattr(st, "st_blocks", 1) == 0
        and st.st_size >= WSL_PLACEHOLDER_MIN_BYTES
    )
