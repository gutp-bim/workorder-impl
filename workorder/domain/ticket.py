"""
Ticket / Estimate スキーマ
OWL: gutp:Ticket, gutp:Estimate (core.ttl)

gutp:currncy は OWL 上のタイポ。本スキーマでは currency として正規化する。
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class EstimateStatus(StrEnum):
    DRAFT = "draft"
    SUBMITTED = "submitted"
    APPROVED = "approved"
    REJECTED = "rejected"


class TicketStatus(StrEnum):
    OPEN = "Open"
    IN_PROGRESS = "InProgress"
    PENDING_ESTIMATE = "PendingEstimate"
    PENDING_APPROVAL = "PendingApproval"
    CLOSED = "Closed"


# ── Estimate ──────────────────────────────────────────────────────────────────

class EstimateCreate(BaseModel):
    """gutp:Estimate 生成リクエスト。

    estimated_duration: gutp:estimatedDuration (xsd:duration) → ISO 8601 文字列（例: "P2D", "PT8H"）
    currency:           gutp:currncy (OWL typo) — ISO 4217 通貨コード（例: "JPY"）
    """
    model_config = ConfigDict(str_strip_whitespace=True)

    ticket_id: str = Field(description="紐づく Ticket ID")
    title: str = Field(description="gutp:title（必須）")
    estimated_cost: Decimal = Field(description="gutp:estimatedCost（必須）")
    estimated_duration: str = Field(description="gutp:estimatedDuration — ISO 8601 期間（例: 'P2D'）")
    currency: str = Field(default="JPY", description="gutp:currncy（OWL typo） — ISO 4217")
    description: str | None = Field(None, description="gutp:description")


class Estimate(EstimateCreate):
    """永続化済み Estimate。"""
    estimate_id: str = Field(description="gutp:estimateID")
    estimate_status: EstimateStatus = Field(EstimateStatus.DRAFT, description="gutp:estimateStatus")
    created_at: datetime = Field(default_factory=datetime.utcnow)
    approved_at: datetime | None = None


# ── Ticket ────────────────────────────────────────────────────────────────────

DEFAULT_PRIORITY = 50
# 問合せの重大度（3 が最も重い）に対応する優先度
_SEVERITY_PRIORITY = {3: 10, 2: DEFAULT_PRIORITY, 1: 90}


def priority_of_severity(severities: Iterable[int | None]) -> int:
    """最も重い重大度に合わせた優先度。重大度が分からなければ既定。"""
    return _SEVERITY_PRIORITY[max((s for s in severities if s), default=2)]


def priority_level(priority: int) -> Literal["P1", "P2", "P3"]:
    """画面に出す 3 段階。P1 が最も高い。"""
    return "P1" if priority <= 30 else "P2" if priority <= 70 else "P3"


def raised_priority(priority: int) -> int | None:
    """画面の段階を 1 つ上げた優先度。既に P1 なら None。"""
    return {"P1": None, "P2": _SEVERITY_PRIORITY[3], "P3": DEFAULT_PRIORITY}[priority_level(priority)]


class TicketCreate(BaseModel):
    """gutp:Ticket 生成リクエスト。

    addresses_issue_ids: gutp:addressesIssue（0以上） — Issue なし定型Ticket を許容。
    """
    model_config = ConfigDict(str_strip_whitespace=True)

    title: str = Field(description="gutp:title（必須）")
    addresses_issue_ids: list[str] = Field(
        default_factory=list,
        description="gutp:addressesIssue — 対応 Issue ID リスト（定型Ticketは空リスト可）",
    )
    priority: int | None = Field(
        None, description="gutp:ticketPriority — 数値（小=高優先）。省くと、対応する問合せの重大度から決める",
    )
    due_at: datetime | None = Field(None, description="gutp:dueAt — 対応目標期限")
    budget: Decimal | None = Field(None, description="gutp:budget — 予算上限")
    currency: str = Field(default="JPY", description="gutp:currncy（OWL typo）")
    description: str | None = Field(None, description="gutp:description")
    external_ref: str | None = Field(
        None, min_length=1, description="計画の番号。同じ番号・同じ内容の送り直しでは、新しく作らない",
    )


class TicketUpdate(BaseModel):
    """作った後の修正。送った項目だけを変える。期限・予算・説明は、null を送ると消える。

    優先度は「優先度を上げる」で変える。
    """
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    title: str = Field("", min_length=1, description="省くと変えない。空と null は不可")
    due_at: datetime | None = None
    budget: Decimal | None = Field(None, ge=0)
    description: str | None = None


class Ticket(TicketCreate):
    """永続化済み Ticket。"""
    ticket_id: str = Field(description="gutp:ticketID")
    priority: int = Field(DEFAULT_PRIORITY, description="gutp:ticketPriority — 数値（小=高優先）")
    ticket_status: TicketStatus = Field(TicketStatus.OPEN, description="gutp:ticketStatus")
    estimated_cost: Decimal | None = Field(None, description="gutp:estimatedCost（承認後集計）")
    actual_cost: Decimal | None = Field(None, description="gutp:actualCost（完了後集計）")
    schedule_id: str | None = Field(None, description="予防保全から作ったときの、元のスケジュールの ID")
    created_at: datetime = Field(default_factory=datetime.utcnow)
