"""Shared in-memory stores and TopologyRegistry for all backend modules."""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime
from typing import TYPE_CHECKING

from .auto import AutoConfig
from .bos.building_os import BuildingOSClient
from .domain.assignment import TaskAssignment, Worker
from .domain.auto_decision import AutoDecision
from .domain.building import BuildingTopology, DeviceNode, SpaceNode
from .domain.building_settings import BuildingSettings
from .domain.external_request import ExternalRequest
from .domain.inquiry_report import InquiryReport
from .domain.issue import Issue
from .domain.issue_comment import IssueComment
from .domain.notification import Notification
from .domain.observation import IoTEvent, Report
from .domain.payment import Payment
from .domain.task_event import TaskEvent
from .domain.ticket import Estimate, Ticket
from .domain.work_report import RecordedReport
from .domain.workorder import Booking, ServiceTask, WorkOrder

if TYPE_CHECKING:
    from .auth import Auth
    from .portal import PortalClient
    from .store import Store
    from .tasks.intake import IntakeService
    from .tasks.report import ReportService

logger = logging.getLogger(__name__)

SYNC_INTERVAL_SEC = int(os.getenv("BUILDING_SYNC_INTERVAL_SEC", "300"))


class TopologyRegistry:
    def __init__(self) -> None:
        self._topologies: dict[str, BuildingTopology] = {}
        self._last_synced_at: datetime | None = None

    def get_all_buildings(self) -> list[dict]:
        return [
            {"dt_id": t.building.dt_id, "id": t.building.id, "name": t.building.name}
            for t in self._topologies.values()
        ]

    def get_floors(self, building_dt_id: str) -> list[dict]:
        topo = self._topologies.get(building_dt_id)
        if not topo:
            return []
        return [f.model_dump() for f in topo.floors]

    def get_spaces(self, building_dt_id: str | None = None) -> list[dict]:
        results: list[SpaceNode] = []
        for topo in self._topologies.values():
            if building_dt_id and topo.building.dt_id != building_dt_id:
                continue
            results.extend(topo.spaces)
        return [s.model_dump() for s in results]

    def get_devices(self, building_dt_id: str | None = None) -> list[dict]:
        results: list[DeviceNode] = []
        for topo in self._topologies.values():
            if building_dt_id and topo.building.dt_id != building_dt_id:
                continue
            results.extend(topo.devices)
        return [d.model_dump() for d in results]

    def find_location(self, building_id: str, location_id: str) -> dict | None:
        """業務 ID（sbco:id）から、そのビルの中の場所を引く。ビルは dtId でなく業務 ID で指定する。"""
        for topo in self._topologies.values():
            if topo.building.id != building_id:
                continue
            groups = (
                ("building", [topo.building]), ("floor", topo.floors), ("space", topo.spaces), ("device", topo.devices),
            )
            for level, nodes in groups:
                for node in nodes:
                    if node.id == location_id:
                        return {"level": level, "dt_id": node.dt_id, "name": node.name}
        return None

    def find_work_place(self, building_id: str, dt_id: str) -> tuple[str, str] | None:
        """dtId から、そのビルの中の、作業の場所（ビル・フロア・スペース・機器）の階層と名前を引く。"""
        for topo in self._topologies.values():
            if topo.building.id != building_id:
                continue
            groups = (
                ("building", [topo.building]), ("floor", topo.floors), ("space", topo.spaces), ("device", topo.devices),
            )
            for level, nodes in groups:
                for node in nodes:
                    if node.dt_id == dt_id:
                        return level, node.name
        return None

    def last_synced_at(self) -> datetime | None:
        return self._last_synced_at

    async def sync_once(self, client: BuildingOSClient) -> None:
        buildings = await client.get_buildings()
        logger.info("sync: %d buildings found", len(buildings))
        for building in buildings:
            try:
                floors = await client.get_floors(building.dt_id)
                device_details = await client.get_device_details(building.dt_id)
                # スペースはフロアごとに取る。フロアを省いた一覧は全ビルの分が混ざり、admin 以外は 403 になる
                spaces = [
                    SpaceNode(
                        dt_id=s.dt_id, id=s.id, name=s.name,
                        floor_dt_id=floor.dt_id, floor_name=floor.name,
                        building_dt_id=building.dt_id, building_name=building.name,
                    )
                    for floor in floors
                    for s in await client.get_spaces(floor.dt_id)
                ]
                devices = [
                    DeviceNode(
                        dt_id=dd.device.dt_id, id=dd.device.id, name=dd.device.name,
                        device_type=dd.device.device_type,
                        space_dt_id=dd.space.dt_id if dd.space else None,
                        floor_dt_id=dd.floor.dt_id if dd.floor else None,
                        building_dt_id=building.dt_id,
                        space_name=dd.space.name if dd.space else None,
                        floor_name=dd.floor.name if dd.floor else None,
                        building_name=building.name,
                    )
                    for dd in device_details
                ]
                self._topologies[building.dt_id] = BuildingTopology(
                    building=building, floors=floors, spaces=spaces, devices=devices,
                )
                logger.info("sync: building=%s floors=%d spaces=%d devices=%d",
                            building.name, len(floors), len(spaces), len(devices))
            except Exception:
                logger.exception("sync failed for building %s", building.dt_id)
        self._last_synced_at = datetime.utcnow()

    async def run_sync_loop(self, client: BuildingOSClient) -> None:
        while True:
            try:
                await self.sync_once(client)
            except Exception:
                logger.exception("sync cycle error")
            await asyncio.sleep(SYNC_INTERVAL_SEC)


