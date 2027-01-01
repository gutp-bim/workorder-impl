"""作業の完了からの、Issue の自動の完了。

担い手の完了の報告を受けたときだけ見る。報告・Issue・申請者への報告・判断の記録は、同じ保存で書かれるので、
報告の送り直しや再起動で、二重に完了にしたり、報告を増やしたりしない。
"""
from __future__ import annotations

import logging

from .. import state
from ..api.auto_decisions import record
from ..api.building_settings import settings_of
from ..api.issues import resolve
from ..domain.auto_decision import AutoDecision, DecisionResult
from ..domain.issue import Issue, IssueStatus
from ..domain.work_report import RecordedReport, ReportKind
from ..domain.workorder import ServiceTask

logger = logging.getLogger(__name__)


def _tasks_of(issue: Issue) -> list[ServiceTask]:
    """Issue につながる、すべての Ticket の、すべての WorkOrder の作業。"""
    tickets = {t.ticket_id for t in state.tickets.values() if issue.issue_id in t.addresses_issue_ids}
    return [state.service_tasks[id_] for wo in state.work_orders.values() if wo.ticket_id in tickets
            for id_ in wo.task_ids]


def _is_on(issue: Issue, tasks: list[ServiceTask]) -> bool:
    """関係するビルが、すべて「入」か。"""
    buildings = {t.building_id for t in tasks}
    if issue.inquiry:
        buildings.add(issue.inquiry.building_id)
    return all(settings_of(b).auto_complete for b in buildings)


def resolve_finished_issues(report: RecordedReport) -> None:
    """完了の報告で、つながる作業がすべて終わった Issue を完了にし、申請者に報告する。保存は呼ぶ側がする。"""
    wo = state.work_orders[state.service_tasks[report.task_id].work_order_id]
    ticket = state.tickets.get(wo.ticket_id) if wo.ticket_id else None
    if not ticket:
        return
    # 管理者が閉じた作業には、完了の報告が無い
    reported = {r.task_id for r in state.work_reports.values() if r.kind == ReportKind.COMPLETED}
    for issue_id in dict.fromkeys(ticket.addresses_issue_ids):
        issue = state.issues.get(issue_id)
        if not issue or issue.issue_status == IssueStatus.RESOLVED or issue_id in state.inquiry_reports:
            continue
        tasks = _tasks_of(issue)
        if not all(t.is_completed and t.task_id in reported for t in tasks) or not _is_on(issue, tasks):
            continue
        resolve(issue)
        record(AutoDecision(
            decided_at=report.received_at, task_id=report.task_id, result=DecisionResult.ISSUE_RESOLVED,
            assignment_id=report.assignment_id, issue_id=issue_id,
        ))
        logger.info("auto-complete: issue %s resolved (task=%s)", issue_id, report.task_id)
