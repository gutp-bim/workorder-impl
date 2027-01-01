"""担い手による作業の進みの報告（IF-BSSP-034 の WorkReport・ReportResult）。"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    WithJsonSchema,
)

from .task_event import TaskEvent, TaskEventKind

_ZONED_TIME = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?(Z|[+-][0-9]{2}:[0-9]{2})"


class ReportKind(StrEnum):
    STARTED = "started"
    INTERRUPTED = "interrupted"
    RESUMED = "resumed"
    COMPLETED = "completed"
    FAILED = "failed"


class InterruptionReason(StrEnum):
    WAITING_PARTS = "waiting_parts"
    WAITING_PEOPLE = "waiting_people"
    EQUIPMENT_FAULT = "equipment_fault"
    ACCESS_BLOCKED = "access_blocked"
    END_OF_WORK_HOURS = "end_of_work_hours"
    OTHER = "other"


class FailureReason(StrEnum):
    LOCATION_UNKNOWN = "location_unknown"
    NO_ACCESS = "no_access"
    CANNOT_REPAIR = "cannot_repair"
    OTHER = "other"


def _check_zoned(value: Any) -> Any:
    """pydantic は数値や時差の無い形も時刻として読むので、先に形を確かめる。"""
    if not isinstance(value, str) or not re.fullmatch(_ZONED_TIME, value):
        raise ValueError("must be an RFC 3339 time with an offset")
    return value


def _to_utc(value: datetime) -> datetime:
    """UTC では表せない時刻（西暦 1 年や 9999 年の端）を、保存に失敗する前に断る。"""
    try:
        return value.astimezone(timezone.utc)
    except OverflowError:
        raise ValueError("out of range") from None


ZonedTime = Annotated[
    datetime, BeforeValidator(_check_zoned), AfterValidator(_to_utc),
    WithJsonSchema({"type": "string", "format": "date-time", "pattern": f"^{_ZONED_TIME}$"}),
]


# ── 要求 ─────────────────────────────────────────────────────────────────────

class _Report(BaseModel):
    model_config = ConfigDict(extra="forbid")

    report_id: str = Field(
        pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$", json_schema_extra={"format": "uuid"},
        description="報告する側が決める ID。同じ ID は 1 回だけ記録する",
    )
    occurred_at: ZonedTime = Field(description="起きた時刻。時差つき")


class ProgressReport(_Report):
    """理由を持たない報告。"""
    kind: Literal[ReportKind.STARTED, ReportKind.RESUMED, ReportKind.COMPLETED]


class InterruptionReport(_Report):
    kind: Literal[ReportKind.INTERRUPTED]
    reason: InterruptionReason


class FailureReport(_Report):
    kind: Literal[ReportKind.FAILED]
    reason: FailureReason


WorkReport = Annotated[ProgressReport | InterruptionReport | FailureReport, Field(discriminator="kind")]


# ── 応答と記録 ────────────────────────────────────────────────────────────────

class ReportedState(StrEnum):
    """報告した後の、割り当ての状態。"""
    IN_PROGRESS = "in_progress"
    INTERRUPTED = "interrupted"
    COMPLETED = "completed"
    FAILED = "failed"


STATE_AFTER = {
    ReportKind.STARTED: ReportedState.IN_PROGRESS,
    ReportKind.INTERRUPTED: ReportedState.INTERRUPTED,
    ReportKind.RESUMED: ReportedState.IN_PROGRESS,
    ReportKind.COMPLETED: ReportedState.COMPLETED,
    ReportKind.FAILED: ReportedState.FAILED,
}


class ReportResult(BaseModel):
    report_id: str = Field(json_schema_extra={"format": "uuid"})
    assignment_id: str = Field(min_length=1)
    state: ReportedState
    received_at: AwareDatetime


#: 報告を残す出来事の種類
EVENT_KINDS = {kind: TaskEventKind(f"task.{kind}") for kind in ReportKind}


class RecordedReport(BaseModel):
    """受け付けた報告。追記だけの `task_events` に出来事として残し、起動時にそこから戻す。"""
    report_id: str
    assignment_id: str
    task_id: str
    worker_id: str
    kind: ReportKind
    occurred_at: AwareDatetime
    reason: str | None = None
    received_at: AwareDatetime

    def matches(self, assignment_id: str, body: ProgressReport | InterruptionReport | FailureReport) -> bool:
        """同じ割り当て・同じ内容の送り直しか。時刻は瞬間で比べる。"""
        return (self.assignment_id, self.kind, self.occurred_at, self.reason) == (
            assignment_id, body.kind, body.occurred_at, getattr(body, "reason", None))

    def result(self) -> ReportResult:
        return ReportResult(
            report_id=self.report_id, assignment_id=self.assignment_id,
            state=STATE_AFTER[self.kind], received_at=self.received_at,
        )

    def to_event(self) -> TaskEvent:
        return TaskEvent(
            kind=EVENT_KINDS[self.kind], task_id=self.task_id, occurred_at=self.occurred_at,
            body=self.model_dump(mode="json", exclude={"kind", "task_id", "occurred_at"}),
        )

    @classmethod
    def from_event(cls, event: TaskEvent) -> RecordedReport:
        return cls(
            kind=ReportKind(event.kind.removeprefix("task.")), task_id=event.task_id,
            occurred_at=event.occurred_at, **event.body,
        )
