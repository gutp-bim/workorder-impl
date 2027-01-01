"""業務の記録の保存と、アプリの起動。"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from datetime import datetime, timedelta, timezone

import pytest
from fake_bos import forget
from fastapi.testclient import TestClient

from workorder import state
from workorder.main import app
from workorder.store import Store
from workorder.tasks import notify


@pytest.fixture
def env(bos, monkeypatch, tmp_path):
    monkeypatch.setenv("BUILDING_OS_URL", bos.url)
    monkeypatch.setenv("BUILDING_OS_TOKEN", "t1")
    monkeypatch.setenv("WO_DB_PATH", str(tmp_path / "data" / "wo.db"))
    return monkeypatch


@pytest.fixture
def stuck(env):
    """通知の送信先が応答を返さない。"""
    async def call(adapter, topic, payload):
        await asyncio.Event().wait()

    env.setattr(notify, "_call_adapter", call)


def _until(check, timeout: float = 5.0) -> None:
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end, "timeout"
        time.sleep(0.01)


def _chain(http: TestClient) -> None:
    report = http.post("/ingest/report", json={"title": "t", "report_comment": "c", "report_confidence": 10})
    assert report.status_code in (200, 201, 202)
    due = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    http.post("/schedules", json={"title": "点検", "interval_days": 7, "issue_type": "EHS", "next_trigger_at": due})
    ticket = http.post("/tickets", json={"title": "修理"}).json()
    estimate = http.post("/estimates", json={
        "ticket_id": ticket["ticket_id"], "title": "見積", "estimated_cost": "1000",
        "estimated_duration": "P1D"}).json()
    assert http.patch(f"/estimates/{estimate['estimate_id']}/approve").status_code == 200


def test_records_survive_a_restart(env, stuck):
    with TestClient(app) as http:
        _chain(http)
        before = state.store._snapshot()
        # 応答を返した時点で書けている（終了の処理に頼らない）
        assert before == state.store._saved
    assert {k for k, _ in before} == {"report", "pending_report", "schedule", "ticket", "estimate", "work_order",
                                       "service_task", "notification"}
    forget()
    with TestClient(app) as http:
        assert state.store._snapshot() == before
        [wo] = http.get("/work-orders").json()
        http.delete(f"/schedules/{next(iter(state.schedules))}")
        http.post(f"/work-orders/{wo['work_order_id']}/tasks", json={"title": "作業"})
    forget()
    with TestClient(app) as http:
        assert http.get("/schedules").json() == []
        assert len(http.get("/work-orders").json()[0]["task_ids"]) == 2  # 承認でできた作業と、足した作業


def test_notification_is_sent_after_the_response_and_resumes_after_a_restart(env, stuck):
    with TestClient(app) as http:
        _chain(http)  # 送信先が止まっていても、承認の応答は返る
        [before] = http.get("/deliveries").json()
        assert (before["topic"], before["status"]) == ("wo.assigned", "pending")
    forget()
    sent = []

    async def call(adapter, topic, payload):
        sent.append((topic, json.loads(payload)["title"]))

    env.setattr(notify, "_call_adapter", call)
    with TestClient(app) as http:
        _until(lambda: http.get("/deliveries").json()[0]["status"] == "success")
        http.post("/work-orders/emergency", json={"ticket_id": "t", "reason": "漏水", "tasks": []})
        _until(lambda: len(sent) == 2)  # 待っている間に増えた通知も送る
    forget()
    with TestClient(app) as http:
        history = http.get("/deliveries").json()
    assert sent == [("wo.assigned", "修理"), ("wo.assigned", "漏水")]
    assert [d["status"] for d in history] == ["success", "success"]
    assert history[0]["delivery_id"] == before["delivery_id"]


async def test_notification_is_not_sent_until_its_record_is_saved(env):
    sent = []

    async def call(adapter, topic, payload):
        sent.append(topic)

    class Unsaved:
        def flush(self):
            raise sqlite3.OperationalError("disk full")

    env.setattr(notify, "_call_adapter", call)
    env.setattr(state, "store", Unsaved())
    notify.enqueue("wo.assigned", "{}")
    with pytest.raises(sqlite3.OperationalError):
        await notify.deliver_pending()
    assert sent == []
    env.setattr(state, "store", None)
    await notify.deliver_pending()
    assert sent == ["wo.assigned"]


def test_second_process_cannot_open_the_same_file(tmp_path):
    path = str(tmp_path / "wo.db")
    first = Store(path)
    other = sqlite3.connect(path, timeout=0)
    with pytest.raises(sqlite3.OperationalError):
        other.execute("SELECT count(*) FROM records").fetchone()
    first.close()


def test_intake_runs_inside_the_app(env, bos):
    bos.put("B1-INQUIRY", 1, datetime.now(timezone.utc) - timedelta(hours=1), "000042")
    env.setenv("INTAKE_POINTS", json.dumps([{"pointId": "B1-INQUIRY", "buildingId": "B1"}]))
    with TestClient(app) as http:
        for _ in range(200):
            if issues := http.get("/issues").json():
                break
        assert issues[0]["inquiry"]["receipt_no"] == "000042"
        status = http.get("/intake/status").json()
    assert status["enabled"] and status["points"][0]["connected"] and status["points"][0]["last_seq"] == 1


def test_intake_without_a_file_does_not_start(env):
    env.delenv("WO_DB_PATH")
    env.setenv("INTAKE_POINTS", '[{"pointId":"a","buildingId":"B1"}]')
    with pytest.raises(RuntimeError, match="WO_DB_PATH"), TestClient(app):
        pass
