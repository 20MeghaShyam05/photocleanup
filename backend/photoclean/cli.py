"""Command line: photoclean [serve | scan | apply | undo | history | calibrate]."""

from __future__ import annotations

import multiprocessing
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import NoReturn

import typer

from photoclean.actions.undo import CannotUndo
from photoclean.config import ALL_DETECTORS, DEFAULT_PORT, AppPaths, Detector, ScanOptions
from photoclean.db import repo
from photoclean.instance import InstanceLock
from photoclean.jobs.manager import Busy, Manager, NeedsConfirmation, Refused
from photoclean.jobs.progress import Progress
from photoclean.logs import setup_logging
from photoclean.report import BLUR, KINDS, build_report, human_size
from photoclean.scanner.discovery import RootError

app = typer.Typer(
    help="Find duplicate, similar and blurry photos. Nothing is ever permanently deleted.",
    add_completion=False,
)


def _fail(message: str) -> NoReturn:
    typer.secho(message, fg="red", err=True)
    raise typer.Exit(1)


@contextmanager
def _manager() -> Iterator[Manager]:
    """The command line shares its data with the app, so only one of them runs at a time."""
    paths = AppPaths.default().ensure()
    setup_logging(paths)
    lock = InstanceLock(paths)
    if not lock.acquire(port=0, token=""):
        _fail("PhotoClean is already running. Use its window, or close it first.")
    manager = None
    try:
        manager = Manager(paths)
        for notice in manager.notices:
            typer.echo(notice)
        yield manager
    except (RootError, Busy, Refused, CannotUndo, repo.NotFound) as err:
        _fail(str(err))
    finally:
        if manager:
            manager.close()
        lock.release()


