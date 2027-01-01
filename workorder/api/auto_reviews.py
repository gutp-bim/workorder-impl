"""人の確認待ちの作業の一覧と、種類・場所を決めて自動の割り当てに戻す操作。"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from .. import state
from ..domain.auto_decision import AutoDecision, DecisionReason, DecisionResult
from ..domain.workorder import AutoSource, ServiceTask, WorkType
from ..tasks import auto_assign
from ..tasks.intake import DEFAULT_CATEGORIES
from .auto_decisions import record
from .building_settings import settings_of

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auto-reviews", tags=["auto-assign"])


class AutoReview(BaseModel):
    """確認待ちの作業 1 件。受付番号と、自由入力の題名・説明は返さない（Issue の画面で見る）。"""
    task_id: str
    work_order_id: str
    issue_id: str | None = Field(description="起点の問合せの Issue。定期の業務では null")
    building_id: str
    auto_assign: bool = Field(description="ビルの自動の割り当て。false の間は進められない")
    reason: DecisionReason
    created_at: AwareDatetime = Field(description="作業が発生した時刻")
    auto_source: AutoSource
    category: str | None = Field(description="問合せの種別の表示名。表に無い種別は、その符号")
    work_type: WorkType | None
    location: str | None = Field(description="場所の表示名か ID")
    location_dt_id: str | None = Field(description="今の作業の場所（ビル・フロア・スペース・機器）の dtId")


class ReleaseBody(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    work_type: WorkType
    location_dt_id: str | None = Field(
        min_length=1,
        description="作業のビルか、その中のフロア・スペース・機器の dtId。null は「場所なし」。省略はできない")


def _view(task: ServiceTask, decision: AutoDecision) -> AutoReview:
    wo = state.work_orders[task.work_order_id]
    ticket = state.tickets.get(wo.ticket_id) if task.auto_source == "inquiry" else None
    inquiry = auto_assign.inquiry_of(task)
    dt_id = task.performed_on or task.performed_at
    if inquiry and not auto_assign.is_released(state.auto_decisions[task.task_id]):
        location = inquiry.location_name or inquiry.location_id
    else:  # 人が場所を決めた後は、受付の場所でなく、作業の場所を見せる
        place = state.topology.find_work_place(task.building_id, dt_id) if dt_id else None
        location = place[1] if place else dt_id
    category = inquiry.category if inquiry else None
    return AutoReview(
        task_id=task.task_id, work_order_id=wo.work_order_id,
        issue_id=next(iter(ticket.addresses_issue_ids), None) if ticket else None,
        building_id=task.building_id, auto_assign=settings_of(task.building_id).auto_assign,
        reason=decision.reason, created_at=wo.created_at.replace(tzinfo=timezone.utc), auto_source=task.auto_source,
        category=DEFAULT_CATEGORIES[category][0] if category in DEFAULT_CATEGORIES else category,
        work_type=task.work_type, location=location, location_dt_id=dt_id,
    )


@router.get("")
async def list_auto_reviews() -> list[AutoReview]:
    """発生した順に返す。"""
    found = [_view(task, decision) for task, decision in auto_assign.pending_reviews()]
    return sorted(found, key=lambda r: (r.created_at, r.task_id))


@router.post("/{task_id}/release", responses={
    404: {"description": "作業が無い"},
    409: {"description": "確認待ちでない、またはビルの自動の割り当てが「切」"},
    422: {"description": "形が合わない、または作業のビルの中の場所でない"},
})
async def release_auto_review(task_id: str, body: ReleaseBody, request: Request) -> AutoDecision:
    """作業の種類と場所を決めて、確認待ちを解く。続けて方策を動かし、この作業の最後の判断を返す。"""
    task = state.service_tasks.get(task_id)
    if not task:
        raise HTTPException(404, detail="Task not found")
    if not any(t is task for t, _ in auto_assign.pending_reviews()):
        raise HTTPException(409, detail="The task is not waiting for a review")
    if not settings_of(task.building_id).auto_assign:
        raise HTTPException(409, detail="auto_assign of the building is off: turn it on, or assign the task by hand")
    chosen, level = body.location_dt_id, None
    if chosen:
        place = state.topology.find_work_place(task.building_id, chosen)
        if not place:
            raise HTTPException(422, detail="location_dt_id is not the building, or a floor, a space or a device in it")
        level = place[0]

    # ここから先は失敗しない。断るときに、一部だけが変わることは無い
    task.work_type = body.work_type
    # 今の場所のままなら、場所と設備の両方が決まっている作業でも、片方を消さない
    if chosen is None or chosen not in (task.performed_at, task.performed_on):
        task.performed_at = chosen if level != "device" else None
        task.performed_on = chosen if level == "device" else None
    # 認証なしで動かしているときは、誰か分からない
    actor = getattr(request.state, "user", None) or "unauthenticated"
    record(AutoDecision(
        decided_at=datetime.now(timezone.utc), actor=actor, task_id=task_id, result=DecisionResult.RELEASED))
    logger.info("auto-assign: task %s released by %s", task_id, actor)
    auto_assign.run()  # 進めた記録を、割り当てより先に保存する。保存できなければ、応答の前の保存も失敗して 500 になる
    return state.auto_decisions[task_id][-1]
