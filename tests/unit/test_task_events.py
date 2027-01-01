"""作業の項目・計画の番号・作業の出来事。"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime

import httpx
import pytest
from fake_bos import forget
from fastapi.testclient import TestClient

from workorder import state
from workorder.api.schedules import ScheduleDef
from workorder.auth import Auth
from workorder.domain.issue import InquiryOrigin, Issue
from workorder.main import app
from workorder.store import Store
from workorder.tasks import wo_scheduler

RECEIPT = "000042"
WO = {"ticket_id": "t", "title": "w", "work_order_type": "Inspection"}


@pytest.fixture
def http():
    return TestClient(app)


@pytest.fixture
def db(tmp_path):
    """保存先を開く。呼び直すと、プロセスの再起動と同じになる。"""
    def open_() -> Store:
        if state.store:
            state.store.close()
        forget()
        state.auth = Auth()
        state.store = Store(str(tmp_path / "wo.db"))
        state.store.load()
        return state.store

    yield open_
    if state.store:
        state.store.close()


@pytest.fixture
async def api():
    """SQLite を開いたテストで使う（TestClient は API を別のスレッドで動かすので、保存できない）。"""
    transport = httpx.ASGITransport(app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://app") as client:
        yield client


def _inquiry_issue(id_: str = "i1", **over) -> str:
    origin = {"point_id": "P", "seq": 1, "building_id": "B1", "receipt_no": RECEIPT, "category": "hvac",
              "location_level": "space", "location_dt_id": "urn:r1", "location_name": "会議室A", **over}
    state.issues[id_] = Issue(issue_id=id_, title=f"[問合せ] 空調（受付番号 {RECEIPT}）", issue_type="FacilityAsset",
                              derived_from_type="Inquiry", inquiry=InquiryOrigin(**origin))
    return id_


def _approve(http, **ticket) -> str:
    """チケットを作って見積もりを承認し、チケットの ID を返す。"""
    ticket_id = http.post("/tickets", json=ticket).json()["ticket_id"]
    estimate = http.post("/estimates", json={
        "ticket_id": ticket_id, "title": f"見積 {RECEIPT}", "description": f"説明 {RECEIPT}",
        "estimated_cost": "1", "estimated_duration": "P1D"}).json()
    assert http.patch(f"/estimates/{estimate['estimate_id']}/approve").status_code == 200
    return ticket_id


def _bodies(kind: str = "task.created") -> list[dict]:
    return [e.body for e in state.task_events if e.kind == kind]


def _rows() -> list[sqlite3.Row]:
    return state.store.db.execute("SELECT * FROM task_events ORDER BY id").fetchall()


# ── 作業の項目 ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("fields", [
    {},
    {"work_type": None, "building_id": None, "headcount": None, "planned_minutes": None},
    {"work_type": "wt-cleaning", "building_id": "B1", "headcount": 1, "planned_minutes": 0.5},
])
def test_task_fields(http, fields):
    assert http.post("/work-orders", json={**WO, "tasks": [{"title": "a", **fields}]}).status_code == 201
    [task] = state.service_tasks.values()
    assert {k: getattr(task, k) for k in ("work_type", "building_id", "headcount", "planned_minutes")} == {
        "work_type": None, "building_id": None, "headcount": None, "planned_minutes": None, **fields}


@pytest.mark.parametrize("field", [
    '"work_type": "wt-other"', '"building_id": ""', '"building_id": "  "', '"headcount": 0', '"headcount": 1.5',
    '"planned_minutes": 0', '"planned_minutes": -1', '"planned_minutes": 1e999', '"planned_minutes": NaN',
])
def test_task_field_out_of_range_is_422(http, field):
    content = '{"ticket_id": "t", "title": "w", "work_order_type": "x", "tasks": [{"title": "a", %s}]}' % field
    resp = http.post("/work-orders", content=content, headers={"Content-Type": "application/json"})
    assert resp.status_code == 422
    assert not state.work_orders and not state.service_tasks and not state.task_events


# ── 計画の番号 ────────────────────────────────────────────────────────────────

TICKET = {"title": "点検", "external_ref": "plan-1", "due_at": "2027-01-01T09:00:00+09:00", "budget": "100"}
ORDER = {**WO, "external_ref": "plan-1", "tasks": [{"title": "a", "planned_minutes": 30}]}


async def test_resending_a_plan(api, db):
    db()
    ticket = await api.post("/tickets", json=TICKET)
    order = await api.post("/work-orders", json=ORDER)  # 同じ番号でも、チケットとは別に数える
    assert (ticket.status_code, order.status_code) == (201, 201)
    assert ticket.json()["external_ref"] == order.json()["external_ref"] == "plan-1"
    url = f"/work-orders/{order.json()['work_order_id']}"
    assert (await api.post(f"{url}/tasks", json={"title": "b"})).status_code == 201
    assert (await api.patch(f"{url}/tasks/{order.json()['task_ids'][0]}/complete")).status_code == 200

    for _ in range(2):
        for due in ("2027-01-01T09:00:00+09:00", "2027-01-01T00:00:00Z", "2027-01-01T00:00:00"):
            again = await api.post("/tickets", json={**TICKET, "due_at": due, "description": None})
            assert (again.status_code, again.json()) == (200, ticket.json())
        again = await api.post("/work-orders", json=ORDER)
        assert (again.status_code, again.json()["work_order_id"]) == (200, order.json()["work_order_id"])
        assert again.json()["work_order_status"] == "InProgress"  # 今の状態を返す
        for path, body in (("/tickets", {**TICKET, "title": "別"}),
                           ("/tickets", {**TICKET, "due_at": "2027-01-01T09:00:00Z"}),
                           ("/work-orders", {**ORDER, "tasks": []})):
            assert (await api.post(path, json=body)).status_code == 409
        assert (len(state.tickets), len(state.work_orders), len(state.service_tasks)) == (1, 1, 2)
        assert [r["kind"] for r in _rows()] == ["task.created", "task.created", "task.closed"]
        db()  # 再起動しても同じ


def test_requests_without_a_number_always_create(http):
    for path, body in (("/tickets", {"title": "t"}), ("/work-orders", WO)):
        for number in ({}, {"external_ref": None}):
            for _ in range(2):
                resp = http.post(path, json={**body, **number})
                assert (resp.status_code, resp.json()["external_ref"]) == (201, None)
        assert http.post(path, json={**body, "external_ref": ""}).status_code == 422
    assert (len(state.tickets), len(state.work_orders), state.external_requests) == (4, 4, {})


# ── 承認でできる作業 ──────────────────────────────────────────────────────────

def test_task_of_an_approved_inquiry_has_no_personal_reference(http):
    _approve(http, title=f"空調 {RECEIPT}", description="本文", addresses_issue_ids=[_inquiry_issue()])
    [task] = state.service_tasks.values()
    assert (task.title, task.description) == ("問合せの対応（空調）", None)
    assert (task.building_id, task.performed_at, task.performed_on) == ("B1", "urn:r1", None)
    assert (task.work_type, task.headcount, task.planned_minutes) == (None, None, None)
    assert RECEIPT not in task.model_dump_json()
    assert next(iter(state.work_orders.values())).task_ids == [task.task_id]
    assert _bodies() == [{"origin": "inquiry", "demand_ref": None, "due_at": None}]


@pytest.mark.parametrize(("second", "expected"), [
    ({}, ("B1", "urn:r1", None)),
    ({"location_dt_id": "urn:r2"}, ("B1", None, None)),
    ({"building_id": "B2"}, (None, "urn:r1", None)),
    ({"location_level": "device", "location_dt_id": "urn:d1"}, ("B1", None, None)),
    ({"location_level": "floor", "location_dt_id": "urn:f1"}, ("B1", None, None)),  # 部屋と、そのフロアも食い違い
    ({"location_level": None, "location_dt_id": None}, ("B1", None, None)),
])
def test_place_of_several_inquiries(http, second, expected):
    _approve(http, title="t", addresses_issue_ids=[_inquiry_issue(), _inquiry_issue("i2", **second)])
    [task] = state.service_tasks.values()
    assert (task.building_id, task.performed_at, task.performed_on) == expected


@pytest.mark.parametrize(("origin", "title", "place"), [
    ({"location_level": "device", "location_dt_id": "urn:d1"}, "問合せの対応（空調）", (None, "urn:d1")),
    ({"location_level": "floor", "location_dt_id": "urn:f1"}, "問合せの対応（空調）", ("urn:f1", None)),
    ({"location_level": "building", "location_dt_id": "urn:b1"}, "問合せの対応（空調）", ("urn:b1", None)),
    ({"location_level": None, "location_dt_id": None}, "問合せの対応（空調）", (None, None)),
    ({"category": f"x-{RECEIPT}"}, "問合せの対応", ("urn:r1", None)),
])
def test_title_and_place_of_an_inquiry(http, origin, title, place):
    _approve(http, title="t", addresses_issue_ids=[_inquiry_issue(**origin)])
    [task] = state.service_tasks.values()
    assert (task.title, (task.performed_at, task.performed_on)) == (title, place)


def test_task_of_another_ticket_takes_its_title(http):
    _approve(http, title="修理")
    [task] = state.service_tasks.values()
    assert (task.title, task.building_id) == ("修理", None)


# ── 発生の出来事 ──────────────────────────────────────────────────────────────

async def test_every_way_to_create_a_task_leaves_one_event(http):
    due = "2027-01-01T09:00:00+09:00"
    ticket = http.post("/tickets", json={"title": "t", "due_at": due}).json()["ticket_id"]

    def last(count: int) -> dict:
        assert len(state.task_events) == len(state.service_tasks) == count
        assert {e.task_id for e in state.task_events} == set(state.service_tasks)
        assert state.task_events[-1].occurred_at.utcoffset() is not None
        return _bodies()[-1]

    wo = http.post("/work-orders", json={**ORDER, "ticket_id": ticket}).json()["work_order_id"]
    assert last(1) == {"origin": "periodic", "demand_ref": "plan-1", "due_at": due}
    http.post("/work-orders/emergency", json={"reason": "漏水", "ticket_id": ticket, "tasks": [{"title": "a"}]})
    assert last(2) == {"origin": "manual", "demand_ref": None, "due_at": due}
    http.post(f"/ops/work-orders/{wo}/tasks", json={"title": "b"})
    assert last(3) == {"origin": "periodic", "demand_ref": "plan-1", "due_at": due}
    _approve(http, title="t", due_at="2027-01-01T00:00:00")
    assert last(4) == {"origin": "manual", "demand_ref": None, "due_at": "2027-01-01T00:00:00+00:00"}
    state.schedules["s"] = ScheduleDef(schedule_id="s", title="点検", interval_days=30, issue_type="Operations",
                                       next_trigger_at=datetime(2024, 1, 1))
    await wo_scheduler.run_cycle()
    assert last(5) == {"origin": "periodic", "demand_ref": None, "due_at": None}


def test_origin_is_decided_in_order(http):
    http.post("/ingest/iot-event", json={"iot_event_type": "Smoke", "event_state": "ACTIVE", "source_id": "s"})
    [fault] = state.issues
    inquiry = _inquiry_issue()
    _approve(http, title="t", addresses_issue_ids=[fault])
    _approve(http, title="t", addresses_issue_ids=[fault, inquiry])
    _approve(http, title="t", addresses_issue_ids=[fault, inquiry], external_ref="plan-1")
    _approve(http, title="t", addresses_issue_ids=["none"])
    assert [b["origin"] for b in _bodies()] == ["fault", "inquiry", "periodic", "manual"]


def test_closing_leaves_one_event_per_unfinished_task(http):
    wo = http.post("/work-orders/emergency", json={
        "reason": "漏水", "tasks": [{"title": "a"}, {"title": "b"}, {"title": "c"}]}).json()
    url, (first, *rest) = f"/work-orders/{wo['work_order_id']}", wo["task_ids"]
    for _ in range(2):
        assert http.patch(f"{url}/tasks/{first}/complete").status_code == 200
    for _ in range(2):
        assert http.patch(f"{url}/complete-emergency").json()["work_order_status"] == "Completed"
    closed = [(e.task_id, e.body) for e in state.task_events if e.kind == "task.closed"]
    assert closed == [(first, {"via": "complete"})] + [(t, {"via": "complete-emergency"}) for t in rest]


# ── 保存 ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("table", ["records", "task_events"])
async def test_events_and_records_are_saved_together(api, db, table):
    store = db()
    store.db.execute(f"CREATE TEMP TRIGGER broken BEFORE INSERT ON main.{table}"
                     " BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    assert (await api.post("/work-orders", json=ORDER)).status_code == 500
    assert _rows() == [] and store.db.execute("SELECT * FROM records").fetchall() == []

    store.db.execute("DROP TRIGGER broken")
    assert (await api.post("/work-orders", json=ORDER)).status_code == 200  # 送り直しで保存できる
    await api.post("/tickets", json={"title": "t"})
    assert len(_rows()) == 1 and state.task_events == []

    db()
    [row], [task_id] = _rows(), state.service_tasks
    assert (row["kind"], row["task_id"]) == ("task.created", task_id)
    assert json.loads(row["body"]) == {"origin": "periodic", "demand_ref": "plan-1", "due_at": None}
    assert datetime.fromisoformat(row["occurred_at"]).utcoffset() is not None


async def test_saved_events_cannot_be_changed(api, db):
    store = db()
    await api.post("/work-orders", json=ORDER)
    before = [tuple(r) for r in _rows()]
    for sql in ("UPDATE task_events SET kind = 'x'", "DELETE FROM task_events",
                "INSERT OR REPLACE INTO task_events VALUES (1, 'x', 'x', 'x', '{}')"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            store.db.execute(sql)
        store.db.rollback()
    assert [tuple(r) for r in _rows()] == before and len(before) == 1


async def test_database_from_before_this_table(api, db):
    store = db()
    old_task = {"title": "a", "description": None, "precedes_task_ids": [], "performed_at": None, "performed_on": None,
                "task_id": "k", "work_order_id": "w", "is_completed": False, "completed_at": None}
    old_order = {"work_order_id": "w", "ticket_id": "t", "title": "w", "work_order_type": "Inspection",
                 "task_ids": ["k"], "created_at": "2026-01-01T00:00:00"}
    old_ticket = {"ticket_id": "t", "title": "t", "created_at": "2026-01-01T00:00:00"}
    with store.db:
        store.db.execute("DROP TABLE task_events")
        store.db.executemany("INSERT INTO records VALUES (?, ?, ?)", [
            ("service_task", "k", json.dumps(old_task)), ("work_order", "w", json.dumps(old_order)),
            ("ticket", "t", json.dumps(old_ticket))])
    db()
    assert (await api.get("/work-orders/w")).json()["task_ids"] == ["k"]
    assert (await api.get("/tickets/t")).json()["external_ref"] is None
    assert _rows() == []  # 前からある作業には、さかのぼって足さない
    assert (await api.post("/work-orders/w/tasks", json={"title": "b"})).status_code == 201
    assert len(_rows()) == 1


def test_omitted_priority_is_not_the_same_request_as_a_given_one(http):
    first = http.post("/tickets", json=TICKET)
    assert (first.status_code, first.json()["priority"]) == (201, 50)
    for same in (TICKET, {**TICKET, "priority": None}):
        assert http.post("/tickets", json=same).json() == first.json()
    assert http.post("/tickets", json={**TICKET, "priority": 50}).status_code == 409


def test_request_stored_before_the_priority_change_can_be_resent(http):
    first = http.post("/tickets", json=TICKET).json()
    stored = state.external_requests["ticket:plan-1"]
    old = {"target_id": stored.target_id, "body": json.dumps({**json.loads(stored.body), "priority": 50})}
    state.external_requests["ticket:plan-1"] = type(stored).model_validate(old)  # 版の無い、更新前の形
    for same in (TICKET, {**TICKET, "priority": 50}):
        resp = http.post("/tickets", json=same)
        assert (resp.status_code, resp.json()) == (200, first)
    assert http.post("/tickets", json={**TICKET, "priority": 10}).status_code == 409
