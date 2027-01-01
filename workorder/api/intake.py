"""問合せの取り込みの状況（運用の確認用）。"""
from __future__ import annotations

from fastapi import APIRouter

from .. import state

router = APIRouter(tags=["intake"])


@router.get("/intake/status")
async def intake_status() -> dict:
    """受付の Point ごとの接続・最後の番号・まだ見つからない番号。"""
    return {"enabled": state.intake is not None, "points": state.intake.status() if state.intake else []}
