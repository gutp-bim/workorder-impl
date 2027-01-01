"""運用ダッシュボードの集約・操作・画面の配信。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from workorder import state
from workorder.domain.issue import InquiryOrigin
from workorder.main import app
from workorder.tasks import obs_analyzer


@pytest.fixture
def http():
    return TestClient(app)  # lifespan は動かさない（保存と購読は test_store.py・test_intake.py）


def _issue(http, **over) -> str:
    return http.post("/issues", json={"title": "空調故障", "issue_type": "FacilityAsset", **over}).json()["issue_id"]


def _act(http, target, name=None, target_id=None, /, **payload):
    return http.post("/ops/actions", json={
        "targetType": target, "action": name, "targetId": target_id, "payload": payload})


def test_empty(http):
    assert http.get("/ops/flows").json() == {
        "flows": [], "filter": {"status": "all", "type": None}, "pending_reports": []}
    assert http.get("/ops/problems").json() == {"problems": []}
    assert http.get("/ops/flows/none").status_code == 404


def test_chain_from_the_screen_to_payment(http):
    other, issue = _issue(http), _issue(http)
    ticket = _act(http, "ticket_create", title="修理", addresses_issue_ids=[issue]).json()["result"]
    _act(http, "estimate_create", ticket_id=ticket["ticket_id"], title="見積",
         estimated_cost="0", estimated_duration="P1D")
    [estimate] = http.get(f"/ops/tickets/{ticket['ticket_id']}/estimates").json()
    assert _act(http, "estimate", "approve", estimate["estimate_id"]).status_code == 200

    [wo] = http.get("/ops/work-orders").json()
    added = http.post(f"/ops/work-orders/{wo['work_order_id']}/tasks", json={"title": "現場確認"})
    assert added.status_code == 201
    assert len(added.json()["task_ids"]) == 2  # 承認でできた作業と、足した作業
    for task_id in added.json()["task_ids"]:
        http.patch(f"/work-orders/{wo['work_order_id']}/tasks/{task_id}/complete")

    flow = http.get(f"/ops/flows/{issue}").json()
    assert (flow["issue"]["issue_id"], flow["tickets"][0]["ticket_id"]) == (issue, ticket["ticket_id"])
    assert flow["work_orders"][0]["work_order_status"] == "Completed"
    assert flow["problem_flags"] == ["unpaid"]
    assert [p["flow_id"] for p in http.get("/ops/problems").json()["problems"]] == [issue]

    payment = http.post("/payments", json={
        "applies_to_work_order_id": wo["work_order_id"], "paid_to": "a", "payment_amount": "1000"}).json()
    http.patch(f"/payments/{payment['payment_id']}/mark-paid")
    flow = http.get(f"/ops/flows/{issue}").json()
    assert (flow["problem_flags"], len(flow["payments"])) == ([], 1)
    assert http.get(f"/ops/flows/{other}").json()["tickets"] == []


def test_report_and_issue_actions(http):
    http.post("/ingest/report", json={"title": "異音", "report_comment": "c", "report_confidence": 80})
    [flow] = http.get("/ops/flows").json()["flows"]
    issue = flow["flow_id"]
    assert _act(http, "report", "evaluate", flow["issue"]["derived_from_id"]).json() == {"accepted": True, "result": {}}
    assert http.get(f"/ops/flows/{issue}").json()["problem_flags"] == ["pending_review"]
    assert _act(http, "issue", "review", issue, action="accept").json()["result"]["issue_status"] == "UnderReview"
    assert _act(http, "issue", "resolve", issue).json()["result"]["issue_status"] == "Resolved"
    assert _act(http, "report", "approve", flow["issue"]["derived_from_id"]).json()["result"]["issue_id"] == issue


def test_emergency_action(http):
    wo = http.post("/work-orders/emergency", json={"reason": "漏水"}).json()
    done = _act(http, "workorder", "complete-emergency", wo["work_order_id"]).json()["result"]
    assert done["work_order_status"] == "Completed"


@pytest.mark.parametrize(("target", "action", "target_id", "payload", "status"), [
    ("unknown", "foo", "x", {}, 400),
    ("issue", "delete", "x", {}, 400),
    ("issue", "resolve", None, {}, 400),
    ("issue", "resolve", "none", {}, 404),
    ("issue", "review", "none", {"action": "maybe"}, 422),
    ("ticket_create", None, None, {}, 422),
    ("estimate_create", None, None, {"ticket_id": "none", "title": "t", "estimated_cost": "0",
                                     "estimated_duration": "P1D"}, 404),
])
def test_rejected_actions(http, target, action, target_id, payload, status):
    assert _act(http, target, action, target_id, **payload).status_code == status


def test_missing_work_order(http):
    assert http.post("/ops/work-orders/none/tasks", json={"title": "t"}).status_code == 404
    assert http.get("/ops/tickets/none/estimates").status_code == 404


def test_screen_is_served(http):
    page = http.get("/dashboard")
    assert page.status_code == 200 and "src/app.jsx" in page.text
    assert http.get("/dashboard/src/app.jsx").status_code == 200


@pytest.mark.parametrize(("priority", "level"), [(0, "P1"), (30, "P1"), (31, "P2"), (50, "P2"), (70, "P2"), (71, "P3")])
def test_priority_level_smaller_is_higher(http, priority, level):
    issue = _issue(http)
    _act(http, "ticket_create", title="修理", addresses_issue_ids=[issue], priority=priority)
    assert http.get(f"/ops/flows/{issue}").json()["priority_level"] == level


def test_priority_level_uses_the_highest_ticket(http):
    issue = _issue(http)
    assert http.get(f"/ops/flows/{issue}").json()["priority_level"] == "P2"  # Ticket も重大度も無い
    for priority in (90, 10, 50):
        _act(http, "ticket_create", title="修理", addresses_issue_ids=[issue], priority=priority)
    assert http.get(f"/ops/flows/{issue}").json()["priority_level"] == "P1"


@pytest.mark.parametrize(("severity", "priority", "level"), [
    (3, 10, "P1"), (2, 50, "P2"), (1, 90, "P3"), (None, 50, "P2")])
def test_severity_becomes_the_priority(http, severity, priority, level):
    def inquiry(value):
        issue = _issue(http)
        state.issues[issue].inquiry = InquiryOrigin(point_id="P", seq=1, building_id="B1", severity=value)
        return issue

    issue = inquiry(severity)
    assert http.get(f"/ops/flows/{issue}").json()["priority_level"] == level  # Ticket ができる前から分かる
    ticket = _act(http, "ticket_create", title="修理", addresses_issue_ids=[issue]).json()["result"]
    assert ticket["priority"] == priority
    assert http.get(f"/ops/flows/{issue}").json()["priority_level"] == level
    # 指定した優先度は変えない。複数の問合せでは、最も重いものに合わせる
    given = _act(http, "ticket_create", title="修理", addresses_issue_ids=[issue], priority=50).json()["result"]
    assert given["priority"] == 50
    issues = [inquiry(1), issue, inquiry(3)]
    both = _act(http, "ticket_create", title="修理", addresses_issue_ids=issues).json()["result"]
    assert both["priority"] == 10


def test_raise_priority_moves_up_one_level_until_the_top(http):
    issue = _issue(http)
    ticket = _act(http, "ticket_create", title="修理", addresses_issue_ids=[issue], priority=90).json()["result"]
    id_ = ticket["ticket_id"]
    for priority, level in ((50, "P2"), (10, "P1")):
        assert _act(http, "ticket", "raise-priority", id_).json()["result"]["priority"] == priority
        assert http.get(f"/ops/flows/{issue}").json()["priority_level"] == level
    assert _act(http, "ticket", "raise-priority", id_).status_code == 409
    assert _act(http, "ticket", "raise-priority", "none").status_code == 404
    assert http.get(f"/tickets/{id_}").json()["priority"] == 10


def test_estimate_waits_for_approval_until_a_work_order_exists(http):
    issue = _issue(http)
    flags = lambda: http.get(f"/ops/flows/{issue}").json()["problem_flags"]  # noqa: E731
    ticket = _act(http, "ticket_create", title="修理", addresses_issue_ids=[issue]).json()["result"]["ticket_id"]
    assert flags() == []
    for cost in ("1", "2"):
        _act(http, "estimate_create", ticket_id=ticket, title="見積", estimated_cost=cost, estimated_duration="P1D")
    assert flags() == ["approval_wait"]
    _act(http, "estimate", "approve", http.get(f"/ops/tickets/{ticket}/estimates").json()[0]["estimate_id"])
    assert flags() == []


@pytest.mark.parametrize(("due", "flags"), [
    ("2020-01-01T00:00:00", ["overdue"]), ("2020-01-01T09:00:00+09:00", ["overdue"]),
    ("2999-01-01T00:00:00Z", []), (None, [])])
def test_overdue_ticket(http, due, flags):
    issue = _issue(http)
    _act(http, "ticket_create", title="修理", addresses_issue_ids=[issue], due_at=due)
    assert http.get(f"/ops/flows/{issue}").json()["problem_flags"] == flags
    http.patch(f"/issues/{issue}/resolve")
    assert http.get(f"/ops/flows/{issue}").json()["problem_flags"] == []


def test_ticket_with_completed_work_is_not_overdue(http):
    issue = _issue(http)
    ticket = _act(http, "ticket_create", title="修理", addresses_issue_ids=[issue], due_at="2020-01-01T00:00:00Z")
    _act(http, "estimate_create", ticket_id=ticket.json()["result"]["ticket_id"], title="見積", estimated_cost="1",
         estimated_duration="P1D")
    [estimate] = state.estimates.values()
    _act(http, "estimate", "approve", estimate.estimate_id)
    assert http.get(f"/ops/flows/{issue}").json()["problem_flags"] == ["overdue"]
    [wo] = state.work_orders.values()
    http.patch(f"/work-orders/{wo.work_order_id}/tasks/{wo.task_ids[0]}/complete")
    assert http.get(f"/ops/flows/{issue}").json()["problem_flags"] == ["unpaid"]


def test_pending_reports_are_those_without_an_issue(http):
    for title, confidence in (("異音", 10), ("水漏れ", 90)):
        http.post("/ingest/report", json={"title": title, "report_comment": "c", "report_confidence": confidence})
    [report] = http.get("/ops/flows").json()["pending_reports"]
    assert report["title"] == "異音"
    assert _act(http, "report", "approve", report["report_id"]).json()["result"]["issue_id"]
    assert http.get("/ops/flows").json()["pending_reports"] == []


async def test_escalated_report_stays_until_evaluated(http, monkeypatch):
    monkeypatch.setattr(obs_analyzer, "ESCALATION_THRESHOLD_SEC", 0)
    http.post("/ingest/report", json={"title": "異音", "report_comment": "c", "report_confidence": 10})
    await obs_analyzer.scan_and_escalate()
    assert not state.pending_reports
    [report] = http.get("/ops/flows").json()["pending_reports"]
    _act(http, "report", "evaluate", report["report_id"])
    assert http.get("/ops/flows").json()["pending_reports"] == []
