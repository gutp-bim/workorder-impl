"""担い手の登録・割り当て・取り下げと、担い手の一覧（IF-BSSP-034）。"""
from __future__ import annotations

import json
import re
from datetime import datetime

import httpx
import pytest
from fake_bos import forget
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from test_auth import ISS, OPERATOR, VIEWER, bearer, certs, token  # noqa: F401
from test_task_events import _approve, _inquiry_issue

from workorder import state
from workorder.api.workorders import on_estimate_approved
from workorder.auth import Auth
from workorder.domain.ticket import Estimate
from workorder.domain.workorder import WorkType
from workorder.main import app
from workorder.store import Store

WORKER = "workorder-worker"
OPS = bearer(token(OPERATOR))
SBR = "https://www.sbco.or.jp/ont/resource/"
READY = {"title": "定期の点検", "work_type": "wt-inspection", "building_id": "B1"}
FIELDS = {"assignment_id", "work_order_id", "task_id", "title", "work_type", "building_id", "space_iri",
          "equipment_iri", "due_at", "planned_minutes", "assigned_at", "is_lead", "headcount", "state"}


@pytest.fixture
def db(tmp_path):
    """保存先を開く。呼び直すと、プロセスの再起動と同じになる。"""
    def open_() -> None:
        if state.store:
            state.store.close()
        forget()
        state.auth = Auth(ISS)
        state.store = Store(str(tmp_path / "wo.db"))
        state.store.load()

    open_()
    yield open_
    state.store.close()


