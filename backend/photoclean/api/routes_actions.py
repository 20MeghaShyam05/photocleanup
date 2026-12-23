"""Apply, history, undo, empty quarantine."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from photoclean.api.deps import ManagerDep

router = APIRouter(prefix="/api")
Scope = Literal["automatic", "decisions"]


class ApplyRequest(BaseModel):
    scan_id: int
    scope: Scope
    confirm_all_delete_groups: bool = False


class EmptyRequest(BaseModel):
    root_id: int
    confirm: bool = False


@router.get("/scans/{scan_id}/apply-preview")
def preview(scan_id: int, scope: Scope, m: ManagerDep) -> dict[str, Any]:
    return m.preview_apply(scan_id, scope)


@router.post("/apply", status_code=202)
def apply(body: ApplyRequest, m: ManagerDep) -> dict[str, int]:
    return {"batch_id": m.apply(body.scan_id, body.scope, body.confirm_all_delete_groups)}


@router.get("/batches")
def batches(m: ManagerDep) -> dict[str, Any]:
    return m.batches()


@router.get("/batches/{batch_id}")
def batch(batch_id: int, m: ManagerDep) -> dict[str, Any]:
    return m.batch_detail(batch_id)


@router.post("/batches/{batch_id}/undo", status_code=202)
def undo_batch(batch_id: int, m: ManagerDep) -> dict[str, int]:
    return {"batch_id": m.undo(batch_id)}


@router.post("/actions/{action_id}/undo", status_code=202)
def undo_action(action_id: int, m: ManagerDep) -> dict[str, int]:
    return {"batch_id": m.undo(action_id=action_id)}


@router.post("/quarantine/empty", status_code=202)
def empty(body: EmptyRequest, m: ManagerDep) -> dict[str, int]:
    if not body.confirm:
        raise HTTPException(400, "Please confirm: undo will no longer be possible in the app.")
    return {"batch_id": m.empty(body.root_id)}
