"""SQLite への保存。再起動しても、業務の記録と受付の取り込みの進み具合が残る。

- 業務の記録（Issue・Ticket など）は、これまでどおりメモリ上の dict（state.py）を正として読み書きし、`flush()` が
  前回の保存から変わったものだけを書く。起動時に `load()` で戻す。
- 作業の出来事（task_events）は追記だけの表。`flush()` が業務の記録と同じトランザクションで書く。
  担い手の報告もここだけに残し、`load()` で戻す。
- 自動の割り当ての判断（auto_decisions）も追記だけの表。判断で変わる記録・出来事と同じトランザクションで書く。
- 受付の取り込みの記録は、このファイルの表が正。受付と、そこから作る Issue・作業の一式は
  1 つのトランザクションで書く。

ファイルは 1 つのプロセスだけが開ける。2 つ目の backend は起動に失敗する（同じ受付を二重に処理させないため）。
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Any

from pydantic import BaseModel

from . import state
from .domain.assignment import TaskAssignment, Worker
from .domain.auto_decision import AutoDecision
from .domain.building_settings import BuildingSettings
from .domain.external_request import ExternalRequest
from .domain.inquiry_report import InquiryReport
from .domain.issue import Issue
from .domain.issue_comment import IssueComment
from .domain.notification import Notification
from .domain.observation import IoTEvent, Report
from .domain.payment import Payment
from .domain.task_event import TaskEvent, TaskEventKind
from .domain.ticket import Estimate, Ticket
from .domain.work_report import EVENT_KINDS, RecordedReport
from .domain.workorder import Booking, ServiceTask, WorkOrder

_SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
  kind TEXT NOT NULL, id TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY (kind, id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS intake_points (
  point_id TEXT PRIMARY KEY, head_seq INTEGER NOT NULL, head_at TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS intakes (
  id INTEGER PRIMARY KEY, point_id TEXT NOT NULL, seq INTEGER NOT NULL, occurred_at TEXT NOT NULL,
  receipt_no TEXT, data TEXT, issue_id TEXT NOT NULL, duplicate INTEGER NOT NULL DEFAULT 0, taken_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS intakes_receipt ON intakes (point_id, receipt_no) WHERE duplicate = 0;
CREATE INDEX IF NOT EXISTS intakes_seq ON intakes (point_id, seq);
CREATE TABLE IF NOT EXISTS intake_gaps (
  id INTEGER PRIMARY KEY, point_id TEXT NOT NULL, seq_from INTEGER NOT NULL, seq_to INTEGER NOT NULL,
  found_at TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, next_try_at TEXT NOT NULL,
  abandoned INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS intake_gaps_point ON intake_gaps (point_id, seq_from);
CREATE TABLE IF NOT EXISTS task_events (
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, task_id TEXT NOT NULL, occurred_at TEXT NOT NULL, body TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS task_events_no_update BEFORE UPDATE ON task_events
BEGIN SELECT RAISE(ABORT, 'task_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS task_events_no_delete BEFORE DELETE ON task_events
BEGIN SELECT RAISE(ABORT, 'task_events is append-only'); END;
CREATE TABLE IF NOT EXISTS auto_decisions (
  id INTEGER PRIMARY KEY, decided_at TEXT NOT NULL, actor TEXT NOT NULL, rule TEXT NOT NULL, task_id TEXT NOT NULL,
  result TEXT NOT NULL, reason TEXT, assignment_id TEXT, issue_id TEXT
);
CREATE INDEX IF NOT EXISTS auto_decisions_task ON auto_decisions (task_id, id);
CREATE TRIGGER IF NOT EXISTS auto_decisions_no_update BEFORE UPDATE ON auto_decisions
BEGIN SELECT RAISE(ABORT, 'auto_decisions is append-only'); END;
CREATE TRIGGER IF NOT EXISTS auto_decisions_no_delete BEFORE DELETE ON auto_decisions
BEGIN SELECT RAISE(ABORT, 'auto_decisions is append-only'); END;
"""


