"""業務の API と周期処理。旧サービスごとの単体テストを、統合後の backend 向けに移したもの。"""
from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from workorder import state
from workorder.api.schedules import ScheduleDef
from workorder.domain import topics
from workorder.domain.observation import Report
from workorder.main import app
from workorder.tasks import notify, obs_analyzer, wo_scheduler


@pytest.fixture
def http():
    return TestClient(app)


@pytest.fixture
def sent():
    """記録した通知の (topic, payload)。"""
    return lambda: [(n.topic, n.payload) for n in notify.deliveries()]


def _post(http, path, status=201, **body) -> dict:
    resp = http.post(path, json=body)
    assert resp.status_code == status, resp.text
    return resp.json()


def _work_order(http, *tasks: str) -> dict:
    return _post(http, "/work-orders", ticket_id="t", title="w", work_order_type="Inspection",
                 tasks=[{"title": t} for t in tasks])


# ── 観測 ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(("event_state", "count"), [("ACTIVE", 1), ("active", 1), ("CLEARED", 0), (None, 0)])
def test_only_an_active_iot_event_becomes_an_issue(http, event_state, count):
    http.post("/ingest/iot-event", json={"iot_event_type": "Smoke", "event_state": event_state, "source_id": "s"})
    issues = http.get("/issues").json()
    assert len(issues) == count
    for issue in issues:
        assert issue["derived_from_type"] == "IoTEvent"
        assert http.get(f"/iot-events/{issue['derived_from_id']}").json()["iot_event_type"] == "Smoke"


@pytest.mark.parametrize(("confidence", "count"), [(70, 1), (69, 0)])
def test_report_with_high_confidence_becomes_an_issue(http, confidence, count):
    http.post("/ingest/report", json={"title": "異音", "report_comment": "c", "report_confidence": confidence})
    assert len(http.get("/issues").json()) == count
    [report_id] = state.pending_reports
    assert http.get(f"/reports/{report_id}").json()["title"] == "異音"


def test_evaluated_report(http):
    http.post("/ingest/report", json={"title": "異音", "report_comment": "c", "report_confidence": 80})
    [report_id] = state.pending_reports
    assert http.post("/reports/unknown/evaluate").status_code == 204
    assert (list(state.pending_reports), http.get("/issues").json()[0]["issue_status"]) == ([report_id], "Open")
    assert http.post(f"/reports/{report_id}/evaluate").status_code == 204
    assert (list(state.pending_reports), http.get("/issues").json()[0]["issue_status"]) == ([], "PendingReview")


def test_approving_a_report_twice_makes_one_issue(http):
    http.post("/ingest/report", json={"title": "異音", "report_comment": "c", "report_confidence": 10})
    [report_id] = state.pending_reports
    first, second = (_post(http, f"/reports/{report_id}/approve", 200) for _ in range(2))
    assert first == second and len(state.issues) == 1
    assert http.post("/reports/unknown/approve").status_code == 404


async def test_only_old_unevaluated_reports_are_escalated(sent):
    old, new = (Report(report_id=i, title=i, report_comment="c") for i in ("old", "new"))
    age = timedelta(seconds=obs_analyzer.ESCALATION_THRESHOLD_SEC + 1)
    state.pending_reports.update(old=(old, datetime.utcnow() - age), new=(new, datetime.utcnow()))
    await obs_analyzer.scan_and_escalate()
    await obs_analyzer.scan_and_escalate()
    assert sent() == [(topics.REPORT_ESCALATION, old.model_dump_json())]
    assert list(state.pending_reports) == ["new"]


# ── Issue ────────────────────────────────────────────────────────────────────

def test_issue_review_and_resolve(http):
    issue = _post(http, "/issues", title="i", issue_type="EHS")
    url = f"/issues/{issue['issue_id']}"
    assert issue["issue_status"] == "Open"
    assert http.patch(f"{url}/review", json={"action": "accept"}).json()["issue_status"] == "UnderReview"
    assert http.patch(f"{url}/review", json={"action": "reject"}).json()["issue_status"] == "Open"
    for _ in range(2):
        assert http.patch(f"{url}/resolve").json()["issue_status"] == "Resolved"
    assert http.patch(f"{url}/review", json={"action": "accept"}).status_code == 409
    assert http.get(url).json()["issue_status"] == http.get("/issues").json()[0]["issue_status"] == "Resolved"


# ── Ticket → Estimate → WorkOrder → Payment ──────────────────────────────────

