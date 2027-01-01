"""受付の Point の取り込み（実際の HTTP で動くフェイクの Building OS を読む）。"""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fake_bos import forget, minutes

from workorder import state
from workorder.bos.auth import BuildingOSAuth
from workorder.bos.building_os import BuildingOSClient
from workorder.domain.issue import IssueStatus, IssueType
from workorder.store import Store
from workorder.tasks import intake as mod
from workorder.tasks import notify
from workorder.tasks.intake import IntakePoint, IntakeService, load_categories, load_points

P = "B1-INQUIRY"
T0 = datetime.now(timezone.utc) - timedelta(hours=2)
POINT = IntakePoint(point_id=P, building_id="B1")


def service(bos, store, points=(POINT,), **kw) -> IntakeService:
    auth = BuildingOSAuth(token_url=f"{bos.url}/token", client_id="wo", client_secret="s")
    return IntakeService(store, list(points), client_factory=lambda: BuildingOSClient(bos.url, auth=auth), **kw)


@asynccontextmanager
async def running(svc: IntakeService):
    task = asyncio.create_task(svc.run())
    try:
        yield
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


async def until(check, timeout: float = 5.0) -> None:
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(0.01)


def receipts() -> list[str]:
    return sorted(i.inquiry.receipt_no for i in state.issues.values())


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(mod, "_GAP_BACKOFF_SEC", (0.05, 0.1))
    monkeypatch.setattr(mod, "_WATCH_BACKOFF_SEC", (0.05, 0.1))


async def test_intake_becomes_an_issue_with_its_place(bos):
    bos.put(P, 1, T0, "000123", severity="3")
    async with running(service(bos, Store())):
        await until(lambda: state.issues)
    [issue] = state.issues.values()
    assert issue.title == "[問合せ] 空調（受付番号 000123）"
    assert (issue.issue_type, issue.issue_status) == (IssueType.FACILITY_ASSET, IssueStatus.OPEN)
    assert (issue.derived_from_type, issue.derived_from_id) == ("Inquiry", f"{P}:1")
    q = issue.inquiry
    assert (q.building_id, q.receipt_no, q.category, q.severity) == ("B1", "000123", "hvac", 3)
    place = (q.location_id, q.location_level, q.location_dt_id, q.location_name)
    assert place == ("R101", "space", "urn:b1r1", "会議室A")
    assert issue.detected_at == T0.replace(tzinfo=None)


@pytest.mark.parametrize(("location", "place"), [
    ("T101", ("space", "urn:b1r1", "会議室A")),
    ("T-FLOOR", ("floor", "urn:b1f1", "1階")),
    ("T-NOWHERE", None), ("T-NO-BUILDING", None),
    ("T201", None),  # 別のビルの計測点
    ("NOPE", None), (".", None), ("a/b?c", None),
])
async def test_place_of_a_measuring_point(bos, location, place):
    bos.put(P, 1, T0, locationId=location)
    async with running(service(bos, Store())):
        await until(lambda: state.issues)
    [issue] = state.issues.values()
    q = issue.inquiry
    assert q.location_id == location  # 受付の値はそのまま残す
    assert (q.location_level, q.location_dt_id, q.location_name) == (place or (None, None, None))
    assert q.review_reasons == ([] if place else ["unknown_location"])
    assert issue.issue_status == (IssueStatus.OPEN if place else IssueStatus.PENDING_REVIEW)


async def test_points_are_looked_up_only_when_needed(bos, fast):
    bos.put(P, 1, T0, locationId="T101")
    bos.put(P, 2, T0 + minutes(1))  # 構成にある場所
    bos.put(P, 4, T0 + minutes(3))
    async with running(service(bos, Store())):
        await until(lambda: len(state.issues) == 3)
        reads = len(bos.range_queries)  # 欠番 3 を探して、同じ期間を読み直す
        await until(lambda: len(bos.range_queries) >= reads + 2)
    assert bos.point_requests == ["T101"]


@pytest.mark.parametrize("failure", [500, 404, "timeout"])
async def test_intake_goes_on_without_the_point_details(bos, monkeypatch, failure):
    if failure == "timeout":
        async def slow(self, point_id):
            bos.point_requests.append(point_id)
            raise httpx.ReadTimeout("slow")
        monkeypatch.setattr(BuildingOSClient, "get_point_detail", slow)
    else:
        bos.point_status = failure
    for n in range(1, 5):
        bos.put(P, n, T0 + minutes(n), locationId="T101")
    store = Store()
    async with running(service(bos, store)):
        await until(lambda: len(state.issues) == 4)
    assert store.intake_status(P)["missing"] == []
    assert {tuple(i.inquiry.review_reasons) for i in state.issues.values()} == {("unknown_location",)}
    # 答えられないときは、同じ読み取りの残りの受付では聞かない（1 件ずつ時間切れを待たない）。
    # 無い点（404）は 1 件ごとに聞く
    assert len(bos.point_requests) == (4 if failure == 404 else 2)


