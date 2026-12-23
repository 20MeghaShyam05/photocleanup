"""The write-ahead log of file moves: SQLite rows, mirrored to actions.jsonl.

Every file of a unit is recorded as pending before the first one moves, and all are marked done
together after the last. A crash in between leaves pending rows, which reconcile.py resolves.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from photoclean.config import AppPaths
from photoclean.db.db import Database, now_iso
from photoclean.db.repo import nfc, status_for

log = logging.getLogger(__name__)

STATUS_AFTER = {"quarantine": "quarantined", "trash": "trashed"}


@dataclass
class Move:
    """One file of a unit on its way from src to dst."""

    photo_id: int
    src: str
    dst: str | None
    size: int
    mtime_ns: int
    sha256: str | None
    role: str
    unit_id: int
    problem: str | None = None
    action_id: int = 0


class Ledger:
    def __init__(self, db: Database, paths: AppPaths) -> None:
        self.db, self.paths = db, paths
        self._lock = threading.Lock()

    # ------------------------------------------------------------ batches
    def open_batch(self, kind: str, scan_id: int | None, root_id: int, **extra: Any) -> int:
        root = self.db.conn.execute("SELECT path FROM roots WHERE id=?", (root_id,)).fetchone()[0]
        summary = {"root_id": root_id, "root": root, **extra}
        with self.db.write(durable=True) as c:
            cur = c.execute(
                "INSERT INTO action_batches(scan_id, kind, status, created_at, summary_json) "
                "VALUES(?, ?, 'running', ?, ?)",
                (scan_id, kind, now_iso(), json.dumps(summary, ensure_ascii=False)),
            )
            return int(cur.lastrowid or 0)

    def close_batch(self, batch_id: int, **extra: Any) -> dict[str, Any]:
        """Count what happened and set the final status."""
        with self.db.write(durable=True) as c:
            row = c.execute(
                "SELECT summary_json FROM action_batches WHERE id=?", (batch_id,)
            ).fetchone()
            summary: dict[str, Any] = json.loads(row["summary_json"] or "{}") | extra
            counts = {"done": 0, "failed": 0, "skipped": 0, "pending": 0}
            size = 0
            for state, n, total in c.execute(
                "SELECT state, count(*), coalesce(sum(size_bytes), 0) FROM actions "
                "WHERE batch_id=? GROUP BY state",
                (batch_id,),
            ):
                counts[state] = n
                if state == "done":
                    size = total
            summary |= {
                "moved": counts["done"], "failed": counts["failed"], "skipped": counts["skipped"],
                "pending": counts["pending"], "bytes": size,
            }  # fmt: skip
            trouble = counts["failed"] + counts["skipped"] + counts["pending"]
            if "stopped" in summary:
                trouble += 1
            status = "done" if not trouble else "partial" if counts["done"] else "failed"
            c.execute(
                "UPDATE action_batches SET status=?, summary_json=? WHERE id=?",
                (status, json.dumps(summary, ensure_ascii=False), batch_id),
            )
        return summary | {"status": status}

    # ------------------------------------------------------------ actions
    def begin(self, batch_id: int, op: str, moves: Sequence[Move]) -> None:
        with self.db.write(durable=True) as c:
            for m in moves:
                m.action_id = int(
                    c.execute(
                        "INSERT INTO actions(batch_id, photo_id, op, src_path, dst_path, "
                        "size_bytes, mtime_ns, sha256, state, ts) "
                        "VALUES(?,?,?,?,?,?,?,?,'pending',?)",
                        (batch_id, m.photo_id, op, m.src, m.dst, m.size, m.mtime_ns, m.sha256,
                         now_iso()),
                    ).lastrowid
                    or 0
                )  # fmt: skip
        self._mirror(batch_id, op, moves, "pending", durable=True)

    def finish(
        self, batch_id: int, op: str, moves: Sequence[Move], state: str,
        errors: dict[int, str] | None = None,
    ) -> None:  # fmt: skip
        """Record the outcome for these moves, and where each file is now."""
        errors = errors or {}
        with self.db.write(durable=True) as c:
            for m in moves:
                c.execute(
                    "UPDATE actions SET state=?, error=?, dst_path=?, ts=? WHERE id=?",
                    (state, errors.get(m.photo_id), m.dst, now_iso(), m.action_id),
                )
                if state == "done":
                    self._relocate(c, m, op)
        self._mirror(batch_id, op, moves, state, errors=errors)

    def reject(
        self, batch_id: int, op: str, moves: Sequence[Move], state: str, errors: dict[int, str]
    ) -> None:
        """Record files that were never touched (skipped or failed before the move)."""
        with self.db.write() as c:
            for m in moves:
                m.action_id = int(
                    c.execute(
                        "INSERT INTO actions(batch_id, photo_id, op, src_path, size_bytes, "
                        "mtime_ns, sha256, state, error, ts) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (batch_id, m.photo_id, op, m.src, m.size, m.mtime_ns, m.sha256, state,
                         errors.get(m.photo_id), now_iso()),
                    ).lastrowid
                    or 0
                )  # fmt: skip
        self._mirror(batch_id, op, moves, state, errors=errors)

    def _relocate(self, c: Any, m: Move, op: str) -> None:
        status = STATUS_AFTER.get(op) or status_for(m.problem)
        if op == "trash" or m.dst is None:
            c.execute(
                "UPDATE photos SET status=?, updated_at=? WHERE id=?",
                (status, now_iso(), m.photo_id),
            )
            return
        # A stale row can hold the target path (a file that was there once and is gone).
        c.execute(
            "UPDATE photos SET path=path || '#gone-' || id, status='missing', updated_at=? "
            "WHERE path=? AND id!=?",
            (now_iso(), m.dst, m.photo_id),
        )
        c.execute(
            "UPDATE photos SET status=?, path=?, path_nfc=?, updated_at=? WHERE id=?",
            (status, m.dst, nfc(m.dst), now_iso(), m.photo_id),
        )

    def _mirror(
        self, batch_id: int, op: str, moves: Sequence[Move], state: str,
        errors: dict[int, str] | None = None, durable: bool = False,
    ) -> None:  # fmt: skip
        batch = self.db.conn.execute(
            "SELECT kind, created_at, summary_json FROM action_batches WHERE id=?", (batch_id,)
        ).fetchone()
        root = json.loads(batch["summary_json"] or "{}").get("root")
        lines = "".join(
            json.dumps(
                {
                    "action_id": m.action_id, "batch_id": batch_id, "batch_kind": batch["kind"],
                    "batch_created": batch["created_at"], "root": root, "op": op, "state": state,
                    "src": m.src, "dst": m.dst, "photo_id": m.photo_id, "unit_id": m.unit_id,
                    "role": m.role, "size": m.size, "mtime_ns": m.mtime_ns, "sha256": m.sha256,
                    "problem": m.problem, "error": (errors or {}).get(m.photo_id),
                    "ts": now_iso(),
                },
                ensure_ascii=False,
            )
            + "\n"
            for m in moves
        )  # fmt: skip
        with self._lock, open(self.paths.actions_log, "a", encoding="utf-8") as f:
            f.write(lines)
            f.flush()
            if durable:
                os.fsync(f.fileno())
