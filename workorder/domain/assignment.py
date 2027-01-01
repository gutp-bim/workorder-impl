"""担い手の登録と、作業の割り当て。"""
from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Annotated, Self

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from .work_hours import WorkHours
from .workorder import WorkType


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ── 担い手 ────────────────────────────────────────────────────────────────────

class WorkerKind(StrEnum):
    HUMAN = "human"
    ROBOT = "robot"


def _check_unique(values: list) -> list:
    if len(set(values)) != len(values):
        raise ValueError("must be unique")
    return values


BuildingIds = Annotated[list[Annotated[str, Field(min_length=1)]], AfterValidator(_check_unique)]
WorkTypes = Annotated[list[WorkType], AfterValidator(_check_unique)]


class WorkerCreate(BaseModel):
    """氏名は持たない。誰かは、トークンの `sub` だけで見分ける。"""
    model_config = ConfigDict(str_strip_whitespace=True)

    sub: str = Field(min_length=1, description="トークンの sub（重複は不可）")
    kind: WorkerKind
    active: bool = Field(True, description="無効にすると /my を使えず、新しく割り当てられない")
    # 自動の割り当ての条件。どれかが空の担い手は候補にならない。手動の割り当てには影響しない
    building_ids: BuildingIds | None = Field(None, description="担当のビルの業務 ID（重複は不可）")
    work_types: WorkTypes | None = Field(None, description="できる作業の種類（重複は不可）")
    work_hours: WorkHours | None = Field(None, description="勤務時間")


class WorkerUpdate(BaseModel):
    """省いた項目（null も同じ）は変えない。条件を消すときは、空の一覧を渡す。"""
    model_config = ConfigDict(str_strip_whitespace=True)

    kind: WorkerKind | None = None
    active: bool | None = None
    building_ids: BuildingIds | None = None
    work_types: WorkTypes | None = None
    work_hours: WorkHours | None = None


class Worker(WorkerCreate):
    worker_id: str


# ── 割り当て ──────────────────────────────────────────────────────────────────

class OpenState(StrEnum):
    """終わっていない割り当ての状態（IF-BSSP-034）。"""
    ASSIGNED = "assigned"
    IN_PROGRESS = "in_progress"
    INTERRUPTED = "interrupted"


class AssignmentState(StrEnum):
    ASSIGNED = "assigned"
    IN_PROGRESS = "in_progress"
    INTERRUPTED = "interrupted"
    COMPLETED = "completed"
    FAILED = "failed"  # 作業は終わっていない。割り当て直せる
    WITHDRAWN = "withdrawn"


class TaskAssignmentCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    task_id: str
    worker_ids: list[str] = Field(min_length=1, description="担い手の worker_id（重複は不可）")
    lead_worker_id: str = Field(description="代表。worker_ids の中の 1 人")
    work_type: WorkType | None = Field(None, description="作業の種類がまだ無いとき、ここで決める")
    building_id: str | None = Field(None, min_length=1, description="ビルの業務 ID がまだ無いとき、ここで決める")

    @model_validator(mode="after")
    def _check_workers(self) -> Self:
        if len(set(self.worker_ids)) != len(self.worker_ids):
            raise ValueError("worker_ids must be unique")
        if self.lead_worker_id not in self.worker_ids:
            raise ValueError("lead_worker_id must be one of worker_ids")
        return self


class TaskAssignment(BaseModel):
    """保存する割り当て。担い手に見せる形は `Assignment`。"""
    assignment_id: str
    task_id: str
    worker_ids: list[str]
    lead_worker_id: str
    state: AssignmentState = AssignmentState.ASSIGNED
    assigned_at: AwareDatetime = Field(default_factory=_now)
    withdrawn_at: AwareDatetime | None = None

    @property
    def is_open(self) -> bool:
        return self.state in set(OpenState)


class Assignment(BaseModel):
    """担い手に見せる割り当て（IF-BSSP-034 の Assignment）。

    契約に無い項目を足さない。ほかの担い手・申請者・連絡先・本文・受付番号は見せない。
    """
    model_config = ConfigDict(extra="forbid")

    assignment_id: str = Field(min_length=1)
    work_order_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    work_type: WorkType
    building_id: str = Field(min_length=1)
    space_iri: str | None
    equipment_iri: str | None
    due_at: AwareDatetime | None
    planned_minutes: float | None = Field(gt=0)
    assigned_at: AwareDatetime
    is_lead: bool
    headcount: int = Field(ge=1)
    state: OpenState


class AssignmentList(BaseModel):
    items: list[Assignment]