async def test_change_after_the_snapshot_is_taken(bos):
    bos.put(P, 1, T0)
    async with running(service(bos, Store())):
        await until(lambda: len(state.issues) == 1)
        bos.put(P, 2, T0 + minutes(1))
        await until(lambda: len(state.issues) == 2)
    assert len(bos.watch_requests) == 1


async def test_numbers_skipped_by_the_stream_are_read_back(bos):
    for n in range(1, 6):
        bos.put(P, n, T0 + minutes(n))
    store = Store()
    async with running(service(bos, store)):
        await until(lambda: len(state.issues) == 5)
    assert store.intake_status(P)["missing"] == []


async def test_late_and_out_of_order_resend_is_found_later(bos, fast):
    bos.put(P, 1, T0)
    bos.put(P, 3, T0 + minutes(2))
    store = Store()
    async with running(service(bos, store)):
        await until(lambda: len(state.issues) == 2)
        assert [(g["seq_from"], g["seq_to"]) for g in store.intake_status(P)["missing"]] == [(2, 2)]
        bos.put(P, 2, T0 + minutes(1))  # 時刻が古いので、WatchLatest には現れない
        await until(lambda: len(state.issues) == 3)
    assert store.intake_status(P)["missing"] == []
    start, end = bos.range_queries[-1]
    assert (start, end) == (T0 - minutes(1), T0 + minutes(3))


async def test_duplicate_rows_make_one_issue(bos):
    for _ in range(3):
        bos.put(P, 1, T0, "000001")
    bos.put(P, 2, T0 + minutes(1), "000002")
    async with running(service(bos, Store())):
        await until(lambda: len(state.issues) == 2)
        await asyncio.sleep(0.1)
    assert receipts() == ["000001", "000002"]


async def test_same_receipt_under_a_new_number_is_not_a_new_issue(bos):
    bos.put(P, 1, T0, "000001")
    bos.put(P, 2, T0 + minutes(1), "000001")
    store = Store()
    async with running(service(bos, store)):
        await until(lambda: state.issues and not store.intake_status(P)["missing"])
    assert receipts() == ["000001"]


def test_reused_number_with_another_receipt_is_kept(bos):
    svc = service(bos, Store())
    row = {"value": 5.0, "datetime": T0.isoformat()}
    for receipt in ("000005", "000900"):
        data = {"schema": "inquiry-intake/1", "receiptNo": receipt, "category": "hvac", "severity": "1",
                "locationId": "R101", "status": "received"}
        assert svc.take(POINT, {**row, "data": json.dumps(data)})
    assert receipts() == ["000005", "000900"]


async def test_same_receipt_number_in_two_buildings_and_series_do_not_mix(bos):
    other = IntakePoint(point_id="B2-INQUIRY", building_id="B2")
    bos.put(P, 1, T0, "000001")
    bos.put("B2-INQUIRY", 1, T0, "000001", locationId="R201")
    bos.put("B2-INQUIRY", 2, T0 + minutes(1), "000002", locationId="R101")  # 別のビルの部屋
    async with running(service(bos, Store(), [POINT, other])):
        await until(lambda: len(state.issues) == 3)
    got = {(i.inquiry.building_id, i.inquiry.receipt_no): i.inquiry.review_reasons for i in state.issues.values()}
    assert got == {("B1", "000001"): [], ("B2", "000001"): [], ("B2", "000002"): ["unknown_location"]}


async def test_restart_neither_repeats_nor_loses(bos, tmp_path):
    path = str(tmp_path / "wo.db")
    bos.put(P, 1, T0)
    bos.put(P, 2, T0 + minutes(1))
    store = Store(path)
    async with running(service(bos, store)):
        await until(lambda: len(state.issues) == 2)
    before = {k: v.model_dump() for k, v in state.issues.items()}
    store.close()
    forget()

    for n in (3, 4, 5):  # 止まっている間に届いた分
        bos.put(P, n, T0 + minutes(n))
    store = Store(path)
    store.load()
    assert {k: v.model_dump() for k, v in state.issues.items()} == before
    async with running(service(bos, store)):
        await until(lambda: len(state.issues) == 5)
        await asyncio.sleep(0.1)
    assert receipts() == [f"{n:06d}" for n in range(1, 6)]
    store.close()


async def test_failed_reads_are_retried(bos, fast):
    bos.fail_queries = True
    bos.put(P, 1, T0)
    store = Store()
    async with running(service(bos, store)):
        await until(lambda: store.intake_status(P)["missing"] and store.intake_status(P)["missing"][0]["attempts"] > 1)
        assert not state.issues
        bos.fail_queries = False
        await until(lambda: state.issues)


@pytest.mark.parametrize(("over", "reasons"), [
    ({"category": "new-kind"}, ["unknown_category"]),
    ({"locationId": "R999"}, ["unknown_location"]),
    ({"schema": "inquiry-intake/2"}, ["invalid_data"]),
    ({"severity": "9"}, ["invalid_data"]),
])
async def test_unclear_intake_waits_for_review(bos, over, reasons):
    bos.put(P, 1, T0, "000007", **over)
    async with running(service(bos, Store())):
        await until(lambda: state.issues)
    [issue] = state.issues.values()
    assert issue.issue_status == IssueStatus.PENDING_REVIEW
    assert (issue.inquiry.review_reasons, issue.inquiry.receipt_no) == (reasons, "000007")


