"""Run one scan as a background job: discover, hash, analyze, group."""

from __future__ import annotations

import json
import logging
import multiprocessing
import os
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Iterator
from concurrent.futures import (
    FIRST_COMPLETED,
    Future,
    ProcessPoolExecutor,
    ThreadPoolExecutor,
    wait,
)
from concurrent.futures.process import BrokenProcessPool
from typing import Any

from photoclean.actions.safe_fs import sha256_file, stat_file
from photoclean.analyzers import embeddings
from photoclean.analyzers.hashing import partial_hash
from photoclean.analyzers.pipeline import Outcome, Task, analyze, analyzer_versions, init_worker
from photoclean.config import (
    ANALYZE_PART,
    CLIP_DOWNLOAD_BYTES,
    CLIP_LOAD_ATTEMPTS,
    NETWORK_WORKERS,
    QUEUE_PER_WORKER,
    WRITE_BATCH_ROWS,
    AppPaths,
    Settings,
)
from photoclean.db import repo
from photoclean.db.db import Database, now_iso
from photoclean.decisions.rules import group_and_classify
from photoclean.grouping.features import GroupingResult
from photoclean.imaging.decode import raw_support
from photoclean.jobs.indexer import CONTENT_FIELDS, Indexer
from photoclean.jobs.progress import Progress
from photoclean.scanner.discovery import RootUnreachable, root_reachable, walk
from photoclean.scanner.fsinfo import describe

log = logging.getLogger(__name__)

NOT_REACHABLE = "Folder not reachable"
MODEL_BANNER = (
    "Similar-photo detection is off for this scan because the similarity model could not be "
    "loaded. Everything else works. Connect to the internet and scan again to include it."
)
EMBEDDING_STOPPED = (
    "Similar-photo detection stopped early, so some similar photos may be missing. "
    "Scan again to finish it."
)
_POLL_SECONDS = 0.25
_COPIED_FIELDS = tuple(f for f in CONTENT_FIELDS if f not in ("partial_hash",)) + (
    "analyzer_versions",
    "status",
)


class Cancelled(Exception):
    pass


def default_embedder() -> str:
    return os.environ.get("PHOTOCLEAN_EMBEDDER", "clip")


