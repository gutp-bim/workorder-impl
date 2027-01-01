"""IF-NOTIFY-002 — 配信履歴"""
from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["notify"])


@router.get("/deliveries")
async def list_deliveries() -> list[dict]:
    from ..tasks.notify import deliveries
    return [n.model_dump(mode="json", exclude={"payload"}) for n in deliveries()]