@pytest.mark.parametrize("data", [None, "not json", "[]", "{}"])
def test_unreadable_data_is_kept_once(bos, data):
    svc = service(bos, Store())
    row = {"value": 1, "datetime": T0.isoformat(), "data": data}
    assert svc.take(POINT, row).inquiry.review_reasons == ["invalid_data"]
    assert svc.take(POINT, row) is None


@pytest.mark.parametrize("value", [None, True, "1", 1.5, 0, -1, float("nan"), 1e300])
def test_value_that_is_not_a_number_of_intake_is_ignored(bos, value):
    store = Store()
    assert service(bos, store).take(POINT, {"value": value, "datetime": T0.isoformat(), "data": "{}"}) is None
    assert store.intake_status(P)["last_seq"] is None


async def test_start_seq_skips_old_intakes(bos):
    for n in range(1, 5):
        bos.put(P, n, T0 + minutes(n))
    point = POINT.model_copy(update={"start_seq": 3})
    async with running(service(bos, Store(), [point])):
        await until(lambda: len(state.issues) == 2)
        await asyncio.sleep(0.1)
    assert receipts() == ["000003", "000004"]


async def test_partial_range_is_read_to_the_start(bos):
    for n in range(1, 7):
        bos.put(P, n, T0 + minutes(n))
    bos.partial_from = T0 + minutes(4)
    async with running(service(bos, Store())):
        await until(lambda: len(state.issues) == 6)


async def test_gap_is_abandoned_once_and_reported(bos):
    bos.put(P, 1, T0)
    bos.put(P, 4, T0 + minutes(3))
    clock = [datetime.now(timezone.utc)]
    store = Store()
    svc = service(bos, store, now=lambda: clock[0])
    svc.take(POINT, bos._wire(bos.rows[0]))
    svc.take(POINT, bos._wire(bos.rows[1]))
    async with svc._client_factory() as client:
        await svc.recover(client)
        assert not notify.deliveries()
        clock[0] += timedelta(days=9)
        await svc.recover(client)
        await svc.recover(client)
    sent = [(n.topic, json.loads(n.payload)) for n in notify.deliveries()]
    assert [(t, p["seq_from"], p["seq_to"]) for t, p in sent] == [("intake.gap.abandoned", 2, 3)]
    assert store.intake_status(P)["missing"][0]["abandoned"] is True


async def test_stream_is_reopened_after_a_normal_close(bos, monkeypatch):
    real_sleep = asyncio.sleep
    monkeypatch.setattr(mod.asyncio, "sleep", lambda s: real_sleep(min(s, 0.02)))
    svc = service(bos, Store())
    async with running(svc):
        await until(lambda: svc.connected[P])
        bos.close_streams += 1
        await until(lambda: len(bos.watch_requests) == 2)
        bos.put(P, 1, T0)
        await until(lambda: state.issues)


async def test_refused_stream_is_reported_and_retried_slowly(bos, caplog):
    bos.watch_status = 7
    svc = service(bos, Store())
    async with running(svc):
        await until(lambda: "Not allowed" in caplog.text)
        assert "retrying in 300s" in caplog.text
        assert svc.status()[0]["connected"] is False


async def test_more_than_100_points_use_several_streams(bos):
    points = [IntakePoint(point_id=f"P{i}", building_id="B1") for i in range(150)]
    async with running(service(bos, Store(), points)):
        await until(lambda: len(bos.watch_requests) == 2)
    assert sorted(len(r) for r in bos.watch_requests) == [50, 100]


async def test_rejected_token_is_replaced(bos):
    auth = BuildingOSAuth(token_url=f"{bos.url}/token", client_id="wo", client_secret="s")
    async with BuildingOSClient(bos.url, auth=auth) as client:
        await client.get_buildings()
        await client.get_buildings()
        assert bos.token_requests == 1
        bos.valid_tokens, bos.next_token = {"t2"}, "t2"
        assert len(await client.get_buildings()) == 2
    assert bos.token_requests == 2


async def test_spaces_belong_to_their_own_building(bos):
    async with BuildingOSClient(bos.url, token="t1") as client:
        await state.topology.sync_once(client)
    assert [s["id"] for s in state.topology.get_spaces("urn:b1")] == ["R101"]
    assert [s["id"] for s in state.topology.get_spaces("urn:b2")] == ["R201"]


def test_settings():
    assert load_points("") == []
    assert load_points('[{"pointId":"a","buildingId":"B1","startSeq":7}]')[0].start_seq == 7
    for bad in ('[{"pointId":"a"}]', '[{"pointId":"a","buildingId":"b"},{"pointId":"a","buildingId":"b"}]'):
        with pytest.raises(ValueError):
            load_points(bad)
    assert load_categories('{"lost":"OfficeServices"}')["lost"] == ("lost", IssueType.OFFICE_SERVICES)
    with pytest.raises(ValueError):
        load_categories('{"lost":"Nope"}')
    with pytest.raises(ValueError):
        BuildingOSAuth(token_url="http://x")
