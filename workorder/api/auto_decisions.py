"""自動の割り当ての判断の記録を読む口。書く口は無い。"""
from __future__ import annotations

from fastapi import APIRouter

from .. import state
from ..domain.auto_decision import AutoDecision

router = APIRouter(tags=["auto-assign"])


def record(decision: AutoDecision) -> None:
    """判断を足す。次の保存で、一緒に変えた業務の記録と同じトランザクションで書く。"""
    state.auto_decisions.setdefault(decision.task_id, []).append(decision)
    state.new_decisions.append(decision)


@router.get("/auto-decisions")
async def list_auto_decisions(task_id: str | None = None) -> list[AutoDecision]:
    """記録した順に返す。"""
    return list(state.store.read_decisions(task_id)) if state.store else []
