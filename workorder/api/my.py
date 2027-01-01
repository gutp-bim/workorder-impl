"""IF-BSSP-034 — 担い手が自分の割り当てを見て、作業の進みを報告する口。

`/my` の下は workorder-worker だけが使える（auth.py）。
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from .. import state
from ..domain.assignment import (
    Assignment,
    AssignmentList,
    AssignmentState,
    OpenState,
    TaskAssignment,
    Worker,
)
from ..domain.work_report import STATE_AFTER, RecordedReport, ReportKind, ReportResult, WorkReport
from ..domain.workorder import ServiceTask, sbr_iri
from ..tasks.auto_complete import resolve_finished_issues
from .assignments import find_worker, list_assignments
from .workorders import due_at, finish_order_if_done, start_order

logger = logging.getLogger(__name__)

#: 今の状態から報告できる種類。ここに無い状態からは進めない
_NEXT = {
    AssignmentState.ASSIGNED: {ReportKind.STARTED, ReportKind.FAILED},
    AssignmentState.IN_PROGRESS: {ReportKind.INTERRUPTED, ReportKind.COMPLETED, ReportKind.FAILED},
    AssignmentState.INTERRUPTED: {ReportKind.RESUMED, ReportKind.FAILED},
}
_MAX_AHEAD = timedelta(minutes=5)  # 担い手の端末の時計の進みを、ここまで許す


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def current_worker(request: Request) -> Worker:
    """トークンの利用者に当たる、有効な担い手。"""
    user = getattr(request.state, "user", None)
    worker = find_worker(user) if user else None
    if not worker or not worker.active:
        raise HTTPException(403, detail="Not registered as an active worker")
    return worker


CurrentWorker = Annotated[Worker, Depends(current_worker)]
router = APIRouter(prefix="/my", tags=["worker"], responses={
    401: {"description": "トークンが無い・無効"},
    403: {"description": "ロールが無い、または担い手として登録されていない"},
})


def _title(task: ServiceTask) -> str:
    """担い手に見せる題名。`task.title` は自由入力で、氏名・連絡先・受付番号が入りうるので使わない。"""
    return task.worker_title or task.work_type.label


def _view(assignment: TaskAssignment, worker: Worker) -> Assignment:
    task = state.service_tasks[assignment.task_id]
    return Assignment(
        assignment_id=assignment.assignment_id,
        work_order_id=task.work_order_id,
        task_id=task.task_id,
        title=_title(task),
        work_type=task.work_type,
        building_id=task.building_id,
        space_iri=sbr_iri(task.performed_at),
        equipment_iri=sbr_iri(task.performed_on),
        due_at=due_at(state.work_orders[task.work_order_id]),
        planned_minutes=task.planned_minutes,
        assigned_at=assignment.assigned_at,
        is_lead=assignment.lead_worker_id == worker.worker_id,
        headcount=len(assignment.worker_ids),
        state=OpenState(assignment.state),
    )


@router.get("/assignments", operation_id="listMyAssignments")
async def list_my_assignments(worker: CurrentWorker) -> AssignmentList:
    """終わっていないものだけを、割り当てた順に返す。"""
    return AssignmentList(items=[
        _view(a, worker) for a in await list_assignments() if a.is_open and worker.worker_id in a.worker_ids
    ])


@router.post("/assignments/{assignment_id}/reports", operation_id="reportWork", status_code=201, responses={
    200: {"model": ReportResult, "description": "同じ ID・同じ内容を記録済み（前と同じ応答）"},
    403: {"description": "ロールが無い、担い手として登録されていない、または代表でない"},
    404: {"description": "自分の割り当てに無い"},
    409: {"description": "同じ ID で内容が違う、今の状態からは進めない、または取り下げられた"},
    422: {"description": "形か時刻が合わない"},
})
async def report_work(
    assignment_id: str, body: WorkReport, worker: CurrentWorker, response: Response,
) -> ReportResult:
    """追記だけで残す。同じ report_id は 1 回だけ記録する。"""
    assignment = state.assignments.get(assignment_id)
    if not assignment or worker.worker_id not in assignment.worker_ids:
        raise HTTPException(404, detail="Assignment not found")
    if assignment.lead_worker_id != worker.worker_id:
        raise HTTPException(403, detail="Only the lead worker can report")
    if known := state.work_reports.get(body.report_id):
        if not known.matches(assignment_id, body):
            raise HTTPException(409, detail="report_id is already used by a different report")
        response.status_code = 200
        return known.result()
    if body.kind not in _NEXT.get(assignment.state, set()):
        raise HTTPException(409, detail=f"Cannot report {body.kind}: the assignment is {assignment.state}")
    received_at = _now()
    if body.occurred_at > received_at + _MAX_AHEAD:
        raise HTTPException(422, detail="occurred_at is more than 5 minutes ahead")
    # 割り当て直した作業では、前の割り当ての報告とも比べる
    if any(r.occurred_at > body.occurred_at for r in state.work_reports.values() if r.task_id == assignment.task_id):
        raise HTTPException(422, detail="occurred_at is before the previous report of the task")

    # ここから先は失敗しない。断るときに、一部だけが変わることは無い
    report = RecordedReport(
        assignment_id=assignment_id, task_id=assignment.task_id, worker_id=worker.worker_id,
        received_at=received_at, **body.model_dump(),
    )
    state.work_reports[report.report_id] = report
    state.task_events.append(report.to_event())
    assignment.state = AssignmentState(STATE_AFTER[report.kind])
    _apply(report)
    if report.kind == ReportKind.COMPLETED:
        resolve_finished_issues(report)
    state.auto_due = True
    logger.info("task %s: %s (assignment=%s)", report.kind, report.task_id, assignment_id)
    return report.result()


def _apply(report: RecordedReport) -> None:
    """報告を作業と WorkOrder に映す。失敗では作業を終わりにしない。"""
    task = state.service_tasks[report.task_id]
    wo = state.work_orders[task.work_order_id]
    at = report.occurred_at.replace(tzinfo=None)  # 作業と WorkOrder の時刻は、時差の無い UTC
    if report.kind == ReportKind.STARTED:
        start_order(wo, at)
    elif report.kind == ReportKind.COMPLETED:
        task.is_completed, task.completed_at = True, at
        finish_order_if_done(wo)
