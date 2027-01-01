"""自動の割り当てと完了の判断か、人が確認待ちを進めた操作 1 件。

追記だけの表（store.py の `auto_decisions`）に残す。
"""
from __future__ import annotations

from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

ACTOR = "policy:auto"
RULE = "auto-assign/1"


class DecisionResult(StrEnum):
    ASSIGNED = "assigned"
    WITHDRAWN = "withdrawn"
    NEEDS_REVIEW = "needs_review"  # 人の確認待ち
    WAITING = "waiting"
    RELEASED = "released"  # 人が確認待ちを進めた
    ISSUE_RESOLVED = "issue_resolved"  # すべての作業が終わり、Issue を完了にした


class DecisionReason(StrEnum):
    # 取り下げ
    START_TIMEOUT = "start_timeout"
    # 人の確認待ち
    INVALID_DATA = "invalid_data"
    UNMAPPED_CATEGORY = "unmapped_category"
    UNKNOWN_LOCATION = "unknown_location"
    START_TIMEOUT_LIMIT = "start_timeout_limit"
    WORK_FAILED = "work_failed"
    # 待ち
    NO_QUALIFIED_WORKER = "no_qualified_worker"
    OUTSIDE_WORK_HOURS = "outside_work_hours"
    NO_FREE_WORKER = "no_free_worker"
    HEADCOUNT_SHORT = "headcount_short"


class AutoDecision(BaseModel):
    """氏名・受付番号・自由文を入れない（後から消せないため）。"""
    model_config = ConfigDict(frozen=True)

    decided_at: AwareDatetime
    actor: str = Field(ACTOR, description="方策か、確認待ちを進めた人のトークンの sub")
    rule: str = Field(RULE, description="規則の版")
    task_id: str
    result: DecisionResult
    reason: DecisionReason | None = Field(
        None, description="理由の符号。割り当て・Issue の完了・人の操作では null")
    assignment_id: str | None = Field(None, description="関係する割り当て。無ければ null")
    issue_id: str | None = Field(None, description="完了にした Issue。ほかの判断では null")
