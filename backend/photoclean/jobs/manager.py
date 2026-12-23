"""Starts jobs, keeps them apart, and owns the database. Shared by the server and the CLI."""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from photoclean.actions import undo as undo_actions
from photoclean.actions.ledger import Ledger
from photoclean.actions.quarantine import Mover, apply_problem, quarantine_base
from photoclean.actions.reconcile import import_log, reconcile
from photoclean.actions.trash import quarantine_size, run_empty
from photoclean.config import AppPaths, ScanOptions, Settings, load_settings, save_settings
from photoclean.db import repo
from photoclean.db.db import Database
from photoclean.jobs.progress import Progress
from photoclean.jobs.runner import ScanJob, regroup
from photoclean.scanner.discovery import check_root
from photoclean.scanner.skip_rules import managed_library_above

log = logging.getLogger(__name__)


class Busy(Exception):
    """Another job is using this folder."""


class NeedsConfirmation(Exception):
    """Some groups would lose every photo, and that was not confirmed."""

    def __init__(self, groups: list[dict[str, Any]]) -> None:
        super().__init__("Every photo in some groups is marked for deletion")
        self.groups = groups


class Refused(Exception):
    """The request makes sense but cannot be carried out. The message is shown to the user."""


def overlaps(a: str, b: str) -> bool:
    a = os.path.normcase(a).rstrip(os.sep) + os.sep
    b = os.path.normcase(b).rstrip(os.sep) + os.sep
    return a.startswith(b) or b.startswith(a)