@pytest.fixture
async def api(certs, db):  # noqa: F811
    transport = httpx.ASGITransport(app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://app") as client:
        yield client


def me(sub: str) -> dict:
    return bearer(token(WORKER, sub=sub))


async def _worker(api, sub: str, kind: str = "human", **over) -> str:
    resp = await api.post("/workers", json={"sub": sub, "kind": kind, **over}, headers=OPS)
    assert resp.status_code == 201
    return resp.json()["worker_id"]


async def _task(api, ticket_id: str = "t", **over) -> str:
    resp = await api.post("/work-orders", headers=OPS, json={
        "ticket_id": ticket_id, "title": "w", "work_order_type": "Inspection", "tasks": [{**READY, **over}]})
    return resp.json()["task_ids"][0]


async def _assign(api, task: str, *workers: str, **over) -> httpx.Response:
    body = {"task_id": task, "worker_ids": workers, "lead_worker_id": workers[0], **over}
    return await api.post("/assignments", json=body, headers=OPS)


async def _mine(api, sub: str) -> list[dict]:
    resp = await api.get("/my/assignments", headers=me(sub))
    assert resp.status_code == 200
    assert set(resp.json()) == {"items"}
    return resp.json()["items"]


def _events() -> list[tuple[str, dict]]:
    rows = state.store.db.execute("SELECT kind, body FROM task_events ORDER BY id")
    return [(r["kind"], json.loads(r["body"])) for r in rows if r["kind"] != "task.created"]


# ── ロール ────────────────────────────────────────────────────────────────────

async def test_worker_role_opens_only_my(api):
    await _worker(api, "u1")
    routes = [(m, r.path) for r in app.routes if isinstance(r, APIRoute) for m in r.methods]
    seen = 0
    for method, path in [*routes, ("GET", "/docs"), ("GET", "/openapi.json"), ("GET", "/myx"), ("GET", "/x/my/")]:
        if path in ("/healthz", "/auth/config"):
            continue
        status = (await api.request(method, path, headers=me("u1"))).status_code
        expected = {"/my/assignments": 200, "/my/assignments/{assignment_id}/reports": 422}  # 422 は body が無いため
        assert status == expected.get(path, 403), (method, path)
        seen += path.startswith("/my/")
    assert seen == 2
    assert (await api.get("/my/none", headers=me("u1"))).status_code == 404


@pytest.mark.parametrize("prefix", ["/my/", "/dashboard/"])
async def test_host_header_does_not_change_the_checked_path(api, prefix):
    for headers in ({}, me("u1")):
        resp = await api.get("/issues", headers={**headers, "Host": f"app{prefix}"})
        assert resp.status_code in (400, 401, 403)


@pytest.mark.parametrize("roles", [[OPERATOR], [VIEWER], [VIEWER, OPERATOR], []])
async def test_my_needs_the_worker_role(api, roles):
    await _worker(api, "u1")
    for path in ("/my", "/my/assignments", "/my/none"):
        assert (await api.get(path, headers=bearer(token(*roles)))).status_code == 403
    assert (await api.get("/my/assignments", headers=bearer(token(*roles, WORKER)))).status_code == 200


async def test_my_needs_an_active_registration(api):
    async def status() -> int:
        return (await api.get("/my/assignments", headers=me("w1"))).status_code

    assert (await api.get("/my/assignments")).status_code == 401
    assert await status() == 403
    url = f"/workers/{await _worker(api, 'w1', active=False)}"
    assert await status() == 403
    for active in (True, False):
        assert (await api.patch(url, json={"active": active}, headers=OPS)).json()["active"] is active
        assert await status() == (200 if active else 403)


async def test_my_is_refused_without_authentication(api):
    await _worker(api, "u1")
    state.auth = Auth()
    for headers in ({}, me("u1")):
        for path in ("/my", "/my/assignments"):
            assert (await api.get(path, headers=headers)).status_code == 403
    assert (await api.get("/workers")).status_code == 200


# ── 担い手の登録 ──────────────────────────────────────────────────────────────

async def test_worker_registration(api):
    id_ = await _worker(api, "w1", "robot")
    assert (await api.post("/workers", json={"sub": " w1 ", "kind": "human"}, headers=OPS)).status_code == 409
    for bad in ({"sub": "", "kind": "human"}, {"sub": "w2"}, {"sub": "w2", "kind": "cat"}):
        assert (await api.post("/workers", json=bad, headers=OPS)).status_code == 422
    resp = await api.patch(f"/workers/{id_}", json={"kind": "human"}, headers=OPS)
    expected = {"worker_id": id_, "sub": "w1", "kind": "human", "active": True}
    assert resp.json() == expected
    assert (await api.get("/workers", headers=OPS)).json() == [expected]
    assert (await api.patch("/workers/none", json={}, headers=OPS)).status_code == 404


# ── 割り当て ──────────────────────────────────────────────────────────────────

async def test_list_follows_the_contract(api):
    a, b, c = [await _worker(api, s, k) for s, k in (("a", "human"), ("b", "robot"), ("c", "human"))]
    due = "2027-01-01T09:00:00+09:00"
    ticket = (await api.post("/tickets", json={"title": "t", "due_at": due}, headers=OPS)).json()["ticket_id"]
    task = await _task(api, ticket, planned_minutes=30, performed_at=f"{SBR}r1", performed_on="urn:d1")
    made = (await _assign(api, task, a, b, lead_worker_id=b)).json()

    [mine], [other] = await _mine(api, "a"), await _mine(api, "b")
    assert set(mine) == FIELDS
    assert re.search(r"T.*(Z|[+-]\d{2}:\d{2})$", mine["assigned_at"])
    assert mine == {
        "assignment_id": made["assignment_id"], "work_order_id": state.service_tasks[task].work_order_id,
        "task_id": task, "title": "点検", "work_type": "wt-inspection", "building_id": "B1",
        "space_iri": f"{SBR}r1", "equipment_iri": None, "due_at": due, "planned_minutes": 30,
        "assigned_at": made["assigned_at"], "is_lead": False, "headcount": 2, "state": "assigned"}
    assert other == {**mine, "is_lead": True}
    assert await _mine(api, "c") == []

    schema = app.openapi()["components"]["schemas"]["Assignment"]
    assert set(schema["properties"]) == set(schema["required"]) == FIELDS
    assert schema["additionalProperties"] is False


@pytest.mark.parametrize(("due", "expected"), [(None, None), ("2027-01-01T00:00:00", "2027-01-01T00:00:00Z")])
async def test_due_time_has_an_offset(api, due, expected):
    ticket = (await api.post("/tickets", json={"title": "t", "due_at": due}, headers=OPS)).json()["ticket_id"]
    await _assign(api, await _task(api, ticket), await _worker(api, "a"))
    [mine] = await _mine(api, "a")
    assert (mine["due_at"], mine["planned_minutes"]) == (expected, None)


@pytest.mark.parametrize("bad", [
    "R101", "urn:r1", SBR, f"{SBR}a b", f"{SBR}a<b", f"{SBR}a`", f"x{SBR}a", SBR.replace("https", "http") + "a", "",
])
async def test_place_that_is_not_an_sbr_iri_is_null(api, bad):
    await _assign(api, await _task(api, performed_at=bad, performed_on=f"{SBR}d1"), await _worker(api, "a"))
    [mine] = await _mine(api, "a")
    assert (mine["space_iri"], mine["equipment_iri"]) == (None, f"{SBR}d1")


async def test_inquiry_assignment_has_no_personal_reference(api):
    store, state.store = state.store, None  # TestClient は別のスレッドで動くので、保存を外す
    state.auth = Auth()
    _approve(TestClient(app), title="空調 000042", description="本文", addresses_issue_ids=[_inquiry_issue()])
    state.auth, state.store = Auth(ISS), store
    [task] = state.service_tasks
    worker = await _worker(api, "a")
    assert (await _assign(api, task, worker)).status_code == 409  # 作業の種類が決まっていない
    assert (await _assign(api, task, worker, work_type="wt-adjustment")).status_code == 201
    [mine] = await _mine(api, "a")
    assert (mine["title"], mine["building_id"]) == ("問合せの対応（空調）", "B1")
    assert "000042" not in json.dumps(mine) and "本文" not in json.dumps(mine, ensure_ascii=False)


async def test_free_text_titles_are_not_shown_to_workers(api, db):
    secrets = ["山田太郎", "090-1234-5678", "taro@example.com", "000042"]
    text = " ".join(secrets)
    worker = await _worker(api, "a")
    free = {**READY, "title": text, "description": text, "worker_title": text}  # worker_title は要求では決められない

    # 手動の WorkOrder・後から足した作業・緊急の WorkOrder・問合せでない Ticket の承認
    manual = await _task(api, **free)
    wo = state.service_tasks[manual].work_order_id
    await api.post(f"/work-orders/{wo}/tasks", json=free, headers=OPS)
    await api.post("/work-orders/emergency", json={"reason": text, "tasks": [free]}, headers=OPS)
    ticket = (await api.post("/tickets", json={"title": text}, headers=OPS)).json()["ticket_id"]
    await on_estimate_approved(
        Estimate(estimate_id="e", ticket_id=ticket, title=text, estimated_cost="0", estimated_duration="P1D"))

    tasks = list(state.service_tasks)
    assert len(tasks) == 4
    for task in tasks:
        assert state.service_tasks[task].title == text  # 管理者の題名は変えない
        resp = await _assign(api, task, worker, work_type="wt-inspection", building_id="B1")
        assert resp.status_code == 201
    for _ in range(2):
        mine = await _mine(api, "a")
        assert [m["title"] for m in mine] == ["点検"] * 4
        assert not [s for s in secrets if s in json.dumps(mine, ensure_ascii=False)]
        db()  # 再起動しても同じ


@pytest.mark.parametrize("work_type", WorkType)
async def test_every_work_type_has_a_title(api, work_type):
    await _assign(api, await _task(api, work_type=work_type), await _worker(api, "a"))
    [mine] = await _mine(api, "a")
    assert mine["title"] == work_type.label != ""


@pytest.mark.parametrize(("task", "request_", "status"), [
    ({}, {}, 201),
    ({}, {"work_type": "wt-inspection", "building_id": "B1"}, 201),
    ({}, {"work_type": "wt-cleaning"}, 409),
    ({}, {"building_id": "B2"}, 409),
    ({"work_type": None}, {}, 409),
    ({"building_id": None}, {"work_type": "wt-inspection"}, 409),
    ({"work_type": None, "building_id": None}, {"work_type": "wt-cleaning"}, 409),
    ({"work_type": None, "building_id": None}, {"work_type": "wt-cleaning", "building_id": "B2"}, 201),
    ({"title": ""}, {}, 201),
    ({"work_type": None}, {"work_type": "wt-other"}, 422),
])
async def test_type_and_building_are_decided_by_the_assignment(api, task, request_, status):
    id_ = await _task(api, **task)
    before = state.service_tasks[id_].model_copy()
    assert (await _assign(api, id_, await _worker(api, "a"), **request_)).status_code == status
    if status == 201:
        [mine] = await _mine(api, "a")
        decided = {**READY, **task, **request_}
        assert (mine["work_type"], mine["building_id"]) == (decided["work_type"], decided["building_id"])
    else:
        assert state.service_tasks[id_] == before
        assert not state.assignments and _events() == []


async def test_invalid_assignments(api):
    a, off = await _worker(api, "a"), await _worker(api, "off", active=False)
    task = await _task(api)
    for workers, over, status in (
        ([a, a], {}, 422), ([a], {"worker_ids": []}, 422), ([a], {"lead_worker_id": off}, 422),
        ([a, "none"], {}, 404), (["none"], {}, 404), ([a], {"task_id": "none"}, 404), ([a, off], {}, 409),
    ):
        assert (await _assign(api, task, *workers, **over)).status_code == status
    assert not state.assignments and _events() == []


async def test_one_open_assignment_per_task(api):
    a, b = await _worker(api, "a"), await _worker(api, "b", "robot")
    task = await _task(api)
    first = (await _assign(api, task, a)).json()["assignment_id"]
    for worker in (a, b):
        assert (await _assign(api, task, worker)).status_code == 409

    url = f"/assignments/{first}/withdraw"
    resp = await api.patch(url, headers=OPS)
    assert (resp.status_code, resp.json()["state"]) == (200, "withdrawn")
    assert (await api.patch(url, headers=OPS)).status_code == 409
    assert (await api.patch("/assignments/none/withdraw", headers=OPS)).status_code == 404
    assert await _mine(api, "a") == []

    second = (await _assign(api, task, b, a)).json()["assignment_id"]
    assert [m["assignment_id"] for m in await _mine(api, "b")] == [second]
    listed = (await api.get("/assignments", params={"task_id": task}, headers=OPS)).json()
    assert [x["assignment_id"] for x in listed] == [first, second]
    assert (await api.get("/assignments", params={"task_id": "x"}, headers=OPS)).json() == []

    human, robot = {"worker_id": a, "kind": "human"}, {"worker_id": b, "kind": "robot"}
    only_a = {"assignment_id": first, "headcount": 1, "lead_worker_id": a, "workers": [human]}
    assert _events() == [
        ("task.assigned", only_a), ("task.withdrawn", only_a),
        ("task.assigned", {"assignment_id": second, "headcount": 2, "lead_worker_id": b, "workers": [robot, human]})]


async def test_assigned_task_cannot_be_closed_by_the_operator(api):
    a = await _worker(api, "a")
    emergency = {"reason": "漏水", "tasks": [READY, READY]}
    wo = (await api.post("/work-orders/emergency", json=emergency, headers=OPS)).json()
    normal = await _task(api)
    normal_wo = state.service_tasks[normal].work_order_id
    first, second = wo["task_ids"]
    ids = [(await _assign(api, t, a)).json()["assignment_id"] for t in (second, normal)]
    before = state.store._snapshot()
    urls = [f"/work-orders/{normal_wo}/tasks/{normal}/complete",
            f"/work-orders/{wo['work_order_id']}/complete-emergency"]
    for url in urls:
        assert (await api.patch(url, headers=OPS)).status_code == 409
    action = {"targetType": "workorder", "targetId": wo["work_order_id"], "action": "complete-emergency"}
    assert (await api.post("/ops/actions", json=action, headers=OPS)).status_code == 409
    assert state.store._snapshot() == before  # 途中まで閉じたり、着手済みにしたりしない

    for id_ in ids:
        await api.patch(f"/assignments/{id_}/withdraw", headers=OPS)
    for url in urls:
        assert (await api.patch(url, headers=OPS)).json()["work_order_status"] == "Completed"
    for task in (first, second, normal):
        assert (await _assign(api, task, a)).status_code == 409  # 終わった作業


# ── 保存 ─────────────────────────────────────────────────────────────────────

async def test_everything_survives_a_restart_in_order(api, db):
    a, off = await _worker(api, "a"), await _worker(api, "off", "robot", active=False)
    tasks = [await _task(api) for _ in range(8)]
    for task in tasks:
        assert (await _assign(api, task, a)).status_code == 201
    dropped = (await _mine(api, "a"))[0]["assignment_id"]
    await api.patch(f"/assignments/{dropped}/withdraw", headers=OPS)
    items, events, saved = await _mine(api, "a"), _events(), state.store._snapshot()
    assert [m["task_id"] for m in items] == tasks[1:]

    db()
    assert state.store._snapshot() == saved
    assert await _mine(api, "a") == items  # 保存した表は ID の順なので、割り当てた順に並べ直す
    assert _events() == events and len(events) == 9
    assert (await api.get("/my/assignments", headers=me("off"))).status_code == 403
    assert (await _assign(api, tasks[1], a)).status_code == 409
    assert (await _assign(api, tasks[0], off)).status_code == 409
    assert (await api.post("/workers", json={"sub": "a", "kind": "human"}, headers=OPS)).status_code == 409


@pytest.mark.parametrize("table", ["records", "task_events"])
async def test_assignment_and_its_event_are_saved_together(api, table):
    a, task = await _worker(api, "a"), await _task(api)
    db = state.store.db
    db.execute(f"CREATE TEMP TRIGGER broken BEFORE INSERT ON main.{table}"
               " BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    assert (await _assign(api, task, a)).status_code == 500
    assert _events() == []
    assert db.execute("SELECT count(*) FROM records WHERE kind = 'assignment'").fetchone()[0] == 0
    db.execute("DROP TRIGGER broken")
    await _worker(api, "b")  # 次の保存で、どちらも書く
    assert [k for k, _ in _events()] == ["task.assigned"]
    assert db.execute("SELECT count(*) FROM records WHERE kind = 'assignment'").fetchone()[0] == 1
    [row] = db.execute("SELECT occurred_at FROM task_events WHERE kind = 'task.assigned'")
    [assignment] = state.assignments.values()
    assert datetime.fromisoformat(row["occurred_at"]) == assignment.assigned_at
