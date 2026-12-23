"""Resolve moves interrupted by a crash, and rebuild history when the database was lost."""

from __future__ import annotations

import json
import logging
from typing import Any

from photoclean.actions import safe_fs
from photoclean.actions.ledger import Ledger, Move
from photoclean.db.db import now_iso
from photoclean.db.repo import nfc
from photoclean.scanner.discovery import root_reachable

log = logging.getLogger(__name__)


def reconcile(ledger: Ledger, skip_batches: frozenset[int] = frozenset()) -> int:
    """Check where each pending action's file really is. Returns how many were resolved.

    Actions on a drive that is not connected stay pending until it is back.
    """
    db = ledger.db
    units: dict[tuple[int, str, int], list[Move]] = {}
    roots: dict[int, str] = {}
    for r in db.conn.execute(
        "SELECT a.*, p.unit_id, p.role, p.problem, b.summary_json FROM actions a "
        "JOIN photos p ON p.id=a.photo_id JOIN action_batches b ON b.id=a.batch_id "
        "WHERE a.state='pending' ORDER BY a.id"
    ).fetchall():
        if r["batch_id"] in skip_batches:
            continue
        roots[r["batch_id"]] = json.loads(r["summary_json"] or "{}").get("root", "")
        move = Move(
            r["photo_id"], r["src_path"], r["dst_path"], r["size_bytes"], r["mtime_ns"],
            r["sha256"], r["role"], r["unit_id"], r["problem"], r["id"],
        )  # fmt: skip
        units.setdefault((r["batch_id"], r["op"], r["unit_id"]), []).append(move)

    resolved = 0
    for (batch_id, op, _), moves in units.items():
        if roots[batch_id] and not root_reachable(roots[batch_id]):
            log.warning("Batch %s waits for %s to be connected", batch_id, roots[batch_id])
            continue
        try:
            _resolve_unit(ledger, batch_id, op, moves)
            resolved += len(moves)
        except OSError as err:
            log.error("Could not reconcile batch %s: %s", batch_id, err)
    for (batch_id,) in db.conn.execute(
        "SELECT id FROM action_batches WHERE status='running'"
    ).fetchall():
        if batch_id not in skip_batches:
            ledger.close_batch(batch_id, interrupted=True)
    for batch_id in {b for b, _, _ in units}:  # batches closed earlier while a drive was away
        ledger.close_batch(batch_id)
    return resolved


def _resolve_unit(ledger: Ledger, batch_id: int, op: str, moves: list[Move]) -> None:
    if op == "trash":
        for m in moves:
            if safe_fs.exists(m.src):
                ledger.finish(batch_id, op, [m], "failed", {m.photo_id: "Interrupted"})
            else:
                ledger.finish(batch_id, op, [m], "done")
        return
    at_source, arrived, lost = [], [], []
    for m in moves:
        dst = m.dst or ""
        if safe_fs.exists(m.src):
            safe_fs.drop_interrupted_copy(m.src, dst)
            at_source.append(m)
        elif safe_fs.exists(dst):
            arrived.append(m)
        else:
            lost.append(m)
    if not at_source and not lost:
        ledger.finish(batch_id, op, arrived, "done")
        return
    # Part of the unit moved: bring it back, so the photo and its companions stay together.
    errors = {m.photo_id: "Interrupted" for m in at_source}
    errors |= {m.photo_id: "Interrupted; the file is at neither place" for m in lost}
    stuck = []
    for m in arrived:
        try:
            safe_fs.move_file(m.dst or "", m.src)
            errors[m.photo_id] = "Interrupted; moved back"
        except OSError as err:
            errors[m.photo_id] = f"Interrupted; could not be moved back: {err.strerror or err}"
            stuck.append(m)
    ledger.finish(batch_id, op, [m for m in moves if m not in stuck], "failed", errors)
    if stuck:
        ledger.finish(batch_id, op, stuck, "done", errors)


