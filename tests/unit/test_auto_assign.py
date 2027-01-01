"""自動の割り当ての前提：ビルごとの設定・担い手の条件・受付からの作業の作成。"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fake_bos import minutes
from fastapi.testclient import TestClient
from test_assignments import OPS, SBR, _assign, _worker, api, certs, db, me  # noqa: F401
from test_auth import VIEWER, bearer, token
from test_task_events import ORDER
from test_work_records import _read, out  # noqa: F401

from workorder import state
from workorder.auto import DEFAULT_WORK_TYPES, AutoConfig
from workorder.domain.building import Building, BuildingTopology, DeviceNode, Floor, SpaceNode
from workorder.domain.workorder import WorkType
from workorder.main import app
from workorder.tasks.intake import IntakePoint, IntakeService

URL = "/building-settings"
P = "B1-INQUIRY"
POINT = IntakePoint(point_id=P, building_id="B1")
T0 = datetime(2026, 12, 28, 1, 0, tzinfo=timezone.utc)
NOW = T0 + minutes(7)
HOURS = {"time_zone": "Asia/Tokyo", "shifts": [{"days": ["mon", "fri"], "start": "22:00", "end": "06:00"}]}
CONDITIONS = {"building_ids": ["B1", "B2"], "work_types": ["wt-cleaning"], "work_hours": HOURS}


def _topology() -> None:
    state.topology._topologies[f"{SBR}B1"] = BuildingTopology(
        building=Building(dt_id=f"{SBR}B1", id="B1", name="本館"),
        floors=[Floor(dt_id=f"{SBR}F1", id="F1", name="1F")],
        spaces=[SpaceNode(dt_id=f"{SBR}R101", id="R101", name="会議室A")],
        devices=[DeviceNode(dt_id=f"{SBR}D1", id="D1", name="空調機")],
    )


def _reading(seq: int = 1, receipt: str | None = None, data: str | None = None, **over) -> dict:
    body = {"schema": "inquiry-intake/1", "receiptNo": receipt or f"{seq:06d}", "category": "lighting",
            "severity": "2", "locationId": "R101", "status": "received", **over}
    return {"value": seq, "datetime": (T0 + minutes(seq)).isoformat(), "data": data or json.dumps(body)}


def _take(reading: dict, point: IntakePoint = POINT):
    _topology()
    return IntakeService(state.store, [point], now=lambda: NOW).take(point, reading)


async def _switch(api, building: str = "B1", **values):  # noqa: F811
    resp = await api.patch(f"{URL}/{building}", json=values or {"auto_assign": True}, headers=OPS)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _counts() -> tuple[int, ...]:
    """メモリ上の記録と、保存した記録が同じであることも確かめる。"""
    kinds = ("issue", "ticket", "work_order", "service_task")
    memory = tuple(map(len, (state.issues, state.tickets, state.work_orders, state.service_tasks)))
    saved = dict(state.store.db.execute("SELECT kind, count(*) FROM records GROUP BY kind").fetchall())
    assert memory == tuple(saved.get(k, 0) for k in kinds)
    return memory


def _created() -> list[sqlite3.Row]:
    return state.store.db.execute("SELECT * FROM task_events WHERE kind = 'task.created' ORDER BY id").fetchall()


# ── ビルごとの設定 ────────────────────────────────────────────────────────────

async def test_settings_are_off_until_changed(api, db):  # noqa: F811
    off = {"building_id": "B1", "auto_assign": False, "auto_complete": False}
    assert (await api.get(URL, headers=OPS)).json() == []
    assert (await api.get(f"{URL}/B1", headers=OPS)).json() == off
    assert state.building_settings == {}  # 読んだだけでは作らない
    assert await _switch(api, auto_complete=True) == {**off, "auto_complete": True}
    on = {**off, "auto_assign": True, "auto_complete": True}
    assert await _switch(api, " B1 ", auto_assign=True, auto_complete=None) == on  # 省略と null は変えない
    db()
    assert (await api.get(URL, headers=OPS)).json() == [on]
    assert (await api.get(f"{URL}/B2", headers=OPS)).json()["auto_assign"] is False
    assert await _switch(api, auto_assign=False) == {**on, "auto_assign": False}


async def test_only_operators_can_change_settings(api):  # noqa: F811
    await _worker(api, "a")
    for headers, read, write in ((bearer(token(VIEWER)), 200, 403), (me("a"), 403, 403), ({}, 401, 401)):
        assert (await api.get(URL, headers=headers)).status_code == read
        assert (await api.get(f"{URL}/B1", headers=headers)).status_code == read
        assert (await api.patch(f"{URL}/B1", json={"auto_assign": True}, headers=headers)).status_code == write
    assert state.building_settings == {}


@pytest.mark.parametrize(("building", "body"), [
    ("B1", {"auto_assign": "yes"}), ("B1", {"auto_assign": 1}), ("B1", {"autoAssign": True}), ("B1", []),
    ("%20", {"auto_assign": True}),
])
async def test_malformed_settings_are_422(api, building, body):  # noqa: F811
    assert (await api.patch(f"{URL}/{building}", json=body, headers=OPS)).status_code == 422
    assert state.building_settings == {}


# ── 全体の設定 ────────────────────────────────────────────────────────────────

def test_global_defaults(monkeypatch):
    for name in ("AUTO_WORK_TYPE_MAP", "AUTO_START_TIMEOUT_MIN", "AUTO_MAX_TIMEOUTS"):
        monkeypatch.setenv(name, "")
    config = AutoConfig.from_env()
    assert config == AutoConfig() and (config.start_timeout, config.max_timeouts) == (timedelta(hours=1), 3)
    assert config.work_types == {
        "hvac": "wt-check-investigation", "equipment-failure": "wt-check-investigation",
        "lighting": "wt-repair-replacement", "cleaning": "wt-cleaning"}


def test_global_settings(monkeypatch):
    monkeypatch.setenv("AUTO_WORK_TYPE_MAP", '{"other": "wt-inspection", "hvac": null}')
    monkeypatch.setenv("AUTO_START_TIMEOUT_MIN", "0.5")
    monkeypatch.setenv("AUTO_MAX_TIMEOUTS", "1")
    monkeypatch.setenv("AUTO_CHECK_INTERVAL_SEC", "5")
    config = AutoConfig.from_env()
    assert (config.start_timeout, config.max_timeouts, config.check_interval_sec) == (timedelta(seconds=30), 1, 5)
    assert config.work_types.keys() == DEFAULT_WORK_TYPES.keys() - {"hvac"} | {"other"}


@pytest.mark.parametrize(("name", "value"), [
    *[("AUTO_WORK_TYPE_MAP", v) for v in ("x", "[]", '{"hvac": "wt-other"}', '{"": "wt-cleaning"}')],
    *[("AUTO_START_TIMEOUT_MIN", v) for v in ("0", "-1", "nan", "inf", "x", "1e300", "1e-300")],
    *[("AUTO_MAX_TIMEOUTS", v) for v in ("0", "-1", "1.5", "x")],
    *[("AUTO_CHECK_INTERVAL_SEC", v) for v in ("0", "0.5", "inf", "x")],
])
def test_bad_global_setting_stops_the_start(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name), TestClient(app):
        pass


# ── 担い手の条件 ──────────────────────────────────────────────────────────────

async def test_worker_conditions(api, db):  # noqa: F811
    plain = {"sub": "a", "kind": "human", "active": True}
    a = (await api.post("/workers", json=plain, headers=OPS)).json()
    assert a == {**plain, "worker_id": a["worker_id"]}  # 条件を決めていなければ、前と同じ応答
    b = (await api.post("/workers", json={**plain, "sub": "b", **CONDITIONS}, headers=OPS)).json()
    assert b == {**plain, "sub": "b", "worker_id": b["worker_id"], **CONDITIONS}

    url = f"/workers/{a['worker_id']}"
    assert (await api.patch(url, json=CONDITIONS, headers=OPS)).json() == {**a, **CONDITIONS}
    changed = (await api.patch(url, json={"building_ids": [], "work_types": None}, headers=OPS)).json()
    assert changed == {**a, **CONDITIONS, "building_ids": []}  # 空の一覧で消し、null は変えない
    db()
    listed = (await api.get("/workers", headers=OPS)).json()
    assert sorted(listed, key=lambda w: w["sub"]) == [changed, b]


@pytest.mark.parametrize("bad", [
    {"building_ids": [" "]}, {"building_ids": ["B1", " B1"]}, {"building_ids": "B1"},
    {"work_types": ["wt-other"]}, {"work_types": ["wt-cleaning", "wt-cleaning"]},
    {"work_hours": {"time_zone": "Asia/Nowhere", "shifts": []}}, {"work_hours": {"time_zone": "Asia/Tokyo"}},
    {"work_hours": {**HOURS, "shifts": [{"days": ["mon"], "start": "09:00", "end": "09:00"}]}},
])
async def test_invalid_conditions_are_422(api, bad):  # noqa: F811
    id_ = await _worker(api, "a")
    before = state.workers[id_].model_copy()
    assert (await api.post("/workers", json={"sub": "b", "kind": "human", **bad}, headers=OPS)).status_code == 422
    assert (await api.patch(f"/workers/{id_}", json={"active": False, **bad}, headers=OPS)).status_code == 422
    assert state.workers == {id_: before}


# ── 受付からの作業 ────────────────────────────────────────────────────────────

@pytest.mark.parametrize(("severity", "priority"), [("3", 10), ("2", 50), ("1", 90)])
async def test_severity_becomes_the_ticket_priority(api, out, severity, priority):  # noqa: F811
    await _switch(api)
    _take(_reading(severity=severity))
    assert [t.priority for t in state.tickets.values()] == [priority]


async def test_lighting_inquiry_becomes_one_task(api, out):  # noqa: F811
    await _switch(api)
    issue = _take(_reading(receipt="000042"))
    assert _counts() == (1, 1, 1, 1)
    [ticket], [wo], [task] = state.tickets.values(), state.work_orders.values(), state.service_tasks.values()
    assert (ticket.addresses_issue_ids, wo.ticket_id, wo.task_ids) == (
        [issue.issue_id], ticket.ticket_id, [task.task_id])
    assert (task.work_order_id, wo.work_order_status, wo.work_order_type) == (
        wo.work_order_id, "Open", "CorrectiveMaintenance")
    assert (task.work_type, task.building_id, task.performed_at, task.performed_on) == (
        "wt-repair-replacement", "B1", f"{SBR}R101", None)
    assert {ticket.title, wo.title, task.title, task.worker_title} == {"問合せの対応（照明）"}
    assert task.auto_source == "inquiry"
    assert ticket.created_at == wo.created_at == NOW.replace(tzinfo=None)
    for record in (ticket, wo, task):
        assert "000042" not in record.model_dump_json()
    assert not state.estimates and not state.notifications and not state.assignments

    [row] = _created()
    assert (row["task_id"], datetime.fromisoformat(row["occurred_at"])) == (task.task_id, NOW)  # 届いた時刻ではない
    assert json.loads(row["body"]) == {"origin": "inquiry", "demand_ref": None, "due_at": None}

    [line], _, _ = await _read(api, out)
    assert (line["record_id"], line["outcome"], line["origin"], line["work_type"], line["space_iri"]) == (
        task.task_id, "open", "inquiry", "wt-repair-replacement", f"{SBR}R101")
    assert datetime.fromisoformat(line["created_at"]) == NOW
    # 増えた印は、これまでの応答に出さない
    assert "auto_source" not in (await api.get("/ops/flows", headers=OPS)).text


@pytest.mark.parametrize(("over", "status", "work_type", "place"), [
    ({"category": "other"}, "Open", None, (f"{SBR}R101", None)),
    ({"category": "accessibility"}, "Open", None, (f"{SBR}R101", None)),
    ({"category": "new-kind"}, "PendingReview", None, (f"{SBR}R101", None)),
    ({"locationId": "R999"}, "PendingReview", "wt-repair-replacement", (None, None)),
    ({"locationId": "D1", "category": "hvac"}, "Open", "wt-check-investigation", (None, f"{SBR}D1")),
    ({"locationId": "F1", "category": "cleaning"}, "Open", "wt-cleaning", (f"{SBR}F1", None)),
    ({"locationId": "B1", "category": "cleaning"}, "Open", "wt-cleaning", (f"{SBR}B1", None)),
    ({"schema": "inquiry-intake/2"}, "PendingReview", None, (None, None)),
    ({"data": "not json"}, "PendingReview", None, (None, None)),
])
async def test_unclear_inquiry_also_becomes_a_task(api, out, over, status, work_type, place):  # noqa: F811
    await _switch(api)
    assert _take(_reading(**over)).issue_status == status
    assert _counts() == (1, 1, 1, 1)
    [task] = state.service_tasks.values()
    assert (task.work_type, (task.performed_at, task.performed_on)) == (work_type, place)
    assert "new-kind" not in task.title
    [line], _, _ = await _read(api, out)
    assert (line["outcome"], line["work_type"], line["building_id"]) == ("open", work_type, "B1")


async def test_work_type_table_can_be_changed(api):  # noqa: F811
    await _switch(api)
    state.auto = AutoConfig(work_types={"other": WorkType.INSPECTION})
    _take(_reading(1, category="other"))
    _take(_reading(2))
    assert [t.work_type for t in state.service_tasks.values()] == ["wt-inspection", None]


async def test_only_inquiries_taken_while_on(api):  # noqa: F811
    await _switch(api, "B2")
    await _switch(api, auto_complete=True)  # 自動の完了だけでは作らない
    _take(_reading(1))
    assert _counts() == (1, 0, 0, 0)
    await _switch(api)
    assert _take(_reading(1)) is None  # 「入」にする前の受付が、もう一度届いた
    assert _counts() == (1, 0, 0, 0)
    _take(_reading(2))
    assert _counts() == (2, 1, 1, 1)
    await _switch(api, auto_assign=False)
    _take(_reading(3))
    assert _counts() == (3, 1, 1, 1)


async def test_building_without_an_id(api):  # noqa: F811
    await _switch(api)
    _take(_reading(1), IntakePoint(point_id=P, building_id=" "))
    assert _counts() == (1, 0, 0, 0)


async def test_resent_inquiry_makes_no_more_work(api, db):  # noqa: F811
    await _switch(api)
    _take(_reading(1, "000001"))
    for _ in range(2):
        assert _take(_reading(1, "000001")) is None
        assert _take(_reading(2, "000001")) is None  # 同じ受付が、別の番号で届いた
        assert _counts() == (1, 1, 1, 1) and len(_created()) == 1
        db()


@pytest.mark.parametrize(("table", "when"), [
    ("intakes", "1"), ("task_events", "1"), ("intake_gaps", "1"),
    *[("records", f"NEW.kind = '{k}'") for k in ("issue", "ticket", "work_order", "service_task")],
])
async def test_failed_save_leaves_nothing_and_is_retried(api, db, table, when):  # noqa: F811
    await _switch(api)
    first = _reading(1)
    state.store.note_head(P, 3, T0, 1, NOW)  # 1〜3 が欠番。1 を埋めると、残りの欠番を書き直す
    state.store.db.execute(f"CREATE TEMP TRIGGER broken BEFORE INSERT ON main.{table} WHEN {when}"
                           " BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    with pytest.raises(sqlite3.IntegrityError, match="disk full"):
        _take(first)
    assert _counts() == (0, 0, 0, 0) and _created() == [] and state.task_events == []
    assert state.store.intake_status(P)["missing"][0]["seq_from"] == 1  # 取り直しの対象のまま

    db()  # 止まって起動し直しても、次の取り込みで 1 組だけできる
    assert _counts() == (0, 0, 0, 0)
    assert _take(first) and _take(first) is None
    assert _counts() == (1, 1, 1, 1) and len(_created()) == 1
    before = state.store._snapshot()
    state.store.flush()
    db()
    assert state.store._snapshot() == before and len(_created()) == 1
    assert _take(first) is None


async def test_approving_an_estimate_adds_no_second_order(api, db):  # noqa: F811
    await _switch(api)
    issue = _take(_reading())
    [ticket] = state.tickets
    before = state.store._snapshot()
    db()
    for _ in range(2):
        estimate = (await api.post("/estimates", headers=OPS, json={
            "ticket_id": ticket, "title": "見積", "estimated_cost": "1", "estimated_duration": "P1D"})).json()
        approved = await api.patch(f"/estimates/{estimate['estimate_id']}/approve", headers=OPS)
        assert (approved.status_code, approved.json()["estimate_status"]) == (200, "approved")
        assert approved.json()["approved_at"]
    assert _counts() == (1, 1, 1, 1) and not state.notifications
    assert before.items() <= state.store._snapshot().items()

    # 人が別に起票した Ticket は、今までどおり
    other = (await api.post("/tickets", headers=OPS, json={
        "title": "t", "addresses_issue_ids": [issue.issue_id]})).json()["ticket_id"]
    estimate = (await api.post("/estimates", headers=OPS, json={
        "ticket_id": other, "title": "見積", "estimated_cost": "1", "estimated_duration": "P1D"})).json()
    await api.patch(f"/estimates/{estimate['estimate_id']}/approve", headers=OPS)
    assert _counts() == (1, 2, 2, 2)
    assert [n.topic for n in state.notifications.values()] == ["wo.assigned"]


async def test_task_from_an_inquiry_can_be_assigned_by_hand(api):  # noqa: F811
    await _switch(api)
    _take(_reading())
    [task] = state.service_tasks
    assert (await _assign(api, task, await _worker(api, "a"))).status_code == 201  # 条件の無い担い手でもよい
    [mine] = (await api.get("/my/assignments", headers=me("a"))).json()["items"]
    assert (mine["title"], mine["work_type"]) == ("問合せの対応（照明）", "wt-repair-replacement")


# ── 定期の業務 ────────────────────────────────────────────────────────────────

async def test_periodic_tasks_are_marked_when_made(api, db):  # noqa: F811
    def marks() -> list[str | None]:
        return [state.service_tasks[t].auto_source for w in state.work_orders.values() for t in w.task_ids]

    tasks = [{"title": "a", "building_id": "B1"}, {"title": "b", "building_id": "B2"}, {"title": "c"}]
    plan = {**ORDER, "tasks": tasks}
    off = await api.post("/work-orders", json={**plan, "external_ref": "before"}, headers=OPS)
    assert marks() == [None] * 3
    await _switch(api)
    assert (await api.post("/work-orders", json={**plan, "external_ref": "before"}, headers=OPS)).status_code == 200
    assert marks() == [None] * 3  # 送り直しでは変わらない
    await api.post("/work-orders", json={**plan, "external_ref": None}, headers=OPS)
    assert marks() == [None] * 6
    on = await api.post("/work-orders", json=plan, headers=OPS)
    assert marks()[6:] == ["periodic", None, None]
    assert on.json().keys() == off.json().keys()

    # 要求では印を付けられない。後から足した作業にも付かない
    url = f"/work-orders/{on.json()['work_order_id']}/tasks"
    await api.post(url, json={"title": "d", "building_id": "B1", "auto_source": "inquiry"}, headers=OPS)
    assert marks()[6:] == ["periodic", None, None, None]
    db()
    assert sorted(map(str, marks())) == ["None"] * 9 + ["periodic"]


async def test_periodic_order_does_not_stop_an_approval(api):  # noqa: F811
    await _switch(api)
    ticket = (await api.post("/tickets", json={"title": "t"}, headers=OPS)).json()["ticket_id"]
    body = {**ORDER, "ticket_id": ticket, "tasks": [{"title": "a", "building_id": "B1"}]}
    await api.post("/work-orders", json=body, headers=OPS)
    estimate = (await api.post("/estimates", headers=OPS, json={
        "ticket_id": ticket, "title": "見積", "estimated_cost": "1", "estimated_duration": "P1D"})).json()
    await api.patch(f"/estimates/{estimate['estimate_id']}/approve", headers=OPS)
    assert len(state.work_orders) == 2


# ── 前の版の記録 ──────────────────────────────────────────────────────────────

async def test_database_from_before_these_fields(api, db):  # noqa: F811
    old = {
        ("worker", "w1"): {"sub": "a", "kind": "human", "active": True, "worker_id": "w1"},
        ("service_task", "k"): {
            "title": "a", "description": None, "precedes_task_ids": [], "performed_at": None, "performed_on": None,
            "work_type": "wt-inspection", "building_id": "B1", "headcount": None, "planned_minutes": None,
            "task_id": "k", "work_order_id": "w", "worker_title": None, "is_completed": False, "completed_at": None},
        ("work_order", "w"): {
            "work_order_id": "w", "ticket_id": "t", "title": "w", "work_order_type": "Inspection", "task_ids": ["k"],
            "created_at": "2026-01-01T00:00:00"},
    }
    with state.store.db:
        state.store.db.executemany(
            "INSERT INTO records VALUES (?, ?, ?)", [(*key, json.dumps(body)) for key, body in old.items()])
    _take(_reading(receipt="000001"))
    db()
    assert (await api.get("/workers", headers=OPS)).json() == [old["worker", "w1"]]
    assert state.service_tasks["k"].auto_source is None
    assert [i.inquiry.receipt_no for i in state.issues.values()] == ["000001"]
    await _switch(api)
    assert _take(_reading(receipt="000001")) is None  # 前に取り込んだ受付には、作らない
    assert list(state.service_tasks) == ["k"]
    assert (await _assign(api, "k", "w1")).status_code == 201
