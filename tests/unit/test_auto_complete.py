"""作業の完了からの、Issue の自動の完了と、申請者への報告。"""
from __future__ import annotations

import uuid

import pytest
from test_assignments import OPS, _assign, _task, _worker, api, certs, db, me  # noqa: F401
from test_auto_assign import _switch
from test_auto_policy import _break, _fit, _report, _take, clock  # noqa: F401
from test_report import inbox, portal, service  # noqa: F401

from workorder import state
from workorder.api import my
from workorder.domain.issue import Issue
from workorder.tasks import auto_assign, report

ON = {"auto_assign": True, "auto_complete": True}


def _resolved() -> list[tuple[str, str, str]]:
    """保存した、Issue の完了の判断。"""
    return [(d.actor, d.task_id, d.issue_id) for d in state.store.read_decisions() if d.result == "issue_resolved"]


async def _inquiry(api, clock, **settings) -> tuple[str, str]:  # noqa: F811
    """受付からできて、担い手 a に割り当てた作業と、その Issue。"""
    await _switch(api, **{**ON, **settings})
    await _fit(api, "a")
    task = _take(clock, 1, receipt="000042")
    auto_assign.run()
    [issue] = state.issues
    return task, issue


async def _finish(api, sub: str = "a", assignment: str | None = None) -> None:  # noqa: F811
    for kind in ("started", "completed"):
        assert (await _report(api, sub, kind, assignment)).status_code == 201


async def _by_hand(api, issue: str, sub: str, building: str = "B1") -> tuple[str, str]:  # noqa: F811
    """同じ Issue の別の Ticket の作業を、手動で割り当てる。作業と割り当ての ID を返す。"""
    ticket = (await api.post("/tickets", headers=OPS, json={
        "title": "t", "addresses_issue_ids": [issue]})).json()["ticket_id"]
    task = await _task(api, ticket, building_id=building)
    made = await _assign(api, task, await _worker(api, sub))
    return task, made.json()["assignment_id"]


# ── 完了と報告 ────────────────────────────────────────────────────────────────

async def test_last_report_resolves_the_issue_and_mails_once(api, db, clock, service, inbox):  # noqa: F811
    task, issue = await _inquiry(api, clock)
    await _report(api, "a", "started")
    assert state.issues[issue].issue_status == "Open"
    [assignment] = state.assignments
    body = {"report_id": str(uuid.uuid4()), "kind": "completed", "occurred_at": my._now().isoformat()}
    url = f"/my/assignments/{assignment}/reports"
    assert (await api.post(url, json=body, headers=me("a"))).status_code == 201
    assert state.issues[issue].issue_status == "Resolved"
    assert _resolved() == [("policy:auto", task, issue)]
    await service.send_due()
    assert (len(inbox.mails), state.inquiry_reports[issue].status) == (1, "sent")

    # 報告の送り直しや再起動で増えない
    mailer, gateway = service._mailer, state.portal
    for _ in range(2):
        assert (await api.post(url, json=body, headers=me("a"))).status_code == 200
        auto_assign.run()
        state.portal, state.reporter = gateway, report.ReportService(gateway, mailer)
        await state.reporter.send_due()
        assert len(inbox.mails) == 1 and len(_resolved()) == 1
        db()
        assert state.issues[issue].issue_status == "Resolved" and state.inquiry_reports[issue].status == "sent"


async def test_switched_off_keeps_the_issue_open(api, clock, service, inbox):  # noqa: F811
    task, issue = await _inquiry(api, clock, auto_complete=False)
    await _finish(api)
    assert state.service_tasks[task].is_completed
    await _switch(api, auto_complete=True)  # 後から「入」にしても、さかのぼらない
    auto_assign.run()
    await service.send_due()
    assert (state.issues[issue].issue_status, state.inquiry_reports, inbox.mails, _resolved()) == ("Open", {}, [], [])


async def test_without_a_mailer_only_the_issue_is_resolved(api, clock):  # noqa: F811
    task, issue = await _inquiry(api, clock)
    await _finish(api)
    assert (state.issues[issue].issue_status, state.inquiry_reports) == ("Resolved", {})
    assert _resolved() == [("policy:auto", task, issue)]


async def test_work_by_hand_counts_without_auto_assign(api):  # noqa: F811
    await _switch(api, auto_complete=True)
    state.issues["i"] = Issue(issue_id="i", title="t", issue_type="FacilityAsset")
    task, assignment = await _by_hand(api, "i", "a")
    await _finish(api, "a", assignment)
    assert state.issues["i"].issue_status == "Resolved" and _resolved() == [("policy:auto", task, "i")]


# ── 完了にしない ──────────────────────────────────────────────────────────────

async def test_waits_for_the_last_of_several_tasks(api, clock, service):  # noqa: F811
    _, issue = await _inquiry(api, clock)
    last, assignment = await _by_hand(api, issue, "b")
    await _finish(api)
    assert state.issues[issue].issue_status == "Open" and state.inquiry_reports == {}
    await _finish(api, "b", assignment)
    assert state.issues[issue].issue_status == "Resolved" and len(state.inquiry_reports) == 1
    assert _resolved() == [("policy:auto", last, issue)]


@pytest.mark.parametrize("how", ["failed", "closed"])
async def test_failed_or_closed_task_blocks(api, clock, service, how):  # noqa: F811
    _, issue = await _inquiry(api, clock)
    task, assignment = await _by_hand(api, issue, "b")
    if how == "failed":
        await _report(api, "b", "failed", assignment, reason="no_access")
    else:
        await api.patch(f"/assignments/{assignment}/withdraw", headers=OPS)
        wo = state.service_tasks[task].work_order_id
        assert (await api.patch(f"/work-orders/{wo}/tasks/{task}/complete", headers=OPS)).status_code == 200
    await _finish(api)
    assert (state.issues[issue].issue_status, state.inquiry_reports, _resolved()) == ("Open", {}, [])
    if how == "failed":  # 割り当て直して終われば、完了になる
        worker = next(w.worker_id for w in state.workers.values() if w.sub == "b")
        again = (await _assign(api, task, worker)).json()["assignment_id"]
        await _finish(api, "b", again)
        assert state.issues[issue].issue_status == "Resolved"


async def test_every_building_must_be_on(api, clock):  # noqa: F811
    _, issue = await _inquiry(api, clock)
    _, assignment = await _by_hand(api, issue, "b", "B2")
    await _finish(api)
    await _finish(api, "b", assignment)
    assert state.issues[issue].issue_status == "Open"


async def test_issue_resolved_by_a_person_is_left_alone(api, clock, service, inbox):  # noqa: F811
    _, issue = await _inquiry(api, clock)
    await api.patch(f"/issues/{issue}/resolve", json={"notify_submitter": False}, headers=OPS)
    await _finish(api)
    await service.send_due()
    assert (state.inquiry_reports, inbox.mails, _resolved()) == ({}, [], [])


# ── 保存の失敗 ────────────────────────────────────────────────────────────────

async def test_report_and_completion_are_saved_together(api, db, clock, service):  # noqa: F811
    _, issue = await _inquiry(api, clock)
    await _report(api, "a", "started")
    [assignment] = state.assignments
    _break("auto_decisions")
    assert (await _report(api, "a", "completed", assignment)).status_code == 500
    db()  # 保存できないまま止まると、報告も完了も残らない。送り直せば、どちらも 1 回だけ残る
    assert state.issues[issue].issue_status == "Open" and state.inquiry_reports == {} and _resolved() == []
    assert (await _report(api, "a", "completed", assignment)).status_code == 201
    assert state.issues[issue].issue_status == "Resolved" and len(_resolved()) == 1
