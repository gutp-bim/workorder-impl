"""テナントの問合せの取り込み。Building OS の受付の Point を購読し、受付 1 件から Issue を 1 件作る。

契約: gutp-building-os-ri の docs/guides/tenant-inquiry-intake.md（`inquiry-intake/1`）§5

- 新しい受付は WatchLatest（gRPC-web）で知る。届くのは通し番号と時刻だけなので、要約（`data`）は REST で読む。
- WatchLatest も最新値も途中の受付を飛ばすことがある。番号の抜けを記録し、前後の受付の時刻で期間を指定して取り直す。
- 重複は（Point, 受付番号）で除く。同じ受付の送り直しも、番号の前後も、正常に起こる。
- 場所や分類が分からない受付も捨てず、確認待ち（PendingReview）の Issue にする。
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import uuid
from collections.abc import Callable
from contextlib import aclosing
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from pydantic.alias_generators import to_camel

from .. import state
from ..bos import grpc_web
from ..bos.building_os import BuildingOSClient
from ..domain import topics
from ..domain.issue import InquiryOrigin, Issue, IssueStatus, IssueType
from ..store import Store

logger = logging.getLogger(__name__)

WATCH_MAX_POINTS = 100
_WATCH_BACKOFF_SEC = (1.0, 60.0)
# 設定か権限の誤り。待っても直らないことが多いので、間隔を長くする
_WATCH_CONFIG_ERRORS = {grpc_web.PERMISSION_DENIED, grpc_web.INVALID_ARGUMENT, grpc_web.UNIMPLEMENTED}
_WATCH_CONFIG_BACKOFF_SEC = 300.0
_GAP_BACKOFF_SEC = (5.0, 900.0)
_GAP_WINDOW_PAD = timedelta(minutes=1)
_MAX_PARTIAL_READS = 50
_TOPOLOGY_RETRY = timedelta(minutes=1)

#: ポータルの種別コード → (表示名, Issue の種類)
DEFAULT_CATEGORIES: dict[str, tuple[str, IssueType]] = {
    "hvac": ("空調", IssueType.FACILITY_ASSET),
    "lighting": ("照明", IssueType.FACILITY_ASSET),
    "equipment-failure": ("設備の故障", IssueType.FACILITY_ASSET),
    "cleaning": ("清掃", IssueType.OFFICE_SERVICES),
    "accessibility": ("使いやすさ", IssueType.SPACE_DESIGN),
    "other": ("その他", IssueType.OPERATIONS),
}


class IntakePoint(BaseModel):
    """読む受付の Point（環境変数 INTAKE_POINTS の 1 件）。"""
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    point_id: str = Field(min_length=1)
    building_id: str = Field(min_length=1, description="Point のあるビルの業務 ID")
    start_seq: int = Field(1, ge=1, description="最初に取り込む番号。運用の途中から読み始めるときに、古い受付を飛ばす")


class IntakeData(BaseModel):
    """受付の要約（`data`）。"""
    model_config = ConfigDict(alias_generator=to_camel)

    schema_: Literal["inquiry-intake/1"] = Field(alias="schema")
    receipt_no: str = Field(min_length=1)
    category: str = Field(min_length=1)
    severity: Literal["1", "2", "3"]
    location_id: str = Field(min_length=1)
    status: Literal["received"]


def load_points(raw: str) -> list[IntakePoint]:
    points = TypeAdapter(list[IntakePoint]).validate_json(raw) if raw.strip() else []
    ids = [p.point_id for p in points]
    if len(ids) != len(set(ids)):
        raise ValueError("INTAKE_POINTS has the same pointId twice")
    return points


def load_categories(raw: str) -> dict[str, tuple[str, IssueType]]:
    """既定の対応表に、INTAKE_CATEGORY_MAP（{"コード": "IssueType"}）を重ねる。"""
    extra = TypeAdapter(dict[str, IssueType]).validate_json(raw) if raw.strip() else {}
    merged = dict(DEFAULT_CATEGORIES)
    for code, issue_type in extra.items():
        merged[code] = (merged.get(code, (code, issue_type))[0], issue_type)
    return merged


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_at(raw: Any) -> datetime:
    at = datetime.fromisoformat(raw)
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def _parse_seq(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value != int(value) or not 1 <= value <= 2**53:
        return None
    return int(value)


def _backoff(bounds: tuple[float, float], attempts: int) -> float:
    return min(bounds[0] * 2 ** min(attempts, 20), bounds[1])


class IntakeService:
    def __init__(
        self,
        store: Store,
        points: list[IntakePoint],
        categories: dict[str, tuple[str, IssueType]] | None = None,
        client_factory: Callable[[], BuildingOSClient] = BuildingOSClient,
        backfill: timedelta = timedelta(days=30),
        give_up: timedelta = timedelta(days=8),
        now: Callable[[], datetime] = _now,
    ) -> None:
        self.points = {p.point_id: p for p in points}
        self.connected: dict[str, bool] = dict.fromkeys(self.points, False)
        self._store = store
        self._categories = categories if categories is not None else DEFAULT_CATEGORIES
        self._client_factory = client_factory
        self._backfill = backfill
        self._give_up = give_up
        self._now = now
        self._wake = asyncio.Event()
        self._topology_tried_at: datetime | None = None

    @classmethod
    def from_env(cls, store: Store) -> IntakeService | None:
        points = load_points(os.getenv("INTAKE_POINTS", ""))
        if not points:
            return None
        return cls(
            store,
            points,
            categories=load_categories(os.getenv("INTAKE_CATEGORY_MAP", "")),
            backfill=timedelta(days=float(os.getenv("INTAKE_BACKFILL_DAYS", "30"))),
            give_up=timedelta(days=float(os.getenv("INTAKE_GAP_GIVE_UP_DAYS", "8"))),
        )

    # ── 購読 ──────────────────────────────────────────────────────────

    async def run(self) -> None:
        ids = list(self.points)
        async with self._client_factory() as client, asyncio.TaskGroup() as tasks:
            for i in range(0, len(ids), WATCH_MAX_POINTS):
                tasks.create_task(self._watch_loop(client, ids[i : i + WATCH_MAX_POINTS]))
            tasks.create_task(self._recover_loop(client))

    async def _watch_loop(self, client: BuildingOSClient, point_ids: list[str]) -> None:
        failures = 0
        while True:
            try:
                # 購読の最初に、各 Point の今の値が届く。切れていた間の受付も、これで番号の抜けとして分かる
                async with aclosing(client.watch_latest(point_ids, lambda: self._set_connected(point_ids))) as events:
                    async for event in events:
                        failures = 0
                        await self._on_event(client, event)
                delay = 1.0  # BOS が 5 分ごとに閉じるのは正常
            except Exception as exc:
                config_error = isinstance(exc, grpc_web.GrpcError) and exc.code in _WATCH_CONFIG_ERRORS
                delay = _WATCH_CONFIG_BACKOFF_SEC if config_error else _backoff(_WATCH_BACKOFF_SEC, failures)
                failures += 1
                logger.log(
                    logging.ERROR if config_error else logging.WARNING,
                    "intake: watch of %s failed (%s: %s), retrying in %.0fs", point_ids, type(exc).__name__, exc, delay,
                )
                self._set_connected(point_ids, False)
            await asyncio.sleep(delay)

    def _set_connected(self, point_ids: list[str], connected: bool = True) -> None:
        self.connected.update(dict.fromkeys(point_ids, connected))

    async def _ensure_topology(self, client: BuildingOSClient) -> None:
        """受付の場所を引く前に、対象のビルの構成がまだ無ければ取る。取れなくても、受付は確認待ちとして取り込む。"""
        known = {b["id"] for b in state.topology.get_all_buildings()}
        now = self._now()
        if all(p.building_id in known for p in self.points.values()):
            return
        if self._topology_tried_at and now - self._topology_tried_at < _TOPOLOGY_RETRY:
            return
        self._topology_tried_at = now
        try:
            await state.topology.sync_once(client)
        except Exception as exc:
            logger.warning("intake: topology sync failed (%s: %s)", type(exc).__name__, exc)

    async def _on_event(self, client: BuildingOSClient, event: Any) -> None:
        point = self.points.get(event.point_id)
        if point is None:
            return
        seq = _parse_seq(event.number_value) if event.WhichOneof("value") == "number_value" else None
        if seq is None or not event.datetime:
            logger.error("intake: %s sent a value that is not a sequence number", event.point_id)
            return
        # 先に番号を記録する。この後の読み取りに失敗しても、欠番として取り直せる
        self._store.note_head(point.point_id, seq, _parse_at(event.datetime), point.start_seq, self._now())
        try:
            await self._ensure_topology(client)
            latest = await client.get_latest_reading(point.point_id)
            if latest is not None:
                await self._take_all(client, point, [latest])
        except Exception as exc:
            logger.warning("intake: reading the latest of %s failed (%s: %s)", point.point_id, type(exc).__name__, exc)
        self._assign()
        self._wake.set()

    @staticmethod
    def _assign() -> None:
        """取り込んだ受付の作業を割り当てる。まとめて取り込んだときは、重大度の順に見るため、最後に 1 回だけ呼ぶ。"""
        from .auto_assign import run_if_due
        run_if_due()

    # ── 欠番の取り直し ──────────────────────────────────────────────────

    async def _recover_loop(self, client: BuildingOSClient) -> None:
        while True:
            self._wake.clear()
            try:
                await self.recover(client)
            except Exception:
                logger.exception("intake: recovery failed")
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=_GAP_BACKOFF_SEC[0])
            except TimeoutError:
                pass

    async def recover(self, client: BuildingOSClient) -> None:
        for gap in self._store.due_gaps(self._now()):
            point_id, lo, hi = gap["point_id"], gap["seq_from"], gap["seq_to"]
            point = self.points.get(point_id)
            if point is None:  # 設定から外した Point
                continue
            before, after = self._store.gap_neighbours(gap)
            start = (before or datetime.fromisoformat(gap["found_at"]) - self._backfill) - _GAP_WINDOW_PAD
            # 今より先を指定しない（#722 の修正前の BOS では、直近の分が欠ける）
            end = max(start, min(after + _GAP_WINDOW_PAD, self._now()))
            try:
                await self._ensure_topology(client)
                await self._take_all(client, point, await self._read_range(client, point_id, start, end))
            except Exception as exc:
                logger.warning("intake: reading %s %d-%d failed (%s: %s)", point_id, lo, hi, type(exc).__name__, exc)
            self._assign()
            delay = _backoff(_GAP_BACKOFF_SEC, gap["attempts"])
            self._store.reschedule_gaps(point_id, lo, hi, self._now() + timedelta(seconds=delay))

        for gap in self._store.abandon_gaps(self._now() - self._give_up):
            logger.error("intake: gave up on %s %d-%d", gap["point_id"], gap["seq_from"], gap["seq_to"])
            from .notify import enqueue
            enqueue(topics.INTAKE_GAP_ABANDONED, json.dumps(dict(gap)))

    @staticmethod
    async def _read_range(
        client: BuildingOSClient, point_id: str, start: datetime, end: datetime
    ) -> list[dict[str, Any]]:
        """期間の値を全部読む。BOS が古い側を省いたら、省かれた期間を続けて読む。"""
        readings: list[dict[str, Any]] = []
        for _ in range(_MAX_PARTIAL_READS):
            result = await client.get_readings(point_id, start, end)
            readings += result.readings
            if result.covered_from is None or not start < result.covered_from < end:
                break
            end = result.covered_from
        return readings

    # ── 受付 → Issue ─────────────────────────────────────────────────

    async def _take_all(self, client: BuildingOSClient, point: IntakePoint, readings: list[dict[str, Any]]) -> None:
        """読み取った値を取り込む。構成に無い場所は、計測点とみて Building OS に部屋を聞く。

        聞けなくても、場所の分からない受付として取り込む。一度失敗したら、この読み取りの残りでは聞かない。
        """
        reachable = True
        for reading in readings:
            place = None
            location_id = self._unplaced(point, reading) if reachable else None
            if location_id:
                try:
                    detail = await client.get_point_detail(location_id)
                    place = detail.place(point.building_id) if detail else None
                except Exception as exc:
                    reachable = False
                    logger.warning(
                        "intake: looking up a place for %s failed (%s: %s)", point.point_id, type(exc).__name__, exc,
                    )
            self.take(point, reading, place)

    def _unplaced(self, point: IntakePoint, reading: dict[str, Any]) -> str | None:
        """新しい受付の場所のうち、同期した構成に無いもの。"""
        seq = _parse_seq(reading.get("value"))
        data, receipt_no = self._parse_data(reading.get("data"))
        if data is None or seq is None or seq < point.start_seq or not reading.get("datetime"):
            return None
        if state.topology.find_location(point.building_id, data.location_id):
            return None
        if self._store.find_intake(point.point_id, seq, receipt_no, _parse_at(reading["datetime"])) is not None:
            return None
        return data.location_id

    def take(self, point: IntakePoint, reading: dict[str, Any], place: dict | None = None) -> Issue | None:
        """1 件の値を取り込む。新しい受付なら Issue を作って返す。取り込み済みなら None。

        place は、受付の場所が同期した構成に無いときに使う場所。
        """
        seq = _parse_seq(reading.get("value"))
        if seq is None or not reading.get("datetime"):
            logger.error("intake: %s has a value that is not a sequence number", point.point_id)
            return None
        at, now = _parse_at(reading["datetime"]), self._now()
        self._store.note_head(point.point_id, seq, at, point.start_seq, now)
        if seq < point.start_seq:
            return None

        raw = reading.get("data")
        data, receipt_no = self._parse_data(raw)
        known = self._store.find_intake(point.point_id, seq, receipt_no, at)
        common = dict(point_id=point.point_id, seq=seq, at=at, receipt_no=receipt_no, data=raw, now=now)
        if known is not None:
            if known["seq"] != seq and not self._store.seq_taken(point.point_id, seq):
                logger.warning("intake: %s receipt %s came again as %d", point.point_id, receipt_no, seq)
                self._store.add_intake(**common, issue_id=known["issue_id"], issue=None)
            return None
        if self._store.seq_taken(point.point_id, seq):
            # 番号の巻き戻し（ポータルの DB の復元など）。受付番号が違えば別の受付なので、捨てない
            logger.error("intake: %s reused %d for receipt %s", point.point_id, seq, receipt_no)

        issue = self._build_issue(point, seq, at, data, receipt_no, place)
        from ..api.workorders import work_for_inquiry
        work = work_for_inquiry(issue, now)
        self._store.add_intake(
            **common, issue_id=issue.issue_id, issue=issue,
            related={
                ("ticket", work.ticket.ticket_id): work.ticket,
                ("work_order", work.work_order.work_order_id): work.work_order,
                ("service_task", work.task.task_id): work.task,
            } if work else {},
            events=[work.created] if work else [],
        )
        # 保存できてから、メモリ上の記録に足す
        state.issues[issue.issue_id] = issue
        logger.info("intake: %s %d (receipt %s) -> issue %s", point.point_id, seq, receipt_no, issue.issue_id)
        if work:
            state.tickets[work.ticket.ticket_id] = work.ticket
            state.work_orders[work.work_order.work_order_id] = work.work_order
            state.service_tasks[work.task.task_id] = work.task
            state.auto_due = True
            logger.info("intake: issue %s -> task %s", issue.issue_id, work.task.task_id)
        return issue

    @staticmethod
    def _parse_data(raw: Any) -> tuple[IntakeData | None, str | None]:
        """要約と受付番号。契約に合わない要約でも、受付番号だけは読めれば使う。"""
        try:
            body = json.loads(raw) if isinstance(raw, str) else raw
            receipt_no = body.get("receiptNo") if isinstance(body, dict) else None
        except ValueError:
            return None, None
        receipt_no = receipt_no if isinstance(receipt_no, str) and receipt_no else None
        try:
            return IntakeData.model_validate(body), receipt_no
        except ValidationError:
            return None, receipt_no

    def _build_issue(
        self, point: IntakePoint, seq: int, at: datetime, data: IntakeData | None, receipt_no: str | None,
        found: dict | None,
    ) -> Issue:
        reasons: list[str] = []
        label, issue_type = "内容を読めない受付", IssueType.OPERATIONS
        location = None
        if data is None:
            reasons.append("invalid_data")
        else:
            if data.category in self._categories:
                label, issue_type = self._categories[data.category]
            else:
                label = data.category
                reasons.append("unknown_category")
            location = state.topology.find_location(point.building_id, data.location_id) or found
            if location is None:
                reasons.append("unknown_location")
        place = location["name"] if location else data.location_id if data else "不明"
        return Issue(
            issue_id=str(uuid.uuid4()),
            title=f"[問合せ] {label}（受付番号 {receipt_no or '不明'}）",
            issue_type=issue_type,
            issue_status=IssueStatus.PENDING_REVIEW if reasons else IssueStatus.OPEN,
            derived_from_id=f"{point.point_id}:{seq}",
            derived_from_type="Inquiry",
            description=f"テナントポータルの問合せ。場所: {place}",
            detected_at=at.astimezone(timezone.utc).replace(tzinfo=None),
            is_standard=False,
            inquiry=InquiryOrigin(
                point_id=point.point_id,
                seq=seq,
                building_id=point.building_id,
                receipt_no=receipt_no,
                category=data.category if data else None,
                severity=int(data.severity) if data else None,
                location_id=data.location_id if data else None,
                location_level=location["level"] if location else None,
                location_dt_id=location["dt_id"] if location else None,
                location_name=location["name"] if location else None,
                review_reasons=reasons,
            ),
        )

    def status(self) -> list[dict[str, Any]]:
        return [
            {
                "point_id": p.point_id,
                "building_id": p.building_id,
                "connected": self.connected[p.point_id],
                **self._store.intake_status(p.point_id),
            }
            for p in self.points.values()
        ]
