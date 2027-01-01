"""作業に起きた出来事 1 件。追記だけの表（store.py の `task_events`）に残す。"""
from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

from pydantic import AwareDatetime, BaseModel, Field


class TaskEventKind(StrEnum):
    CREATED = "task.created"
    CLOSED = "task.closed"  # 運用者が既存の口で閉じた。担い手の報告による完了ではない
    ASSIGNED = "task.assigned"
    WITHDRAWN = "task.withdrawn"  # 割り当てを取り下げた
    # 担い手の報告（work_report.py）
    STARTED = "task.started"
    INTERRUPTED = "task.interrupted"
    RESUMED = "task.resumed"
    COMPLETED = "task.completed"
    FAILED = "task.failed"


class TaskEvent(BaseModel):
    """body に、氏名・受付番号・題名・本文を入れない（後から消せないため）。"""
    kind: TaskEventKind
    task_id: str
    occurred_at: AwareDatetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    body: dict[str, Any]
