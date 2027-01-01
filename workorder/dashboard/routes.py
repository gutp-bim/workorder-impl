"""IF-OPS-001 — 運用ダッシュボード: 業務フローの集約と、画面からの操作 (FUN-OPS-001/002/003)"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field, ValidationError

from .. import state
from ..api import issues, obs, tickets, workorders
from ..domain.issue import IssueStatus
from ..domain.observation import Report
from ..domain.ticket import (
    Estimate,
    EstimateCreate,
    EstimateStatus,
    Ticket,
    TicketCreate,
    priority_level,
    priority_of_severity,
)
from ..domain.workorder import ServiceTaskCreate, WorkOrder

router = APIRouter(prefix="/ops", tags=["dashboard"])


def _is_overdue(ticket: Ticket, wos: list[WorkOrder], now: datetime) -> bool:
    if not ticket.due_at or (wos and all(wo.work_order_status == "Completed" for wo in wos)):
        return False
    due = ticket.due_at if ticket.due_at.tzinfo else ticket.due_at.replace(tzinfo=timezone.utc)
    return due < now


def _build_flows() -> list[dict]:
    """Issue ごとに Ticket → WorkOrder → Payment の連鎖をまとめる。"""
    tickets_by_issue = defaultdict(list)
    for ticket in state.tickets.values():
        for issue_id in ticket.addresses_issue_ids:
            tickets_by_issue[issue_id].append(ticket)
    wos_by_ticket = defaultdict(list)
    for wo in state.work_orders.values():
        if wo.ticket_id:
            wos_by_ticket[wo.ticket_id].append(wo)
    payments_by_wo = defaultdict(list)
    for payment in state.payments.values():
        payments_by_wo[payment.applies_to_work_order_id].append(payment)
    estimates_by_ticket = defaultdict(list)
    for estimate in state.estimates.values():
        estimates_by_ticket[estimate.ticket_id].append(estimate.estimate_status)
    now = datetime.now(timezone.utc)

    flows = []
    for issue in state.issues.values():
        issue_tickets = tickets_by_issue[issue.issue_id]
        issue_wos = [wo for t in issue_tickets for wo in wos_by_ticket[t.ticket_id]]
        flags = set()
        if issue.issue_status == "PendingReview":
            flags.add("pending_review")
        if issue.issue_status != IssueStatus.RESOLVED:
            for ticket in issue_tickets:
                statuses, wos = estimates_by_ticket[ticket.ticket_id], wos_by_ticket[ticket.ticket_id]
                if not wos and EstimateStatus.DRAFT in statuses and EstimateStatus.APPROVED not in statuses:
                    flags.add("approval_wait")
                if _is_overdue(ticket, wos, now):
                    flags.add("overdue")
        report = state.inquiry_reports.get(issue.issue_id)
        if report and report.status == "failed":
            flags.add("report_failed")
        for wo in issue_wos:
            paid = any(p.payment_status == "Paid" for p in payments_by_wo[wo.work_order_id])
            if wo.work_order_status == "Completed" and not paid:
                flags.add("unpaid")
        # Ticket がまだ無ければ、作ったときに付く優先度で見せる
        priority = min((t.priority for t in issue_tickets), default=priority_of_severity(
            [issue.inquiry.severity if issue.inquiry else None]))
        flows.append(jsonable_encoder({
            "flow_id": issue.issue_id,
            "issue": issue,
            "tickets": issue_tickets,
            "work_orders": issue_wos,
            "payments": [p for wo in issue_wos for p in payments_by_wo[wo.work_order_id]],
            "problem_flags": sorted(flags),
            "priority_level": priority_level(priority),
            "inquiry_report": report,
            "can_look_up": bool(state.portal and issue.inquiry and issue.inquiry.receipt_no),
            "can_report": issues.report_problem(issue) is None,
        }))
    return flows


def _pending_reports() -> list[Report]:
    """評価を待っていて、まだ Issue になっていない報告。

    pending_reports は通知の待ち行列で、通知すると外れるので、評価の記録で見分ける。
    記録の無い古い報告は、待ち行列にある間だけ出す。
    """
    taken = {issue.derived_from_id for issue in state.issues.values()}
    return [report for id_, report in state.reports.items()
            if id_ not in taken and (report.evaluated is False or id_ in state.pending_reports)]


@router.get("/flows")
async def list_flows(status: str = "all", flow_type: str | None = Query(None, alias="type")) -> dict:
    return {"flows": _build_flows(), "filter": {"status": status, "type": flow_type},
            "pending_reports": _pending_reports()}


@router.get("/flows/{flow_id}")
async def get_flow(flow_id: str) -> dict:
    flow = next((f for f in _build_flows() if f["flow_id"] == flow_id), None)
    if not flow:
        raise HTTPException(404, detail="Flow not found")
    return flow


@router.get("/flows/{flow_id}/timeline")
async def get_flow_timeline(flow_id: str) -> dict:
    """FUN-OPS-002 — 状態遷移の記録はまだ無いので、空を返す。"""
    return {"flowId": flow_id, "timeline": []}


@router.get("/problems")
async def list_problems() -> dict:
    return {"problems": [f for f in _build_flows() if f["problem_flags"]]}


@router.get("/work-orders")
async def list_work_orders() -> list[WorkOrder]:
    return await workorders.list_work_orders()


@router.post("/work-orders/{wo_id}/tasks", status_code=201)
async def add_task(wo_id: str, body: ServiceTaskCreate) -> WorkOrder:
    return await workorders.add_task(wo_id, body)


@router.get("/tickets/{ticket_id}/estimates")
async def list_ticket_estimates(ticket_id: str) -> list[Estimate]:
    return await tickets.list_ticket_estimates(ticket_id)


class OpsAction(BaseModel):
    targetType: str
    targetId: str | None = None
    action: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


# 画面から実行できる操作。(対象, 操作) → 対象の ID と payload を受け取る処理。作成には操作の名前が無い
_ACTIONS: dict[tuple[str, str | None], Callable[[str, dict], Awaitable[Any]]] = {
    ("issue", "review"): lambda id_, p: issues.review_issue(id_, issues.ReviewBody.model_validate(p)),
    ("issue", "resolve"): lambda id_, p: issues.resolve_issue(id_, issues.ResolveBody.model_validate(p)),
    ("issue", "report"): lambda id_, p: issues.request_report(id_, issues.ReportBody.model_validate(p)),
    ("workorder", "complete-emergency"): lambda id_, p: workorders.complete_emergency_work_order(id_),
    ("estimate", "approve"): lambda id_, p: tickets.approve_estimate(id_),
    ("report", "approve"): lambda id_, p: obs.approve_report(id_),
    ("report", "evaluate"): lambda id_, p: obs.evaluate_report(id_),
    ("ticket", "raise-priority"): lambda id_, p: tickets.raise_priority(id_),
    ("ticket_create", None): lambda id_, p: tickets.create_ticket(TicketCreate.model_validate(p), Response()),
    ("estimate_create", None): lambda id_, p: tickets.create_estimate(EstimateCreate.model_validate(p)),
}


@router.post("/actions")
async def post_action(body: OpsAction) -> dict:
    """FUN-OPS-003 — 画面の操作を、対応する業務の処理に渡す。"""
    creates = body.targetType.endswith("_create")
    handler = _ACTIONS.get((body.targetType, None if creates else body.action))
    if not handler or not (creates or body.targetId):
        raise HTTPException(400, detail=f"Unknown action: {body.targetType}/{body.action}")
    try:
        result = await handler(body.targetId or "", body.payload)
    except ValidationError as exc:
        raise RequestValidationError(exc.errors(include_url=False, include_context=False)) from exc
    return {"accepted": True, "result": jsonable_encoder(result) or {}}