class Manager:
    def __init__(self, paths: AppPaths, embedder: str | None = None) -> None:
        self.paths = paths.ensure()
        self.db = Database(paths)
        self.ledger = Ledger(self.db, paths)
        self.embedder = embedder
        self.settings: Settings = load_settings(paths)
        self.notices: list[str] = []
        self.scans: dict[int, ScanJob] = {}
        self.write_jobs: dict[int, tuple[str, Progress]] = {}  # batch id -> (root, progress)
        self._threads: list[threading.Thread] = []
        self._lock = threading.RLock()
        if self.db.recovered:
            found = import_log(self.ledger)
            how = (
                "the latest backup was restored"
                if self.db.recovered == "backup"
                else "a new one was created"
            )
            self.notices.append(
                f"The PhotoClean database was damaged, so {how}. {found} quarantined files were "
                "found again and can be restored from History. Scan your folders again to continue."
            )
        reconcile(self.ledger)
        with self.db.write() as c:  # scans cut off by a restart can be resumed
            c.execute("UPDATE scans SET status='paused' WHERE status='running'")

    def close(self) -> None:
        for job in list(self.scans.values()):
            if job.progress.status in ("running", "paused"):
                job.interrupt()
        for thread in self._threads:
            thread.join(timeout=10)
        self.db.close()

    def _spawn(self, target: Callable[[], None], name: str) -> None:
        thread = threading.Thread(target=target, name=name, daemon=True)
        self._threads = [t for t in self._threads if t.is_alive()] + [thread]
        thread.start()

    def wait(self) -> None:
        """Block until every started job has ended (CLI and tests)."""
        for thread in list(self._threads):
            while thread.is_alive():
                thread.join(0.2)

    # ------------------------------------------------------------ settings
    def update_settings(self, settings: Settings) -> Settings:
        if settings.quarantine_dir and managed_library_above(settings.quarantine_dir):
            raise Refused("The quarantine folder cannot be inside a photo app's library.")
        save_settings(self.paths, settings)
        self.settings = settings
        return settings

    # ------------------------------------------------------------ scans
    def _active_scans(self) -> list[ScanJob]:
        return [j for j in self.scans.values() if j.progress.status in ("running", "paused")]

    def _check_free(self, root: str) -> None:
        if any(overlaps(j.root, root) for j in self._active_scans()):
            raise Busy("A scan of this folder, or of one that contains it, is still running.")
        if any(overlaps(r, root) for r, p in self.write_jobs.values() if p.status == "running"):
            raise Busy("Files in this folder are being moved. Please wait until that is done.")

    def start_scan(
        self, root: str, options: ScanOptions, settings: Settings | None = None
    ) -> ScanJob:
        real = check_root(root)
        with self._lock:
            root_id = repo.get_or_add_root(self.db, real)
            real = repo.root_path(self.db, root_id)
            self._check_free(real)
            reconcile(self.ledger, self._running_batches())
            scan_id = repo.create_scan(self.db, root_id, settings or self.settings, options)
            return self._launch(scan_id)

    def _launch(self, scan_id: int) -> ScanJob:
        job = ScanJob(self.db, self.paths, scan_id, self.embedder, after=self._auto_apply)
        self.scans[scan_id] = job
        self._spawn(job.run, f"scan-{scan_id}")
        return job

    def scan_control(self, scan_id: int, action: str) -> None:
        with self._lock:
            job = self.scans.get(scan_id)
            if job and job.progress.status in ("running", "paused"):
                {"pause": job.pause, "resume": job.resume, "cancel": job.cancel}[action]()
                return
            row = repo.scan_row(self.db, scan_id)
            if row["status"] != "paused":
                raise Busy(f"This scan is {row['status']}.")
            if action == "cancel":
                repo.update_scan(self.db, scan_id, status="cancelled")
            elif action == "resume":  # left over from an earlier run of the app
                check_root(row["root_path"])
                self._check_free(row["root_path"])
                self._launch(scan_id)

    def scan_status(self, scan_id: int) -> dict[str, Any]:
        row = repo.scan_row(self.db, scan_id)
        job = self.scans.get(scan_id)
        if job:
            live = job.progress.snapshot()
        else:
            live = Progress().snapshot() | {"status": row["status"], "stage": row["stage"]}
        return live | {"id": scan_id, "root": row["root_path"], "started_at": row["started_at"]}

    def regroup(self, scan_id: int, settings: Settings, dry_run: bool) -> dict[str, Any]:
        row = repo.scan_row(self.db, scan_id)
        with self._lock:
            if row["status"] != "done":
                raise Busy("The scan has not finished yet.")
            if not dry_run:
                self._check_free(row["root_path"])
            return regroup(self.db, self.paths, scan_id, settings, dry_run)

    # ------------------------------------------------------------ apply, undo, empty
    def _running_batches(self) -> frozenset[int]:
        return frozenset(b for b, (_, p) in self.write_jobs.items() if p.status == "running")

    def preview_apply(self, scan_id: int, scope: str) -> dict[str, Any]:
        row = repo.scan_row(self.db, scan_id)
        plan = repo.plan_apply(self.db, scan_id, scope)
        plan["photos"] = len(plan.pop("units"))
        plan["destination"] = quarantine_base(row["root_path"], self.settings)
        plan["blocked"] = apply_problem(row["root_path"], self.settings)
        return plan

    def apply(self, scan_id: int, scope: str, confirm_all_delete: bool = False) -> int:
        row = repo.scan_row(self.db, scan_id)
        root = row["root_path"]
        with self._lock:
            self._check_free(root)
            blocked = apply_problem(root, self.settings)
            if blocked:
                raise Refused(blocked)
            reconcile(self.ledger, self._running_batches())
            plan = repo.plan_apply(self.db, scan_id, scope)
            if plan["all_delete_groups"] and not confirm_all_delete:
                raise NeedsConfirmation(plan["all_delete_groups"])
            units = plan["units"]
            if not units:
                raise Refused("There is nothing to move.")
            categories = {k: v["photos"] for k, v in plan["categories"].items()}
            batch_id = self.ledger.open_batch(
                "quarantine", scan_id, row["root_id"], scope=scope, categories=categories
            )
            self._write_job(
                batch_id, root, len(units), lambda p: self._run_apply(batch_id, root, units, p)
            )
        return batch_id

    def _run_apply(
        self, batch_id: int, root: str, units: list[int],
        progress: Callable[[int, int], None] | None,
    ) -> None:  # fmt: skip
        Mover(self.ledger).quarantine(batch_id, root, units, self.settings, progress)
        self.ledger.close_batch(batch_id)

    def _auto_apply(self, job: ScanJob) -> None:
        if not job.settings.auto_apply:
            return
        blocked = apply_problem(job.root, self.settings)
        if blocked:
            job.progress.add_banner(blocked)
            return
        plan = repo.plan_apply(self.db, job.scan_id, "automatic")
        if plan["all_delete_groups"] or not plan["units"]:
            return
        batch_id = self.ledger.open_batch(
            "quarantine", job.scan_id, job.root_id, scope="automatic", auto=True,
            categories={k: v["photos"] for k, v in plan["categories"].items()},
        )  # fmt: skip
        self._run_apply(batch_id, job.root, plan["units"], None)
        job.extra_counts["auto_batch"] = batch_id
        job.progress.add_banner(
            f"{plan['files']} files were moved to quarantine automatically. "
            "You can undo this from History."
        )

    def undo(self, batch_id: int | None = None, action_id: int | None = None) -> int:
        """Undo a whole batch, or the one photo (with companions) that action_id belongs to."""
        unit_id = None
        if action_id is not None:
            batch_id, unit_id = undo_actions.unit_of_action(self.db, action_id)
        assert batch_id is not None
        old = batch_id
        root = str(json.loads(undo_actions.batch_row(self.db, old)["summary_json"])["root"])
        with self._lock:
            self._check_free(root)
            new = undo_actions.open_undo(self.ledger, old, unit_id)
            self._write_job(
                new, root, 0,
                lambda p: undo_actions.run_undo(self.ledger, new, old, self.settings, unit_id, p),
            )  # fmt: skip
        return new

    def empty(self, root_id: int) -> int:
        root = repo.root_path(self.db, root_id)
        with self._lock:
            self._check_free(root)
            if not quarantine_size(self.db, root_id)["files"]:
                raise Refused("The quarantine is already empty.")
            batch_id = self.ledger.open_batch("empty_to_trash", None, root_id)
            self._write_job(
                batch_id, root, 0, lambda p: run_empty(self.ledger, batch_id, root_id, p)
            )
        return batch_id

    def _write_job(
        self, batch_id: int, root: str, total: int,
        work: Callable[[Callable[[int, int], None]], Any],
    ) -> None:  # fmt: skip
        progress = Progress()
        progress.start_stage("move", total)
        self.write_jobs[batch_id] = (root, progress)

        def report(done: int, of: int) -> None:
            progress.update(done=done, total=of)

        def run() -> None:
            try:
                work(report)
                progress.update(status="done")
            except Exception as err:
                log.exception("Batch %s failed", batch_id)
                try:
                    reconcile(self.ledger, self._running_batches() - {batch_id})
                    self.ledger.close_batch(batch_id, stopped=str(err))
                finally:
                    progress.update(status="failed", message=str(err))

        self._spawn(run, f"batch-{batch_id}")

    # ------------------------------------------------------------ history
    def batches(self) -> dict[str, Any]:
        roots = []
        limit = datetime.now(UTC) - timedelta(days=self.settings.quarantine_reminder_days)
        for r in self.db.conn.execute("SELECT id, path FROM roots ORDER BY path").fetchall():
            size = quarantine_size(self.db, r["id"])
            if not size["files"]:
                continue
            oldest = self.db.conn.execute(
                "SELECT min(a.ts) FROM actions a JOIN photos p ON p.id=a.photo_id "
                "AND p.path=a.dst_path WHERE p.root_id=? AND p.status='quarantined' "
                "AND a.op='quarantine' AND a.state='done'",
                (r["id"],),
            ).fetchone()[0]
            due = oldest is not None and datetime.fromisoformat(oldest) < limit
            roots.append({"root_id": r["id"], "root": r["path"], "reminder": due, **size})
        rows = self.db.conn.execute("SELECT * FROM action_batches ORDER BY id DESC").fetchall()
        return {"batches": [self._batch_json(b) for b in rows], "quarantine": roots}

    def _batch_json(self, b: Any) -> dict[str, Any]:
        job = self.write_jobs.get(b["id"])
        return {
            "id": b["id"], "scan_id": b["scan_id"], "kind": b["kind"], "status": b["status"],
            "created_at": b["created_at"], "summary": json.loads(b["summary_json"] or "{}"),
            "undoable": len(undo_actions.undoable(self.db, b["id"])),
            "progress": job[1].snapshot() if job and job[1].status == "running" else None,
        }  # fmt: skip

    def batch_detail(self, batch_id: int) -> dict[str, Any]:
        batch = self._batch_json(undo_actions.batch_row(self.db, batch_id))
        can_undo = {a["id"] for a in undo_actions.undoable(self.db, batch_id)}
        batch["actions"] = [
            {
                "id": r["id"], "photo_id": r["photo_id"], "unit_id": r["unit_id"],
                "role": r["role"], "op": r["op"], "src": r["src_path"], "dst": r["dst_path"],
                "size": r["size_bytes"], "state": r["state"], "error": r["error"],
                "undoable": r["id"] in can_undo,
            }
            for r in self.db.conn.execute(
                "SELECT a.*, p.unit_id, p.role FROM actions a JOIN photos p ON p.id=a.photo_id "
                "WHERE a.batch_id=? ORDER BY a.id",
                (batch_id,),
            )
        ]  # fmt: skip
        return batch
