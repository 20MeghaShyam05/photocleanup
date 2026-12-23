"""Logging to a rotating file in the app's log folder."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

from photoclean.config import AppPaths

_MAX_BYTES = 2_000_000
_BACKUPS = 3


def setup_logging(paths: AppPaths, console: bool = False) -> None:
    root = logging.getLogger("photoclean")
    if any(isinstance(h, RotatingFileHandler) for h in root.handlers):
        return
    root.setLevel(logging.INFO)
    paths.logs.mkdir(parents=True, exist_ok=True)
    handler: logging.Handler = RotatingFileHandler(
        paths.logs / "photoclean.log", maxBytes=_MAX_BYTES, backupCount=_BACKUPS, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(handler)
    if console:
        root.addHandler(logging.StreamHandler())
