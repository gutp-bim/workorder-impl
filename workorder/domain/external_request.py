"""計画の番号（external_ref）の付いた、最初の作成の要求。"""
from __future__ import annotations

from pydantic import BaseModel, Field


class ExternalRequest(BaseModel):
    target_id: str = Field(description="この要求で作った Ticket か WorkOrder の ID")
    body: str = Field(description="検証後の要求（JSON）")
    version: int = Field(1, description="1 の記録では、省いた priority が 50 になっている。2 からは null で残す")
