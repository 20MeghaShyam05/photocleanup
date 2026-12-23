"""Live state of one job, read by the API while the job runs."""

from __future__ import annotations

import threading
import time
from typing import Any

STAGES = (
    ("discover", "Finding photos"),
    ("exact", "Checking for exact duplicates"),
    ("model", "Preparing the similarity model"),
    ("analyze", "Analyzing photos"),
    ("group", "Grouping and choosing suggestions"),
)


class Progress:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.version = 0
        self.status = "running"
        self.stage = "discover"
        self.done = 0
        self.total: int | None = None
        self.message: str | None = None
        self.banners: list[str] = []
        self.counters = {"photos": 0, "duplicates": 0, "blurry": 0, "problems": 0, "skipped": 0}
        self._stage_started = time.monotonic()

    def start_stage(self, stage: str, total: int | None = None) -> None:
        with self._lock:
            self.stage, self.done, self.total = stage, 0, total
            self._stage_started = time.monotonic()
            self.version += 1

    def advance(self, n: int = 1, **counters: int) -> None:
        with self._lock:
            self.done += n
            for name, amount in counters.items():
                self.counters[name] += amount
            self.version += 1

    def update(self, **fields: Any) -> None:
        with self._lock:
            for name, value in fields.items():
                setattr(self, name, value)
            self.version += 1

    def add_banner(self, text: str) -> None:
        with self._lock:
            if text not in self.banners:
                self.banners.append(text)
            self.version += 1

    def fraction(self) -> float:
        return min(1.0, self.done / self.total) if self.total else 0.0

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            elapsed = max(1e-6, time.monotonic() - self._stage_started)
            rate = self.done / elapsed
            left = (self.total - self.done) / rate if self.total and rate > 0 else None
            return {
                "status": self.status, "stage": self.stage, "done": self.done,
                "total": self.total, "rate": round(rate, 1),
                "eta_seconds": round(left) if left is not None else None,
                "message": self.message, "banners": list(self.banners),
                "counters": dict(self.counters),
                "stages": [{"id": i, "label": label} for i, label in STAGES],
            }  # fmt: skip
