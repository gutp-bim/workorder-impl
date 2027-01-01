"""IF-OBS-001/002/003 — 観測データ収集"""
from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException

from .. import state
from ..domain.observation import IoTEvent, IoTEventCreate, Report, ReportCreate
from ..tasks import obs_analyzer

router = APIRouter(tags=["obs"])


@router.post("/ingest/iot-event", status_code=202)
async def receive_iot_event(body: IoTEventCreate) -> dict[str, str]:
    """ビル OS からの IoTEvent を受け取り、評価する (IF-OBS-001)。"""
    record = IoTEvent(iot_event_id=str(uuid.uuid4()), received_at=datetime.utcnow(), **body.model_dump())
    state.iot_events[record.iot_event_id] = record
    await obs_analyzer.handle_iot_event(record)
    return {"status": "accepted"}


@router.post("/ingest/report", status_code=202)
async def receive_report(body: ReportCreate) -> dict[str, str]:
    """ビル OS・利用者アプリからの Report を受け取り、評価する (IF-OBS-002)。"""
    record = Report(report_id=str(uuid.uuid4()), received_at=datetime.utcnow(), evaluated=False, **body.model_dump())
    state.reports[record.report_id] = record
    await obs_analyzer.handle_report_created(record)
    return {"status": "accepted"}


@router.get("/iot-events/{iot_event_id}")
async def get_iot_event(iot_event_id: str) -> IoTEvent:
    record = state.iot_events.get(iot_event_id)
    if not record:
        raise HTTPException(404, detail="IoTEvent not found")
    return record


@router.get("/reports/{report_id}")
async def get_report(report_id: str) -> Report:
    record = state.reports.get(report_id)
    if not record:
        raise HTTPException(404, detail="Report not found")
    return record


@router.post("/reports/{report_id}/evaluate", status_code=204)
async def evaluate_report(report_id: str) -> None:
    """obs.report.evaluated — 評価済みとしてマークし pending キューから除去する (FUN-OBS-007)."""
    await obs_analyzer.handle_report_evaluated(report_id)


@router.post("/reports/{report_id}/approve")
async def approve_report(report_id: str) -> dict:
    """FM が Report を手動承認して Issue を生成する (FUN-OBS-004)."""
    record = state.reports.get(report_id)
    if not record:
        raise HTTPException(404, detail="Report not found")
    existing = next((i for i in state.issues.values() if i.derived_from_id == report_id), None)
    if not existing:
        import uuid as _uuid

        from ..domain.issue import Issue, IssueType
        issue = Issue(
            issue_id=str(_uuid.uuid4()),
            title=f"[承認] {record.title}",
            issue_type=IssueType.FACILITY_ASSET,
            derived_from_id=report_id,
            derived_from_type="Report",
            description=record.report_comment,
            is_standard=False,
        )
        state.issues[issue.issue_id] = issue
        issue_id = issue.issue_id
    else:
        issue_id = existing.issue_id
    await obs_analyzer.handle_report_evaluated(report_id)
    return {"issue_id": issue_id, "report_id": report_id}