class ScanJob:
    """Call run() in a thread. pause(), resume() and cancel() work from any thread."""

    def __init__(
        self, db: Database, paths: AppPaths, scan_id: int, embedder: str | None = None,
        after: Callable[[ScanJob], None] | None = None,
    ) -> None:  # fmt: skip
        self.db, self.paths, self.scan_id, self.after = db, paths, scan_id, after
        row = repo.scan_row(db, scan_id)
        self.root_id, self.root = int(row["root_id"]), str(row["root_path"])
        self.settings, self.options = repo.scan_config(row)
        self.embedder = embedder or default_embedder()
        self.progress = Progress()
        self.decoded = 0  # images opened in this run
        self.extra_counts: dict[str, Any] = {}
        self._go = threading.Event()
        self._go.set()
        self._cancel = threading.Event()
        self._closing = False
        self._clip: ProcessPoolExecutor | None = None
        self._clip_batch = self.settings.clip_batch_size
        self._clip_model = ""

    # ------------------------------------------------------------ control
    def pause(self, message: str | None = None) -> None:
        self._go.clear()
        self.progress.update(status="paused", message=message)
        repo.update_scan(self.db, self.scan_id, status="paused")

    def resume(self) -> None:
        self.progress.update(status="running", message=None)
        repo.update_scan(self.db, self.scan_id, status="running")
        self._go.set()

    def cancel(self) -> None:
        self._cancel.set()
        self._go.set()

    def interrupt(self) -> None:
        """The app is closing: stop, but leave the scan resumable."""
        self._closing = True
        self.cancel()

    def _checkpoint(self) -> None:
        while not self._go.wait(_POLL_SECONDS):
            if self._cancel.is_set():
                break
        if self._cancel.is_set():
            raise Cancelled

    def _root_lost(self) -> None:
        """Pause until the user resumes. Resuming while the folder is still gone pauses again."""
        while not root_reachable(self.root):
            self.pause(NOT_REACHABLE)
            self._checkpoint()

    # ------------------------------------------------------------ the job
    def run(self) -> None:
        repo.update_scan(self.db, self.scan_id, status="running")
        started = time.monotonic()
        try:
            self._discover()
            self._hash_duplicates()
            self._analyze()
            result, reset = self._group()
            self._finish(result, reset)
            log.info(
                "Scan %s of %s finished in %.1f s (%d decoded)",
                self.scan_id, self.root, time.monotonic() - started, self.decoded,
            )  # fmt: skip
        except Cancelled:
            status = "paused" if self._closing else "cancelled"
            self.progress.update(status=status, message=None)
            repo.update_scan(self.db, self.scan_id, status=status, finished_at=now_iso())
        except Exception as err:
            log.exception("Scan %s failed", self.scan_id)
            self.progress.update(status="failed", message=f"{type(err).__name__}: {err}")
            repo.update_scan(
                self.db, self.scan_id, status="failed", finished_at=now_iso(),
                counts_json=json.dumps({"error": str(err)}),
            )  # fmt: skip
        finally:
            self._stop_model(wait=False)

    def _stage(self, name: str, total: int | None = None) -> None:
        self.progress.start_stage(name, total)
        repo.update_scan(self.db, self.scan_id, stage=name, progress=0.0)

    # ------------------------------------------------------------ stages 2-4
    def _discover(self) -> None:
        while True:
            self._root_lost()
            self._stage("discover")
            self.progress.update(
                counters={"photos": 0, "duplicates": 0, "blurry": 0, "problems": 0, "skipped": 0}
            )
            with self.db.write() as c:  # a resumed scan starts its file list again
                c.execute("DELETE FROM scan_units WHERE scan_id=?", (self.scan_id,))
                c.execute("DELETE FROM scan_skips WHERE scan_id=?", (self.scan_id,))
            self.fs = describe(self.root)
            indexer = Indexer(
                self.db, self.scan_id, self.root_id, self.root, self.settings, self.options,
                self.fs, self.progress,
            )  # fmt: skip
            try:
                for folder in walk(
                    self.root, self.settings, self.options.include_subfolders, self.fs
                ):
                    self._checkpoint()
                    indexer.add(folder)
                if not root_reachable(self.root):
                    raise RootUnreachable(self.root)
                indexer.finish()
                return
            except RootUnreachable:
                self._root_lost()

    # ------------------------------------------------------------ stage 5
    def _hash_duplicates(self) -> None:
        """Size buckets, then partial hashes, then full hashes; also find moved files."""
        rows = self.db.conn.execute(
            "SELECT p.id, p.path, p.size_bytes, p.partial_hash, p.sha256, p.analyzer_versions "
            "FROM scan_units su JOIN units u ON u.id=su.unit_id "
            "JOIN photos p ON p.id=u.primary_photo_id "
            "WHERE su.scan_id=? AND p.status='active' AND p.size_bytes>0",
            (self.scan_id,),
        ).fetchall()
        buckets: dict[int, list[Any]] = defaultdict(list)
        for r in rows:
            buckets[r["size_bytes"]].append(r)
        shared = [r for b in buckets.values() if len(b) > 1 for r in b]
        known_sizes = {
            r[0]
            for r in self.db.conn.execute(
                "SELECT DISTINCT size_bytes FROM photos WHERE role='primary' "
                "AND sha256 IS NOT NULL AND analyzer_versions!='{}'"
            )
        }
        moved = [
            r
            for r in rows
            if r["sha256"] is None and r["analyzer_versions"] == "{}"
            and r["size_bytes"] in known_sizes
        ]  # fmt: skip
        need_partial = [r for r in shared if r["partial_hash"] is None and r["sha256"] is None]
        self._stage("exact", len(need_partial))
        partial = {r["id"]: r["partial_hash"] for r in shared}
        for photo_id, value in self._hash_files(partial_hash, need_partial, "partial_hash"):
            partial[photo_id] = value
        full_ids = {r["id"] for r in moved}
        for bucket in buckets.values():
            if len(bucket) < 2:
                continue
            # A file that already has its full hash may have no partial one, so it counts as a
            # possible match for every other file of its size.
            has_full = any(r["sha256"] and not partial.get(r["id"]) for r in bucket)
            same: dict[str | None, list[Any]] = defaultdict(list)
            for r in bucket:
                same[partial.get(r["id"])].append(r)
            for key, members in same.items():
                if key is not None and (len(members) > 1 or has_full):
                    full_ids.update(r["id"] for r in members)
        need_full = [r for r in rows if r["id"] in full_ids and r["sha256"] is None]
        self.progress.update(total=len(need_partial) + len(need_full))
        for _ in self._hash_files(sha256_file, need_full, "sha256"):
            pass
        duplicates = self.db.conn.execute(
            "SELECT coalesce(sum(n - 1), 0) FROM (SELECT count(*) AS n FROM scan_units su "
            "JOIN units u ON u.id=su.unit_id JOIN photos p ON p.id=u.primary_photo_id "
            "WHERE su.scan_id=? AND p.status='active' AND p.sha256 IS NOT NULL GROUP BY p.sha256)",
            (self.scan_id,),
        ).fetchone()[0]
        self.progress.advance(0, duplicates=duplicates)

    def _hash_files(
        self, function: Callable[[str], str], rows: list[Any], column: str
    ) -> Iterator[tuple[int, str]]:
        def work(row: Any) -> tuple[int, str | None, str | None]:
            for _ in range(2):  # read once more if the file changes under us
                try:
                    before = stat_file(row["path"])
                    value = function(row["path"])
                    after = stat_file(row["path"])
                except OSError as err:
                    return row["id"], None, err.strerror or str(err)
                if (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns):
                    return row["id"], value, None
            return row["id"], None, "The file kept changing during the scan"

        workers = NETWORK_WORKERS if self.fs.is_network else self.settings.workers
        with ThreadPoolExecutor(workers) as pool:
            for begin in range(0, len(rows), WRITE_BATCH_ROWS):
                self._checkpoint()
                part = rows[begin : begin + WRITE_BATCH_ROWS]
                results = list(pool.map(work, part))
                if any(error for _, _, error in results) and not root_reachable(self.root):
                    self._root_lost()
                    results = list(pool.map(work, part))
                with self.db.write() as c:
                    for photo_id, value, error in results:
                        if error is None:
                            c.execute(f"UPDATE photos SET {column}=? WHERE id=?", (value, photo_id))
                        else:
                            c.execute(
                                "UPDATE photos SET status='problem', problem='in_use', "
                                "problem_detail=? WHERE id=?",
                                (error, photo_id),
                            )
                self.progress.advance(
                    len(part), problems=sum(1 for _, _, error in results if error)
                )
                yield from ((i, v) for i, v, _ in results if v is not None)

    # ------------------------------------------------------------ stage 6
    def _wanted(self) -> frozenset[str]:
        detectors = set(self.options.detectors)
        if detectors <= {"exact"}:
            return frozenset()
        wanted = {"hash", "blur"}
        if "similar" in detectors and self.settings.clip_enabled:
            wanted.add("clip")
        return frozenset(wanted)

    def _missing_analyzers(self, r: Any, wanted: frozenset[str]) -> frozenset[str]:
        """Which analyzers still have to run for this row. Empty means the cache is good."""
        versions = json.loads(r["analyzer_versions"])
        if "tried" in versions:
            if r["problem"] != "too_large":
                return frozenset()
            limit = self.settings.max_image_megapixels * 1_000_000
            pixels = (r["width"] or 0) * (r["height"] or 0)
            return frozenset() if not pixels or pixels > limit else wanted
        if "no_preview" in versions:  # look again if RAW support was installed since
            return wanted if raw_support() > versions["no_preview"] else frozenset()
        small = max(r["width"] or 0, r["height"] or 0) < self.settings.min_dimension_px
        if "tiny" in versions and small:
            return frozenset()
        current = analyzer_versions(self.settings)
        missing = {a for a in wanted if versions.get(a) != current[a]}
        if r["is_animated"]:
            missing.discard("clip")
        return frozenset(missing)

    def _plan(self, wanted: frozenset[str]) -> tuple[list[Task], dict[int, list[int]]]:
        """Photos to decode, and for each the identical copies that will share its results."""
        rows = self.db.conn.execute(
            "SELECT p.id, p.path, p.size_bytes, p.mtime_ns, p.sha256, p.width, p.height, "
            "p.problem, p.is_animated, p.analyzer_versions FROM scan_units su "
            "JOIN units u ON u.id=su.unit_id JOIN photos p ON p.id=u.primary_photo_id "
            "WHERE su.scan_id=? AND p.status='active' AND p.size_bytes>=? ORDER BY p.path",
            (self.scan_id, max(1, self.settings.min_file_bytes)),
        ).fetchall()
        tasks: list[Task] = []
        copies: dict[int, list[int]] = {}
        leader: dict[str, int] = {}
        todo = [(r, missing) for r in rows if (missing := self._missing_analyzers(r, wanted))]
        shas = {r["sha256"] for r, _ in todo if r["sha256"]}
        donors = self._donors(shas, wanted)
        reuse: list[tuple[int, int]] = []
        for r, missing in todo:
            sha = r["sha256"]
            if sha and sha in donors:
                reuse.append((donors[sha], r["id"]))
            elif sha and sha in leader:
                copies.setdefault(leader[sha], []).append(r["id"])
            else:
                if sha:
                    leader[sha] = r["id"]
                tasks.append(
                    Task(
                        r["id"], r["path"], r["size_bytes"], r["mtime_ns"], missing,
                        json.loads(r["analyzer_versions"]),
                    )
                )  # fmt: skip
        with self.db.write():
            for donor, photo_id in reuse:
                self._copy_features(donor, [photo_id])
        return tasks, copies

    def _donors(self, shas: set[str], wanted: frozenset[str]) -> dict[str, int]:
        """Rows with the same content whose results are complete, wherever the file was."""
        out: dict[str, int] = {}
        for part in repo.chunks(sorted(shas)):
            for r in self.db.conn.execute(
                "SELECT id, sha256, width, height, problem, is_animated, analyzer_versions "
                f"FROM photos WHERE analyzer_versions!='{{}}' AND sha256 IN ({repo.marks(part)})",
                tuple(part),
            ):
                if not self._missing_analyzers(r, wanted):
                    out[r["sha256"]] = r["id"]
        return out

    def _copy_features(self, donor: int, targets: list[int]) -> None:
        """Identical content, identical results. Only the path-based ones are worked out later."""
        names = ", ".join(_COPIED_FIELDS)
        with self.db.write() as c:
            row = c.execute(f"SELECT {names}, role FROM photos WHERE id=?", (donor,)).fetchone()
            values = [row[f] for f in _COPIED_FIELDS]
            at = _COPIED_FIELDS.index("status")
            values[at] = repo.status_for(row["problem"])
            if row["problem"] == "wrong_extension":  # depends on the other file's name
                values[_COPIED_FIELDS.index("problem")] = None
                values[_COPIED_FIELDS.index("problem_detail")] = None
            sets = ", ".join(f"{f}=?" for f in _COPIED_FIELDS)
            for target in targets:
                c.execute(f"UPDATE photos SET {sets} WHERE id=?", (*values, target))
                path = c.execute("SELECT path FROM photos WHERE id=?", (target,)).fetchone()[0]
                note = _wrong_extension(path, row["format"])
                if note:
                    c.execute(
                        "UPDATE photos SET problem='wrong_extension', problem_detail=? "
                        "WHERE id=? AND problem IS NULL",
                        (note, target),
                    )

    def _analyze(self) -> None:
        wanted = self._wanted()
        if not wanted:
            return
        self._stage("analyze")
        tasks, copies = self._plan(wanted)
        if any("clip" in t.analyzers for t in tasks) and not self._start_model():
            self.options = self.options.model_copy(
                update={"detectors": [d for d in self.options.detectors if d != "similar"]}
            )
            tasks, copies = self._plan(self._wanted())
        self._stage("analyze", len(tasks))
        if not tasks:
            return
        workers = min(self.settings.workers, len(tasks))
        if self.fs.is_network:
            workers = min(workers, NETWORK_WORKERS)
        sink = _ResultSink(self, copies)
        # Large libraries go in parts. Between parts every result is saved and the worker and
        # model processes start afresh, so memory they collected over a long run is returned.
        for start in range(0, len(tasks), ANALYZE_PART):
            if start:
                sink.drain()
                self._restart_model()
            queue = tasks[start : start + ANALYZE_PART]
            while queue:
                queue = self._run_pool(queue, workers, sink)
        sink.close()
        self._stop_model(wait=True)  # grouping does not need it

    def _pool(self, workers: int) -> ProcessPoolExecutor:
        return ProcessPoolExecutor(
            workers,
            mp_context=multiprocessing.get_context("spawn"),
            initializer=init_worker,
            initargs=(self.settings.model_dump_json(), str(self.paths.thumbs)),
        )

    def _run_pool(self, tasks: list[Task], workers: int, sink: _ResultSink) -> list[Task]:
        """Analyze tasks with a bounded queue. Returns the tasks that must be tried again."""
        waiting = iter(tasks)
        running: dict[Future[Outcome], Task] = {}
        again: list[Task] = []
        pool = self._pool(workers)
        finished_cleanly = False
        try:
            exhausted = False
            while running or not exhausted:
                self._checkpoint()
                while not exhausted and len(running) < workers * QUEUE_PER_WORKER:
                    task = next(waiting, None)
                    if task is None:
                        exhausted = True
                        break
                    try:
                        running[pool.submit(analyze, task)] = task
                    except BrokenProcessPool:
                        running[Future()] = task
                        raise
                if not running:
                    break
                finished, _ = wait(running, timeout=_POLL_SECONDS, return_when=FIRST_COMPLETED)
                for future in finished:
                    task = running[future]
                    outcome = future.result()  # raises BrokenProcessPool if a worker died
                    del running[future]
                    if outcome.unreadable:
                        # The drive may be gone, or may have been gone for a moment.
                        reachable = root_reachable(self.root)
                        if not reachable or not task.retried:
                            task.retried = reachable
                            again.append(task)
                            continue
                    self.decoded += 1
                    sink.add(outcome)
                if again and not root_reachable(self.root):
                    self._root_lost()
            finished_cleanly = True
        except BrokenProcessPool:
            log.warning("An analysis process crashed; retrying its photos one at a time")
            self._run_isolated(list(running.values()), sink)
            return again + list(waiting)
        finally:
            # After a normal finish, wait for the workers to exit so the next set never runs
            # alongside them. After an error or a cancel, do not wait.
            pool.shutdown(wait=finished_cleanly, cancel_futures=True)
        return again

    def _run_isolated(self, suspects: list[Task], sink: _ResultSink) -> None:
        """One photo per attempt, so a file that crashes the decoder is found and listed."""
        pool = self._pool(1)
        for task in suspects:
            self._checkpoint()
            try:
                outcome = pool.submit(analyze, task).result()
            except BrokenProcessPool:
                pool = self._pool(1)
                outcome = Outcome(
                    task.photo_id,
                    {
                        "status": "problem", "problem": "decode_error",
                        "problem_detail": "The decoder crashed on this file",
                        "analyzer_versions": json.dumps({"tried": 1}),
                    },
                )  # fmt: skip
            self.decoded += 1
            sink.add(outcome)
        pool.shutdown(wait=False)

    # ------------------------------------------------------------ the similarity model
    def _start_model(self, quiet: bool = False) -> bool:
        """Load the model in its own process. quiet: a restart between parts, so the progress
        bar stays on the analysis and a failure is left to the caller."""
        if not quiet:
            self._stage("model", CLIP_DOWNLOAD_BYTES)
        for attempt in range(CLIP_LOAD_ATTEMPTS):
            pool = ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn"))
            try:
                future = pool.submit(
                    embeddings.load, self.embedder, str(self.paths.models), self.settings.device,
                    self.settings.clip_batch_size,
                )  # fmt: skip
                while not future.done():
                    self._checkpoint()
                    size = sum(
                        f.stat().st_size
                        for f in self.paths.models.rglob("*")
                        if f.is_file() and not f.is_symlink()
                    )
                    if not quiet:
                        self.progress.update(done=min(size, CLIP_DOWNLOAD_BYTES))
                    wait([future], timeout=_POLL_SECONDS)
                self._clip_model, device, self._clip_batch = future.result()
                self._clip = pool
                log.info("Model %s on %s, batch %d", self._clip_model, device, self._clip_batch)
                return True
            except Cancelled:
                pool.shutdown(wait=False, cancel_futures=True)
                raise
            except Exception as err:  # offline, out of memory, package missing
                log.warning("Model load attempt %d failed: %s", attempt + 1, err)
                pool.shutdown(wait=False, cancel_futures=True)
        if not quiet:
            self.progress.add_banner(MODEL_BANNER)
        return False

    def _stop_model(self, wait: bool) -> None:
        if self._clip is not None:
            self._clip.shutdown(wait=wait, cancel_futures=True)
            self._clip = None

    def _restart_model(self) -> None:
        if self._clip is None:
            return
        self._stop_model(wait=True)
        if not self._start_model(quiet=True):
            self.progress.add_banner(EMBEDDING_STOPPED)

    # ------------------------------------------------------------ stages 7-8
    def _group(self) -> tuple[GroupingResult, int]:
        self._stage("group")
        self._checkpoint()
        units = repo.load_features(self.db, self.scan_id, self.settings)
        result = group_and_classify(units, self.settings, self.options, self.paths.neighbours)
        self._checkpoint()
        earlier = self.db.conn.execute(
            "SELECT max(g.scan_id) FROM groups g JOIN scans s ON s.id=g.scan_id "
            "WHERE s.root_id=? AND s.id<=?",
            (self.root_id, self.scan_id),
        ).fetchone()[0]
        if earlier is None:
            earlier = self.db.conn.execute(
                "SELECT max(i.scan_id) FROM standalone_items i JOIN scans s ON s.id=i.scan_id "
                "WHERE s.root_id=? AND s.id<=?",
                (self.root_id, self.scan_id),
            ).fetchone()[0]
        reset = repo.save_result(self.db, self.scan_id, result, units, earlier)
        self.extra_counts |= repo.result_counts(result, units)
        return result, reset

    def _finish(self, result: GroupingResult, reset: int) -> None:
        if not self.extra_counts.get("photos"):
            self.progress.add_banner("No photos found")
        if reset:
            self.progress.add_banner(_reset_notice(reset))
        online = repo.skip_counts(self.db, self.scan_id).get("online_only", 0)
        if online:
            self.progress.add_banner(
                "1 online-only file skipped; make it available offline to include it."
                if online == 1
                else f"{online} online-only files skipped; "
                "make them available offline to include them."
            )
        with self.db.write() as c:  # earlier scans of this folder are out of date now
            old = (self.root_id, self.scan_id)
            for table in ("scan_units", "scan_skips", "standalone_items"):
                c.execute(
                    f"DELETE FROM {table} WHERE scan_id IN "
                    "(SELECT id FROM scans WHERE root_id=? AND id<?)",
                    old,
                )
        repo.purge_missing(self.db)
        if self.after:
            self.after(self)
        counts = self.extra_counts | {
            "banners": self.progress.banners, "decoded": self.decoded,
            "detectors_run": self.options.detectors,
        }  # fmt: skip
        repo.update_scan(
            self.db, self.scan_id, status="done", stage="done", progress=1.0,
            finished_at=now_iso(), counts_json=json.dumps(counts, ensure_ascii=False),
        )  # fmt: skip
        self.progress.update(status="done")


