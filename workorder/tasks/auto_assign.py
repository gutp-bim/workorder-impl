"""自動の割り当ての方策 `policy:auto`（規則 `auto-assign/1`）。

今の記録と時刻だけから、次にすることを決める。同じ状態からは、どこから何度呼んでも同じ結果になる。
決めたことは 1 つのトランザクションで保存し、保存できてからメモリ上の記録に映す。途中で失敗すれば何も変わらず、
次に動かしたときに決め直す。
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .. import state
from ..api.assignments import assignment_event
from ..api.building_settings import settings_of
from ..api.workorders import inquiries_of
from ..domain.assignment import AssignmentState, TaskAssignment, Worker
from ..domain.auto_decision import AutoDecision, DecisionReason, DecisionResult
from ..domain.issue import InquiryOrigin
from ..domain.task_event import TaskEvent, TaskEventKind
from ..domain.work_hours import is_working, working_minutes
from ..domain.work_report import ReportKind
from ..domain.workorder import ServiceTask, WorkOrderStatus

logger = logging.getLogger(__name__)

_NEVER = datetime.min.replace(tzinfo=timezone.utc)


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ── 記録の読み取り ────────────────────────────────────────────────────────────

def inquiry_of(task: ServiceTask) -> InquiryOrigin | None:
    """受付から作った作業の、起点の問合せ。"""
    if task.auto_source != "inquiry":
        return None
    ticket = state.tickets.get(state.work_orders[task.work_order_id].ticket_id)
    return next(iter(inquiries_of(ticket)), None) if ticket else None


def _is_unfinished(task: ServiceTask) -> bool:
    """自動の対象として作られ、まだ終わっていない作業か。ビルの入・切は見ない。"""
    return (task.auto_source is not None and not task.is_completed
            and state.work_orders[task.work_order_id].work_order_status != WorkOrderStatus.COMPLETED)


def _targets() -> list[ServiceTask]:
    """自動の対象の作業を、割り当てる順に返す。重大度 3 の問合せが先で、ほかは発生順。"""
    def order(task: ServiceTask) -> tuple:
        inquiry = inquiry_of(task)
        urgent = inquiry is not None and inquiry.severity == 3
        # 印の付く作業は、必ず WorkOrder と同時に発生する
        return not urgent, state.work_orders[task.work_order_id].created_at, task.task_id

    return sorted((
        t for t in state.service_tasks.values() if _is_unfinished(t) and settings_of(t.building_id).auto_assign
    ), key=order)


def _taken_over(assignments: Iterable[TaskAssignment], history: list[AutoDecision]) -> bool:
    """管理者が割り当てか取り下げをした作業か。方策がしたものは、必ず判断の記録にある。"""
    ours = {(d.result, d.assignment_id) for d in history}
    return any(
        (DecisionResult.ASSIGNED, a.assignment_id) not in ours
        or (a.state == AssignmentState.WITHDRAWN and (DecisionResult.WITHDRAWN, a.assignment_id) not in ours)
        for a in assignments
    )


def _assignments_by_task() -> dict[str, list[TaskAssignment]]:
    by_task: dict[str, list[TaskAssignment]] = defaultdict(list)
    for assignment in state.assignments.values():
        by_task[assignment.task_id].append(assignment)
    return by_task


def pending_reviews() -> list[tuple[ServiceTask, AutoDecision]]:
    """人の確認待ちの作業と、確認待ちにした判断。管理者が割り当てか取り下げをした作業は除く。"""
    by_task = _assignments_by_task()
    found = []
    for task in filter(_is_unfinished, state.service_tasks.values()):
        history = state.auto_decisions.get(task.task_id)
        if (history and history[-1].result == DecisionResult.NEEDS_REVIEW
                and not _taken_over(by_task[task.task_id], history)):
            found.append((task, history[-1]))
    return found


def is_released(history: list[AutoDecision]) -> bool:
    """人が、作業の種類と場所を決めて進めたことがあるか。"""
    return any(d.result == DecisionResult.RELEASED for d in history)


def _unclear(task: ServiceTask, history: list[AutoDecision]) -> DecisionReason | None:
    """割り当てる前に人の確認が要る理由。人が決めた後は、受付の内容を見直さない。"""
    if is_released(history):
        return None
    inquiry = inquiry_of(task)
    if task.auto_source == "inquiry" and (inquiry is None or "invalid_data" in inquiry.review_reasons):
        return DecisionReason.INVALID_DATA
    if task.work_type is None:
        return DecisionReason.UNMAPPED_CATEGORY
    if inquiry and inquiry.location_level is None:
        return DecisionReason.UNKNOWN_LOCATION
    return None


def _timed_out(assignment: TaskAssignment, now: datetime) -> bool:
    """開始の報告が無いまま、代表の勤務時間の中で設定の時間がたったか。"""
    hours = state.workers[assignment.lead_worker_id].work_hours
    if assignment.state != AssignmentState.ASSIGNED or hours is None:
        return False
    return working_minutes(hours, assignment.assigned_at, now) >= state.auto.start_timeout / timedelta(minutes=1)


def _timeouts_in_a_row(history: list[AutoDecision]) -> int:
    """最後に開始の報告があった割り当てか、人が進めたときより後の、時間切れの回数。"""
    started = {r.assignment_id for r in state.work_reports.values() if r.kind == ReportKind.STARTED}
    count = 0
    for decision in reversed(history):
        if decision.assignment_id in started or decision.result == DecisionResult.RELEASED:
            break
        count += decision.result == DecisionResult.WITHDRAWN
    return count


# ── 決める ───────────────────────────────────────────────────────────────────

@dataclass
class _Plan:
    """これから保存する変更。state は変えない。"""
    now: datetime
    assignments: dict[str, TaskAssignment] = field(default_factory=dict)
    events: list[TaskEvent] = field(default_factory=list)
    decisions: list[AutoDecision] = field(default_factory=list)

    def history(self, task_id: str) -> list[AutoDecision]:
        return [*state.auto_decisions.get(task_id, []), *(d for d in self.decisions if d.task_id == task_id)]

    def decide(
        self, task: ServiceTask, result: DecisionResult, reason: DecisionReason | None = None,
        assignment_id: str | None = None,
    ) -> None:
        self.decisions.append(AutoDecision(
            decided_at=self.now, task_id=task.task_id, result=result, reason=reason, assignment_id=assignment_id))

    def withdraw(self, task: ServiceTask, assignment: TaskAssignment) -> None:
        closed = assignment.model_copy(update={"state": AssignmentState.WITHDRAWN, "withdrawn_at": self.now})
        self.assignments[closed.assignment_id] = closed
        self.events.append(assignment_event(TaskEventKind.WITHDRAWN, closed, self.now))
        self.decide(task, DecisionResult.WITHDRAWN, DecisionReason.START_TIMEOUT, closed.assignment_id)

    def assign(self, task: ServiceTask, workers: list[Worker]) -> None:
        ids = [w.worker_id for w in workers]
        made = TaskAssignment(
            assignment_id=str(uuid.uuid4()), task_id=task.task_id, worker_ids=ids, lead_worker_id=ids[0],
            assigned_at=self.now,
        )
        self.assignments[made.assignment_id] = made
        self.events.append(assignment_event(TaskEventKind.ASSIGNED, made, self.now))
        self.decide(task, DecisionResult.ASSIGNED, assignment_id=made.assignment_id)


class _Workers:
    """担い手の空き。割り当てるたびに減る。"""

    def __init__(self, assignments: Iterable[TaskAssignment], now: datetime) -> None:
        self._now = now
        self.busy: set[str] = set()
        self._free_since: dict[str, datetime] = {}
        ended = {
            r.assignment_id: r.received_at for r in state.work_reports.values()
            if r.kind in (ReportKind.COMPLETED, ReportKind.FAILED)
        }
        for a in assignments:
            at = a.withdrawn_at or ended.get(a.assignment_id, a.assigned_at)
            for id_ in a.worker_ids:
                if a.is_open:
                    self.busy.add(id_)
                self._free_since[id_] = max(self._free_since.get(id_, _NEVER), at)

    def candidates(self, task: ServiceTask) -> tuple[list[Worker], DecisionReason | None]:
        """手の空いた候補を選ぶ順に返す。人数に足りなければ、理由を添える。"""
        found = [
            w for w in state.workers.values()
            if w.active and task.building_id in (w.building_ids or []) and task.work_type in (w.work_types or [])
        ]
        if not found:
            return [], DecisionReason.NO_QUALIFIED_WORKER
        found = [w for w in found if w.work_hours and is_working(w.work_hours, self._now)]
        if not found:
            return [], DecisionReason.OUTSIDE_WORK_HOURS
        found = [w for w in found if w.worker_id not in self.busy]
        if not found:
            return [], DecisionReason.NO_FREE_WORKER
        found.sort(key=lambda w: (self._free_since.get(w.worker_id, _NEVER), w.worker_id))
        return found, DecisionReason.HEADCOUNT_SHORT if len(found) < (task.headcount or 1) else None


def _previous_workers(plan: _Plan, task: ServiceTask) -> set[str]:
    """この作業で、最後に時間切れになった割り当ての人たち。"""
    for decision in reversed(plan.history(task.task_id)):
        if decision.result == DecisionResult.WITHDRAWN:
            return set(state.assignments[decision.assignment_id].worker_ids)
    return set()


def _make_plan(now: datetime) -> _Plan:
    plan = _Plan(now)
    by_task = _assignments_by_task()

    # 1. 時間切れの取り下げと、人の確認待ち
    unassigned: list[ServiceTask] = []
    for task in _targets():
        history = plan.history(task.task_id)
        last = history[-1] if history else None
        if _taken_over(by_task[task.task_id], history) or (last and last.result == DecisionResult.NEEDS_REVIEW):
            continue
        current = state.assignments[last.assignment_id] if last and last.result == DecisionResult.ASSIGNED else None
        if current and current.is_open:
            if not _timed_out(current, now):
                continue
            plan.withdraw(task, current)
            if _timeouts_in_a_row(plan.history(task.task_id)) >= state.auto.max_timeouts:
                plan.decide(task, DecisionResult.NEEDS_REVIEW, DecisionReason.START_TIMEOUT_LIMIT,
                            current.assignment_id)
                continue
        elif current and current.state == AssignmentState.FAILED:
            plan.decide(task, DecisionResult.NEEDS_REVIEW, DecisionReason.WORK_FAILED, current.assignment_id)
            continue
        elif reason := _unclear(task, history):
            plan.decide(task, DecisionResult.NEEDS_REVIEW, reason)
            continue
        unassigned.append(task)

    # 2. 割り当て。割り当てられない作業があっても、後の作業に進む
    workers = _Workers({**state.assignments, **plan.assignments}.values(), now)
    waiting: list[ServiceTask] = []
    for task in unassigned:
        found, short = workers.candidates(task)
        if short:
            waiting.append(task)
            continue
        headcount, previous = task.headcount or 1, _previous_workers(plan, task)
        others = [w for w in found if w.worker_id not in previous]
        chosen = (others if len(others) >= headcount else found)[:headcount]
        plan.assign(task, chosen)
        workers.busy.update(w.worker_id for w in chosen)

    # 3. 待ち。後の作業が人を使うと理由が変わるので、すべて割り当てた後の空きで見る
    for task in waiting:
        _, reason = workers.candidates(task)
        history = plan.history(task.task_id)
        if not history or (history[-1].result, history[-1].reason) != (DecisionResult.WAITING, reason):
            plan.decide(task, DecisionResult.WAITING, reason)
    return plan


# ── 動かす ───────────────────────────────────────────────────────────────────

def _run() -> None:
    if not any(s.auto_assign for s in state.building_settings.values()):
        return
    if state.store:
        state.store.flush()  # 判断のもとになる記録を、判断より先に保存する
    plan = _make_plan(_now())
    if not plan.decisions:
        return
    if state.store:
        state.store.add_decisions(plan.decisions, plan.assignments, plan.events)
    else:
        state.task_events.extend(plan.events)
    # 保存できてから、メモリ上の記録に映す
    state.assignments.update(plan.assignments)
    for decision in plan.decisions:
        state.auto_decisions.setdefault(decision.task_id, []).append(decision)
        logger.info("auto-assign: task %s %s (reason=%s, assignment=%s)",
                    decision.task_id, decision.result, decision.reason, decision.assignment_id)


def run() -> None:
    """方策を 1 回動かす。失敗しても呼んだ側には伝えず、次の機会にやり直す。"""
    state.auto_due = False
    try:
        _run()
    except Exception:
        state.auto_due = True
        logger.exception("auto-assign failed")


def run_if_due() -> None:
    """割り当てに関わる変更があったときだけ動かす。変更を保存した後に呼ぶ。"""
    if state.auto_due:
        run()


async def loop() -> None:
    """時間の経過（時間切れ・勤務の始まり）で変わる分。起動の直後にも 1 回動かす。"""
    while True:
        run()
        await asyncio.sleep(state.auto.check_interval_sec)
