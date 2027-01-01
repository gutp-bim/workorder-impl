"""担当者が Issue に書き残すコメント 1 件。追記だけで、修正と削除はしない。"""
from __future__ import annotations

from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, Field


class IssueCommentCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    body: str = Field(min_length=1, max_length=2000, description="コメント。申請者と担い手には見せない")


class IssueComment(IssueCommentCreate):
    comment_id: str
    issue_id: str
    author: str = Field(description="書いた人のトークンの sub。認証なしで動かしているときは unauthenticated")
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