def _reset_notice(n: int) -> str:
    return f"{n} earlier decision{'s were' if n != 1 else ' was'} reset because the groups changed."


def _wrong_extension(path: str, fmt: str | None) -> str | None:
    from photoclean.config import FORMAT_EXTS
    from photoclean.scanner.pairing import ext_of

    if fmt in FORMAT_EXTS and ext_of(path) not in FORMAT_EXTS[fmt]:
        return f"The content is {fmt.upper()}"
    return None


class _ResultSink:
    """Collects analysis results, feeds the model process, and writes in batches."""

    _MAX_MODEL_BATCHES = 3

    def __init__(self, job: ScanJob, copies: dict[int, list[int]]) -> None:
        self.job, self.copies = job, copies
        self.rows: list[Outcome] = []
        self.inputs: list[tuple[int, bytes]] = []
        self.batches: list[tuple[list[int], Future[list[bytes]]]] = []

    def add(self, outcome: Outcome) -> None:
        job = self.job
        fields = outcome.fields
        if fields.get("gray_std") is not None:
            blurry = fields["sharpness"] < job.settings.blur_hard
        else:
            blurry = False
        job.progress.advance(1, blurry=int(blurry), problems=int(fields.get("status") == "problem"))
        self.rows.append(outcome)
        if outcome.clip_input is not None and job._clip is not None:
            self.inputs.append((outcome.photo_id, outcome.clip_input))
            outcome.clip_input = None
            if len(self.inputs) >= job._clip_batch:
                self._submit()
        if len(self.rows) >= WRITE_BATCH_ROWS:
            self.flush()

    def _submit(self) -> None:
        if not self.inputs or self.job._clip is None:
            return
        ids = [i for i, _ in self.inputs]
        self.batches.append(
            (ids, self.job._clip.submit(embeddings.embed_batch, [b for _, b in self.inputs]))
        )
        self.inputs = []
        while len(self.batches) >= self._MAX_MODEL_BATCHES:
            self._collect()

    def _collect(self) -> None:
        ids, future = self.batches.pop(0)
        try:
            while not future.done():
                self.job._checkpoint()
                wait([future], timeout=_POLL_SECONDS)
            vectors = future.result()
        except Cancelled:
            raise
        except Exception as err:  # out of memory, or the model process died
            log.warning("Embedding failed: %s", err)
            self.job.progress.add_banner(EMBEDDING_STOPPED)
            return
        self.flush()  # the rows must exist before their embeddings are added
        version = analyzer_versions(self.job.settings)["clip"]
        with self.job.db.write() as c:
            c.executemany(
                "UPDATE photos SET embedding=?, embedding_model=?, analyzer_versions="
                "json_set(analyzer_versions, '$.clip', ?) WHERE id=?",
                [(v, self.job._clip_model, version, i) for i, v in zip(ids, vectors, strict=True)],
            )

    def flush(self) -> None:
        if not self.rows:
            return
        with self.job.db.write() as c:
            for outcome in self.rows:
                fields = outcome.fields | {"updated_at": now_iso()}
                names = ", ".join(f"{k}=?" for k in fields)
                c.execute(
                    f"UPDATE photos SET {names} WHERE id=?", (*fields.values(), outcome.photo_id)
                )
        repo.update_scan(
            self.job.db, self.job.scan_id, progress=round(self.job.progress.fraction(), 4)
        )
        self.rows = []

    def drain(self) -> None:
        """Wait for every embedding sent to the model and save all rows."""
        self._submit()
        while self.batches:
            self._collect()
        self.flush()

    def close(self) -> None:
        self.drain()
        with self.job.db.write():
            for donor, targets in self.copies.items():
                self.job._copy_features(donor, targets)


