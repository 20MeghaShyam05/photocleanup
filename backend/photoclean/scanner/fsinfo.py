"""What kind of drive a folder is on: FAT time resolution, network mounts."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass

import psutil

from photoclean.config import FAT_FILESYSTEMS, NETWORK_FILESYSTEMS


@dataclass(frozen=True)
class FsInfo:
    is_fat: bool = False  # 2-second modified times, no file ids
    is_network: bool = False
    is_wsl_windows: bool = False  # a Windows drive seen from WSL


def describe(path: str) -> FsInfo:
    if os.name == "nt" and path.startswith("\\\\") and not path.startswith("\\\\?\\"):
        return FsInfo(is_network=True)
    best, fstype, opts = "", "", ""
    try:
        partitions = psutil.disk_partitions(all=True)
    except Exception:  # psutil can fail on unusual mounts; treat those as ordinary drives
        return FsInfo()
    folded = os.path.normcase(os.path.abspath(path))
    for part in partitions:
        mount = os.path.normcase(part.mountpoint)
        prefix = mount if mount.endswith(os.sep) else mount + os.sep
        if (folded == mount or folded.startswith(prefix)) and len(mount) >= len(best):
            best, fstype, opts = mount, part.fstype.lower(), part.opts.lower()
    network = fstype in NETWORK_FILESYSTEMS or "remote" in opts.split(",")
    wsl = sys.platform == "linux" and (
        fstype == "drvfs" or (fstype == "9p" and "aname=drvfs" in opts)
    )
    return FsInfo(is_fat=fstype in FAT_FILESYSTEMS, is_network=network, is_wsl_windows=wsl)
