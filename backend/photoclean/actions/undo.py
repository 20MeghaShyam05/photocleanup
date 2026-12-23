"""Undo a batch, or one photo of it. An undo is a batch itself, so it can be undone too."""

from __future__ import annotations

import json
import os
import sqlite3

from photoclean.actions import safe_fs
from photoclean.actions.ledger import Ledger
from photoclean.actions.quarantine import Mover, Progress
from photoclean.config import QUARANTINE_DIR_NAME, Settings
from photoclean.db import repo
from photoclean.db.db import Database


class CannotUndo(Exception):
    pass


def batch_row(db: Database, batch_id: int) -> sqlite3.Row:
    row: sqlite3.Row | None = db.conn.execute(
        "SELECT * FROM action_batches WHERE id=?", (batch_id,)
    ).fetchone()
    if row is None:
        raise repo.NotFound("Batch not found")
    return row


def undoable(db: Database, batch_id: int) -> list[sqlite3.Row]:
    """Actions of this batch whose file is still exactly where the batch put it."""
    batch = batch_row(db, batch_id)
    where = {
        "quarantine": "p.status='quarantined'",
        "restore": "p.status IN ('active','problem')",
    }.get(batch["kind"])
    if where is None:
        return []
    return db.conn.execute(
        "SELECT a.*, p.unit_id, p.role FROM actions a JOIN photos p ON p.id=a.photo_id "
        f"WHERE a.batch_id=? AND a.state='done' AND a.dst_path=p.path AND {where} ORDER BY a.id",
        (batch_id,),
    ).fetchall()


def unit_of_action(db: Database, action_id: int) -> tuple[int, int]:
    row = db.conn.execute(
        "SELECT a.batch_id, p.unit_id FROM actions a JOIN photos p ON p.id=a.photo_id WHERE a.id=?",
        (action_id,),
    ).fetchone()
    if row is None:
        raise repo.NotFound("Action not found")
    return row["batch_id"], row["unit_id"]


def open_undo(ledger: Ledger, batch_id: int, unit_id: int | None = None) -> int:
    """Check that there is something to undo and create the new batch."""
    batch = batch_row(ledger.db, batch_id)
    actions = undoable(ledger.db, batch_id)
    if unit_id is not None:
        actions = [a for a in actions if a["unit_id"] == unit_id]
    if not actions:
        raise CannotUndo("These files are no longer where this batch put them.")
    root_id = json.loads(batch["summary_json"])["root_id"]
    kind = "restore" if batch["kind"] == "quarantine" else "quarantine"
    return ledger.open_batch(kind, batch["scan_id"], root_id, undo_of=batch_id)


def run_undo(
    ledger: Ledger, new_batch: int, batch_id: int, settings: Settings, unit_id: int | None = None,
    progress: Progress | None = None,
) -> dict[str, object]:  # fmt: skip
    db, mover = ledger.db, Mover(ledger)
    batch = batch_row(db, batch_id)
    info = json.loads(batch["summary_json"])
    actions = [a for a in undoable(db, batch_id) if unit_id is None or a["unit_id"] == unit_id]
    units = list(dict.fromkeys(a["unit_id"] for a in actions))
    if batch["kind"] == "restore":
        mover.quarantine(new_batch, info["root"], units, settings, progress)
        return ledger.close_batch(new_batch)
    targets = {a["photo_id"]: a["src_path"] for a in actions}
    notes = mover.restore(new_batch, info["root"], targets, progress)
    with db.write() as c:
        repo.clear_delete_decisions(c, units)
    for folder in {_batch_folder(a["dst_path"]) for a in actions} - {None}:
        assert folder is not None
        safe_fs.prune_empty_dirs(folder, os.path.dirname(folder))
    return ledger.close_batch(new_batch, notes=notes)


def _batch_folder(path: str) -> str | None:
    """<...>/.photoclean-quarantine/<batch>, the only place empty folders are cleaned up."""
    parts = path.split(os.sep)
    if QUARANTINE_DIR_NAME not in parts:
        return None
    at = len(parts) - 1 - parts[::-1].index(QUARANTINE_DIR_NAME)
    return os.sep.join(parts[: at + 2]) if len(parts) > at + 2 else None