# ---------------------------------------------------------------- regroup without a scan
def regroup(
    db: Database, paths: AppPaths, scan_id: int, settings: Settings, dry_run: bool
) -> dict[str, Any]:
    """Re-run stages 7 and 8 from stored features. No image is opened."""
    row = repo.scan_row(db, scan_id)
    old_settings, options = repo.scan_config(row)
    counts = json.loads(row["counts_json"] or "{}")
    if "detectors_run" in counts:
        options = options.model_copy(update={"detectors": counts["detectors_run"]})
    units = repo.load_features(db, scan_id, settings)
    result = group_and_classify(units, settings, options, paths.neighbours)
    new_counts = repo.result_counts(result, units)
    if dry_run:
        return {"counts": new_counts, "reset_decisions": 0, "notice": None}
    reset = repo.save_result(db, scan_id, result, units, carry_from=scan_id)
    options_json = {
        "settings": settings.model_dump(),
        "options": repo.scan_config(row)[1].model_dump(),
    }
    repo.update_scan(
        db, scan_id, settings_json=json.dumps(options_json, ensure_ascii=False),
        counts_json=json.dumps(counts | new_counts, ensure_ascii=False),
    )  # fmt: skip
    return {
        "counts": new_counts, "reset_decisions": reset,
        "notice": _reset_notice(reset) if reset else None,
    }  # fmt: skip