def test_approved_estimate_creates_a_work_order(http, sent):
    ticket = _post(http, "/tickets", title="修理")
    estimate = _post(http, "/estimates", ticket_id=ticket["ticket_id"], title="見積", description="部品交換",
                     estimated_cost="1000", estimated_duration="P1D")
    assert http.get("/work-orders").json() == []
    approved = http.patch(f"/estimates/{estimate['estimate_id']}/approve").json()
    assert approved["estimate_status"] == "approved" and approved["approved_at"]
    [wo] = http.get("/work-orders").json()
    assert (wo["ticket_id"], wo["title"], wo["description"]) == (ticket["ticket_id"], "修理", "部品交換")
    assert (wo["work_order_type"], wo["work_order_status"]) == ("CorrectiveMaintenance", "Open")
    assert [topic for topic, _ in sent()] == [topics.WO_ASSIGNED]
    assert http.get("/tickets").json() == [http.get(f"/tickets/{ticket['ticket_id']}").json()]


def test_work_order_completes_with_its_last_task(http):
    wo = _work_order(http, "a", "b")
    url = f"/work-orders/{wo['work_order_id']}"
    first = http.patch(f"{url}/tasks/{wo['task_ids'][0]}/complete").json()
    assert first["work_order_status"] == "InProgress" and first["started_at"]
    last = http.patch(f"{url}/tasks/{wo['task_ids'][1]}/complete").json()
    assert last["work_order_status"] == "Completed" and last["done_at"]
    assert http.get(url).json() == last
    assert http.post(f"{url}/tasks", json={"title": "c"}).status_code == 409


def test_task_added_later(http):
    url = f"/work-orders/{_work_order(http)['work_order_id']}"
    assert len(_post(http, f"{url}/tasks", title="c")["task_ids"]) == 1


def test_emergency_work_order(http, sent):
    wo = _post(http, "/work-orders/emergency", reason="漏水", ticket_id="t", tasks=[{"title": "止水"}])
    assert (wo["work_order_status"], wo["ticket_id"], len(wo["task_ids"])) == ("InProgress", "t", 1)
    assert _post(http, "/work-orders/emergency", reason="停電")["ticket_id"] is None
    done = http.patch(f"/work-orders/{wo['work_order_id']}/complete-emergency").json()
    assert done["work_order_status"] == "Completed" and done["done_at"]
    assert [topic for topic, _ in sent()] == [topics.WO_ASSIGNED, topics.WO_ASSIGNED, topics.WO_EMERGENCY_COMPLETED]
    normal = _work_order(http)["work_order_id"]
    assert http.patch(f"/work-orders/{normal}/complete-emergency").status_code == 409


def test_bookings(http):
    a, b = (_work_order(http)["work_order_id"] for _ in range(2))

    def book(wo, start, end):
        return http.post("/bookings", json={"work_order_id": wo, "assigned_to": "x",
                                            "scheduled_start": f"2026-01-01T{start}:00:00",
                                            "scheduled_end": f"2026-01-01T{end}:00:00"})
    first = book(a, "09", "11")
    assert (first.status_code, first.json()["booking_status"]) == (201, "Tentative")
    assert book(a, "10", "12").status_code == 409
    assert book(a, "11", "12").status_code == 201
    assert book(b, "10", "12").status_code == 201
    confirm = f"/bookings/{first.json()['booking_id']}/confirm"
    assert http.patch(confirm).json()["booking_status"] == "Confirmed"
    assert http.get(f"/work-orders/{a}").json()["work_order_status"] == "InProgress"
    assert http.get(f"/work-orders/{b}").json()["work_order_status"] == "Open"
    assert http.patch(confirm).status_code == 409


def test_payment(http):
    body = {"paid_to": "a", "payment_amount": "1000"}
    wo = _work_order(http)["work_order_id"]
    payment = _post(http, "/payments", applies_to_work_order_id=wo, **body)
    url = f"/payments/{payment['payment_id']}"
    assert http.patch(f"{url}/mark-paid").json()["payment_status"] == "Paid"
    assert http.get("/payments").json() == [http.get(url).json()]
    _post(http, "/payments", 404, applies_to_work_order_id="none", **body)


@pytest.mark.parametrize(("method", "path"), [
    ("GET", "/issues/x"), ("PATCH", "/issues/x/resolve"), ("GET", "/tickets/x"), ("PATCH", "/estimates/x/approve"),
    ("GET", "/work-orders/x"), ("PATCH", "/work-orders/x/tasks/y/complete"),
    ("PATCH", "/work-orders/x/complete-emergency"), ("PATCH", "/bookings/x/confirm"), ("GET", "/payments/x"),
    ("PATCH", "/payments/x/mark-paid"), ("DELETE", "/schedules/x"), ("GET", "/reports/x"), ("GET", "/iot-events/x"),
    ("GET", "/topology/buildings/x/floors"),
])
def test_unknown_id_is_404(http, method, path):
    assert http.request(method, path).status_code == 404


# ── 予防保全 ─────────────────────────────────────────────────────────────────