# ── Shared stores ────────────────────────────────────────────────────────────
topology: TopologyRegistry = TopologyRegistry()
store: Store | None = None
intake: IntakeService | None = None
portal: PortalClient | None = None  # 問合せの本文と連絡先の照会先（設定が無ければ None）
reporter: ReportService | None = None  # 申請者への完了報告（設定が無ければ None）
auto: AutoConfig = AutoConfig()  # 自動の割り当ての全体の設定。起動時に環境変数から読む
auto_due: bool = False  # 割り当てに関わる変更があり、方策をまだ動かしていない
auth: Auth | None = None  # 起動するまで None で、その間は API の要求を受け付けない

iot_events: dict[str, IoTEvent] = {}
reports: dict[str, Report] = {}
pending_reports: dict[str, tuple[Report, datetime]] = {}

schedules: dict = {}
issues: dict[str, Issue] = {}
inquiry_reports: dict[str, InquiryReport] = {}  # Issue の ID ごと
issue_comments: dict[str, IssueComment] = {}
tickets: dict[str, Ticket] = {}
estimates: dict[str, Estimate] = {}
work_orders: dict[str, WorkOrder] = {}
service_tasks: dict[str, ServiceTask] = {}
bookings: dict[str, Booking] = {}
workers: dict[str, Worker] = {}
building_settings: dict[str, BuildingSettings] = {}  # ビルの業務 ID ごと。無いビルは、どれも「切」
assignments: dict[str, TaskAssignment] = {}
auto_decisions: dict[str, list[AutoDecision]] = {}  # 作業の ID ごと、記録した順。起動時に store の表から戻す
payments: dict[str, Payment] = {}
notifications: dict[str, Notification] = {}
external_requests: dict[str, ExternalRequest] = {}  # 「ticket:番号」「work_order:番号」ごと
work_reports: dict[str, RecordedReport] = {}  # 報告の ID ごと。保存先は task_events で、起動時にそこから戻す
new_decisions: list[AutoDecision] = []  # まだ保存していない判断だけ。auto_decisions には、もう入っている
task_events: list[TaskEvent] = []  # まだ保存していない出来事だけ。保存した分は store の表が正
