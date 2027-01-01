"""運用への通知 1 件と、その配信の結果。"""
from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


class DeliveryStatus(str, Enum):
    PENDING = "pending"
    SUCCESS = "success"
    ERROR = "error"


class Notification(BaseModel):
    delivery_id: str
    topic: str
    payload: str | None = Field(description="送る JSON。送り終えたら（あきらめたときも）消す")
    status: DeliveryStatus = DeliveryStatus.PENDING
    adapter: str | None = None
    attempt: int = 0
    created_at: datetime = Field(default_factory=datetime.utcnow)
    timestamp: datetime | None = Field(None, description="配信を終えた時刻")
