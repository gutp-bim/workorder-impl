"""IF-TICKET-001 — Ticket / Estimate 管理"""
from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, Response

from .. import external_ref, state
from ..domain.ticket import (
    Estimate,
    EstimateCreate,
    EstimateStatus,
    Ticket,
    TicketCreate,
    TicketUpdate,
    priority_of_severity,
    raised_priority,
)

router = APIRouter(tags=["tickets"])


@router.post("/tickets", status_code=201, responses=external_ref.RESPONSES)
async def create_ticket(body: TicketCreate, response: Response) -> Ticket:
    if known := external_ref.find("ticket", body):
        response.status_code = 200
        return state.tickets[known]
    record = Ticket(ticket_id=str(uuid.uuid4()), **body.model_dump(exclude_none=True))
    if body.priority is None:
        from .workorders import inquiries_of
        record.priority = priority_of_severity(q.severity for q in inquiries_of(record))
    state.tickets[record.ticket_id] = record
    external_ref.remember("ticket", body, record.ticket_id)
    return record


@router.get("/tickets")
async def list_tickets() -> list[Ticket]:
    return list(state.tickets.values())


@router.get("/tickets/{ticket_id}")
async def get_ticket(ticket_id: str) -> Ticket:
    record = state.tickets.get(ticket_id)
    if not record:
        raise HTTPException(404, detail="Ticket not found")
    return record


@router.patch("/tickets/{ticket_id}")
async def update_ticket(ticket_id: str, body: TicketUpdate) -> Ticket:
    """送った項目だけを変える。できている WorkOrder と作業の題名は変わらない。"""
    record = await get_ticket(ticket_id)
    for name in body.model_fields_set:
        setattr(record, name, getattr(body, name))
    return record


@router.patch("/tickets/{ticket_id}/raise-priority")
async def raise_priority(ticket_id: str) -> Ticket:
    """画面の優先度を 1 段上げる（P3 → P2 → P1）。"""
    record = await get_ticket(ticket_id)
    raised = raised_priority(record.priority)
    if raised is None:
        raise HTTPException(409, detail="Ticket already has the highest priority")
    record.priority = raised
    return record


@router.post("/estimates", status_code=201)
async def create_estimate(body: EstimateCreate) -> Estimate:
    if body.ticket_id not in state.tickets:
        raise HTTPException(404, detail="Ticket not found")
    record = Estimate(estimate_id=str(uuid.uuid4()), **body.model_dump())
    state.estimates[record.estimate_id] = record
    return record


@router.get("/tickets/{ticket_id}/estimates")
async def list_ticket_estimates(ticket_id: str) -> list[Estimate]:
    if ticket_id not in state.tickets:
        raise HTTPException(404, detail="Ticket not found")
    return [e for e in state.estimates.values() if e.ticket_id == ticket_id]


@router.patch("/estimates/{estimate_id}/approve")
async def approve_estimate(estimate_id: str) -> Estimate:
    record = state.estimates.get(estimate_id)
    if not record:
        raise HTTPException(404, detail="Estimate not found")
    if record.estimate_status == EstimateStatus.APPROVED:  # もう一度通すと、WorkOrder が 2 つできる
        raise HTTPException(409, detail="Estimate is already approved")
    record.estimate_status = EstimateStatus.APPROVED
    record.approved_at = datetime.utcnow()
    from .workorders import on_estimate_approved
    await on_estimate_approved(record)
    return record
