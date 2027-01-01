"""ビルごとの、自動の割り当ての設定。"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, StrictBool


class BuildingSettingsUpdate(BaseModel):
    """省いた項目（null も同じ）は変えない。"""
    model_config = ConfigDict(extra="forbid")

    auto_assign: StrictBool | None = Field(None, description="自動の割り当て")
    auto_complete: StrictBool | None = Field(None, description="自動の完了")


class BuildingSettings(BaseModel):
    building_id: str = Field(description="ビルの業務 ID")
    auto_assign: bool = False
    auto_complete: bool = False