@app.callback(invoke_without_command=True)
def main(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        serve(port=DEFAULT_PORT, browser=True)


@app.command()
def serve(
    port: int = typer.Option(DEFAULT_PORT, help="Preferred port; another is used if it is taken."),
    browser: bool = typer.Option(True, help="Open the app in the browser."),
) -> None:
    """Start the app and open it in the browser."""
    from photoclean.main import run_server

    run_server(port, browser)


@app.command()
def scan(
    folder: str,
    report: Path | None = typer.Option(None, help="Write an HTML report to this file."),
    subfolders: bool = typer.Option(True, help="Include subfolders."),
    quick: bool = typer.Option(False, help="Skip similar-photo detection."),
    detectors: str = typer.Option(",".join(ALL_DETECTORS), help="Which detectors to run."),
) -> None:
    """Scan a folder and print what was found. Changes nothing in the folder."""
    names: list[Detector] = [d for d in ALL_DETECTORS if d in detectors.split(",")]
    if quick:
        names = [d for d in names if d != "similar"]
    if not names:
        _fail(f"Choose at least one detector from: {', '.join(ALL_DETECTORS)}")
    with _manager() as m:
        path = str(Path(folder).expanduser().absolute())
        job = m.start_scan(path, ScanOptions(include_subfolders=subfolders, detectors=names))
        _follow(job.progress)
        m.wait()
        state = job.progress.snapshot()
        if state["status"] != "done":
            _fail(state["message"] or f"The scan was {state['status']}.")
        info = repo.summary(m.db, job.scan_id)
        cards = info["cards"]
        typer.echo(f"Scan {job.scan_id}: {info['photos']} photos in {info['root']}")
        for kind, label in KINDS:
            c = cards[kind]
            size = human_size(c["bytes"])
            typer.echo(f"  {label:18} {c['extra']:6} in {c['groups']} groups, {size}")
        for kind, label in BLUR:
            typer.echo(f"  {label:18} {cards[kind]['count']:6}")
        typer.echo(f"  {'Problems':18} {sum(info['problems'].values()):6}")
        typer.echo(f"  {'Skipped':18} {sum(info['skipped'].values()):6}")
        typer.echo(f"  {'Images decoded':18} {job.decoded:6}")
        for banner in info["banners"]:
            typer.echo(banner)
        if report:
            report.write_text(build_report(m.db, job.scan_id), "utf-8")
            typer.echo(f"Report written to {report}")


def _follow(progress: Progress) -> None:
    live = sys.stderr.isatty()
    while True:
        s = progress.snapshot()
        if live:
            total = f"/{s['total']}" if s["total"] else ""
            typer.echo(f"\r{s['stage']:10} {s['done']}{total}   ", nl=False, err=True)
        if s["status"] == "paused":
            _fail(f"{s['message'] or 'Paused'}. Run the scan again to continue where it stopped.")
        if s["status"] != "running":
            break
        time.sleep(0.1)
    if live:
        typer.echo("", err=True)


@app.command()
def apply(
    scan_id: int,
    scope: str = typer.Option("automatic", help="automatic (copies and blurry) or decisions."),
    yes: bool = typer.Option(False, "--yes", help="Do not ask."),
    confirm_all_delete: bool = typer.Option(
        False, help="Also move groups where every photo is marked for deletion."
    ),
) -> None:
    """Move photos to quarantine. Undo with `photoclean undo`."""
    if scope not in ("automatic", "decisions"):
        _fail("--scope must be automatic or decisions")
    with _manager() as m:
        plan = m.preview_apply(scan_id, scope)
        if plan["blocked"]:
            _fail(plan["blocked"])
        typer.echo(
            f"{plan['files']} files ({human_size(plan['bytes'])}) will move to "
            f"{plan['destination']}. Nothing is permanently deleted."
        )
        if not yes and not typer.confirm("Continue?"):
            raise typer.Exit()
        try:
            batch = m.apply(scan_id, scope, confirm_all_delete)
        except NeedsConfirmation as err:
            for g in err.groups:
                typer.echo("Every photo of this group is marked: " + ", ".join(g["paths"]))
            _fail("Add --confirm-all-delete to move these groups too.")
        m.wait()
        _print_batch(m, batch)


@app.command()
def undo(batch_id: int) -> None:
    """Put back everything a batch moved."""
    with _manager() as m:
        new = m.undo(batch_id)
        m.wait()
        _print_batch(m, new)


@app.command()
def history() -> None:
    """List batches, newest first."""
    with _manager() as m:
        for b in m.batches()["batches"]:
            s = b["summary"]
            size = human_size(s.get("bytes", 0))
            typer.echo(
                f"{b['id']:4} {b['created_at'][:16]} {b['kind']:14} {b['status']:8} "
                f"{s.get('moved', 0)} files, {size}  {s.get('root', '')}"
            )


@app.command()
def calibrate(
    folder: str,
    labels: Path = typer.Option(..., exists=True, help="CSV with the columns path,label."),
    sheet: Path = typer.Option(Path("calibration.html"), help="Where to write the contact sheet."),
) -> None:
    """Try thresholds on labelled photos and recommend safe ones. Changes no photo."""
    from photoclean import calibrate as tool

    with _manager() as m:
        job = m.start_scan(str(Path(folder).expanduser().absolute()), ScanOptions())
        _follow(job.progress)
        m.wait()
        state = job.progress.snapshot()
        if state["status"] != "done":
            _fail(state["message"] or f"The scan was {state['status']}.")
        root = repo.scan_row(m.db, job.scan_id)["root_path"]
        units = repo.load_features(m.db, job.scan_id, m.settings)
        try:
            known = tool.read_labels(labels, root, units)
        except (tool.LabelError, UnicodeDecodeError) as err:
            _fail(str(err))
        for path in known.unknown:
            typer.echo(f"Not among the scanned photos: {path}")
        if not known.blur and len(known.group) < 2:
            _fail("No usable labels were found.")
        result = tool.calibrate(units, known, m.settings)
        s = m.settings
        if result.blur:
            title = "Blurry photos (blur_hard, removed automatically)"
            typer.echo(tool.format_table(title, result.blur, s.blur_hard, result.blur_hard))
        if result.similar:
            title = "Similar photos (similar_threshold, always reviewed)"
            typer.echo(
                tool.format_table(
                    title, result.similar, s.similar_threshold, result.similar_threshold
                )
            )
        typer.echo("Recommended, with no sharp photo removed and no wrong pair grouped:")
        for name in ("blur_hard", "blur_soft", "similar_threshold"):
            value = getattr(result, name)
            shown = "not enough labels, keep" if value is None else f"{value:g}, now"
            typer.echo(f"  {name}: {shown} {getattr(s, name):g}")
        sheet.write_text(
            tool.contact_sheet(units, known, result, s, m.paths.thumbs), encoding="utf-8"
        )
        typer.echo(f"Contact sheet written to {sheet}")


def _print_batch(m: Manager, batch_id: int) -> None:
    b = m.batch_detail(batch_id)
    s = b["summary"]
    typer.echo(
        f"Batch {batch_id} {b['status']}: {s['moved']} moved, {s['skipped']} skipped, "
        f"{s['failed']} failed"
    )
    for a in b["actions"]:
        if a["error"]:
            typer.echo(f"  {a['src']}: {a['error']}")
    for note in s.get("notes", []):
        typer.echo(f"  {note}")


def run() -> None:
    multiprocessing.freeze_support()
    app()


if __name__ == "__main__":
    run()
