"""担い手の登録と、管理者による割り当て・取り下げ。IF-BSSP-034 には無い、このシステムの口。"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException

from .. import state
from ..domain.assignment import (
    AssignmentState,
    TaskAssignment,
    TaskAssignmentCreate,
    Worker,
    WorkerCreate,
    WorkerUpdate,
)
from ..domain.task_event import TaskEvent, TaskEventKind
from ..domain.workorder import ServiceTask, WorkOrderStatus

logger = logging.getLogger(__name__)
router = APIRouter(tags=["assignments"])


# ── 担い手 ────────────────────────────────────────────────────────────────────

def find_worker(sub: str) -> Worker | None:
    return next((w for w in state.workers.values() if w.sub == sub), None)


# 決めていない条件は、応答に出さない（条件ができる前の応答と同じになる）
@router.post("/workers", status_code=201, response_model_exclude_none=True)
async def create_worker(body: WorkerCreate) -> Worker:
    if find_worker(body.sub):
        raise HTTPException(409, detail="This sub is already registered")
    worker = Worker(worker_id=str(uuid.uuid4()), **body.model_dump())
    state.workers[worker.worker_id] = worker
    state.auto_due = True
    return worker


@router.get("/workers", response_model_exclude_none=True)
async def list_workers() -> list[Worker]:
    return list(state.workers.values())


@router.patch("/workers/{worker_id}", response_model_exclude_none=True)
async def update_worker(worker_id: str, body: WorkerUpdate) -> Worker:
    worker = _worker(worker_id)
    for name in WorkerUpdate.model_fields:
        if (value := getattr(body, name)) is not None:
            setattr(worker, name, value)
    state.auto_due = True
    return worker


def _worker(worker_id: str) -> Worker:
    worker = state.workers.get(worker_id)
    if not worker:
        raise HTTPException(404, detail="Worker not found")
    return worker


# ── 割り当て ──────────────────────────────────────────────────────────────────

def open_assignment(task_id: str) -> TaskAssignment | None:
    return next((a for a in state.assignments.values() if a.task_id == task_id and a.is_open), None)


def refuse_if_assigned(tasks: list[ServiceTask]) -> None:
    """終わっていない割り当てがある作業を、運用者の口で閉じさせない。"""
    if any(open_assignment(t.task_id) for t in tasks):
        raise HTTPException(409, detail="The task has an open assignment: withdraw it first")


def assignment_event(kind: TaskEventKind, assignment: TaskAssignment, at: datetime) -> TaskEvent:
    """割り当て・取り下げの出来事。残すのは呼ぶ側がする。"""
    workers = [state.workers[id_] for id_ in assignment.worker_ids]
    return TaskEvent(kind=kind, task_id=assignment.task_id, occurred_at=at, body={
        "assignment_id": assignment.assignment_id,
        "headcount": len(workers),
        "lead_worker_id": assignment.lead_worker_id,
        "workers": [{"worker_id": w.worker_id, "kind": w.kind} for w in workers],
    })


@router.post("/assignments", status_code=201)
async def create_assignment(body: TaskAssignmentCreate) -> TaskAssignment:
    task = state.service_tasks.get(body.task_id)
    if not task:
        raise HTTPException(404, detail="Task not found")
    inactive = [w.worker_id for w in map(_worker, body.worker_ids) if not w.active]
    wo = state.work_orders[task.work_order_id]
    if task.is_completed or wo.work_order_status == WorkOrderStatus.COMPLETED:
        raise HTTPException(409, detail="The task is already completed")
    if open_assignment(task.task_id):
        raise HTTPException(409, detail="The task already has an open assignment")
    if inactive:
        raise HTTPException(409, detail=f"Inactive workers: {', '.join(inactive)}")
    for name in ("work_type", "building_id"):
        current, requested = getattr(task, name), getattr(body, name)
        if current is None and requested is None:
            raise HTTPException(409, detail=f"{name} is not decided: set it in this request")
        if current is not None and requested is not None and current != requested:
            raise HTTPException(409, detail=f"{name} is already decided: {current}")

    # ここから先は失敗しない。断るときに、作業の項目だけが変わることは無い
    task.work_type = task.work_type or body.work_type
    task.building_id = task.building_id or body.building_id
    assignment = TaskAssignment(
        assignment_id=str(uuid.uuid4()), task_id=task.task_id,
        worker_ids=body.worker_ids, lead_worker_id=body.lead_worker_id,
    )
    state.assignments[assignment.assignment_id] = assignment
    state.task_events.append(assignment_event(TaskEventKind.ASSIGNED, assignment, assignment.assigned_at))
    logger.info("task assigned: %s (assignment=%s)", task.task_id, assignment.assignment_id)
    return assignment


@router.get("/assignments")
async def list_assignments(task_id: str | None = None) -> list[TaskAssignment]:
    """終わったもの・取り下げたものも含めて、割り当てた順に返す。"""
    found = [a for a in state.assignments.values() if task_id is None or a.task_id == task_id]
    return sorted(found, key=lambda a: a.assigned_at)


@router.patch("/assignments/{assignment_id}/withdraw")
async def withdraw_assignment(assignment_id: str) -> TaskAssignment:
    assignment = state.assignments.get(assignment_id)
    if not assignment:
        raise HTTPException(404, detail="Assignment not found")
    if not assignment.is_open:
        raise HTTPException(409, detail="The assignment is not open")
    assignment.state = AssignmentState.WITHDRAWN
    assignment.withdrawn_at = datetime.now(timezone.utc)
    state.task_events.append(assignment_event(TaskEventKind.WITHDRAWN, assignment, assignment.withdrawn_at))
    state.auto_due = True
    logger.info("assignment withdrawn: %s", assignment_id)
    return assignment
