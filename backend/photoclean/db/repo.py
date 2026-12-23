"""Every query the app makes, apart from the scan's own indexing and the action log."""

from __future__ import annotations

import json
import os
import sqlite3
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np

from photoclean.analyzers.screenshot import is_screenshot
from photoclean.config import (
    BLUR_PERCENTILE,
    MISSING_PURGE_DAYS,
    ScanOptions,
    Settings,
)
from photoclean.db.db import Database, now_iso
from photoclean.decisions.rules import looks_edited
from photoclean.grouping.features import GroupingResult, UnitFeatures
from photoclean.scanner.skip_rules import NOTABLE

PROBLEM_STATES = ("decode_error", "zero_bytes", "in_use", "unsupported", "no_permission")
QUARANTINABLE_PROBLEMS = ("decode_error", "zero_bytes")
_SQL_VARS = 900


class NotFound(LookupError):
    pass


def nfc(path: str) -> str:
    return unicodedata.normalize("NFC", path)


def status_for(problem: str | None) -> str:
    return "problem" if problem in PROBLEM_STATES else "active"


def chunks(items: Sequence[Any], size: int = _SQL_VARS) -> Iterable[Sequence[Any]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


def marks(items: Sequence[Any]) -> str:
    return ",".join("?" * len(items))


# ------------------------------------------------------------------------- roots, scans
def get_or_add_root(db: Database, path: str) -> int:
    with db.write() as c:
        for row in c.execute("SELECT id, path FROM roots"):
            if nfc(row["path"]) == nfc(path):
                return int(row["id"])
            try:  # same folder under a different spelling (case-insensitive drives)
                if os.path.samefile(row["path"], path):
                    return int(row["id"])
            except OSError:
                continue
        cur = c.execute("INSERT INTO roots(path, added_at) VALUES(?, ?)", (path, now_iso()))
        return int(cur.lastrowid or 0)


def root_path(db: Database, root_id: int) -> str:
    row = db.conn.execute("SELECT path FROM roots WHERE id=?", (root_id,)).fetchone()
    if row is None:
        raise NotFound("Folder not found")
    return str(row["path"])


def create_scan(db: Database, root_id: int, settings: Settings, options: ScanOptions) -> int:
    payload = json.dumps(
        {"settings": settings.model_dump(), "options": options.model_dump()}, ensure_ascii=False
    )
    with db.write() as c:
        cur = c.execute(
            "INSERT INTO scans(root_id, started_at, status, stage, progress, settings_json) "
            "VALUES(?, ?, 'running', 'discover', 0, ?)",
            (root_id, now_iso(), payload),
        )
        return int(cur.lastrowid or 0)


def scan_row(db: Database, scan_id: int) -> sqlite3.Row:
    row: sqlite3.Row | None = db.conn.execute(
        "SELECT s.*, r.path AS root_path FROM scans s JOIN roots r ON r.id=s.root_id WHERE s.id=?",
        (scan_id,),
    ).fetchone()
    if row is None:
        raise NotFound("Scan not found")
    return row


def scan_config(row: sqlite3.Row) -> tuple[Settings, ScanOptions]:
    data = json.loads(row["settings_json"])
    return Settings(**data["settings"]), ScanOptions(**data["options"])


def update_scan(db: Database, scan_id: int, **fields: Any) -> None:
    names = ", ".join(f"{k}=?" for k in fields)
    with db.write() as c:
        c.execute(f"UPDATE scans SET {names} WHERE id=?", (*fields.values(), scan_id))


def roots_overview(db: Database) -> list[dict[str, Any]]:
    out = []
    for r in db.conn.execute("SELECT * FROM roots"):
        scan = db.conn.execute(
            "SELECT id, status, started_at, finished_at FROM scans WHERE root_id=? "
            "ORDER BY id DESC LIMIT 1",
            (r["id"],),
        ).fetchone()
        unreviewed = 0
        if scan:
            unreviewed = sum(
                t["total"] - t["reviewed"] for t in group_totals(db, scan["id"]).values()
            )
        out.append(
            {
                "id": r["id"], "path": r["path"], "reachable": os.path.isdir(r["path"]),
                "last_scan": dict(scan) if scan else None, "unreviewed_groups": unreviewed,
            }
        )  # fmt: skip
    out.sort(key=lambda o: (o["last_scan"] or {}).get("started_at") or "", reverse=True)
    return out


# ------------------------------------------------------------------------- features
_FEATURE_COLUMNS = (
    "p.id, p.unit_id, p.path, p.size_bytes, p.mtime_ns, p.sha256, p.format, p.width, p.height, "
    "p.phash, p.dhash, p.rot_hashes, p.mean_luma, p.gray_std, p.clipped_frac, p.anisotropy, "
    "p.top_colors_frac, p.exposure_time, p.exif_datetime, p.date_source, p.camera_make, "
    "p.camera_model, p.software, p.is_animated, p.embedding, p.sharpness, p.textured_tiles"
)


def load_features(db: Database, scan_id: int, settings: Settings) -> list[UnitFeatures]:
    """Everything stages 7 and 8 need, for units whose photo is still in place."""
    scan = scan_row(db, scan_id)
    root = scan["root_path"]
    inside = root.rstrip(os.sep) + os.sep
    units: list[UnitFeatures] = []
    tiles: list[bytes | None] = []
    cursor = db.conn.execute(
        f"SELECT {_FEATURE_COLUMNS}, p.blur_tiles FROM scan_units su "
        "JOIN units u ON u.id=su.unit_id JOIN photos p ON p.id=u.primary_photo_id "
        "WHERE su.scan_id=? AND p.status='active' ORDER BY p.path",
        (scan_id,),
    )
    for r in cursor:
        (pid, uid, path, size, mtime, sha, fmt, w, h, ph, dh, rot, luma, std, clip, aniso, top,
         expo, taken, source, make, model, software, animated, emb, sharp, textured,
         tile) = r  # fmt: skip
        rel = path[len(inside) :] if path.startswith(inside) else os.path.relpath(path, root)
        u = UnitFeatures(uid, pid, path, rel, size, mtime)
        u.sha256, u.format, u.width, u.height = sha, fmt, w or 0, h or 0
        u.phash = int(ph, 16) if ph else None
        u.dhash = int(dh, 16) if dh else None
        u.turned, u.mean_luma, u.gray_std = rot, luma or 0.0, std
        u.clipped_frac, u.anisotropy, u.top_colors_frac = clip or 0.0, aniso or 0.0, top or 0.0
        u.exposure_time, u.camera_model, u.software = expo, model, software
        u.has_camera, u.is_animated, u.embedding = bool(make or model), bool(animated), emb
        u.sharpness, u.textured_tiles, u.total_bytes = sharp, textured or 0, size
        if source == "exif" and taken:
            u.capture_ts = datetime.fromisoformat(taken).replace(tzinfo=UTC).timestamp()
        name = os.path.basename(path)
        u.is_screenshot = u.width > 0 and is_screenshot(
            name, fmt, u.width, u.height, u.has_camera, u.top_colors_frac,
            settings.screenshot_name_patterns,
        )  # fmt: skip
        u.is_edit = looks_edited(path, software)
        units.append(u)
        tiles.append(tile)
    _score_tiles(units, tiles, settings.blur_flat_tile_std)
    by_id = {u.unit_id: u for u in units}
    for uid, role, size in db.conn.execute(
        "SELECT p.unit_id, p.role, p.size_bytes FROM scan_units su JOIN photos p "
        "ON p.unit_id=su.unit_id WHERE su.scan_id=? AND p.role!='primary' AND p.status='active'",
        (scan_id,),
    ):
        if uid in by_id:
            by_id[uid].companions += 1
            by_id[uid].total_bytes += size
            by_id[uid].has_raw |= role == "raw"
    return units


def _score_tiles(units: list[UnitFeatures], tiles: list[bytes | None], flat_std: float) -> None:
    """Vectorized blur.sharpness(), so a changed flat-tile setting needs no decoding."""
    by_length: dict[int, list[int]] = defaultdict(list)
    for i, t in enumerate(tiles):
        if t:
            by_length[len(t)].append(i)
    for length, rows in by_length.items():
        raw = b"".join(tiles[i] or b"" for i in rows)
        data = np.frombuffer(raw, np.float32).reshape(len(rows), length // 8, 2)
        textured = data[:, :, 0] >= flat_std
        count = textured.sum(axis=1)
        scores = np.sort(np.where(textured, data[:, :, 1].astype(np.float64), np.inf), axis=1)
        position = np.maximum(count - 1, 0) * BLUR_PERCENTILE / 100
        low = np.floor(position).astype(int)
        high = np.minimum(low + 1, np.maximum(count - 1, 0))
        line = np.arange(len(rows))
        a, b = scores[line, low], scores[line, high]
        with np.errstate(invalid="ignore"):
            value = np.where(count > 0, a + (b - a) * (position - low), 0.0)
        for i, sharp, n in zip(rows, value.tolist(), count.tolist(), strict=True):
            units[i].sharpness, units[i].textured_tiles = sharp, n


# ------------------------------------------------------------------------- saving groups
def result_counts(result: GroupingResult, units: list[UnitFeatures]) -> dict[str, Any]:
    size = {u.unit_id: u.total_bytes for u in units}
    counts: dict[str, Any] = {"photos": len(units)}
    for kind in ("exact", "near", "similar"):
        groups = [g for g in result.groups if g.kind == kind]
        counts[f"{kind}_groups"] = len(groups)
        counts[f"{kind}_extra"] = sum(len(g.members) - 1 for g in groups)
        counts[f"{kind}_bytes"] = sum(
            size[m.unit_id] for g in groups for m in g.members if m.unit_id != g.keeper
        )
    for category in ("hard", "borderline", "blank"):
        items = [s for s in result.standalone if s.category == category]
        counts[category] = len(items)
        counts[f"{category}_bytes"] = sum(size[s.unit_id] for s in items)
    return counts


def save_result(
    db: Database, scan_id: int, result: GroupingResult, units: list[UnitFeatures],
    carry_from: int | None,
) -> int:  # fmt: skip
    """Replace this scan's groups. Returns how many earlier decisions had to be reset."""
    size = {u.unit_id: u.total_bytes for u in units}
    ordered = sorted(
        result.groups,
        key=lambda g: -sum(size[m.unit_id] for m in g.members if m.unit_id != g.keeper),
    )
    with db.write() as c:
        previous = _Previous(c, carry_from) if carry_from is not None else None
        _delete_groups(c, scan_id)
        if carry_from is not None and carry_from != scan_id:
            _delete_groups(c, carry_from)
        next_id = c.execute("SELECT coalesce(max(id), 0) FROM groups").fetchone()[0]
        group_rows, member_rows = [], []
        for g in ordered:
            next_id += 1
            ids = {m.unit_id for m in g.members}
            kept, reviewed = previous.for_group(g.kind, ids) if previous else ({}, False)
            group_rows.append((next_id, scan_id, g.kind, g.keeper, int(reviewed)))
            member_rows += [
                (next_id, m.unit_id, m.quality, json.dumps(m.score) if m.score else None,
                 m.suggestion, kept.get(m.unit_id))
                for m in g.members
            ]  # fmt: skip
        c.executemany(
            "INSERT INTO groups(id, scan_id, kind, suggested_keep_unit, reviewed) "
            "VALUES(?,?,?,?,?)",
            group_rows,
        )
        c.executemany(
            "INSERT INTO group_members(group_id, unit_id, quality, score_json, suggestion, "
            "decision) VALUES(?,?,?,?,?,?)",
            member_rows,
        )
        alone = previous.standalone if previous else {}
        listed = {s.unit_id for s in result.standalone}
        c.executemany(
            "INSERT INTO standalone_items(scan_id, unit_id, category, suggestion, decision) "
            "VALUES(?,?,?,?,?)",
            [
                (scan_id, s.unit_id, s.category, s.suggestion, alone.get(s.unit_id))
                for s in result.standalone
            ],
        )
        if previous:
            previous.used_standalone = sum(1 for u in alone if u in listed)
        c.execute(
            "INSERT OR IGNORE INTO standalone_items(scan_id, unit_id, category, suggestion) "
            "SELECT su.scan_id, su.unit_id, 'problem', 'none' FROM scan_units su "
            "JOIN units u ON u.id=su.unit_id JOIN photos p ON p.id=u.primary_photo_id "
            f"WHERE su.scan_id=? AND p.status='problem' AND p.problem IN "
            f"({marks(QUARANTINABLE_PROBLEMS)})",
            (scan_id, *QUARANTINABLE_PROBLEMS),
        )
        if previous:
            c.executemany(
                "UPDATE standalone_items SET decision=? WHERE scan_id=? AND unit_id=? "
                "AND category='problem'",
                [(d, scan_id, u) for u, d in previous.problems.items()],
            )
        _save_classes(c, result, units)
        return previous.reset_count() if previous else 0


def _delete_groups(c: sqlite3.Connection, scan_id: int) -> None:
    c.execute(
        "DELETE FROM group_members WHERE group_id IN (SELECT id FROM groups WHERE scan_id=?)",
        (scan_id,),
    )
    c.execute("DELETE FROM groups WHERE scan_id=?", (scan_id,))
    c.execute("DELETE FROM standalone_items WHERE scan_id=?", (scan_id,))


def _save_classes(c: sqlite3.Connection, result: GroupingResult, units: list[UnitFeatures]) -> None:
    c.execute("CREATE TEMP TABLE IF NOT EXISTS classes"
              "(id INTEGER PRIMARY KEY, a, b, c, d, e, f)")  # fmt: skip
    c.execute("DELETE FROM classes")
    c.executemany(
        "INSERT INTO classes VALUES(?,?,?,?,?,?,?)",
        [
            (u.photo_id, *result.blur.get(u.unit_id, (None, None)), int(u.is_screenshot),
             int(u.is_edit), u.sharpness, u.textured_tiles)
            for u in units
        ],
    )  # fmt: skip
    c.execute(
        "UPDATE photos SET blur_class=k.a, blur_exempt_reason=k.b, is_screenshot=k.c, is_edit=k.d, "
        "sharpness=k.e, textured_tiles=k.f FROM classes k WHERE photos.id=k.id AND "
        "(blur_class IS NOT k.a OR blur_exempt_reason IS NOT k.b OR is_screenshot IS NOT k.c "
        "OR is_edit IS NOT k.d OR sharpness IS NOT k.e OR textured_tiles IS NOT k.f)"
    )
    c.execute("DELETE FROM classes")
    for part in chunks([u.unit_id for u in units]):
        c.execute(
            f"UPDATE units SET edit_of_unit_id=NULL WHERE edit_of_unit_id IS NOT NULL "
            f"AND id IN ({marks(part)})",
            tuple(part),
        )
    c.executemany(
        "UPDATE units SET edit_of_unit_id=? WHERE id=?",
        [(original, edited) for edited, original in result.edit_of.items()],
    )


class _Previous:
    """Decisions made before a regroup or rescan, and which of them still make sense.

    A keep survives if any photo it was grouped with is still in the group. A delete survives
    only if one of the photos that was being kept (or left undecided) is still there too.
    """

    def __init__(self, c: sqlite3.Connection, scan_id: int) -> None:
        self.groups: dict[int, tuple[str, bool, dict[int, str | None]]] = {}
        self.by_unit: dict[tuple[str, int], int] = {}
        for gid, kind, reviewed, unit, decision in c.execute(
            "SELECT g.id, g.kind, g.reviewed, m.unit_id, m.decision FROM groups g "
            "JOIN group_members m ON m.group_id=g.id WHERE g.scan_id=?",
            (scan_id,),
        ):
            self.groups.setdefault(gid, (kind, bool(reviewed), {}))[2][unit] = decision
            self.by_unit[(kind, unit)] = gid
        self.standalone: dict[int, str] = {}
        self.problems: dict[int, str] = {}
        for unit, category, decision in c.execute(
            "SELECT unit_id, category, decision FROM standalone_items "
            "WHERE scan_id=? AND decision IS NOT NULL",
            (scan_id,),
        ):
            (self.problems if category == "problem" else self.standalone)[unit] = decision
        active = {
            r[0]
            for r in c.execute(
                "SELECT su.unit_id FROM scan_units su JOIN units u ON u.id=su.unit_id "
                "JOIN photos p ON p.id=u.primary_photo_id WHERE su.scan_id=? "
                "AND p.status='active'",
                (scan_id,),
            )
        }
        self.decided = sum(
            1
            for _, _, members in self.groups.values()
            for unit, d in members.items()
            if d and unit in active
        ) + sum(1 for u in self.standalone if u in active)
        self.used = 0
        self.used_standalone = 0

    def for_group(self, kind: str, ids: set[int]) -> tuple[dict[int, str], bool]:
        kept: dict[int, str] = {}
        reviewed = False
        for gid in {self.by_unit[(kind, u)] for u in ids if (kind, u) in self.by_unit}:
            _, was_reviewed, old = self.groups[gid]
            still = old.keys() & ids
            if len(still) < 2:
                continue
            whole = old.keys() == ids
            survivors = any(old[u] != "delete" for u in still)
            for u in still:
                decision = old[u]
                if decision == "keep" or (decision == "delete" and (survivors or whole)):
                    kept[u] = decision
            reviewed = reviewed or (was_reviewed and whole)
        self.used += len(kept)
        return kept, reviewed

    def reset_count(self) -> int:
        return max(0, self.decided - self.used - self.used_standalone)


# ------------------------------------------------------------------------- reading results
_LIVE_GROUPS = (
    "SELECT g.id, g.kind, g.reviewed, g.suggested_keep_unit, count(*) AS n FROM groups g "
    "JOIN group_members m ON m.group_id=g.id JOIN units u ON u.id=m.unit_id "
    "JOIN photos p ON p.id=u.primary_photo_id "
    "WHERE g.scan_id=? AND p.status='active' GROUP BY g.id HAVING n > 1"
)


def group_totals(db: Database, scan_id: int) -> dict[str, dict[str, int]]:
    out = {k: {"total": 0, "reviewed": 0} for k in ("exact", "near", "similar")}
    for kind, total, reviewed in db.conn.execute(
        f"SELECT kind, count(*), coalesce(sum(reviewed), 0) FROM ({_LIVE_GROUPS}) GROUP BY kind",
        (scan_id,),
    ):
        out[kind] = {"total": total, "reviewed": reviewed}
    return out


def photo_json(r: sqlite3.Row, root: str | None = None) -> dict[str, Any]:
    path = r["path"]
    folder = os.path.dirname(path)
    inside = root is not None and (path == root or path.startswith(root.rstrip(os.sep) + os.sep))
    return {
        "id": r["id"], "unit_id": r["unit_id"], "name": os.path.basename(path), "path": path,
        "folder": os.path.relpath(folder, root) if inside and root else folder,
        "size": r["size_bytes"], "format": r["format"], "width": r["width"], "height": r["height"],
        "taken": r["exif_datetime"]
        or datetime.fromtimestamp(r["mtime_ns"] / 1e9, UTC).isoformat(timespec="seconds"),
        "date_source": r["date_source"] or "mtime",
        "camera": " ".join(x for x in (r["camera_make"], r["camera_model"]) if x) or None,
        "sharpness": r["sharpness"], "blur_class": r["blur_class"],
        "blur_exempt_reason": r["blur_exempt_reason"], "is_screenshot": bool(r["is_screenshot"]),
        "is_animated": bool(r["is_animated"]), "is_edit": bool(r["is_edit"]),
        "status": r["status"], "problem": r["problem"], "problem_detail": r["problem_detail"],
        "version": f"{r['mtime_ns']}-{r['size_bytes']}",
    }  # fmt: skip


def companions_for(db: Database, unit_ids: Sequence[int]) -> dict[int, list[dict[str, Any]]]:
    out: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for part in chunks(unit_ids):
        for r in db.conn.execute(
            f"SELECT unit_id, role, path, size_bytes FROM photos WHERE unit_id IN ({marks(part)}) "
            "AND role!='primary' AND status NOT IN ('missing', 'trashed') ORDER BY path",
            tuple(part),
        ):
            out[r["unit_id"]].append(
                {"role": r["role"], "name": os.path.basename(r["path"]), "size": r["size_bytes"]}
            )
    return out


def groups_json(db: Database, rows: Sequence[sqlite3.Row], root: str) -> list[dict[str, Any]]:
    members: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for part in chunks([r["id"] for r in rows]):
        for m in db.conn.execute(
            "SELECT m.group_id, m.quality, m.score_json, m.suggestion, m.decision, "
            "u.edit_of_unit_id, p.* FROM group_members m JOIN units u ON u.id=m.unit_id "
            f"JOIN photos p ON p.id=u.primary_photo_id WHERE m.group_id IN ({marks(part)}) "
            "AND p.status='active' ORDER BY m.rowid",
            tuple(part),
        ):
            members[m["group_id"]].append(m)
    extras = companions_for(db, [m["unit_id"] for ms in members.values() for m in ms])
    return [
        {
            "id": g["id"], "kind": g["kind"], "reviewed": bool(g["reviewed"]),
            "keeper": g["suggested_keep_unit"],
            "members": [
                {
                    "unit_id": m["unit_id"], "quality": m["quality"],
                    "score": json.loads(m["score_json"]) if m["score_json"] else None,
                    "suggestion": m["suggestion"], "decision": m["decision"],
                    "edit_of": m["edit_of_unit_id"], "companions": extras.get(m["unit_id"], []),
                    "photo": photo_json(m, root),
                }
                for m in members[g["id"]]
            ],
        }
        for g in rows
    ]  # fmt: skip


def list_groups(
    db: Database, scan_id: int, kind: str, reviewed: bool | None, offset: int, limit: int
) -> dict[str, Any]:
    root = scan_row(db, scan_id)["root_path"]
    rows = [r for r in db.conn.execute(_LIVE_GROUPS, (scan_id,)) if r["kind"] == kind]
    first_open = next((i for i, r in enumerate(rows) if not r["reviewed"]), None)
    done = sum(r["reviewed"] for r in rows)
    wanted = [r for r in rows if reviewed is None or bool(r["reviewed"]) == reviewed]
    page = wanted[offset : offset + limit]
    return {
        "total": len(wanted), "reviewed": done, "offset": offset,
        "first_unreviewed": first_open, "groups": groups_json(db, page, root),
    }  # fmt: skip


def get_group(db: Database, group_id: int) -> dict[str, Any]:
    g = db.conn.execute(
        "SELECT g.*, r.path AS root_path FROM groups g JOIN scans s ON s.id=g.scan_id "
        "JOIN roots r ON r.id=s.root_id WHERE g.id=?",
        (group_id,),
    ).fetchone()
    if g is None:
        raise NotFound("This group no longer exists. The folder may have been scanned again.")
    return groups_json(db, [g], g["root_path"])[0]


def list_standalone(
    db: Database, scan_id: int, category: str | None, max_sharpness: float | None, offset: int,
    limit: int,
) -> dict[str, Any]:  # fmt: skip
    root = scan_row(db, scan_id)["root_path"]
    where = "s.scan_id=? AND p.status IN ('active','problem')"
    args: list[Any] = [scan_id]
    if category:
        where += " AND s.category=?"
        args.append(category)
    else:
        where += " AND s.category!='problem'"
    if max_sharpness is not None:
        where += " AND p.sharpness<?"
        args.append(max_sharpness)
    source = (
        "FROM standalone_items s JOIN units u ON u.id=s.unit_id "
        f"JOIN photos p ON p.id=u.primary_photo_id WHERE {where}"
    )
    total, decided = db.conn.execute(
        f"SELECT count(*), count(s.decision) {source}", args
    ).fetchone()
    rows = db.conn.execute(
        f"SELECT s.category, s.suggestion, s.decision, p.* {source} "
        "ORDER BY p.sharpness, p.id LIMIT ? OFFSET ?",
        (*args, limit, offset),
    ).fetchall()
    extras = companions_for(db, [r["unit_id"] for r in rows])
    items = [
        {
            "unit_id": r["unit_id"], "category": r["category"], "suggestion": r["suggestion"],
            "decision": r["decision"], "companions": extras.get(r["unit_id"], []),
            "photo": photo_json(r, root),
        }
        for r in rows
    ]  # fmt: skip
    return {"total": total, "reviewed": decided, "offset": offset, "items": items}


def list_problems(db: Database, scan_id: int) -> dict[str, Any]:
    root = scan_row(db, scan_id)["root_path"]
    files = []
    for r in db.conn.execute(
        "SELECT p.*, s.decision FROM scan_units su JOIN units u ON u.id=su.unit_id "
        "JOIN photos p ON p.id=u.primary_photo_id LEFT JOIN standalone_items s "
        "ON s.scan_id=su.scan_id AND s.unit_id=su.unit_id AND s.category='problem' "
        "WHERE su.scan_id=? AND p.problem IS NOT NULL AND p.status IN ('active','problem') "
        "ORDER BY p.problem, p.path",
        (scan_id,),
    ):
        files.append(
            {
                "unit_id": r["unit_id"], "photo_id": r["id"], "path": r["path"],
                "reason": r["problem"], "detail": r["problem_detail"], "decision": r["decision"],
                "can_quarantine": r["problem"] in QUARANTINABLE_PROBLEMS,
                "photo": photo_json(r, root),
            }
        )  # fmt: skip
    skips = [
        dict(r)
        for r in db.conn.execute(
            f"SELECT id, path, reason, detail FROM scan_skips WHERE scan_id=? "
            f"AND reason IN ({marks(NOTABLE)}) ORDER BY reason, path",
            (scan_id, *NOTABLE),
        )
    ]
    return {"files": files, "skipped": skips, "skip_counts": skip_counts(db, scan_id)}


def skip_counts(db: Database, scan_id: int) -> dict[str, int]:
    return dict(
        db.conn.execute(
            "SELECT reason, count(*) FROM scan_skips WHERE scan_id=? GROUP BY reason", (scan_id,)
        ).fetchall()
    )


def unit_sizes(db: Database, unit_ids: Iterable[int]) -> dict[int, tuple[int, int]]:
    """unit -> (files, bytes) still in place."""
    out: dict[int, tuple[int, int]] = {}
    for part in chunks(sorted(set(unit_ids))):
        for unit, n, size in db.conn.execute(
            "SELECT unit_id, count(*), sum(size_bytes) FROM photos "
            f"WHERE unit_id IN ({marks(part)}) AND status IN ('active','problem') GROUP BY unit_id",
            tuple(part),
        ):
            out[unit] = (n, size)
    return out


def summary(db: Database, scan_id: int) -> dict[str, Any]:
    scan = scan_row(db, scan_id)
    counts = json.loads(scan["counts_json"] or "{}")
    totals = group_totals(db, scan_id)
    live = [r for r in db.conn.execute(_LIVE_GROUPS, (scan_id,))]
    by_kind: dict[str, set[int]] = {"exact": set(), "near": set(), "similar": set()}
    kind_of = {r["id"]: r["kind"] for r in live}
    for gid, unit, suggestion, keeper in db.conn.execute(
        "SELECT m.group_id, m.unit_id, m.suggestion, g.suggested_keep_unit FROM group_members m "
        "JOIN groups g ON g.id=m.group_id WHERE g.scan_id=?",
        (scan_id,),
    ):
        if (
            gid in kind_of
            and unit != keeper
            and (kind_of[gid] != "exact" or suggestion == "delete")
        ):
            by_kind[kind_of[gid]].add(unit)
    cards: dict[str, Any] = {}
    for kind, ids in by_kind.items():
        sizes = unit_sizes(db, ids)
        cards[kind] = {
            "groups": totals[kind]["total"], "reviewed": totals[kind]["reviewed"],
            "extra": len(sizes), "bytes": sum(b for _, b in sizes.values()),
        }  # fmt: skip
    for category in ("hard", "borderline", "blank"):
        sizes = unit_sizes(
            db,
            [
                r[0]
                for r in db.conn.execute(
                    "SELECT unit_id FROM standalone_items WHERE scan_id=? AND category=?",
                    (scan_id, category),
                )
            ],
        )
        cards[category] = {"count": len(sizes), "bytes": sum(b for _, b in sizes.values())}
    problems = dict(
        db.conn.execute(
            "SELECT p.problem, count(*) FROM scan_units su JOIN units u ON u.id=su.unit_id "
            "JOIN photos p ON p.id=u.primary_photo_id WHERE su.scan_id=? AND p.problem IS NOT NULL "
            "AND p.status IN ('active','problem') GROUP BY p.problem",
            (scan_id,),
        ).fetchall()
    )
    photos = db.conn.execute(
        "SELECT count(*) FROM scan_units su JOIN units u ON u.id=su.unit_id "
        "JOIN photos p ON p.id=u.primary_photo_id "
        "WHERE su.scan_id=? AND p.status IN ('active','problem')",
        (scan_id,),
    ).fetchone()[0]
    return {
        "scan_id": scan_id, "root": scan["root_path"], "status": scan["status"], "photos": photos,
        "finished_at": scan["finished_at"], "cards": cards, "problems": problems,
        "skipped": skip_counts(db, scan_id), "banners": counts.get("banners", []),
        "auto_batch": counts.get("auto_batch"),
    }  # fmt: skip


# ------------------------------------------------------------------------- decisions
def _scan_open(c: sqlite3.Connection, group_id: int) -> sqlite3.Row:
    row: sqlite3.Row | None = c.execute("SELECT * FROM groups WHERE id=?", (group_id,)).fetchone()
    if row is None:
        raise NotFound("This group no longer exists. The folder may have been scanned again.")
    return row


def set_group_decisions(
    db: Database, group_id: int, decisions: dict[int, str | None], propagate: bool,
    reviewed: bool | None = None,
) -> list[dict[str, Any]]:  # fmt: skip
    """Save decisions. Returns the earlier values of everything changed, for undo.

    With `propagate`, keeping a photo also lifts a delete the same photo got in another group.
    """
    undo: list[dict[str, Any]] = []
    with db.write() as c:
        group = _scan_open(c, group_id)
        before = dict(
            c.execute(
                "SELECT unit_id, decision FROM group_members WHERE group_id=?", (group_id,)
            ).fetchall()
        )
        unknown = set(decisions) - set(before)
        if unknown:
            raise NotFound(f"Photos {sorted(unknown)} are not in this group")
        undo.append(
            {
                "group_id": group_id,
                "decisions": {u: before[u] for u in decisions},
                "reviewed": bool(group["reviewed"]),
            }
        )
        c.executemany(
            "UPDATE group_members SET decision=? WHERE group_id=? AND unit_id=?",
            [(d, group_id, u) for u, d in decisions.items()],
        )
        if reviewed is not None:
            c.execute("UPDATE groups SET reviewed=? WHERE id=?", (int(reviewed), group_id))
        if propagate:
            for unit in (u for u, d in decisions.items() if d == "keep"):
                for (other,) in c.execute(
                    "SELECT g.id FROM group_members m JOIN groups g ON g.id=m.group_id "
                    "WHERE m.unit_id=? AND g.scan_id=? AND g.id!=? AND m.decision='delete'",
                    (unit, group["scan_id"], group_id),
                ).fetchall():
                    c.execute(
                        "UPDATE group_members SET decision='keep' WHERE group_id=? AND unit_id=?",
                        (other, unit),
                    )
                    undo.append({"group_id": other, "decisions": {unit: "delete"}})
        if group["kind"] == "exact":
            _follow_keeper(c, group)
    return undo


def _follow_keeper(c: sqlite3.Connection, group: sqlite3.Row) -> None:
    """When the user keeps a different identical copy, that copy takes the old keeper's place in
    the near-duplicate and similar groups."""
    old = group["suggested_keep_unit"]
    state = {
        r["unit_id"]: r["decision"] or r["suggestion"]
        for r in c.execute("SELECT * FROM group_members WHERE group_id=?", (group["id"],))
    }
    if state.get(old) != "delete":
        return
    new = next((u for u, s in sorted(state.items()) if s == "keep"), None)
    if new is None:
        return
    c.execute("UPDATE groups SET suggested_keep_unit=? WHERE id=?", (new, group["id"]))
    others = c.execute(
        "SELECT g.id, g.suggested_keep_unit FROM group_members m JOIN groups g ON g.id=m.group_id "
        "WHERE m.unit_id=? AND g.scan_id=? AND g.id!=?",
        (old, group["scan_id"], group["id"]),
    ).fetchall()
    for gid, keeper in others:
        c.execute(
            "UPDATE OR IGNORE group_members SET unit_id=? WHERE group_id=? AND unit_id=?",
            (new, gid, old),
        )
        if keeper == old:
            c.execute("UPDATE groups SET suggested_keep_unit=? WHERE id=?", (new, gid))


def accept_group(db: Database, group_id: int) -> list[dict[str, Any]]:
    """Turn suggestions into decisions where the user has not decided, and mark reviewed."""
    with db.write() as c:
        _scan_open(c, group_id)
        open_members = {
            r["unit_id"]: r["suggestion"]
            for r in c.execute(
                "SELECT unit_id, suggestion FROM group_members WHERE group_id=? "
                "AND decision IS NULL AND suggestion IN ('keep','delete')",
                (group_id,),
            )
        }
        return set_group_decisions(db, group_id, open_members, propagate=False, reviewed=True)


def keep_best_everywhere(
    db: Database, scan_id: int, kind: str, include_reviewed: bool, dry_run: bool
) -> dict[str, Any]:
    """Keep the best photo and mark the others for deletion in every group of one kind, and mark
    those groups reviewed. Groups already reviewed are left alone unless `include_reviewed`.
    Returns the counts and, unless `dry_run`, the earlier state of every changed group for undo."""
    with db.write() as c:
        if c.execute("SELECT 1 FROM scans WHERE id=?", (scan_id,)).fetchone() is None:
            raise NotFound("This scan no longer exists.")
        rows = c.execute(
            "SELECT g.id, g.reviewed, g.suggested_keep_unit AS keeper, m.unit_id, m.decision "
            "FROM groups g JOIN group_members m ON m.group_id=g.id "
            "WHERE g.scan_id=? AND g.kind=? AND (? OR g.reviewed=0) ORDER BY g.id, m.rowid",
            (scan_id, kind, int(include_reviewed)),
        ).fetchall()
        groups: dict[int, list[sqlite3.Row]] = {}
        for r in rows:
            groups.setdefault(r["id"], []).append(r)
        undo: list[dict[str, Any]] = []
        updates: list[tuple[str, int, int]] = []
        deletes = 0
        for gid, members in groups.items():
            keeper = members[0]["keeper"]
            if not any(m["unit_id"] == keeper for m in members):
                continue  # never leave a group without a photo to keep
            undo.append(
                {
                    "group_id": gid,
                    "decisions": {m["unit_id"]: m["decision"] for m in members},
                    "reviewed": bool(members[0]["reviewed"]),
                }
            )
            for m in members:
                decision = "keep" if m["unit_id"] == keeper else "delete"
                deletes += decision == "delete"
                updates.append((decision, gid, m["unit_id"]))
        counts = {"groups": len(undo), "photos_to_delete": deletes}
        if dry_run:
            return {**counts, "undo": []}
        c.executemany("UPDATE group_members SET decision=? WHERE group_id=? AND unit_id=?", updates)
        c.executemany("UPDATE groups SET reviewed=1 WHERE id=?", [(s["group_id"],) for s in undo])
    return {**counts, "undo": undo}


def restore_group_decisions(db: Database, scan_id: int, steps: list[dict[str, Any]]) -> None:
    """Put back the state keep_best_everywhere() returned. Groups no longer there are skipped."""
    with db.write() as c:
        known = {gid for (gid,) in c.execute("SELECT id FROM groups WHERE scan_id=?", (scan_id,))}
        for step in steps:
            gid = int(step["group_id"])
            if gid not in known:
                continue
            c.executemany(
                "UPDATE group_members SET decision=? WHERE group_id=? AND unit_id=?",
                [(d, gid, int(u)) for u, d in step["decisions"].items()],
            )
            if step.get("reviewed") is not None:
                c.execute("UPDATE groups SET reviewed=? WHERE id=?", (int(step["reviewed"]), gid))


def set_standalone_decisions(
    db: Database, scan_id: int, decisions: dict[int, str | None]
) -> dict[int, str | None]:
    with db.write() as c:
        before: dict[int, str | None] = {}
        for part in chunks(list(decisions)):
            before.update(
                c.execute(
                    "SELECT unit_id, decision FROM standalone_items "
                    f"WHERE scan_id=? AND unit_id IN ({marks(part)})",
                    (scan_id, *part),
                ).fetchall()
            )
        unknown = set(decisions) - set(before)
        if unknown:
            raise NotFound("Some of these photos are no longer in the list. Please reload.")
        c.executemany(
            "UPDATE standalone_items SET decision=? WHERE scan_id=? AND unit_id=?",
            [(d, scan_id, u) for u, d in decisions.items()],
        )
    return before


# ------------------------------------------------------------------------- what Apply would do
def plan_apply(db: Database, scan_id: int, scope: str) -> dict[str, Any]:
    """Units to quarantine, by category, and the groups that would lose every photo.

    scope "automatic": exact copies and hard-blurry photos, minus anything the user keeps.
    scope "decisions": only what the user has decided to delete.
    """
    groups: dict[int, dict[str, Any]] = {}
    for r in db.conn.execute(
        "SELECT g.id, g.kind, m.unit_id, m.suggestion, m.decision, p.path FROM groups g "
        "JOIN group_members m ON m.group_id=g.id JOIN units u ON u.id=m.unit_id "
        "JOIN photos p ON p.id=u.primary_photo_id WHERE g.scan_id=? AND p.status='active' "
        "ORDER BY m.rowid",
        (scan_id,),
    ):
        g = groups.setdefault(r["id"], {"kind": r["kind"], "members": []})
        g["members"].append(r)

    delete: dict[int, str] = {}  # unit -> category
    keep_anywhere = {
        m["unit_id"] for g in groups.values() for m in g["members"] if m["decision"] == "keep"
    }
    for g in groups.values():
        if len(g["members"]) < 2:
            continue
        for m in g["members"]:
            wanted = m["decision"]
            if scope == "automatic":
                if g["kind"] != "exact":
                    continue
                wanted = wanted or m["suggestion"]
                if wanted == "delete" and m["decision"] is None and m["unit_id"] in keep_anywhere:
                    continue
            if wanted == "delete":
                delete.setdefault(m["unit_id"], g["kind"])
    for r in db.conn.execute(
        "SELECT s.unit_id, s.category, s.suggestion, s.decision FROM standalone_items s "
        "JOIN units u ON u.id=s.unit_id JOIN photos p ON p.id=u.primary_photo_id "
        "WHERE s.scan_id=? AND p.status IN ('active','problem')",
        (scan_id,),
    ):
        wanted = r["decision"]
        if scope == "automatic":
            if r["category"] != "hard":
                continue
            wanted = wanted or r["suggestion"]
        if wanted == "delete":
            delete.setdefault(r["unit_id"], r["category"])

    emptied = {
        gid
        for gid, g in groups.items()
        if len(g["members"]) > 1 and all(m["unit_id"] in delete for m in g["members"])
    }
    # Identical copies may all go when the near-duplicate or similar group they belong to keeps
    # another photo: the picture itself is still kept.
    saved_by_outer = set()
    for gid in emptied:
        if groups[gid]["kind"] != "exact":
            continue
        ids = {m["unit_id"] for m in groups[gid]["members"]}
        if any(
            g["kind"] != "exact" and oid not in emptied and len(g["members"]) > 1
            and any(m["unit_id"] in ids for m in g["members"])
            for oid, g in groups.items()
        ):  # fmt: skip
            saved_by_outer.add(gid)
    emptied -= saved_by_outer
    sizes = unit_sizes(db, delete)
    categories: dict[str, dict[str, int]] = {}
    for unit, category in delete.items():
        files, size = sizes.get(unit, (0, 0))
        c = categories.setdefault(category, {"photos": 0, "files": 0, "bytes": 0})
        c["photos"] += 1
        c["files"] += files
        c["bytes"] += size
    return {
        "units": sorted(delete), "categories": categories,
        "files": sum(c["files"] for c in categories.values()),
        "bytes": sum(c["bytes"] for c in categories.values()),
        "all_delete_groups": [
            {"id": gid, "kind": groups[gid]["kind"],
             "paths": [m["path"] for m in groups[gid]["members"]],
             "units": [m["unit_id"] for m in groups[gid]["members"]]}
            for gid in sorted(emptied)
        ],
    }  # fmt: skip


def marked_for_deletion(db: Database, scan_id: int) -> dict[str, int]:
    """For the footer: what "Apply" would move right now."""
    units = {
        r[0]
        for r in db.conn.execute(
            "SELECT m.unit_id FROM groups g JOIN group_members m ON m.group_id=g.id "
            "WHERE g.scan_id=? AND m.decision='delete' UNION "
            "SELECT unit_id FROM standalone_items WHERE scan_id=? AND decision='delete'",
            (scan_id, scan_id),
        )
    }
    sizes = unit_sizes(db, units)
    return {"photos": len(sizes), "bytes": sum(b for _, b in sizes.values())}


def clear_delete_decisions(c: sqlite3.Connection, unit_ids: Sequence[int]) -> None:
    """After an undo, so the next Apply does not move the restored photos again."""
    for part in chunks(unit_ids):
        c.execute(
            "UPDATE groups SET reviewed=0 WHERE id IN (SELECT group_id FROM group_members "
            f"WHERE decision='delete' AND unit_id IN ({marks(part)}))",
            tuple(part),
        )
        for table in ("group_members", "standalone_items"):
            c.execute(
                f"UPDATE {table} SET decision=NULL WHERE decision='delete' "
                f"AND unit_id IN ({marks(part)})",
                tuple(part),
            )


# ------------------------------------------------------------------------- housekeeping
def purge_missing(db: Database) -> int:
    """Forget files that have been gone for 30 days, unless the action log mentions them."""
    limit = (datetime.now(UTC) - timedelta(days=MISSING_PURGE_DAYS)).isoformat(timespec="seconds")
    with db.write() as c:
        rows = c.execute(
            "SELECT id, unit_id, role FROM photos WHERE status='missing' AND updated_at<? "
            "AND id NOT IN (SELECT photo_id FROM actions)",
            (limit,),
        ).fetchall()
        for r in rows:
            c.execute("DELETE FROM photos WHERE id=?", (r["id"],))
        c.execute("CREATE TEMP TABLE IF NOT EXISTS dead_units(id INTEGER PRIMARY KEY)")
        c.execute("DELETE FROM dead_units")
        c.execute(
            "INSERT INTO dead_units SELECT id FROM units WHERE id NOT IN "
            "(SELECT unit_id FROM photos WHERE unit_id IS NOT NULL)"
        )
        for table in ("group_members", "standalone_items", "scan_units"):
            c.execute(f"DELETE FROM {table} WHERE unit_id IN (SELECT id FROM dead_units)")
        c.execute("DELETE FROM units WHERE id IN (SELECT id FROM dead_units)")
        c.execute("DELETE FROM dead_units")
    return len(rows)
