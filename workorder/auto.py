"""自動の割り当ての、全体の設定。ビルごとの入・切は domain/building_settings.py。

設定（環境変数）:
  AUTO_WORK_TYPE_MAP      … 問合せの種別コード → 作業の種類。既定の表に重ねる。null にすると表から外す
  AUTO_START_TIMEOUT_MIN  … 割り当てた後、代表の勤務時間の中で開始を待つ時間（分）
  AUTO_MAX_TIMEOUTS       … 時間切れが続いてこの回数に達したら、人の確認待ちにする
  AUTO_CHECK_INTERVAL_SEC … 時間切れと勤務の始まりを調べる間隔（秒）
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Annotated

from pydantic import Field, TypeAdapter

from .domain.workorder import WorkType

DEFAULT_WORK_TYPES: dict[str, WorkType] = {
    "hvac": WorkType.CHECK_INVESTIGATION,
    "equipment-failure": WorkType.CHECK_INVESTIGATION,
    "lighting": WorkType.REPAIR_REPLACEMENT,
    "cleaning": WorkType.CLEANING,
}

_WORK_TYPES = TypeAdapter(dict[Annotated[str, Field(min_length=1)], WorkType | None])
_MINUTES = TypeAdapter(Annotated[float, Field(gt=0, allow_inf_nan=False)])
_COUNT = TypeAdapter(Annotated[int, Field(ge=1)])
_SECONDS = TypeAdapter(Annotated[float, Field(ge=1, allow_inf_nan=False)])


def _timeout(raw: str) -> timedelta:
    value = timedelta(minutes=_MINUTES.validate_python(raw))
    if not value:
        raise ValueError("too small")
    return value


@dataclass(frozen=True)
class AutoConfig:
    work_types: dict[str, WorkType] = field(default_factory=lambda: dict(DEFAULT_WORK_TYPES))
    start_timeout: timedelta = timedelta(minutes=60)
    max_timeouts: int = 3
    check_interval_sec: float = 60

    @classmethod
    def from_env(cls) -> AutoConfig:
        """空の変数は既定値。不正な値なら、変数の名前を添えて ValueError。"""
        def read(name: str, default: str, parse):
            try:
                return parse(os.getenv(name, "").strip() or default)
            except (ValueError, OverflowError) as exc:
                raise ValueError(f"{name} is invalid: {exc}") from exc

        merged = DEFAULT_WORK_TYPES | read("AUTO_WORK_TYPE_MAP", "{}", _WORK_TYPES.validate_json)
        return cls(
            work_types={code: work_type for code, work_type in merged.items() if work_type},
            start_timeout=read("AUTO_START_TIMEOUT_MIN", "60", _timeout),
            max_timeouts=read("AUTO_MAX_TIMEOUTS", "3", _COUNT.validate_python),
            check_interval_sec=read("AUTO_CHECK_INTERVAL_SEC", "60", _SECONDS.validate_python),
        )