def test_schedule_crud(http):
    body = {"title": "点検", "issue_type": "EHS", "next_trigger_at": "2026-01-01T09:00:00+09:00"}
    sched = _post(http, "/schedules", interval_days=7, **body)
    assert sched["next_trigger_at"] == "2026-01-01T00:00:00"
    assert http.get("/schedules").json() == [sched]
    assert http.delete(f"/schedules/{sched['schedule_id']}").status_code == 204
    assert http.get("/schedules").json() == []
    assert http.post("/schedules", json={"interval_days": 0, **body}).status_code == 422


async def test_due_schedule_issues_a_work_order_once(sent):
    def sched(id_, at):
        return ScheduleDef(schedule_id=id_, title=id_, interval_days=30, issue_type="Operations", next_trigger_at=at)
    due, future = sched("due", datetime(2024, 1, 1)), sched("future", datetime(2099, 1, 1))
    state.schedules.update(due=due, future=future)
    await wo_scheduler.run_cycle()
    await wo_scheduler.run_cycle()
    [issue], [ticket], [wo] = (list(d.values()) for d in (state.issues, state.tickets, state.work_orders))
    assert issue.is_standard and ticket.addresses_issue_ids == [issue.issue_id] and wo.ticket_id == ticket.ticket_id
    assert due.next_trigger_at == due.last_triggered_at + timedelta(days=30)
    assert future.last_triggered_at is None
    assert [topic for topic, _ in sent()] == [topics.WO_ASSIGNED]


# ── 通知 ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(("adapter", "url", "codes", "status", "attempt"), [
    ("slack", "http://hook.test/", [200], "success", 1),
    ("webhook", "http://hook.test/", [500, 200], "success", 2),
    ("slack", "http://hook.test/", [500, 500, 500], "error", 3),
    ("slack", "", [], "error", 3),
    ("webhook", "", [], "error", 3),
    ("email", "", [], "success", 1),
])
@respx.mock
async def test_notification(http, monkeypatch, adapter, url, codes, status, attempt):
    monkeypatch.setattr(notify.asyncio, "sleep", AsyncMock())
    monkeypatch.setenv("NOTIFY_ADAPTER", adapter)
    monkeypatch.setenv("SLACK_WEBHOOK_URL", url)
    monkeypatch.setenv("WEBHOOK_URL", url)
    route = respx.post("http://hook.test/").mock(side_effect=[httpx.Response(c) for c in codes])
    notify.enqueue("wo.assigned", "{}")
    [record] = http.get("/deliveries").json()
    assert record["status"] == "pending"
    await notify.deliver_pending()
    [record] = http.get("/deliveries").json()
    assert (record["adapter"], record["topic"]) == (adapter, "wo.assigned")
    assert (record["status"], record["attempt"], route.call_count) == (status, attempt, len(codes))
    assert "payload" not in record


async def test_old_deliveries_are_dropped_but_pending_ones_are_kept(monkeypatch):
    monkeypatch.setattr(notify, "_KEEP_FINISHED", 2)
    for topic in "abcd":
        notify.enqueue(topic, "{}")
    await notify.deliver_pending()
    notify.enqueue("e", "{}")
    assert [(n.topic, n.status.value) for n in notify.deliveries()] == [
        ("c", "success"), ("d", "success"), ("e", "pending")]


def test_ticket_is_updated_by_the_sent_fields_only(http):
    ticket = _post(http, "/tickets", title="修理", due_at="2027-01-08T09:00:00Z", budget="30000",
                   description="夜間", priority=10)
    url = f"/tickets/{ticket['ticket_id']}"
    changed = http.patch(url, json={"title": " 交換 ", "due_at": "2027-01-09T09:00:00Z", "budget": None})
    assert changed.json() == ticket | {"title": "交換", "due_at": "2027-01-09T09:00:00Z", "budget": None}
    assert http.patch(url, json={}).json() == http.get(url).json() == changed.json()


@pytest.mark.parametrize("body", [
    {"title": None}, {"title": " "}, {"budget": "-1"}, {"due_at": "明日"}, {"priority": 1},
    {"ticket_status": "Closed"}])
def test_rejected_ticket_update_changes_nothing(http, body):
    ticket = _post(http, "/tickets", title="修理")
    url = f"/tickets/{ticket['ticket_id']}"
    assert http.patch(url, json={"description": "x", **body}).status_code == 422
    assert http.get(url).json() == ticket


def test_estimate_is_approved_only_once(http, sent):
    ticket = _post(http, "/tickets", title="修理")
    estimate = _post(http, "/estimates", ticket_id=ticket["ticket_id"], title="見積",
                     estimated_cost="1000", estimated_duration="PT90M")
    url = f"/estimates/{estimate['estimate_id']}/approve"
    assert [http.patch(url).status_code for _ in range(2)] == [200, 409]
    assert len(http.get("/work-orders").json()) == 1
    assert [topic for topic, _ in sent()] == [topics.WO_ASSIGNED]
