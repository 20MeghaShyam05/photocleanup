"""Scans, groups, decisions."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from photoclean.api.deps import ManagerDep
from photoclean.config import ALL_DETECTORS, Detector, ScanOptions, Settings
from photoclean.db import repo

router = APIRouter(prefix="/api")

Decision = Literal["keep", "delete"] | None
Kind = Literal["exact", "near", "similar"]
_EVENT_SECONDS = 0.3
_KEEPALIVE_TICKS = 40
_MAX_PAGE = 500
_MAX_ITEMS = 5000


class ScanRequest(BaseModel):
    root: str
    include_subfolders: bool = True
    detectors: list[Detector] = Field(default_factory=lambda: list(ALL_DETECTORS), min_length=1)


class RegroupRequest(BaseModel):
    settings: Settings | None = None
    dry_run: bool = False


@router.post("/scans", status_code=202)
def start(body: ScanRequest, m: ManagerDep) -> dict[str, int]:
    options = ScanOptions(include_subfolders=body.include_subfolders, detectors=body.detectors)
    return {"scan_id": m.start_scan(body.root, options).scan_id}


@router.get("/scans/{scan_id}")
def status(scan_id: int, m: ManagerDep) -> dict[str, Any]:
    return m.scan_status(scan_id)


@router.get("/scans/{scan_id}/events")
async def events(scan_id: int, request: Request, m: ManagerDep) -> StreamingResponse:
    await asyncio.to_thread(m.scan_status, scan_id)  # 404 before the stream starts

    async def stream() -> AsyncIterator[str]:
        last, quiet = "", 0
        while not await request.is_disconnected():
            state = await asyncio.to_thread(m.scan_status, scan_id)
            text = json.dumps(state, ensure_ascii=False)
            if text != last:
                last, quiet = text, 0
                yield f"event: progress\ndata: {text}\n\n"
            else:
                quiet += 1
                if quiet % _KEEPALIVE_TICKS == 0:
                    yield ": still here\n\n"
            if state["status"] in ("done", "failed", "cancelled"):
                break
            await asyncio.sleep(_EVENT_SECONDS)

    return StreamingResponse(
        stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store"}
    )


@router.get("/scans/{scan_id}/summary")
def summary(scan_id: int, m: ManagerDep) -> dict[str, Any]:
    return repo.summary(m.db, scan_id) | {"marked": repo.marked_for_deletion(m.db, scan_id)}


@router.post("/scans/{scan_id}/regroup")
def regroup(scan_id: int, body: RegroupRequest, m: ManagerDep) -> dict[str, Any]:
    return m.regroup(scan_id, body.settings or m.settings, body.dry_run)


@router.post("/scans/{scan_id}/{action}")
def control(
    scan_id: int, action: Literal["pause", "resume", "cancel"], m: ManagerDep
) -> dict[str, Any]:
    m.scan_control(scan_id, action)
    return m.scan_status(scan_id)


@router.get("/scans/{scan_id}/groups")
def groups(
    scan_id: int, m: ManagerDep, kind: Kind = "similar", reviewed: bool | None = None,
    offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=_MAX_PAGE),
) -> dict[str, Any]:  # fmt: skip
    return repo.list_groups(m.db, scan_id, kind, reviewed, offset, limit)


@router.get("/groups/{group_id}")
def group(group_id: int, m: ManagerDep) -> dict[str, Any]:
    return repo.get_group(m.db, group_id)


def _changed(m: ManagerDep, group_id: int, undo: list[dict[str, Any]]) -> dict[str, Any]:
    row = m.db.conn.execute("SELECT scan_id FROM groups WHERE id=?", (group_id,)).fetchone()
    return {
        "group": repo.get_group(m.db, group_id),
        "undo": undo,
        "marked": repo.marked_for_deletion(m.db, row["scan_id"]),
    }


@router.put("/groups/{group_id}/decisions")
def decide(
    group_id: int, decisions: dict[int, Decision], m: ManagerDep, propagate: bool = True,
    reviewed: bool | None = None,
) -> dict[str, Any]:  # fmt: skip
    """`propagate`: keeping a photo also lifts a delete it got in another group.
    `reviewed`: set the group's reviewed mark as well."""
    undo = repo.set_group_decisions(m.db, group_id, dict(decisions), propagate, reviewed)
    return _changed(m, group_id, undo)


@router.post("/groups/{group_id}/accept")
def accept(group_id: int, m: ManagerDep) -> dict[str, Any]:
    return _changed(m, group_id, repo.accept_group(m.db, group_id))


class KeepBestBody(BaseModel):
    kind: Literal["near", "similar"]
    include_reviewed: bool = False
    dry_run: bool = False


@router.post("/scans/{scan_id}/groups/keep-best")
def keep_best_everywhere(scan_id: int, body: KeepBestBody, m: ManagerDep) -> dict[str, Any]:
    """Keep best only, in every group of one kind. `dry_run` only counts."""
    result = repo.keep_best_everywhere(
        m.db, scan_id, body.kind, body.include_reviewed, body.dry_run
    )
    return {**result, "marked": repo.marked_for_deletion(m.db, scan_id)}


class UndoStepBody(BaseModel):
    group_id: int
    decisions: dict[int, Decision]
    reviewed: bool | None = None


class RestoreBody(BaseModel):
    steps: list[UndoStepBody] = Field(max_length=1_000_000)


@router.post("/scans/{scan_id}/groups/restore")
def restore_groups(scan_id: int, body: RestoreBody, m: ManagerDep) -> dict[str, Any]:
    """Undo of keep-best: put back the decisions and reviewed marks it returned."""
    repo.restore_group_decisions(m.db, scan_id, [s.model_dump() for s in body.steps])
    return {"marked": repo.marked_for_deletion(m.db, scan_id)}


@router.get("/scans/{scan_id}/standalone")
def standalone(
    scan_id: int, m: ManagerDep,
    category: Literal["hard", "borderline", "blank", "problem"] | None = None,
    max_sharpness: float | None = None, offset: int = Query(0, ge=0),
    limit: int = Query(200, ge=1, le=_MAX_ITEMS),
) -> dict[str, Any]:  # fmt: skip
    return repo.list_standalone(m.db, scan_id, category, max_sharpness, offset, limit)


@router.put("/scans/{scan_id}/standalone/decisions")
def decide_standalone(
    scan_id: int, decisions: dict[int, Decision], m: ManagerDep
) -> dict[str, Any]:
    before = repo.set_standalone_decisions(m.db, scan_id, dict(decisions))
    return {"undo": before, "marked": repo.marked_for_deletion(m.db, scan_id)}


@router.get("/scans/{scan_id}/problems")
def problems(scan_id: int, m: ManagerDep) -> dict[str, Any]:
    return repo.list_problems(m.db, scan_id)
