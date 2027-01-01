"""実施記録（IF-BSSP-035 の WorkRecord・ExportMeta）と、作業の出来事を 1 作業 1 行にまとめる規則。"""
from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from .assignment import WorkerKind
from .task_event import TaskEvent, TaskEventKind
from .work_report import FailureReason, InterruptionReason, ZonedTime
from .workorder import ServiceTask, WorkType, sbr_iri


class Outcome(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"  # 取り消しの操作がまだ無いので、今は出ない
    CLOSED = "closed"  # 担い手の完了の報告が無いまま、管理者が閉じた
    OPEN = "open"


class Performer(BaseModel):
    kind: WorkerKind
    headcount: int = Field(ge=1)


class Interruption(BaseModel):
    reason: InterruptionReason
    started_at: AwareDatetime
    ended_at: AwareDatetime | None = None


class WorkRecord(BaseModel):
    """契約に無い項目を足さない。担い手の ID・題名・受付番号・自由文は出さない。"""
    model_config = ConfigDict(extra="forbid")

    record_id: str = Field(min_length=1)
    synthetic: bool
    work_type: WorkType | None
    origin: Literal["inquiry", "periodic", "fault", "manual"]
    demand_ref: str | None
    building_id: str = Field(min_length=1)
    space_iri: str | None
    equipment_iri: str | None
    performer: Performer | None
    reassigned: int = Field(ge=0)
    created_at: AwareDatetime
    due_at: AwareDatetime | None
    assigned_at: AwareDatetime | None
    started_at: AwareDatetime | None
    ended_at: AwareDatetime | None
    work_minutes: int | float | None
    interruptions: list[Interruption]
    outcome: Outcome
    failure_reason: FailureReason | None


def summarize(task: ServiceTask, events: Iterable[TaskEvent], synthetic: bool) -> WorkRecord:
    """1 つの作業の出来事を、記録した順に見て 1 行にする。events には task.created が要る。"""
    created: TaskEvent | None = None
    assigned_at = started_at = ended_at = None
    performer: Performer | None = None
    assigned = 0
    running_since: datetime | None = None  # 作業中の区間の始まり
    worked = timedelta()
    interruptions: list[Interruption] = []
    outcome, failure_reason = Outcome.OPEN, None

    def stop(at: datetime) -> None:
        nonlocal running_since, worked
        if running_since is not None:
            # 取り下げはサーバの時計、報告は端末の時計なので、終わりが前になることがある
            worked += max(at - running_since, timedelta())
            running_since = None

    def end_interruption(at: datetime) -> None:
        if interruptions and interruptions[-1].ended_at is None:
            interruptions[-1].ended_at = at

    for event in events:
        at = event.occurred_at
        match event.kind:
            case TaskEventKind.CREATED:
                created = event
            case TaskEventKind.ASSIGNED:
                assigned += 1
                assigned_at = assigned_at or at
                lead = event.body["lead_worker_id"]
                kind = next(w["kind"] for w in event.body["workers"] if w["worker_id"] == lead)
                performer = Performer(kind=kind, headcount=event.body["headcount"])
                outcome, ended_at, failure_reason = Outcome.OPEN, None, None  # 前の失敗は途中の出来事になる
            case TaskEventKind.WITHDRAWN:
                stop(at)  # 中断は終わらせない
            case TaskEventKind.STARTED | TaskEventKind.RESUMED:
                started_at = started_at or at
                end_interruption(at)
                running_since = at
            case TaskEventKind.INTERRUPTED:
                stop(at)
                interruptions.append(Interruption(reason=event.body["reason"], started_at=at))
            case TaskEventKind.COMPLETED:
                stop(at)
                outcome, ended_at = Outcome.COMPLETED, at
            case TaskEventKind.FAILED:
                stop(at)
                end_interruption(at)
                outcome, ended_at, failure_reason = Outcome.FAILED, at, event.body["reason"]
            case TaskEventKind.CLOSED:
                end_interruption(at)
                outcome, ended_at, failure_reason = Outcome.CLOSED, at, None

    minutes = None
    if started_at and outcome in (Outcome.COMPLETED, Outcome.FAILED):
        minutes = worked / timedelta(minutes=1)
        minutes = int(minutes) if minutes.is_integer() else minutes
    return WorkRecord(
        record_id=task.task_id, synthetic=synthetic, work_type=task.work_type,
        origin=created.body["origin"], demand_ref=created.body["demand_ref"], building_id=task.building_id,
        space_iri=sbr_iri(task.performed_at), equipment_iri=sbr_iri(task.performed_on),
        performer=performer, reassigned=max(assigned - 1, 0),
        created_at=created.occurred_at, due_at=created.body["due_at"], assigned_at=assigned_at,
        started_at=started_at, ended_at=ended_at, work_minutes=minutes, interruptions=interruptions,
        outcome=outcome, failure_reason=failure_reason,
    )


# ── 書き出し ──────────────────────────────────────────────────────────────────

class Period(BaseModel):
    """発生の時刻の範囲（from 以上 to 未満）。"""
    model_config = ConfigDict(extra="forbid")

    from_: ZonedTime = Field(alias="from")
    to: ZonedTime

    @model_validator(mode="after")
    def _check_order(self) -> Self:
        if self.from_ >= self.to:
            raise ValueError("from must be before to")
        return self

    def __contains__(self, at: datetime) -> bool:
        return self.from_ <= at < self.to


class ExportRequest(BaseModel):
    """書き出す場所は指定できない。"""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    period: Period
    building_ids: list[Annotated[str, Field(min_length=1)]] = Field(
        min_length=1, description="ビルの業務 ID（重複は不可）", json_schema_extra={"uniqueItems": True})

    @model_validator(mode="after")
    def _check_buildings(self) -> Self:
        if len(set(self.building_ids)) != len(self.building_ids):
            raise ValueError("building_ids must be unique")
        return self


class ExportMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["work-records/1"] = "work-records/1"
    synthetic: bool
    building_ids: list[str]
    period: Period
    exported_at: AwareDatetime
    record_count: int
    records_sha256: str
    source_version: str = Field(min_length=1)


class ExportResult(BaseModel):
    directory: str = Field(description="WO_EXPORT_DIR の下にできたディレクトリの名前")
    record_count: int
    records_sha256: str
    unknown_building_count: int = Field(description="期間内に発生したが、ビルが分からず出せなかった作業の件数")
