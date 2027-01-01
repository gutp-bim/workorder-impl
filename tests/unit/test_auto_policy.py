"""自動の割り当ての方策 `policy:auto`：割り当て・時間切れの取り下げ・人の確認待ち・判断の記録。"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fake_bos import minutes
from test_assignments import OPS, _assign, _events, _mine, _worker, api, certs, db, me  # noqa: F401
from test_auth import VIEWER, bearer, token
from test_auto_assign import POINT, _reading, _switch, _topology
from test_task_events import WO

from workorder import state
from workorder.api import my
from workorder.auto import AutoConfig
from workorder.bos.building_os import BuildingOSClient
from workorder.main import app
from workorder.tasks import auto_assign
from workorder.tasks.intake import IntakeService

T0 = datetime(2026, 12, 28, 1, 0, tzinfo=timezone.utc)  # 月曜の 10:00（日本時間）
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
ALWAYS = {"time_zone": "UTC", "shifts": [{"days": DAYS, "start": "00:00", "end": "12:00"},
                                         {"days": DAYS, "start": "12:00", "end": "00:00"}]}
OFFICE = {"time_zone": "Asia/Tokyo", "shifts": [{"days": DAYS[:5], "start": "09:00", "end": "18:00"}]}
FIT = {"building_ids": ["B1"], "work_types": ["wt-repair-replacement", "wt-inspection"], "work_hours": ALWAYS}


class Clock:
    now = T0

    def advance(self, n: float) -> None:
        self.now += minutes(n)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    clock = Clock()
    for module in (auto_assign, my):
        monkeypatch.setattr(module, "_now", lambda: clock.now)
    return clock


async def _fit(api, sub: str, **over) -> str:  # noqa: F811
    return await _worker(api, sub, **{**FIT, **over})


def _take(clock, seq: int, **over) -> str:
    """受付を 1 件取り込み、できた作業の ID を返す。方策はまだ動かさない。"""
    _topology()
    before = set(state.service_tasks)
    IntakeService(state.store, [POINT], now=lambda: clock.now).take(POINT, _reading(seq, **over))
    [task] = set(state.service_tasks) - before
    return task


async def _plan(api, *tasks: dict) -> list[str]:  # noqa: F811
    """計画の番号つきの WorkOrder（定期の業務）。"""
    resp = await api.post("/work-orders", headers=OPS, json={
        **WO, "external_ref": str(uuid.uuid4()),
        "tasks": [{"title": "t", "work_type": "wt-inspection", "building_id": "B1", **t} for t in tasks]})
    assert resp.status_code == 201
    return resp.json()["task_ids"]


async def _report(api, sub: str, kind: str, assignment: str | None = None, **over):  # noqa: F811
    id_ = assignment or (await _mine(api, sub))[0]["assignment_id"]
    return await api.post(f"/my/assignments/{id_}/reports", headers=me(sub), json={
        "report_id": str(uuid.uuid4()), "kind": kind, "occurred_at": my._now().isoformat(), **over})


def _log(task: str | None = None) -> list[tuple[str, str | None]]:
    """保存した判断の、結果と理由。メモリ上の記録と同じであることも確かめる。"""
    saved = list(state.store.read_decisions(task))
    kept = [d for ds in state.auto_decisions.values() for d in ds if task in (None, d.task_id)]
    assert sorted(saved, key=str) == sorted(kept, key=str)
    return [(d.result, d.reason) for d in saved]


def _holders(task: str) -> list[str]:
    """作業の終わっていない割り当ての人（sub）。代表が先頭。"""
    found = [a for a in state.assignments.values() if a.task_id == task and a.is_open]
    assert len(found) <= 1
    return [state.workers[id_].sub for a in found for id_ in a.worker_ids]


def _break(table: str) -> None:
    state.store.db.execute(f"CREATE TEMP TRIGGER broken BEFORE INSERT ON main.{table}"
                           " BEGIN SELECT RAISE(ABORT, 'disk full'); END")


ASSIGNED, TIMEOUT = ("assigned", None), ("withdrawn", "start_timeout")


# ── 割り当て ──────────────────────────────────────────────────────────────────

async def test_inquiry_reaches_a_worker_without_anyone(api, db, clock):  # noqa: F811
    await _switch(api)
    worker = await _fit(api, "a")
    task = _take(clock, 1, receipt="000042")
    auto_assign.run_if_due()
    [mine] = await _mine(api, "a")
    assert (mine["task_id"], mine["is_lead"], mine["headcount"], mine["state"]) == (task, True, 1, "assigned")
    assert datetime.fromisoformat(mine["assigned_at"]) == T0
    assert not state.estimates and not state.notifications

    [decision] = (await api.get("/auto-decisions", params={"task_id": task}, headers=OPS)).json()
    assert datetime.fromisoformat(decision.pop("decided_at")) == T0
    assert decision == {"actor": "policy:auto", "rule": "auto-assign/1", "task_id": task, "result": "assigned",
                        "reason": None, "assignment_id": mine["assignment_id"], "issue_id": None}
    assert _events() == [("task.assigned", {
        "assignment_id": mine["assignment_id"], "headcount": 1, "lead_worker_id": worker,
        "workers": [{"worker_id": worker, "kind": "human"}]})]
    # 保存した記録と同じで、次の保存で書くものは残らない
    before = state.store._snapshot()
    db()
    assert state.store._snapshot() == before and await _mine(api, "a") == [mine]


async def test_nothing_happens_while_off(api, clock):  # noqa: F811
    await _switch(api)
    await _fit(api, "a")
    [first, second] = await _plan(api, {}, {})
    held = first if _holders(first) else second
    log = _log()
    await _switch(api, auto_assign=False)
    clock.advance(600)  # 時間切れも待ちも見ない
    await _fit(api, "b")
    auto_assign.run()
    assert _log() == log and _holders(held) == ["a"]
    await _switch(api)
    assert _log(held)[1] == TIMEOUT


async def test_buildings_without_settings_do_not_change(api, clock):  # noqa: F811
    await _fit(api, "a")
    _topology()
    IntakeService(state.store, [POINT], now=lambda: clock.now).take(POINT, _reading(1))
    await _plan(api, {})
    await _switch(api, "B2")
    await _plan(api, {})  # 別のビルだけが「入」
    clock.advance(600)
    auto_assign.run()
    assert not state.assignments and _log() == [] and _events() == []


async def test_third_task_waits_for_the_first_free_worker(api, clock):  # noqa: F811
    await _switch(api)
    for sub in ("a", "b"):
        await _fit(api, sub)
    tasks = []
    for seq in (1, 2, 3):
        tasks.append(_take(clock, seq))
        auto_assign.run()
        clock.advance(1)
    assert _log(tasks[2]) == [("waiting", "no_free_worker")]
    [first] = _holders(tasks[1])
    assert (await _report(api, first, "started")).status_code == 201
    for _ in range(3):
        auto_assign.run()
    assert _log(tasks[2]) == [("waiting", "no_free_worker")]  # 理由が同じ間は増えない
    assert (await _report(api, first, "completed")).status_code == 201
    assert _holders(tasks[2]) == [first]
    assert _log(tasks[2]) == [("waiting", "no_free_worker"), ASSIGNED]


async def test_severe_inquiry_goes_first_without_interrupting(api, clock):  # noqa: F811
    await _switch(api)
    await _fit(api, "a")
    running = _take(clock, 1, severity="1")
    auto_assign.run()
    await _report(api, "a", "started")
    order = [("1", 2), ("2", 3), ("3", 4), ("3", 5)]
    tasks = {}
    for severity, seq in order:
        clock.advance(1)
        tasks[seq] = _take(clock, seq, severity=severity)
        auto_assign.run()
    assert _holders(running) == ["a"]
    done = []
    for _ in order:
        await _report(api, "a", "completed")
        [now] = [seq for seq, task in tasks.items() if _holders(task)]
        done.append(now)
        await _report(api, "a", "started")
    assert done == [4, 5, 2, 3]  # 重大度 1 と 2 は区別せず、発生順


async def test_tasks_of_one_order_go_by_id_and_do_not_block_each_other(api):  # noqa: F811
    await _switch(api)
    await _fit(api, "a")
    [impossible] = await _plan(api, {"work_type": "wt-cleaning"})
    tasks = await _plan(api, {}, {}, {})
    created = {r[0] for r in state.store.db.execute(
        "SELECT occurred_at FROM task_events WHERE kind = 'task.created' AND task_id != ?", (impossible,))}
    assert len(created) == 1  # 一緒に頼まれた作業は、同時に発生する
    assert _log(impossible) == [("waiting", "no_qualified_worker")]
    assert [bool(_holders(t)) for t in sorted(tasks)] == [True, False, False]


async def test_longest_free_worker_is_chosen(api, clock):  # noqa: F811
    await _switch(api)
    ids = sorted([(await _fit(api, s), s) for s in ("a", "b", "c")])
    first, second, third = (s for _, s in ids)

    async def next_one(**task) -> list[str]:
        clock.advance(1)
        return _holders((await _plan(api, task))[0])

    async def finish(sub: str) -> None:
        clock.advance(1)
        await _report(api, sub, "started")
        assert (await _report(api, sub, "completed")).status_code == 201

    assert await next_one() == [first]  # 誰も割り当てられていなければ、ID 順
    await finish(first)
    assert await next_one() == [second]  # 一度も割り当てられていない人が先
    assert await next_one() == [third]
    await finish(third)
    await finish(second)
    assert await next_one(headcount=2) == [first, third]  # 空いた順。先頭が代表
    [task] = [t for t in state.assignments.values() if t.is_open]
    assert task.lead_worker_id == task.worker_ids[0]


# ── 待ちの理由 ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(("workers", "headcount", "reason"), [
    ([], 1, "no_qualified_worker"),
    ([{"building_ids": ["B2"]}, {"work_types": ["wt-cleaning"]}, {"active": False}], 1, "no_qualified_worker"),
    ([{"building_ids": []}, {"work_types": None}], 1, "no_qualified_worker"),
    ([{"work_hours": {"time_zone": "UTC", "shifts": []}}, {"work_hours": None}], 1, "outside_work_hours"),
    ([{}], 2, "headcount_short"),
    ([{}, {"work_hours": None}], 2, "headcount_short"),
])
async def test_reason_for_waiting(api, workers, headcount, reason):  # noqa: F811
    await _switch(api)
    for i, over in enumerate(workers):
        await _fit(api, f"w{i}", **over)
    [task] = await _plan(api, {"headcount": headcount})
    assert _log(task) == [("waiting", reason)] and not state.assignments
    for i in range(headcount):
        await _fit(api, f"new{i}")
    assert _log(task)[-1] == ASSIGNED


async def test_waiting_is_recorded_when_the_reason_changes(api, clock):  # noqa: F811
    await _switch(api)
    [task] = await _plan(api, {})
    worker = await _worker(api, "a", **{**FIT, "work_hours": OFFICE, "active": False})
    clock.now = T0 + timedelta(hours=9)  # 19:00
    url = f"/workers/{worker}"
    for active in (True, True, False):
        await api.patch(url, json={"active": active}, headers=OPS)
    assert _log(task) == [("waiting", r) for r in ("no_qualified_worker", "outside_work_hours", "no_qualified_worker")]
    await api.patch(url, json={"active": True}, headers=OPS)
    clock.now = T0 + timedelta(hours=23)  # 翌日の 9:00。勤務の始まりは、一定の間隔の呼び出しで分かる
    auto_assign.run()
    assert _log(task)[-1] == ASSIGNED and _holders(task) == ["a"]


async def test_second_run_changes_nothing(api, clock):  # noqa: F811
    await _switch(api)
    await _fit(api, "a")
    [pair] = await _plan(api, {"headcount": 2, "work_type": "wt-cleaning"})
    _take(clock, 1, category="other")
    # 2 人要る作業は「人数に足りない」が、後の作業がその 1 人を使うので「手の空いた人がいない」になる
    [worker] = state.workers
    before = _log(pair)
    await api.patch(f"/workers/{worker}", headers=OPS, json={"active": False, "work_types": [*FIT["work_types"],
                                                                                        "wt-cleaning"]})
    [single] = await _plan(api, {})
    await api.patch(f"/workers/{worker}", json={"active": True}, headers=OPS)
    assert _holders(single) == ["a"] and _log(pair) == [*before, ("waiting", "no_free_worker")]
    clock.advance(60)
    for _ in range(3):
        auto_assign.run()
        done = _log(), state.store._snapshot(), _events()
        auto_assign.run()
        assert (_log(), state.store._snapshot(), _events()) == done


# ── 人の確認待ち ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize(("over", "reason"), [
    ({"category": "other"}, "unmapped_category"),
    ({"category": "new-kind"}, "unmapped_category"),
    ({"category": "other", "locationId": "R999"}, "unmapped_category"),
    ({"locationId": "R999"}, "unknown_location"),
    ({"data": "not json"}, "invalid_data"),
    ({"schema": "inquiry-intake/2"}, "invalid_data"),
])
async def test_unclear_inquiry_waits_for_a_person(api, db, clock, over, reason):  # noqa: F811
    await _switch(api)
    await _fit(api, "a")
    task = _take(clock, 1, **over)
    for _ in range(2):
        for _ in range(2):
            auto_assign.run()
        assert _log(task) == [("needs_review", reason)]
        assert not state.assignments and state.service_tasks[task].is_completed is False
        db()


@pytest.mark.parametrize("place", ["B1", "R101"])
async def test_known_place_is_enough(api, clock, place):  # noqa: F811
    await _switch(api)
    await _fit(api, "a")
    task = _take(clock, 1, locationId=place)
    auto_assign.run()
    assert _log(task) == [ASSIGNED]


async def test_periodic_work_needs_a_type_but_no_place(api):  # noqa: F811
    await _switch(api)
    await _fit(api, "a")
    [no_place] = await _plan(api, {})
    [no_type] = await _plan(api, {"work_type": None})
    assert (_log(no_place), _log(no_type)) == ([ASSIGNED], [("needs_review", "unmapped_category")])


@pytest.mark.parametrize("path", [["failed"], ["started", "failed"], ["started", "interrupted", "failed"]])
async def test_failed_work_waits_for_a_person(api, path):  # noqa: F811
    await _switch(api)
    await _fit(api, "a")
    await _fit(api, "b")
    [task] = await _plan(api, {})
    [sub] = _holders(task)
    reasons = {"failed": "no_access", "interrupted": "waiting_parts"}
    for kind in path:
        over = {"reason": reasons[kind]} if kind in reasons else {}
        assert (await _report(api, sub, kind, **over)).status_code == 201
    auto_assign.run()
    assert _log(task) == [ASSIGNED, ("needs_review", "work_failed")] and _holders(task) == []
    # 人は、確認待ちの作業も割り当てられる
    assert (await _assign(api, task, next(iter(state.workers)))).status_code == 201


# ── 時間切れ ──────────────────────────────────────────────────────────────────

async def test_unstarted_work_moves_on_and_stops_after_three(api, db, clock):  # noqa: F811
    await _switch(api)
    for sub in ("a", "b"):
        await _fit(api, sub)
    task = _take(clock, 1)
    auto_assign.run()
    seen = []
    for turn in range(3):
        [sub] = _holders(task)
        [mine] = await _mine(api, sub)
        seen.append(sub)
        clock.advance(59.9)
        auto_assign.run()
        assert _holders(task) == [sub]
        clock.advance(0.1)
        auto_assign.run()
        assert (await _report(api, sub, "started", mine["assignment_id"])).status_code == 409
        assert state.assignments[mine["assignment_id"]].withdrawn_at == clock.now
        db()  # 数えた回数は、再起動しても残る
    assert seen[0] == seen[2] != seen[1]
    assert _log(task) == [ASSIGNED, TIMEOUT] * 3 + [("needs_review", "start_timeout_limit")]
    assert [k for k, _ in _events()] == ["task.assigned", "task.withdrawn"] * 3
    clock.advance(600)
    auto_assign.run()
    assert _holders(task) == [] and len(_log(task)) == 7


async def test_only_worker_gets_the_same_work_again(api, clock):  # noqa: F811
    await _switch(api)
    await _fit(api, "a")
    [task] = await _plan(api, {})
    clock.advance(60)
    auto_assign.run()
    assert _holders(task) == ["a"] and _log(task) == [ASSIGNED, TIMEOUT, ASSIGNED]


@pytest.mark.parametrize(("spare", "replaced"), [(1, False), (2, True)])
async def test_previous_group_is_avoided_only_when_enough_others(api, clock, spare, replaced):  # noqa: F811
    await _switch(api)
    for sub in ("a", "b"):
        await _fit(api, sub)
    [task] = await _plan(api, {"headcount": 2})
    for i in range(spare):
        await _fit(api, f"spare{i}")
    clock.advance(60)
    auto_assign.run()
    now = set(_holders(task))
    assert len(now) == 2
    assert now.isdisjoint({"a", "b"}) if replaced else "spare0" in now


async def test_time_outside_work_hours_does_not_count(api, clock):  # noqa: F811
    await _switch(api)
    clock.now = T0 + timedelta(hours=7, minutes=30)  # 17:30。勤務は 18:00 まで
    await _fit(api, "a", work_hours=OFFICE)
    [task] = await _plan(api, {})
    for later, timed_out in ((timedelta(hours=15, minutes=59), False), (timedelta(hours=16), True)):
        clock.now = T0 + timedelta(hours=7, minutes=30) + later  # 翌日の 9:29 と 9:30
        auto_assign.run()
        assert (TIMEOUT in _log(task)) is timed_out


async def test_started_and_interrupted_work_stays_with_its_worker(api, clock):  # noqa: F811
    await _switch(api)
    await _fit(api, "a")
    [task] = await _plan(api, {})
    clock.advance(59)
    await _report(api, "a", "started")
    await _fit(api, "b")
    await _report(api, "a", "interrupted", reason="waiting_parts")
    [other] = await _plan(api, {})
    clock.advance(6000)
    await _report(api, "b", "started")
    auto_assign.run()
    assert (_holders(task), _log(task)) == (["a"], [ASSIGNED])
    [waiting] = await _plan(api, {})
    # b も時間切れで手が空かない。中断中の人にも、ほかの作業を渡さない
    assert _holders(waiting) in ([], ["b"]) and _holders(task) == ["a"]
    assert "a" not in _holders(other)


async def test_start_resets_the_count(api, clock):  # noqa: F811
    from workorder.domain.auto_decision import AutoDecision
    from workorder.domain.work_report import RecordedReport

    def step(result: str, id_: str) -> AutoDecision:
        return AutoDecision(decided_at=T0, task_id="k", result=result, assignment_id=id_)

    history = [step("assigned", "1"), step("withdrawn", "1"), step("assigned", "2")]
    assert auto_assign._timeouts_in_a_row(history) == 1
    state.work_reports["r"] = RecordedReport(
        report_id="r", assignment_id="2", task_id="k", worker_id="w", kind="started", occurred_at=T0, received_at=T0)
    assert auto_assign._timeouts_in_a_row(history) == 0
    assert auto_assign._timeouts_in_a_row([*history, step("assigned", "3"), step("withdrawn", "3")]) == 1


async def test_timeout_settings(api, clock):  # noqa: F811
    state.auto = AutoConfig(start_timeout=minutes(5), max_timeouts=1)
    await _switch(api)
    await _fit(api, "a")
    [task] = await _plan(api, {})
    clock.advance(5)
    auto_assign.run()
    assert _log(task) == [ASSIGNED, TIMEOUT, ("needs_review", "start_timeout_limit")]


# ── 人の操作 ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("by_hand", ["assign", "assign and withdraw", "withdraw"])
async def test_policy_leaves_work_touched_by_a_person(api, db, clock, by_hand):  # noqa: F811
    await _switch(api)
    if by_hand == "withdraw":
        await _fit(api, "a")
        [task] = await _plan(api, {})
        id_ = (await _mine(api, "a"))[0]["assignment_id"]
    else:
        [task] = await _plan(api, {})
        id_ = (await _assign(api, task, await _worker(api, "x"))).json()["assignment_id"]
    if by_hand != "assign":
        assert (await api.patch(f"/assignments/{id_}/withdraw", headers=OPS)).status_code == 200
    log, held = _log(), _holders(task)
    await _fit(api, "b")
    for _ in range(2):
        clock.advance(6000)
        auto_assign.run()
        assert (_log(), _holders(task)) == (log, held)
        db()


async def test_withdrawing_frees_the_worker_for_other_work(api):  # noqa: F811
    await _switch(api)
    await _fit(api, "a")
    [first] = await _plan(api, {})
    [second] = await _plan(api, {})
    await api.patch(f"/assignments/{(await _mine(api, 'a'))[0]['assignment_id']}/withdraw", headers=OPS)
    assert (_holders(first), _holders(second)) == ([], ["a"])


# ── 失敗と再起動 ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("table", ["records", "task_events", "auto_decisions"])
async def test_failed_save_leaves_nothing_and_is_retried(api, db, clock, table):  # noqa: F811
    await _switch(api)
    await _fit(api, "a")
    task = _take(clock, 1)
    for restart in (False, True):
        _break(table)
        auto_assign.run()  # 例外は外に出ない
        assert not state.assignments and state.task_events == [] and _log() == [] and _events() == []
        assert await _mine(api, "a") == []  # 保存していない割り当てを見せない
        assert state.auto_due
        if restart:
            db()
        else:
            state.store.db.execute("DROP TRIGGER broken")
    for _ in range(2):
        auto_assign.run()
        assert _holders(task) == ["a"] and _log() == [ASSIGNED] and len(_events()) == 1
        db()


async def test_failed_withdrawal_leaves_the_assignment_as_it_was(api, clock):  # noqa: F811
    await _switch(api)
    await _fit(api, "a")
    [task] = await _plan(api, {})
    before = state.store._snapshot()
    _break("auto_decisions")
    clock.advance(60)
    auto_assign.run()
    assert state.store._snapshot() == before and _log() == [ASSIGNED]
    assert (await _report(api, "a", "started")).status_code == 201  # 取り下げていないので、報告は通る
    state.store.db.execute("DROP TRIGGER broken")
    auto_assign.run()
    assert _log(task) == [ASSIGNED]


async def test_failure_of_the_policy_does_not_fail_the_caller(api, monkeypatch, clock):  # noqa: F811
    await _switch(api)
    await _fit(api, "a")
    [first] = await _plan(api, {})

    def broken(now):
        raise RuntimeError("broken")

    with monkeypatch.context() as patch:
        patch.setattr(auto_assign, "_make_plan", broken)
        for kind in ("started", "completed"):
            assert (await _report(api, "a", kind)).status_code == 201
        [second] = await _plan(api, {})
        service = IntakeService(state.store, [POINT], now=lambda: clock.now)
        _topology()
        await service._on_event(_Latest(_reading(1)), _Event(1))
        assert len(state.issues) == 1
    assert state.service_tasks[first].is_completed and _log(second) == [] and await _mine(api, "a") == []
    auto_assign.run_if_due()  # 次の機会にやり直す
    assert sorted(_log(), key=str) == sorted([ASSIGNED, ASSIGNED, ("waiting", "no_free_worker")], key=str)
    assert len(await _mine(api, "a")) == 1


# ── 動かすとき ────────────────────────────────────────────────────────────────

class _Event:
    """購読で届く値の、要る所だけ。"""
    point_id, datetime = POINT.point_id, T0.isoformat()

    def __init__(self, seq: int) -> None:
        self.number_value = seq

    def WhichOneof(self, _: str) -> str:
        return "number_value"


class _Latest(BuildingOSClient):
    def __init__(self, reading: dict) -> None:
        self._reading = reading

    async def get_latest_reading(self, point_id: str) -> dict:
        return self._reading


async def test_new_inquiry_starts_the_policy(api, clock):  # noqa: F811
    await _switch(api)
    await _fit(api, "a")
    _topology()
    await IntakeService(state.store, [POINT], now=lambda: clock.now)._on_event(_Latest(_reading(1)), _Event(1))
    assert len(await _mine(api, "a")) == 1


async def test_policy_runs_at_an_interval(api, clock, monkeypatch):  # noqa: F811
    await _switch(api)
    await _fit(api, "a")
    [task] = await _plan(api, {})
    clock.advance(60)
    waits = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(auto_assign.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        await auto_assign.loop()
    assert waits == [60, 60] and _log(task) == [ASSIGNED, TIMEOUT, ASSIGNED]


# ── 判断の記録 ────────────────────────────────────────────────────────────────

async def test_decisions_are_for_viewers_and_operators(api):  # noqa: F811
    await _switch(api)
    tasks = [(await _plan(api, {}))[0] for _ in range(2)]
    await _worker(api, "a")
    for headers, status in ((OPS, 200), (bearer(token(VIEWER)), 200), (me("a"), 403), ({}, 401)):
        assert (await api.get("/auto-decisions", headers=headers)).status_code == status
    listed = (await api.get("/auto-decisions", headers=OPS)).json()
    assert [d["task_id"] for d in listed] == tasks
    assert (await api.get("/auto-decisions", params={"task_id": tasks[1]}, headers=OPS)).json() == listed[1:]
    assert (await api.get("/auto-decisions", params={"task_id": "x"}, headers=OPS)).json() == []
    assert [m for r in app.routes if getattr(r, "path", "") == "/auto-decisions" for m in r.methods] == ["GET"]


async def test_saved_decisions_cannot_be_changed(api):  # noqa: F811
    await _switch(api)
    await _plan(api, {})
    conn = state.store.db
    before = [tuple(r) for r in conn.execute("SELECT * FROM auto_decisions")]
    for sql in ("UPDATE auto_decisions SET result = 'x'", "DELETE FROM auto_decisions",
                "INSERT OR REPLACE INTO auto_decisions VALUES (1, 'x', 'x', 'x', 'x', 'x', NULL, NULL, NULL)"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(sql)
        conn.rollback()
    assert [tuple(r) for r in conn.execute("SELECT * FROM auto_decisions")] == before and len(before) == 1


async def test_decisions_have_no_personal_reference(api, clock):  # noqa: F811
    await _switch(api)
    text = "山田太郎 090-1234-5678"
    await _fit(api, "sub-of-taro")
    _take(clock, 1, receipt="000042", category=text)
    _take(clock, 2, receipt="000043")
    await _plan(api, {"title": text, "description": text})
    rows = json.dumps([tuple(r) for r in state.store.db.execute("SELECT * FROM auto_decisions")], ensure_ascii=False)
    assert len(_log()) == 3
    for secret in ("000042", "000043", "山田", "090-1234", "taro"):
        assert secret not in rows
