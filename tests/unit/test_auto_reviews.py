"""人の確認待ちの一覧と、種類・場所を決めて進める操作。"""
from __future__ import annotations

import sqlite3
from datetime import datetime

import pytest
from fake_bos import minutes
from test_assignments import OPS, SBR, _assign, _mine, _worker, api, certs, db, me  # noqa: F401
from test_auth import OPERATOR, VIEWER, bearer, token
from test_auto_assign import _switch, _topology
from test_auto_policy import (  # noqa: F401
    ASSIGNED,
    T0,
    TIMEOUT,
    _break,
    _fit,
    _holders,
    _log,
    _plan,
    _report,
    _take,
    clock,
)
from test_work_records import _read, out  # noqa: F401

from workorder import state
from workorder.domain.building import Building, BuildingTopology, Floor, SpaceNode
from workorder.domain.workorder import WorkType
from workorder.main import _STATIC
from workorder.store import Store
from workorder.tasks import auto_assign

URL = "/auto-reviews"
ROOM, DEVICE, FLOOR, BUILDING = (f"{SBR}{id_}" for id_ in ("R101", "D1", "F1", "B1"))
TYPE = "wt-repair-replacement"
RELEASED = ("released", None)


async def _list(api, headers=OPS) -> list[dict]:  # noqa: F811
    resp = await api.get(URL, headers=headers)
    assert resp.status_code == 200
    return resp.json()


async def _release(api, task: str, place: str | None = ROOM, headers=OPS, **over):  # noqa: F811
    body = {"work_type": TYPE, "location_dt_id": place, **over}
    return await api.post(f"{URL}/{task}/release", json=body, headers=headers)


async def _waiting(api, clock, reason: str) -> str:  # noqa: F811
    """その理由で確認待ちの作業を作る。担い手は 1 人いて、手が空いている。"""
    await _switch(api)
    await _fit(api, "a")
    unclear = {"invalid_data": {"data": "not json"}, "unmapped_category": {"category": "other"},
               "unknown_location": {"locationId": "R999"}}
    task = _take(clock, 1, **unclear.get(reason, {}))
    auto_assign.run()
    if reason == "start_timeout_limit":
        for _ in range(3):
            clock.advance(60)
            auto_assign.run()
    elif reason == "work_failed":
        assert (await _report(api, "a", "failed", reason="no_access")).status_code == 201
    assert _log(task)[-1] == ("needs_review", reason)
    return task


# ── 進める ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "reason", ["invalid_data", "unmapped_category", "unknown_location", "start_timeout_limit", "work_failed"])
async def test_every_reason_can_be_released(api, db, clock, out, reason):  # noqa: F811
    task = await _waiting(api, clock, reason)
    [item] = await _list(api)
    assert (item["task_id"], item["reason"], item["building_id"]) == (task, reason, "B1")
    [before], _, _ = await _read(api, out)

    resp = await _release(api, task, headers=bearer(token(OPERATOR, sub="boss")))
    assert resp.status_code == 200, resp.text
    assert (resp.json()["result"], resp.json()["task_id"]) == ("assigned", task)
    assert _holders(task) == ["a"] and _log(task)[-2:] == [RELEASED, ASSIGNED]
    assert await _list(api) == []
    released = [d for d in state.store.read_decisions(task) if d.result == "released"]
    assert [d.actor for d in released] == ["boss"]
    assert (await _mine(api, "a"))[0]["work_type"] == TYPE

    db()  # 再起動しても同じ。方策は、受付の内容を理由に確認待ちに戻さない
    auto_assign.run()
    assert _holders(task) == ["a"] and _log(task)[-2:] == [RELEASED, ASSIGNED]
    [after], _, _ = await _read(api, out)
    assert (after["created_at"], after["work_type"], after["space_iri"]) == (before["created_at"], TYPE, ROOM)


async def test_release_without_a_worker_waits(api, clock):  # noqa: F811
    task = await _waiting(api, clock, "unmapped_category")
    resp = await _release(api, task, work_type="wt-cleaning")
    assert (resp.json()["result"], resp.json()["reason"]) == ("waiting", "no_qualified_worker")
    await _fit(api, "cleaner", work_types=["wt-cleaning"])
    assert _holders(task) == ["cleaner"]
    assert (await _release(api, task)).status_code == 409


async def test_timeouts_are_counted_again_after_release(api, clock):  # noqa: F811
    task = await _waiting(api, clock, "start_timeout_limit")
    await _release(api, task)
    before = len(_log(task))
    for _ in range(3):
        assert _holders(task) == ["a"]
        clock.advance(60)
        auto_assign.run()
    limit = ("needs_review", "start_timeout_limit")
    assert _log(task)[before:] == [TIMEOUT, ASSIGNED, TIMEOUT, ASSIGNED, TIMEOUT, limit]
    assert [i["task_id"] for i in await _list(api)] == [task]
    assert (await _release(api, task)).json()["result"] == "assigned"  # 何度でも進められる


