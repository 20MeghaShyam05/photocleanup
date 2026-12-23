"""Empty quarantine: hand the files to the OS trash, or stop. Never delete."""

from __future__ import annotations

import os

from photoclean.actions import safe_fs
from photoclean.actions.ledger import Ledger
from photoclean.actions.quarantine import Progress, _move
from photoclean.actions.undo import _batch_folder
from photoclean.db.db import Database


def quarantine_size(db: Database, root_id: int) -> dict[str, int]:
    n, size = db.conn.execute(
        "SELECT count(*), coalesce(sum(size_bytes), 0) FROM photos "
        "WHERE root_id=? AND status='quarantined'",
        (root_id,),
    ).fetchone()
    return {"files": n, "bytes": size}


def run_empty(
    ledger: Ledger, batch_id: int, root_id: int, progress: Progress | None = None
) -> dict[str, object]:
    rows = ledger.db.conn.execute(
        "SELECT * FROM photos WHERE root_id=? AND status='quarantined' ORDER BY path", (root_id,)
    ).fetchall()
    folders: set[str] = set()
    stopped: dict[str, object] = {}
    for n, row in enumerate(rows):
        move = _move(row)
        if not safe_fs.exists(move.src):
            ledger.reject(
                batch_id, "trash", [move], "skipped",
                {move.photo_id: "The file is no longer in quarantine"},
            )  # fmt: skip
            continue
        ledger.begin(batch_id, "trash", [move])
        try:
            safe_fs.send_to_trash(move.src)
        except safe_fs.TrashUnavailable as err:
            why = err.strerror or str(err)
            ledger.finish(batch_id, "trash", [move], "failed", {move.photo_id: why})
            stopped = {"stopped": f"{why}. The remaining files are still in quarantine."}
            break
        ledger.finish(batch_id, "trash", [move], "done")
        folder = _batch_folder(move.src)
        if folder:
            folders.add(folder)
        if progress:
            progress(n + 1, len(rows))
    for folder in folders:
        safe_fs.prune_empty_dirs(folder, os.path.dirname(folder))
    return ledger.close_batch(batch_id, **stopped)
