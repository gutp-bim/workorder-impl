"""IF-WO-001/002 — WorkOrder 管理"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import NamedTuple

from fastapi import APIRouter, HTTPException, Response

from .. import external_ref, state
from ..domain import topics
from ..domain.issue import InquiryOrigin, Issue
from ..domain.task_event import TaskEvent, TaskEventKind
from ..domain.ticket import Estimate, Ticket, priority_of_severity
from ..domain.workorder import (
    AutoSource,
    Booking,
    BookingCreate,
    BookingStatus,
    EmergencyWorkOrderCreate,
    ServiceTask,
    ServiceTaskCreate,
    WorkOrder,
    WorkOrderCreate,
    WorkOrderStatus,
)
from ..tasks.intake import DEFAULT_CATEGORIES
from .assignments import refuse_if_assigned
from .building_settings import settings_of

logger = logging.getLogger(__name__)
router = APIRouter(tags=["workorders"])


def inquiries_of(ticket: Ticket) -> list[InquiryOrigin]:
    issues = (state.issues.get(id_) for id_ in ticket.addresses_issue_ids)
    return [i.inquiry for i in issues if i and i.inquiry]


def _origin(wo: WorkOrder, ticket: Ticket | None) -> str:
    """作業の起点。上から順に見る。"""
    if wo.external_ref or (ticket and (ticket.external_ref or ticket.schedule_id)):
        return "periodic"
    if ticket and inquiries_of(ticket):
        return "inquiry"
    issues = [state.issues.get(id_) for id_ in ticket.addresses_issue_ids] if ticket else []
    if any(i and i.derived_from_type == "IoTEvent" for i in issues):
        return "fault"
    return "manual"


def due_at(wo: WorkOrder) -> datetime | None:
    """Ticket の期限。時差が無ければ UTC とみなす。"""
    ticket = state.tickets.get(wo.ticket_id) if wo.ticket_id else None
    due = ticket.due_at if ticket else None
    return due.replace(tzinfo=timezone.utc) if due and due.tzinfo is None else due


def _new_task(
    wo: WorkOrder, body: ServiceTaskCreate, origin: str, due: datetime | None = None, at: datetime | None = None,
    worker_title: str | None = None, auto_source: AutoSource | None = None,
) -> tuple[ServiceTask, TaskEvent]:
    """作業と、その発生の出来事を作って WorkOrder に付ける。作業を作る道は、すべてここを通る。保存は呼ぶ側がする。

    worker_title は担い手に見せる。システムが作った題名だけを渡し、自由入力の題名は渡さない。
    """
    task = ServiceTask(
        task_id=str(uuid.uuid4()), work_order_id=wo.work_order_id, worker_title=worker_title,
        auto_source=auto_source, **body.model_dump(),
    )
    event = TaskEvent(
        kind=TaskEventKind.CREATED, task_id=task.task_id, occurred_at=at or datetime.now(timezone.utc),
        body={"origin": origin, "demand_ref": wo.external_ref, "due_at": due.isoformat() if due else None},
    )
    wo.task_ids.append(task.task_id)
    return task, event


def _add_task(
    wo: WorkOrder, body: ServiceTaskCreate, worker_title: str | None = None, auto_source: AutoSource | None = None,
    at: datetime | None = None,
) -> None:
    """作業を足し、発生の出来事を残す。"""
    ticket = state.tickets.get(wo.ticket_id) if wo.ticket_id else None
    task, event = _new_task(
        wo, body, _origin(wo, ticket), due_at(wo), at, worker_title=worker_title, auto_source=auto_source)
    state.service_tasks[task.task_id] = task
    state.task_events.append(event)


def _close_task(task: ServiceTask, via: str) -> None:
    """運用者の操作で作業を閉じる。既に終わっている作業には、出来事を足さない。"""
    if not task.is_completed:
        state.task_events.append(TaskEvent(kind=TaskEventKind.CLOSED, task_id=task.task_id, body={"via": via}))
    task.is_completed = True
    task.completed_at = datetime.utcnow()


def start_order(wo: WorkOrder, at: datetime) -> None:
    """最初の着手で WorkOrder を進める。at は、ほかの項目と同じ時差の無い UTC。"""
    if wo.work_order_status == WorkOrderStatus.OPEN:
        wo.work_order_status = WorkOrderStatus.IN_PROGRESS
        wo.started_at = at


def finish_order_if_done(wo: WorkOrder) -> None:
    """すべての作業が終わっていれば WorkOrder も完了にする。終わりの時刻は、最後に終わった作業の時刻。"""
    tasks = [state.service_tasks[tid] for tid in wo.task_ids]
    if all(t.is_completed for t in tasks):
        wo.work_order_status = WorkOrderStatus.COMPLETED
        wo.done_at = max((t.completed_at for t in tasks if t.completed_at), default=datetime.utcnow())


def _build_work_order(body: WorkOrderCreate) -> WorkOrder:
    wo_id = str(uuid.uuid4())
    record = WorkOrder(
        work_order_id=wo_id,
        ticket_id=body.ticket_id,
        title=body.title,
        work_order_type=body.work_order_type,
        description=body.description,
        external_ref=body.external_ref,
    )
    state.work_orders[wo_id] = record
    created_at = record.created_at.replace(tzinfo=timezone.utc)  # 一緒に頼まれた作業は、同時に発生したとみなす
    for task in body.tasks:
        # 定期の業務（計画の番号つき）のうち、今「入」のビルのものは、自動の割り当ての対象にする
        periodic = body.external_ref is not None and settings_of(task.building_id).auto_assign
        _add_task(record, task, auto_source="periodic" if periodic else None, at=created_at)
    return record


def _task_for_inquiries(inquiries: list[InquiryOrigin]) -> ServiceTaskCreate:
    """問合せに対応する最初の作業。

    題名は種別の表示名だけから作る。Issue や Ticket の題名には受付番号や本文が入りうるので写さない。
    """
    def agreed(values: list[str | None]) -> str | None:
        """すべての問合せで同じ値。食い違えば None。"""
        return values[0] if len(set(values)) == 1 else None

    # 表に無い種別コードは、外から来た文字列なので使わない
    labels = dict.fromkeys(DEFAULT_CATEGORIES[q.category][0] for q in inquiries if q.category in DEFAULT_CATEGORIES)
    return ServiceTaskCreate(
        title=f"問合せの対応（{'・'.join(labels)}）" if labels else "問合せの対応",
        building_id=agreed([q.building_id.strip() or None for q in inquiries]),
        performed_at=agreed([q.location_dt_id if q.location_level != "device" else None for q in inquiries]),
        performed_on=agreed([q.location_dt_id if q.location_level == "device" else None for q in inquiries]),
    )


class InquiryWork(NamedTuple):
    """受付から作る一式。取り込みが、受付・Issue と一緒に保存する。"""
    ticket: Ticket
    work_order: WorkOrder
    task: ServiceTask
    created: TaskEvent


def work_for_inquiry(issue: Issue, at: datetime) -> InquiryWork | None:
    """自動の割り当てが「入」のビルの新しい受付から作る一式。対象でなければ None。state は変えない。"""
    inquiry = issue.inquiry
    if not inquiry or not settings_of(inquiry.building_id).auto_assign:
        return None
    body = _task_for_inquiries([inquiry])
    body.work_type = state.auto.work_types.get(inquiry.category) if inquiry.category else None
    created_at = at.astimezone(timezone.utc).replace(tzinfo=None)  # ほかの記録と同じ、時差の無い UTC
    ticket = Ticket(
        ticket_id=str(uuid.uuid4()), title=body.title, addresses_issue_ids=[issue.issue_id], created_at=created_at,
        priority=priority_of_severity([inquiry.severity]),
    )
    wo = WorkOrder(
        work_order_id=str(uuid.uuid4()), ticket_id=ticket.ticket_id, title=body.title,
        work_order_type="CorrectiveMaintenance", created_at=created_at,
    )
    task, event = _new_task(wo, body, "inquiry", at=at, worker_title=body.title, auto_source="inquiry")
    return InquiryWork(ticket, wo, task, event)


def _work_order_from_intake(ticket: Ticket) -> WorkOrder | None:
    """受付の取り込みが、この Ticket と一緒に作った WorkOrder。"""
    orders = (state.work_orders[t.work_order_id] for t in state.service_tasks.values() if t.auto_source == "inquiry")
    return next((wo for wo in orders if wo.ticket_id == ticket.ticket_id), None)


async def on_estimate_approved(estimate: Estimate) -> WorkOrder | None:
    """Estimate 承認で WorkOrder を自動生成し通知する (FUN-WO-001)."""
    ticket = state.tickets.get(estimate.ticket_id)
    if not ticket:
        logger.warning("ticket %s not found, skipping WO creation", estimate.ticket_id)
        return None
    if existing := _work_order_from_intake(ticket):
        logger.info("ticket %s already has the work order %s from the intake", ticket.ticket_id, existing.work_order_id)
        return existing
    wo = _build_work_order(WorkOrderCreate(
        ticket_id=ticket.ticket_id,
        title=ticket.title,
        work_order_type="CorrectiveMaintenance",
        description=estimate.description,
    ))
    if inquiries := inquiries_of(ticket):
        task = _task_for_inquiries(inquiries)
        _add_task(wo, task, worker_title=task.title)
    else:
        _add_task(wo, ServiceTaskCreate(title=ticket.title))
    from ..tasks.notify import enqueue
    enqueue(topics.WO_ASSIGNED, wo.model_dump_json())
    logger.info("wo.assigned: %s (ticket=%s)", wo.work_order_id, ticket.ticket_id)
    return wo


@router.post("/work-orders", status_code=201, responses=external_ref.RESPONSES)
async def create_work_order(body: WorkOrderCreate, response: Response) -> WorkOrder:
    if known := external_ref.find("work_order", body):
        response.status_code = 200
        return state.work_orders[known]
    record = _build_work_order(body)
    external_ref.remember("work_order", body, record.work_order_id)
    state.auto_due = True
    return record


@router.post("/work-orders/emergency", status_code=201)
async def create_emergency_work_order(body: EmergencyWorkOrderCreate) -> WorkOrder:
    wo_id = str(uuid.uuid4())
    wo = WorkOrder(
        work_order_id=wo_id,
        ticket_id=body.ticket_id,
        title=body.reason,
        work_order_type="EmergencyMaintenance",
        work_order_status=WorkOrderStatus.IN_PROGRESS,
        started_at=datetime.utcnow(),
    )
    state.work_orders[wo_id] = wo
    for task in body.tasks:
        _add_task(wo, task)
    from ..tasks.notify import enqueue
    enqueue(topics.WO_ASSIGNED, wo.model_dump_json())
    logger.info("emergency wo created: %s", wo_id)
    return wo


@router.get("/work-orders")
async def list_work_orders() -> list[WorkOrder]:
    return list(state.work_orders.values())


@router.get("/work-orders/{wo_id}")
async def get_work_order(wo_id: str) -> WorkOrder:
    record = state.work_orders.get(wo_id)
    if not record:
        raise HTTPException(404, detail="WorkOrder not found")
    return record


@router.post("/work-orders/{wo_id}/tasks", status_code=201)
async def add_task(wo_id: str, body: ServiceTaskCreate) -> WorkOrder:
    wo = state.work_orders.get(wo_id)
    if not wo:
        raise HTTPException(404, detail="WorkOrder not found")
    if wo.work_order_status == WorkOrderStatus.COMPLETED:
        raise HTTPException(409, detail="Completed WorkOrder にタスクを追加できません")
    _add_task(wo, body)
    return wo


@router.patch("/work-orders/{wo_id}/tasks/{task_id}/complete")
async def complete_task(wo_id: str, task_id: str) -> WorkOrder:
    wo = state.work_orders.get(wo_id)
    task = state.service_tasks.get(task_id)
    if not wo or not task:
        raise HTTPException(404)
    refuse_if_assigned([task])
    start_order(wo, datetime.utcnow())
    _close_task(task, "complete")
    finish_order_if_done(wo)
    return wo


@router.patch("/work-orders/{wo_id}/complete-emergency")
async def complete_emergency_work_order(wo_id: str) -> WorkOrder:
    wo = state.work_orders.get(wo_id)
    if not wo:
        raise HTTPException(404, detail="WorkOrder not found")
    if wo.work_order_type != "EmergencyMaintenance":
        raise HTTPException(409, detail="WorkOrder is not an emergency work order")
    if wo.work_order_status != WorkOrderStatus.COMPLETED:
        tasks = [state.service_tasks[tid] for tid in wo.task_ids]
        refuse_if_assigned(tasks)
        for task in tasks:
            if not task.is_completed:
                _close_task(task, "complete-emergency")
    wo.work_order_status = WorkOrderStatus.COMPLETED
    wo.done_at = datetime.utcnow()
    from ..tasks.notify import enqueue
    enqueue(topics.WO_EMERGENCY_COMPLETED, wo.model_dump_json())
    logger.info("emergency wo completed: %s", wo_id)
    return wo


def _bookings_overlap(wo_id: str, start: datetime, end: datetime) -> bool:
    for b in state.bookings.values():
        if b.work_order_id != wo_id:
            continue
        if start < b.scheduled_end and end > b.scheduled_start:
            return True
    return False


@router.post("/bookings", status_code=201)
async def create_booking(body: BookingCreate) -> Booking:
    if _bookings_overlap(body.work_order_id, body.scheduled_start, body.scheduled_end):
        raise HTTPException(409, detail="Booking conflict: overlapping time slot for this WorkOrder")
    record = Booking(booking_id=str(uuid.uuid4()), **body.model_dump())
    state.bookings[record.booking_id] = record
    return record


@router.patch("/bookings/{booking_id}/confirm")
async def confirm_booking(booking_id: str) -> Booking:
    booking = state.bookings.get(booking_id)
    if not booking:
        raise HTTPException(404, detail="Booking not found")
    if booking.booking_status != BookingStatus.TENTATIVE:
        raise HTTPException(409, detail="Only Tentative bookings can be confirmed")
    booking.booking_status = BookingStatus.CONFIRMED
    wo = state.work_orders.get(booking.work_order_id)
    if wo and wo.work_order_status == WorkOrderStatus.OPEN:
        wo.work_order_status = WorkOrderStatus.IN_PROGRESS
        wo.started_at = datetime.utcnow()
    return booking
