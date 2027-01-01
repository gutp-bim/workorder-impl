"""担い手による作業の進みの報告（IF-BSSP-034 の reportWork）。"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from test_assignments import (  # noqa: F401
    OPS,
    READY,
    _assign,
    _events,
    _mine,
    _task,
    _worker,
    api,
    certs,
    db,
    me,
)
from test_auth import OPERATOR, bearer, token

from workorder import state
from workorder.api import my
from workorder.domain.issue import Issue
from workorder.domain.work_report import FailureReason, InterruptionReason
from workorder.main import app

NOW = datetime(2027, 1, 1, 3, 0, 0, 123456, tzinfo=timezone.utc)
REASONS = {"interrupted": "waiting_parts", "failed": "no_access"}
#: その状態にするまでの報告
PATHS = {
    "assigned": [], "in_progress": ["started"], "interrupted": ["started", "interrupted"],
    "completed": ["started", "completed"], "failed": ["failed"],
}


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """受けた時刻を止める。"""
    monkeypatch.setattr(my, "_now", lambda: NOW)


def _body(kind: str, at: datetime | str = NOW, **over) -> dict:
    body = {"report_id": str(uuid.uuid4()), "kind": kind,
            "occurred_at": at if isinstance(at, str) else at.isoformat()}
    if kind in REASONS:
        body["reason"] = REASONS[kind]
    return {**body, **over}


async def _send(api, assignment: str, body: dict, sub: str = "a") -> httpx.Response:  # noqa: F811
    return await api.post(f"/my/assignments/{assignment}/reports", json=body, headers=me(sub))


async def _open(api, *subs: str, **task) -> tuple[str, str]:  # noqa: F811
    """作業を作り、subs（先頭が代表）に割り当てる。作業と割り当ての ID を返す。"""
    known = {w.sub: w.worker_id for w in state.workers.values()}
    workers = [known.get(s) or await _worker(api, s) for s in subs or ("a",)]
    task_id = await _task(api, **task)
    return task_id, (await _assign(api, task_id, *workers)).json()["assignment_id"]


def _reported() -> list[str]:
    """保存した報告の種類。"""
    kinds = [k.removeprefix("task.") for k, _ in _events()]
    return [k for k in kinds if k not in ("assigned", "withdrawn", "closed")]


def _order(task: str):
    return state.work_orders[state.service_tasks[task].work_order_id]


# ── 進み方 ───────────────────────────────────────────────────────────────────

async def test_work_from_start_to_completion(api):  # noqa: F811
    state.issues["i"] = Issue(issue_id="i", title="t", issue_type="Operations")
    resp = await api.post("/tickets", json={"title": "t", "addresses_issue_ids": ["i"]}, headers=OPS)
    ticket = resp.json()["ticket_id"]
    lead = await _worker(api, "a")
    task = await _task(api, ticket)
    id_ = (await _assign(api, task, lead)).json()["assignment_id"]
    start = NOW - timedelta(hours=1)
    steps = [("started", "in_progress"), ("interrupted", "interrupted"),
             ("resumed", "in_progress"), ("completed", "completed")]
    for i, (kind, after) in enumerate(steps):
        body = _body(kind, (start + timedelta(minutes=i)).astimezone(timezone(timedelta(hours=9))))
        resp = await _send(api, id_, body)
        assert resp.status_code == 201
        assert resp.json() == {"report_id": body["report_id"], "assignment_id": id_, "state": after,
                               "received_at": "2027-01-01T03:00:00.123456Z"}
        assert re.search(r"T.*(Z|[+-]\d{2}:\d{2})$", resp.json()["received_at"])
        assert [m["state"] for m in await _mine(api, "a")] == ([after] if after != "completed" else [])
        wo = _order(task)
        assert wo.started_at == start.replace(tzinfo=None)  # 再開では変わらない
        assert wo.work_order_status == ("Completed" if after == "completed" else "InProgress")
        assert state.service_tasks[task].is_completed is (after == "completed")

        kind_, saved = _events()[-1]
        assert kind_ == f"task.{kind}"
        assert saved == {"report_id": body["report_id"], "assignment_id": id_, "worker_id": lead,
                         "reason": body.get("reason"), "received_at": "2027-01-01T03:00:00.123456Z"}
    end = (start + timedelta(minutes=3)).replace(tzinfo=None)
    assert state.service_tasks[task].completed_at == _order(task).done_at == end
    assert state.issues["i"].issue_status == "Open"  # 自動では完了にしない
    assert (await _assign(api, task, lead)).status_code == 409


@pytest.mark.parametrize("before", PATHS)
@pytest.mark.parametrize("kind", ["started", "interrupted", "resumed", "completed", "failed"])
async def test_allowed_steps(api, before, kind):  # noqa: F811
    _, id_ = await _open(api)
    for step in PATHS[before]:
        assert (await _send(api, id_, _body(step))).status_code == 201
    allowed = {"assigned": {"started", "failed"}, "in_progress": {"interrupted", "completed", "failed"},
               "interrupted": {"resumed", "failed"}}.get(before, set())
    saved = state.store._snapshot()
    resp = await _send(api, id_, _body(kind))
    assert resp.status_code == (201 if kind in allowed else 409)
    assert _reported() == PATHS[before] + ([kind] if kind in allowed else [])
    if kind not in allowed:
        assert state.store._snapshot() == saved


async def test_order_completes_after_all_of_its_tasks(api):  # noqa: F811
    first, a = await _open(api)
    wo = _order(first)
    await api.post(f"/work-orders/{wo.work_order_id}/tasks", json=READY, headers=OPS)
    second = wo.task_ids[1]
    b = (await _assign(api, second, *state.workers)).json()["assignment_id"]
    late, early = NOW - timedelta(minutes=1), NOW - timedelta(minutes=9)
    # 後から届いた報告のほうが、前に起きている
    for id_, at in ((a, late), (b, early)):
        assert wo.work_order_status != "Completed"
        for kind in ("started", "completed"):
            assert (await _send(api, id_, _body(kind, at))).status_code == 201
    assert (wo.work_order_status, wo.done_at) == ("Completed", late.replace(tzinfo=None))


async def test_start_keeps_the_time_of_an_emergency_order(api):  # noqa: F811
    wo = (await api.post("/work-orders/emergency", json={"reason": "漏水", "tasks": [READY]}, headers=OPS)).json()
    id_ = (await _assign(api, wo["task_ids"][0], await _worker(api, "a"))).json()["assignment_id"]
    await _send(api, id_, _body("started"))
    assert (await api.get(f"/work-orders/{wo['work_order_id']}", headers=OPS)).json() == wo


async def test_failed_task_can_be_assigned_again(api):  # noqa: F811
    task, first = await _open(api)
    for kind in ("started", "failed"):
        assert (await _send(api, first, _body(kind))).status_code == 201
    assert await _mine(api, "a") == []
    assert not state.service_tasks[task].is_completed and _order(task).work_order_status == "InProgress"
    assert (await api.patch(f"/assignments/{first}/withdraw", headers=OPS)).status_code == 409

    second = (await _assign(api, task, await _worker(api, "b"))).json()["assignment_id"]
    # 前の割り当ての報告より前には戻れない
    early = _body("started", NOW - timedelta(microseconds=1))
    assert (await _send(api, second, early, "b")).status_code == 422
    for kind in ("started", "completed"):
        assert (await _send(api, second, _body(kind), "b")).status_code == 201
    assert _order(task).work_order_status == "Completed"


@pytest.mark.parametrize("before", ["assigned", "in_progress", "interrupted"])
async def test_new_report_after_withdrawal_is_refused(api, before):  # noqa: F811
    _, id_ = await _open(api)
    sent = [_body(kind) for kind in PATHS[before]]
    first = [(await _send(api, id_, body)).json() for body in sent]
    assert (await api.patch(f"/assignments/{id_}/withdraw", headers=OPS)).status_code == 200
    for kind in ("started", "interrupted", "resumed", "completed", "failed"):
        assert (await _send(api, id_, _body(kind))).status_code == 409
    for body, result in zip(sent, first, strict=True):
        again = await _send(api, id_, body)
        assert (again.status_code, again.json()) == (200, result)
    assert _reported() == PATHS[before]


# ── 送り直し ──────────────────────────────────────────────────────────────────

async def test_resending_is_recorded_once(api, db, monkeypatch):  # noqa: F811
    _, id_ = await _open(api)
    _, other = await _open(api)
    sent = [_body(k) for k in ("started", "interrupted", "resumed", "completed")]
    first = []
    for body in sent:
        first.append((await _send(api, id_, body)).json())
        assert (await _send(api, id_, body)).status_code == 200
    saved = state.store._snapshot()

    for _ in range(2):
        monkeypatch.setattr(my, "_now", lambda: NOW + timedelta(days=1))
        for body, result in zip(sent, first, strict=True):
            same_instant = datetime.fromisoformat(body["occurred_at"]).astimezone(timezone(timedelta(hours=9)))
            for resend in (body, {**body, "occurred_at": same_instant.isoformat()}):
                again = await _send(api, id_, resend)
                assert (again.status_code, again.json()) == (200, result)
            different = [{**body, "occurred_at": (same_instant - timedelta(seconds=1)).isoformat()},
                         _body("failed", report_id=body["report_id"])]
            if "reason" in body:
                different.append({**body, "reason": "other"})
            for changed in different:
                assert (await _send(api, id_, changed)).status_code == 409
            assert (await _send(api, other, body)).status_code == 409  # 別の割り当て
        assert _reported() == ["started", "interrupted", "resumed", "completed"]
        assert state.store._snapshot() == saved
        db()  # 再起動しても同じ


async def test_time_order_survives_a_restart(api, db):  # noqa: F811
    _, id_ = await _open(api)
    await _send(api, id_, _body("started"))
    db()
    assert [m["state"] for m in await _mine(api, "a")] == ["in_progress"]
    assert (await _send(api, id_, _body("completed", NOW - timedelta(microseconds=1)))).status_code == 422
    assert (await _send(api, id_, _body("completed"))).status_code == 201


@pytest.mark.parametrize("table", ["records", "task_events"])
async def test_report_and_records_are_saved_together(api, db, table):  # noqa: F811
    task, id_ = await _open(api)
    state.store.db.execute(f"CREATE TEMP TRIGGER broken BEFORE INSERT ON main.{table}"
                           " BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    body = _body("started")
    for _ in range(2):  # 保存できない間は、送り直しにも成功とは答えない
        assert (await _send(api, id_, body)).status_code == 500
    assert _reported() == []
    [row] = state.store.db.execute("SELECT body FROM records WHERE kind = 'assignment'")
    assert json.loads(row["body"])["state"] == "assigned"

    state.store.db.execute("DROP TRIGGER broken")
    assert (await _send(api, id_, body)).status_code == 200
    db()
    assert _reported() == ["started"]
    assert state.assignments[id_].state == "in_progress" and _order(task).work_order_status == "InProgress"


# ── 判定の順 ──────────────────────────────────────────────────────────────────

async def test_only_the_lead_can_report(api):  # noqa: F811
    _, id_ = await _open(api, "a", "b")
    await _worker(api, "c")
    body = _body("started")
    for sub, assignment, status in (("b", id_, 403), ("c", id_, 404), ("a", "none", 404)):
        assert (await _send(api, assignment, body, sub)).status_code == status
    assert (await _send(api, id_, body, "unknown")).status_code == 403
    url = f"/my/assignments/{id_}/reports"
    assert (await api.post(url, json=body)).status_code == 401
    assert (await api.post(url, json=body, headers=bearer(token(OPERATOR)))).status_code == 403
    assert _reported() == []

    assert (await _send(api, id_, body)).status_code == 201
    assert (await _send(api, id_, body, "b")).status_code == 403  # 記録済みかより先に見る
    assert (await _send(api, id_, body, "c")).status_code == 404


async def test_checks_run_in_order(api):  # noqa: F811
    _, id_ = await _open(api, "a", "b")
    future = NOW + timedelta(days=1)
    assert (await _send(api, id_, _body("resumed", future))).status_code == 409  # 時刻より先に、状態を見る
    malformed = _body("started", reason="other")
    for sub, assignment in (("a", id_), ("b", id_), ("a", "none")):  # 形の誤りは、いつでも 422
        assert (await _send(api, assignment, malformed, sub)).status_code == 422
    body = _body("started")
    await _send(api, id_, body)
    assert (await _send(api, id_, {**body, "occurred_at": future.isoformat()})).status_code == 409
    await _send(api, id_, _body("completed"))
    assert (await _send(api, id_, malformed)).status_code == 422


# ── 形 ───────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(("kind", "over"), [
    *[(k, {"reason": r}) for k in ("started", "resumed", "completed") for r in ("other", None)],
    *[(k, {"reason": r}) for k in ("interrupted", "failed") for r in (None, "", "unknown", 1)],
    ("interrupted", {"reason": "cannot_repair"}), ("failed", {"reason": "waiting_parts"}),
    ("started", {"note": "x"}), ("failed", {"note": "x"}), ("started", {"kind": "paused"}), ("started", {"kind": None}),
    *[("started", {"report_id": i}) for i in (
        "", "x", None, 1, "0F8FAD5B-D9CB-469F-A165-70867728950E", "0f8fad5bd9cb469fa16570867728950e",
        "0f8fad5b-d9cb-469f-a165-70867728950e\n")],
    *[("started", {"occurred_at": t}) for t in (
        "2027-01-01T03:00:00", "2027-01-01", "2027-01-01 03:00:00Z", "2027-01-01T03:00:00+0900", "2027-01-01T03:00Z",
        "2027-01-01T03:00:00Z\n", "2027-02-30T03:00:00Z", "0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-14:00",
        "1798772400", 1798772400, None, "")],
])
async def test_malformed_report_is_422(api, kind, over):  # noqa: F811
    _, id_ = await _open(api)
    for step in {"started": [], "failed": []}.get(kind, ["started"]):
        await _send(api, id_, _body(step))
    before = _reported()
    assert (await _send(api, id_, {**_body(kind), **over})).status_code == 422
    assert _reported() == before


@pytest.mark.parametrize("missing", ["report_id", "kind", "occurred_at", "reason"])
async def test_missing_field_is_422(api, missing):  # noqa: F811
    _, id_ = await _open(api)
    body = _body("failed")
    del body[missing]
    assert (await _send(api, id_, body)).status_code == 422
    assert _reported() == []


@pytest.mark.parametrize(("kind", "reason"), [
    *[("interrupted", r) for r in InterruptionReason], *[("failed", r) for r in FailureReason]])
async def test_every_reason_is_recorded(api, kind, reason):  # noqa: F811
    _, id_ = await _open(api)
    await _send(api, id_, _body("started"))
    assert (await _send(api, id_, _body(kind, reason=reason))).status_code == 201
    assert _events()[-1][1]["reason"] == reason


# ── 時刻 ─────────────────────────────────────────────────────────────────────

async def test_time_limits_include_the_edges(api):  # noqa: F811
    _, id_ = await _open(api)
    tick, ahead = timedelta(microseconds=1), NOW + timedelta(minutes=5)
    assert (await _send(api, id_, _body("started", ahead + tick))).status_code == 422
    assert (await _send(api, id_, _body("started", ahead))).status_code == 201
    assert (await _send(api, id_, _body("interrupted", ahead - tick))).status_code == 422
    assert (await _send(api, id_, _body("interrupted", ahead))).status_code == 201
    assert _reported() == ["started", "interrupted"]

    _, other = await _open(api)  # 別の作業の報告とは比べない
    assert (await _send(api, other, _body("started", NOW - timedelta(days=30)))).status_code == 201


# ── 契約 ─────────────────────────────────────────────────────────────────────

def test_openapi_follows_the_contract():
    spec = app.openapi()
    post = spec["paths"]["/my/assignments/{assignment_id}/reports"]["post"]
    assert post["operationId"] == "reportWork"
    assert set(post["responses"]) == {"200", "201", "401", "403", "404", "409", "422"}
    schemas = spec["components"]["schemas"]
    required = {"report_id", "kind", "occurred_at"}
    for name, extra in (("ProgressReport", set()), ("InterruptionReport", {"reason"}), ("FailureReport", {"reason"})):
        assert set(schemas[name]["required"]) == set(schemas[name]["properties"]) == required | extra
        assert schemas[name]["additionalProperties"] is False
    result = schemas["ReportResult"]
    assert set(result["required"]) == {"report_id", "assignment_id", "state", "received_at"}