# ------------------------------------------------------------------- rebuild from actions.jsonl
def import_log(ledger: Ledger) -> int:
    """After the database was lost: bring back every file that is still in quarantine, so History
    can restore it. Returns the number of files found."""
    latest: dict[str, dict[str, Any]] = {}  # current location -> last entry about it
    try:
        lines = ledger.paths.actions_log.read_text("utf-8", errors="replace").splitlines()
    except OSError:
        return 0
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue  # a half-written last line
        if entry.get("op") == "quarantine" and entry.get("dst") and entry["state"] in (
            "done", "pending",
        ):  # fmt: skip
            latest[entry["dst"]] = entry
        elif entry.get("op") in ("restore", "trash") and entry["state"] == "done":
            latest.pop(entry["src"], None)
    found = {d: e for d, e in latest.items() if safe_fs.exists(d) and not safe_fs.exists(e["src"])}
    db = ledger.db
    imported = 0
    batches: dict[int, int] = {}
    units: dict[tuple[int, int], int] = {}
    with db.write(durable=True) as c:
        known = {r[0] for r in c.execute("SELECT path FROM photos WHERE status='quarantined'")}
        for dst, e in found.items():
            if dst in known:
                continue
            root = e["root"]
            c.execute("INSERT OR IGNORE INTO roots(path, added_at) VALUES(?,?)", (root, now_iso()))
            root_id = c.execute("SELECT id FROM roots WHERE path=?", (root,)).fetchone()[0]
            old_batch = e["batch_id"]
            if old_batch not in batches:
                batches[old_batch] = _import_batch(c, e, root_id)
            unit_key = (old_batch, e["unit_id"])
            if unit_key not in units:
                units[unit_key] = c.execute("INSERT INTO units DEFAULT VALUES").lastrowid or 0
            unit_id = units[unit_key]
            c.execute("DELETE FROM photos WHERE path=? AND id NOT IN (SELECT photo_id FROM actions)"
                      " AND status='missing'", (dst,))  # fmt: skip
            # A restored backup may still list the photo at its old place.
            old = c.execute("SELECT id, unit_id FROM photos WHERE path=?", (e["src"],)).fetchone()
            if old:
                photo_id = old["id"]
                c.execute(
                    "UPDATE photos SET path=?, path_nfc=?, status='quarantined' WHERE id=?",
                    (dst, nfc(dst), photo_id),
                )
            else:
                photo_id = c.execute(
                    "INSERT INTO photos(root_id, path, path_nfc, unit_id, role, size_bytes, "
                    "mtime_ns, sha256, problem, analyzer_versions, status, updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,'{}','quarantined',?)",
                    (root_id, dst, nfc(dst), unit_id, e["role"], e["size"], e["mtime_ns"],
                     e["sha256"], e.get("problem"), now_iso()),
                ).lastrowid  # fmt: skip
                if e["role"] == "primary":
                    c.execute("UPDATE units SET primary_photo_id=? WHERE id=?", (photo_id, unit_id))
            c.execute(
                "INSERT INTO actions(batch_id, photo_id, op, src_path, dst_path, size_bytes, "
                "mtime_ns, sha256, state, ts) VALUES(?,?,'quarantine',?,?,?,?,?,'done',?)",
                (batches[old_batch], photo_id, e["src"], dst, e["size"], e["mtime_ns"],
                 e["sha256"], e["ts"]),
            )  # fmt: skip
            imported += 1
    for batch_id in batches.values():
        ledger.close_batch(batch_id, recovered=True)
    if imported:
        log.warning("Recovered %d quarantined files from %s", imported, ledger.paths.actions_log)
    return imported


def _import_batch(c: Any, entry: dict[str, Any], root_id: int) -> int:
    same = c.execute(
        "SELECT id FROM action_batches WHERE id=? AND created_at=?",
        (entry["batch_id"], entry["batch_created"]),
    ).fetchone()
    if same:
        return int(same[0])
    taken = c.execute("SELECT 1 FROM action_batches WHERE id=?", (entry["batch_id"],)).fetchone()
    summary = json.dumps({"root_id": root_id, "root": entry["root"]}, ensure_ascii=False)
    return int(
        c.execute(
            "INSERT INTO action_batches(id, kind, status, created_at, summary_json) "
            "VALUES(?, 'quarantine', 'running', ?, ?)",
            (None if taken else entry["batch_id"], entry["batch_created"], summary),
        ).lastrowid
    )
