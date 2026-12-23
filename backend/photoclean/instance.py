"""One running instance at a time, found through a lock file in the app data folder."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

import psutil

from photoclean.actions import safe_fs
from photoclean.config import AppPaths

_TIMEOUT_SECONDS = 2.0


class InstanceLock:
    def __init__(self, paths: AppPaths) -> None:
        self.paths = paths
        self.held = False

    def read(self) -> dict[str, Any] | None:
        try:
            data: dict[str, Any] = json.loads(self.paths.lock.read_text("utf-8"))
            return data
        except (OSError, ValueError):
            return None

    def acquire(self, port: int, token: str) -> bool:
        """False if another instance is alive. A lock left by a crash is taken over."""
        for _ in range(2):
            try:
                fd = os.open(self.paths.lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                if self._alive():
                    return False
                safe_fs.remove_app_file(self.paths.lock, self.paths.data)
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                started = psutil.Process().create_time()
                json.dump({"pid": os.getpid(), "started": started, "port": port, "token": token}, f)
            self.held = True
            return True
        return False

    def _alive(self) -> bool:
        data = self.read()
        if not data:
            return False
        try:
            process = psutil.Process(int(data["pid"]))
            return bool(abs(process.create_time() - float(data["started"])) < 1.0)
        except (psutil.Error, KeyError, ValueError, TypeError):
            return False

    def running_url(self) -> str | None:
        """Where to open the instance that holds the lock, if it answers."""
        data = self.read()
        if not data or not data.get("port"):
            return None
        base = f"http://127.0.0.1:{data['port']}"
        request = urllib.request.Request(
            f"{base}/api/health", headers={"X-Token": str(data["token"])}
        )
        try:
            with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
                return f"{base}/?token={data['token']}" if response.status == 200 else None
        except (urllib.error.URLError, OSError):
            return None

    def release(self) -> None:
        if self.held:
            safe_fs.remove_app_file(self.paths.lock, self.paths.data)
            self.held = False
