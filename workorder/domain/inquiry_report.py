"""問合せの申請者への、対応完了の報告 1 件。"""
from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ReportStatus(StrEnum):
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"


class InquiryReport(BaseModel):
    """Issue ごとに 1 件。宛先は持たない（送る直前にポータルから取る）。"""
    issue_id: str
    message: str | None = Field(None, description="担当者が書いた連絡文")
    status: ReportStatus = ReportStatus.PENDING
    reason: str | None = Field(None, description="最後に送れなかった理由の符号")
    attempts: int = 0
    created_at: datetime = Field(default_factory=utcnow)
    next_try_at: datetime = Field(default_factory=utcnow)
    sent_at: datetime | None = None
