"""
Building OS のクライアント (IF-BUILDING-001、受付の Point の読み取り)
参照: gutp-bim/gutp-building-os-ri

REST:
  GET /api/v1/buildings                           — ビル一覧
  GET /api/v1/floors?buildingDtId={dtId}          — フロア一覧
  GET /api/v1/spaces?floorDtId={dtId}             — フロアのスペース一覧（フロアを省くと admin 以外は 403）
  GET /api/v1/device-details?buildingDtId={dtId}  — デバイス詳細（フロア・スペース文脈付き）
  GET /api/v1/point-details/{pointId}             — 計測点と、そのある部屋・フロア・ビル
  GET /api/v1/telemetries/query                   — テレメトリ（最新値・期間指定）
gRPC-web:
  telemetrynotification.TelemetryNotificationService/WatchLatest — 最新値の購読

認証は auth.py（client credentials、または固定のトークン）。
"""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx

from ..domain.building import Building, DeviceDetail, Floor, PointDetail, Space
from . import grpc_web
from .auth import BuildingOSAuth
from .telemetry_notification_pb2 import LatestValueEvent, WatchLatestRequest

_API = "/api/v1"
_WATCH_LATEST = "/telemetrynotification.TelemetryNotificationService/WatchLatest"
# BOS は購読を 5 分で閉じる。それより長く何も届かなければ、切れたとみなす
_WATCH_READ_TIMEOUT_SEC = 330.0
# 受付の取り込みを待たせないよう、短くする
_POINT_TIMEOUT_SEC = 10.0


@dataclass(frozen=True)
class RangeResult:
    readings: list[dict[str, Any]]
    #: 期間の古い側が省かれたとき、データがそろっている最初の時刻（X-Covered-From）
    covered_from: datetime | None = None


class BuildingOSClient:
    """Building OS への非同期クライアント。

    使用例:
        async with BuildingOSClient() as client:
            buildings = await client.get_buildings()
            details = await client.get_device_details(buildings[0].dt_id)
    """

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        timeout: float = 30.0,
        auth: BuildingOSAuth | None = None,
    ) -> None:
        self._base_url = (base_url or os.getenv("BUILDING_OS_URL", "http://localhost:5000")).rstrip("/")
        self._auth = auth or (BuildingOSAuth(static_token=token) if token else BuildingOSAuth.from_env())
        self._timeout = timeout
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> "BuildingOSClient":
        self._client = httpx.AsyncClient(base_url=self._base_url, auth=self._auth, timeout=self._timeout)
        return self

    async def __aexit__(self, *_: Any) -> None:
        if self._client:
            await self._client.aclose()

    def _c(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError("BuildingOSClient must be used as async context manager")
        return self._client

    async def get_buildings(self) -> list[Building]:
        """GET /buildings — ビル一覧を取得する。"""
        resp = await self._c().get(f"{_API}/buildings")
        resp.raise_for_status()
        return [Building.model_validate(item) for item in resp.json()]

    async def get_floors(self, building_dt_id: str) -> list[Floor]:
        """GET /floors?buildingDtId={dtId} — フロア一覧を取得する。"""
        resp = await self._c().get(f"{_API}/floors", params={"buildingDtId": building_dt_id})
        resp.raise_for_status()
        return [Floor.model_validate(item) for item in resp.json()]

    async def get_spaces(self, floor_dt_id: str) -> list[Space]:
        """GET /spaces?floorDtId={dtId} — フロアのスペース一覧を取得する。"""
        resp = await self._c().get(f"{_API}/spaces", params={"floorDtId": floor_dt_id})
        resp.raise_for_status()
        return [Space.model_validate(item) for item in resp.json()]

    async def get_device_details(self, building_dt_id: str) -> list[DeviceDetail]:
        """GET /device-details?buildingDtId={dtId} — デバイス詳細（フロア・スペース文脈付き）を取得する。"""
        resp = await self._c().get(f"{_API}/device-details", params={"buildingDtId": building_dt_id})
        resp.raise_for_status()
        return [DeviceDetail.model_validate(item) for item in resp.json()]

    async def get_point_detail(self, point_id: str) -> PointDetail | None:
        """GET /point-details/{pointId} — 計測点とその場所。無い点と、読む権限の無い点は None（BOS は区別しない）。"""
        if point_id in (".", ".."):  # パスの記号になり、別の API を呼んでしまう
            return None
        resp = await self._c().get(f"{_API}/point-details/{quote(point_id, safe='')}", timeout=_POINT_TIMEOUT_SEC)
        if resp.status_code in (403, 404):
            return None
        resp.raise_for_status()
        detail = PointDetail.model_validate(resp.json())
        return detail if detail.point.id == point_id else None

    async def get_latest_reading(self, point_id: str) -> dict[str, Any] | None:
        """GET /telemetries/query?latest=true — 最新の 1 件（`data` 付き）。無ければ None。"""
        resp = await self._c().get(
            f"{_API}/telemetries/query", params={"pointId": point_id, "latest": "true"}
        )
        resp.raise_for_status()
        rows = resp.json()
        return rows[-1] if rows else None

    async def get_readings(self, point_id: str, start: datetime, end: datetime) -> RangeResult:
        """GET /telemetries/query — 期間内のすべての値。`start` / `end` は UTC。"""
        resp = await self._c().get(
            f"{_API}/telemetries/query",
            params={
                "pointId": point_id,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "granularity": "raw",
            },
        )
        resp.raise_for_status()
        covered = resp.headers.get("X-Covered-From") if resp.headers.get("X-Partial-Result") == "true" else None
        return RangeResult(resp.json(), datetime.fromisoformat(covered) if covered else None)

    async def watch_latest(
        self, point_ids: list[str], on_open: Callable[[], None] | None = None
    ) -> AsyncGenerator[LatestValueEvent, None]:
        """WatchLatest を購読する（1〜100 Point）。BOS が 5 分で閉じると正常に抜けるので、呼ぶ側が張り直す。"""
        timeout = httpx.Timeout(self._timeout, read=_WATCH_READ_TIMEOUT_SEC)
        async with httpx.AsyncClient(base_url=self._base_url, auth=self._auth, timeout=timeout) as client:
            request = WatchLatestRequest(point_ids=point_ids).SerializeToString()
            async with aclosing(grpc_web.server_stream(client, _WATCH_LATEST, request, on_open)) as stream:
                async for payload in stream:
                    yield LatestValueEvent.FromString(payload)