async def test_failure_after_release_needs_a_person_again(api, clock):  # noqa: F811
    task = await _waiting(api, clock, "unknown_location")
    await _release(api, task, DEVICE)
    await _report(api, "a", "failed", reason="location_unknown")
    [item] = await _list(api)
    # 人が決めた場所を見せる。受付の場所には戻らない
    assert (item["reason"], item["location"], item["location_dt_id"]) == ("work_failed", "空調機", DEVICE)
    assert (await _release(api, task, None)).status_code == 200
    assert state.service_tasks[task].performed_on is None


@pytest.mark.parametrize(("place", "expected"), [
    (ROOM, (ROOM, None)), (FLOOR, (FLOOR, None)), (BUILDING, (BUILDING, None)), (DEVICE, (None, DEVICE)),
    (None, (None, None))])
async def test_chosen_place(api, clock, place, expected):  # noqa: F811
    task = await _waiting(api, clock, "unmapped_category")
    assert state.service_tasks[task].performed_at == ROOM
    assert (await _release(api, task, place)).status_code == 200
    saved = state.service_tasks[task]
    assert (saved.performed_at, saved.performed_on) == expected


@pytest.mark.parametrize(("place", "name"), [(FLOOR, "1F"), (BUILDING, "本館")])
async def test_chosen_floor_or_building_is_shown(api, clock, place, name):  # noqa: F811
    task = await _waiting(api, clock, "unknown_location")
    await _release(api, task, place)
    [mine] = await _mine(api, "a")
    assert (mine["space_iri"], mine["equipment_iri"]) == (place, None)
    await _report(api, "a", "failed", reason="no_access")
    [item] = await _list(api)
    assert (item["location"], item["location_dt_id"]) == (name, place)


async def test_floors_to_choose_from(api):  # noqa: F811
    _topology()
    for building, expected in ((BUILDING, [{"dt_id": FLOOR, "id": "F1", "name": "1F"}]), (f"{SBR}none", [])):
        resp = await api.get("/topology/floors", params={"building_dt_id": building}, headers=OPS)
        assert (resp.status_code, resp.json()) == (200, expected)


async def test_keeping_the_place_keeps_both_parts(api):  # noqa: F811
    _topology()
    await _switch(api)
    [task] = await _plan(api, {"work_type": None, "performed_at": ROOM, "performed_on": DEVICE})
    [item] = await _list(api)
    assert (item["auto_source"], item["issue_id"], item["category"], item["location"]) == (
        "periodic", None, None, "空調機")
    assert (await _release(api, task, DEVICE)).status_code == 200
    assert (state.service_tasks[task].performed_at, state.service_tasks[task].performed_on) == (ROOM, DEVICE)


# ── 断る ──────────────────────────────────────────────────────────────────────

async def test_only_waiting_tasks_can_be_released(api, clock):  # noqa: F811
    task = await _waiting(api, clock, "unmapped_category")
    [running] = await _plan(api, {})
    [waiting] = await _plan(api, {})
    assert _log(running) == [ASSIGNED] and _log(waiting) == [("waiting", "no_free_worker")]
    log = _log()
    for id_ in (running, waiting):
        assert (await _release(api, id_)).status_code == 409
    assert (await _release(api, "none")).status_code == 404
    assert _log() == log

    # 管理者が割り当てた作業は、もう確認待ちではない。取り下げても、方策には戻らない
    made = await _assign(api, task, await _worker(api, "x"), work_type=TYPE)
    assert made.status_code == 201 and await _list(api) == []
    await api.patch(f"/assignments/{made.json()['assignment_id']}/withdraw", headers=OPS)
    assert await _list(api) == [] and (await _release(api, task)).status_code == 409


async def test_closed_task_is_not_listed(api, clock):  # noqa: F811
    task = await _waiting(api, clock, "unmapped_category")
    wo = state.service_tasks[task].work_order_id
    assert (await api.patch(f"/work-orders/{wo}/tasks/{task}/complete", headers=OPS)).status_code == 200
    assert await _list(api) == [] and (await _release(api, task)).status_code == 409


