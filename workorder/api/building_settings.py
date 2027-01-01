"""ビルごとの、自動の割り当ての設定。設定の無いビルは、どれも「切」。"""
from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Path
from pydantic import StringConstraints

from .. import state
from ..domain.building_settings import BuildingSettings, BuildingSettingsUpdate

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/building-settings", tags=["building-settings"])

BuildingId = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1), Path(description="ビルの業務 ID"),
]


def settings_of(building_id: str | None) -> BuildingSettings:
    key = (building_id or "").strip()
    return state.building_settings.get(key) or BuildingSettings(building_id=key)


@router.get("")
async def list_building_settings() -> list[BuildingSettings]:
    """一度でも設定したビルだけを返す。"""
    return list(state.building_settings.values())


@router.get("/{building_id}")
async def get_building_settings(building_id: BuildingId) -> BuildingSettings:
    return settings_of(building_id)


@router.patch("/{building_id}")
async def update_building_settings(building_id: BuildingId, body: BuildingSettingsUpdate) -> BuildingSettings:
    record = settings_of(building_id).model_copy(update=body.model_dump(exclude_none=True))
    state.building_settings[record.building_id] = record
    state.auto_due = True
    logger.info("building settings: %s", record)
    return record