def iso(at: datetime) -> str:
    """UTC の固定長の文字列（文字の順が時刻の順になる）。"""
    return at.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _kinds() -> dict[str, tuple[dict, type]]:
    from .api.schedules import ScheduleDef

    return {
        "iot_event": (state.iot_events, IoTEvent),
        "report": (state.reports, Report),
        "schedule": (state.schedules, ScheduleDef),
        "issue": (state.issues, Issue),
        "inquiry_report": (state.inquiry_reports, InquiryReport),
        "issue_comment": (state.issue_comments, IssueComment),
        "ticket": (state.tickets, Ticket),
        "estimate": (state.estimates, Estimate),
        "work_order": (state.work_orders, WorkOrder),
        "service_task": (state.service_tasks, ServiceTask),
        "booking": (state.bookings, Booking),
        "worker": (state.workers, Worker),
        "building_settings": (state.building_settings, BuildingSettings),
        "assignment": (state.assignments, TaskAssignment),
        "payment": (state.payments, Payment),
        "notification": (state.notifications, Notification),
        "external_request": (state.external_requests, ExternalRequest),
    }


class Store:
    def __init__(self, path: str = ":memory:") -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=5.0)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA locking_mode = EXCLUSIVE")
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA synchronous = FULL")
        self.db.execute("PRAGMA recursive_triggers = ON")  # REPLACE による行の削除も、トリガーで拒む
        self.db.executescript(_SCHEMA)
        # issue_id ができる前のファイルには、列を足す
        if "issue_id" not in {row["name"] for row in self.db.execute("PRAGMA table_info(auto_decisions)")}:
            self.db.execute("ALTER TABLE auto_decisions ADD COLUMN issue_id TEXT")
        self._saved: dict[tuple[str, str], str] = {}

    def close(self) -> None:
        self.db.close()

    # ── 業務の記録 ────────────────────────────────────────────────────

    def _snapshot(self) -> dict[tuple[str, str], str]:
        out = {
            (kind, key): record.model_dump_json()
            for kind, (records, _) in _kinds().items()
            for key, record in records.items()
        }
        for key, (_, received_at) in state.pending_reports.items():
            out["pending_report", key] = json.dumps(received_at.isoformat())
        return out

    def load(self) -> None:
        """保存した記録を state に戻す（起動時に 1 回）。"""
        kinds = _kinds()
        pending: dict[str, str] = {}
        for kind, key, body in self.db.execute("SELECT kind, id, body FROM records"):
            self._saved[kind, key] = body
            if kind == "pending_report":
                pending[key] = json.loads(body)
            else:
                records, model = kinds[kind]
                records[key] = model.model_validate_json(body)
        for key, received_at in pending.items():
            if key in state.reports:
                state.pending_reports[key] = (state.reports[key], datetime.fromisoformat(received_at))
        for event in self.read_events(EVENT_KINDS.values()):
            report = RecordedReport.from_event(event)
            state.work_reports[report.report_id] = report
        for decision in self.read_decisions():
            state.auto_decisions.setdefault(decision.task_id, []).append(decision)

    def read_events(self, kinds: Iterable[TaskEventKind] = TaskEventKind) -> Iterator[TaskEvent]:
        """保存した作業の出来事を、記録した順に返す。"""
        kinds = list(kinds)
        marks = ", ".join("?" * len(kinds))
        for row in self.db.execute(
            f"SELECT kind, task_id, occurred_at, body FROM task_events WHERE kind IN ({marks}) ORDER BY id", kinds,
        ):
            yield TaskEvent(**{**dict(row), "body": json.loads(row["body"])})

    def flush(self) -> None:
        """前回の保存から変わった記録と、まだ書いていない出来事・判断を書く。失敗したら、どれも次の保存で書く。"""
        now = self._snapshot()
        changed = [(kind, key, body) for (kind, key), body in now.items() if self._saved.get((kind, key)) != body]
        removed = [key for key in self._saved if key not in now]
        events, decisions = list(state.task_events), list(state.new_decisions)
        if not (changed or removed or events or decisions):
            return
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO records (kind, id, body) VALUES (?, ?, ?)", changed)
            self.db.executemany("DELETE FROM records WHERE kind = ? AND id = ?", removed)
            self._insert_events(events)
            self._insert_decisions(decisions)
        self._saved = now
        del state.task_events[:len(events)]
        del state.new_decisions[:len(decisions)]

    def _insert_events(self, events: Iterable[TaskEvent]) -> None:
        self.db.executemany(
            "INSERT INTO task_events (kind, task_id, occurred_at, body) VALUES (?, ?, ?, ?)",
            [(e.kind, e.task_id, iso(e.occurred_at), json.dumps(e.body, ensure_ascii=False)) for e in events],
        )

    # ── 自動の割り当ての判断 ──────────────────────────────────────────────

    def read_decisions(self, task_id: str | None = None) -> Iterator[AutoDecision]:
        """保存した判断を、記録した順に返す。"""
        where, args = ("", ()) if task_id is None else ("WHERE task_id = ?", (task_id,))
        for row in self.db.execute(
            "SELECT decided_at, actor, rule, task_id, result, reason, assignment_id, issue_id"
            f" FROM auto_decisions {where} ORDER BY id", args,
        ):
            yield AutoDecision(**dict(row))

    def add_decisions(
        self, decisions: Iterable[AutoDecision], assignments: Mapping[str, TaskAssignment],
        events: Iterable[TaskEvent],
    ) -> None:
        """判断と、それで変わる割り当て・出来事を一緒に書く。失敗したら、どれも書かない。"""
        bodies = {("assignment", id_): a.model_dump_json() for id_, a in assignments.items()}
        with self.db:
            self.db.executemany(
                "INSERT OR REPLACE INTO records (kind, id, body) VALUES (?, ?, ?)",
                [(*key, body) for key, body in bodies.items()],
            )
            self._insert_events(events)
            self._insert_decisions(decisions)
        self._saved.update(bodies)

    def _insert_decisions(self, decisions: Iterable[AutoDecision]) -> None:
        self.db.executemany(
            "INSERT INTO auto_decisions (decided_at, actor, rule, task_id, result, reason, assignment_id, issue_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(iso(d.decided_at), d.actor, d.rule, d.task_id, d.result, d.reason, d.assignment_id, d.issue_id)
             for d in decisions],
        )

    # ── 受付の取り込み ──────────────────────────────────────────────────

    def note_head(self, point_id: str, seq: int, at: datetime, start_seq: int, now: datetime) -> None:
        """その Point で見えた最大の番号を進め、まだ受け取っていない番号を欠番として記録する。"""
        with self.db:
            head = self.db.execute("SELECT head_seq FROM intake_points WHERE point_id = ?", (point_id,)).fetchone()
            first = start_seq if head is None else head["head_seq"] + 1
            if head is not None and seq < first:
                return
            self.db.execute(
                "INSERT OR REPLACE INTO intake_points (point_id, head_seq, head_at) VALUES (?, ?, ?)",
                (point_id, seq, iso(at)),
            )
            if first <= seq:
                self.db.execute(
                    "INSERT INTO intake_gaps (point_id, seq_from, seq_to, found_at, next_try_at)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (point_id, first, seq, iso(now), iso(now)),
                )

    def find_intake(self, point_id: str, seq: int, receipt_no: str | None, at: datetime) -> sqlite3.Row | None:
        """取り込み済みの同じ受付。受付番号で比べ、番号の無い（読めなかった）受付だけは通し番号と時刻で比べる。"""
        if receipt_no is not None:
            return self.db.execute(
                "SELECT * FROM intakes WHERE point_id = ? AND receipt_no = ? AND duplicate = 0", (point_id, receipt_no)
            ).fetchone()
        return self.db.execute(
            "SELECT * FROM intakes WHERE point_id = ? AND seq = ? AND occurred_at = ? AND receipt_no IS NULL",
            (point_id, seq, iso(at)),
        ).fetchone()

    def seq_taken(self, point_id: str, seq: int) -> bool:
        return self.db.execute(
            "SELECT 1 FROM intakes WHERE point_id = ? AND seq = ?", (point_id, seq)
        ).fetchone() is not None

    def add_intake(
        self, *, point_id: str, seq: int, at: datetime, receipt_no: str | None, data: str | None,
        issue_id: str, issue: Issue | None, now: datetime,
        related: Mapping[tuple[str, str], BaseModel] = MappingProxyType({}), events: Iterable[TaskEvent] = (),
    ) -> None:
        """受付と Issue を一緒に書き、欠番から外す。`issue` が無ければ、既にある受付の重複として書く。

        `related`（種類と ID ごとの記録）と `events` は、受付から作った作業の一式。同じトランザクションで書く。
        """
        records = {("issue", issue_id): issue, **related} if issue is not None else {}
        bodies = {key: record.model_dump_json() for key, record in records.items()}
        with self.db:
            self.db.execute(
                "INSERT INTO intakes (point_id, seq, occurred_at, receipt_no, data, issue_id, duplicate, taken_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (point_id, seq, iso(at), receipt_no, data, issue_id, int(issue is None), iso(now)),
            )
            self.db.executemany(
                "INSERT INTO records (kind, id, body) VALUES (?, ?, ?)", [(*key, body) for key, body in bodies.items()],
            )
            self._insert_events(events)
            gap = self.db.execute(
                "SELECT * FROM intake_gaps WHERE point_id = ? AND seq_from <= ? AND seq_to >= ?", (point_id, seq, seq)
            ).fetchone()
            if gap is not None:
                self.db.execute("DELETE FROM intake_gaps WHERE id = ?", (gap["id"],))
                rest = [(gap["seq_from"], seq - 1), (seq + 1, gap["seq_to"])]
                self.db.executemany(
                    "INSERT INTO intake_gaps (point_id, seq_from, seq_to, found_at, attempts, next_try_at, abandoned)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [
                        (point_id, lo, hi, gap["found_at"], gap["attempts"], gap["next_try_at"], gap["abandoned"])
                        for lo, hi in rest if lo <= hi
                    ],
                )
        self._saved.update(bodies)

    def due_gaps(self, now: datetime) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT * FROM intake_gaps WHERE abandoned = 0 AND next_try_at <= ? ORDER BY next_try_at", (iso(now),)
        ).fetchall()

    def gap_neighbours(self, gap: sqlite3.Row) -> tuple[datetime | None, datetime]:
        """欠番の直前と直後の受付の時刻。直前が無ければ None、直後が無ければ見えている最新の時刻。"""
        before = self.db.execute(
            "SELECT occurred_at FROM intakes WHERE point_id = ? AND seq < ? ORDER BY seq DESC LIMIT 1",
            (gap["point_id"], gap["seq_from"]),
        ).fetchone()
        after = self.db.execute(
            "SELECT occurred_at FROM intakes WHERE point_id = ? AND seq > ? ORDER BY seq LIMIT 1",
            (gap["point_id"], gap["seq_to"]),
        ).fetchone() or self.db.execute(
            "SELECT head_at FROM intake_points WHERE point_id = ?", (gap["point_id"],)
        ).fetchone()
        return (datetime.fromisoformat(before[0]) if before else None), datetime.fromisoformat(after[0])

    def reschedule_gaps(self, point_id: str, lo: int, hi: int, next_try_at: datetime) -> None:
        """lo〜hi のうち、まだ埋まっていない欠番を、後でもう一度取り直す。"""
        with self.db:
            self.db.execute(
                "UPDATE intake_gaps SET attempts = attempts + 1, next_try_at = ?"
                " WHERE point_id = ? AND seq_from >= ? AND seq_to <= ? AND abandoned = 0",
                (iso(next_try_at), point_id, lo, hi),
            )

    def abandon_gaps(self, found_before: datetime) -> list[sqlite3.Row]:
        """長く見つからない欠番をあきらめ、あきらめたものを返す。"""
        with self.db:
            return self.db.execute(
                "UPDATE intake_gaps SET abandoned = 1 WHERE abandoned = 0 AND found_at < ?"
                " RETURNING point_id, seq_from, seq_to, found_at",
                (iso(found_before),),
            ).fetchall()

    def intake_status(self, point_id: str) -> dict[str, Any]:
        head = self.db.execute("SELECT * FROM intake_points WHERE point_id = ?", (point_id,)).fetchone()
        gaps = self.db.execute(
            "SELECT seq_from, seq_to, found_at, attempts, abandoned FROM intake_gaps"
            " WHERE point_id = ? ORDER BY seq_from",
            (point_id,),
        ).fetchall()
        return {
            "last_seq": head["head_seq"] if head else None,
            "last_at": head["head_at"] if head else None,
            "missing": [{**dict(g), "abandoned": bool(g["abandoned"])} for g in gaps],
        }