@pytest.mark.parametrize("body", [
    {"location_dt_id": f"{SBR}OTHER"}, {"location_dt_id": f"{SBR}F2"}, {"location_dt_id": f"{SBR}B2"},
    {"location_dt_id": "R101"}, {"location_dt_id": "F1"}, {"location_dt_id": "B1"},
    {"location_dt_id": ""}, {"work_type": None}, {"work_type": "wt-other"}, {"note": "x"},
])
async def test_bad_choice_changes_nothing(api, clock, body):  # noqa: F811
    task = await _waiting(api, clock, "unmapped_category")
    other = Building(dt_id=f"{SBR}B2", id="B2", name="別館")
    state.topology._topologies[f"{SBR}B2"] = BuildingTopology(
        building=other, floors=[Floor(dt_id=f"{SBR}F2", id="F2", name="別館の階")],
        spaces=[SpaceNode(dt_id=f"{SBR}OTHER", id="R201", name="別館の部屋")])
    before, log = state.store._snapshot(), _log()
    assert (await _release(api, task, **body)).status_code == 422
    assert (state.store._snapshot(), _log()) == (before, log)


@pytest.mark.parametrize("missing", ["work_type", "location_dt_id"])
async def test_both_choices_are_required(api, clock, missing):  # noqa: F811
    task = await _waiting(api, clock, "unmapped_category")
    body = {"work_type": TYPE, "location_dt_id": None}
    del body[missing]
    assert (await api.post(f"{URL}/{task}/release", json=body, headers=OPS)).status_code == 422


async def test_building_switched_off(api, clock):  # noqa: F811
    task = await _waiting(api, clock, "unmapped_category")
    await _switch(api, auto_assign=False)
    [item] = await _list(api)  # 見えなくはしない
    assert item["auto_assign"] is False
    assert (await _release(api, task)).status_code == 409
    await _switch(api)
    assert (await _release(api, task)).status_code == 200


async def test_roles(api, clock):  # noqa: F811
    task = await _waiting(api, clock, "unmapped_category")
    for headers, read, write in ((bearer(token(VIEWER)), 200, 403), (me("a"), 403, 403), ({}, 401, 401)):
        assert (await api.get(URL, headers=headers)).status_code == read
        assert (await _release(api, task, headers=headers)).status_code == write
    assert _log(task) == [("needs_review", "unmapped_category")]


async def test_failed_save_is_not_reported_as_success(api, clock):  # noqa: F811
    task = await _waiting(api, clock, "unmapped_category")
    _break("auto_decisions")
    assert (await _release(api, task)).status_code == 500
    assert not state.assignments
    assert [d.result for d in state.store.read_decisions(task)] == ["needs_review"]
    state.store.db.execute("DROP TRIGGER broken")
    auto_assign.run()  # 次の機会に、進めた記録を先に保存してから割り当てる
    assert _log(task) == [("needs_review", "unmapped_category"), RELEASED, ASSIGNED]


# ── 一覧 ──────────────────────────────────────────────────────────────────────

async def test_list_shows_what_is_needed_and_no_receipt(api, clock):  # noqa: F811
    await _switch(api)
    second = _take(clock, 2, receipt="000043", locationId="R999")
    clock.now -= minutes(30)
    first = _take(clock, 1, receipt="000042", category="other")
    auto_assign.run()
    resp = await api.get(URL, headers=OPS)
    one, two = resp.json()
    assert (one["task_id"], two["task_id"]) == (first, second)  # 発生した順
    assert datetime.fromisoformat(two["created_at"]) == T0
    assert (one["category"], one["location"], one["work_type"]) == ("その他", "会議室A", None)
    assert (two["category"], two["location"], two["work_type"]) == ("照明", "R999", TYPE)
    assert state.issues[one["issue_id"]].inquiry.receipt_no == "000042"
    assert "000042" not in resp.text and "000043" not in resp.text


def test_screen_knows_every_work_type():
    page = (_STATIC / "src" / "review-page.jsx").read_text("utf-8")
    for work_type in WorkType:
        assert f'"{work_type}":' in page and f'"{work_type.label}"' in page
    index = (_STATIC / "index.html").read_text("utf-8")
    assert index.index("src/review-page.jsx") < index.index("src/app.jsx")


# ── 前の形のファイル ──────────────────────────────────────────────────────────

def test_file_without_issue_id_is_upgraded(tmp_path):
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.executescript("""
        CREATE TABLE auto_decisions (
          id INTEGER PRIMARY KEY, decided_at TEXT NOT NULL, actor TEXT NOT NULL, rule TEXT NOT NULL,
          task_id TEXT NOT NULL, result TEXT NOT NULL, reason TEXT, assignment_id TEXT);
        INSERT INTO auto_decisions VALUES
          (1, '2026-12-28T01:00:00.000000+00:00', 'policy:auto', 'auto-assign/1', 't', 'assigned', NULL, 'a');
    """)
    old.close()
    for _ in range(2):
        store = Store(path)
        [decision] = store.read_decisions()
        assert (decision.assignment_id, decision.issue_id) == ("a", None)
        store.close()
