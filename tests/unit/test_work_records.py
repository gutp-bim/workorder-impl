"""実施記録の書き出し（IF-BSSP-035）。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from importlib.metadata import version
from pathlib import Path

import pytest
import yaml
from test_assignments import (  # noqa: F401
    OPS,
    READY,
    SBR,
    _assign,
    _task,
    _worker,
    api,
    certs,
    db,
    me,
)
from test_auth import VIEWER, bearer, token
from test_task_events import _inquiry_issue

from workorder import state
from workorder.api import work_records
from workorder.domain.task_event import TaskEvent
from workorder.domain.work_record import summarize
from workorder.domain.workorder import ServiceTask

URL = "/work-records/exports"
JST = timezone(timedelta(hours=9))
ALWAYS = {"from": "2000-01-01T00:00:00Z", "to": "2100-01-01T00:00:00Z"}
RECORDS, META = "work-records.jsonl", "work-records.meta.json"


# ── 契約のスキーマ ────────────────────────────────────────────────────────────

_CONTRACT = Path(__file__).parent / "work_records_schema.yaml"
_SCHEMAS = yaml.safe_load(_CONTRACT.read_text("utf-8"))["components"]["schemas"]
_TYPES = {"string": str, "boolean": bool, "integer": int, "number": (int, float), "object": dict, "array": list,
          "null": type(None)}


def _is_type(value, name: str) -> bool:
    return isinstance(value, _TYPES[name]) and (name == "boolean" or not isinstance(value, bool))


def _is_time(value: str) -> bool:
    try:
        return datetime.fromisoformat(value).utcoffset() is not None
    except ValueError:
        return False


def conforms(value, schema: dict) -> bool:
    """契約が使う範囲の JSON Schema。知らない語があれば KeyError で落ちる。"""
    is_str, is_obj, is_list = (isinstance(value, t) for t in (str, dict, list))
    is_num = _is_type(value, "number")
    checks = {
        "$ref": lambda v: conforms(value, _SCHEMAS[v.rsplit("/", 1)[1]]),
        "type": lambda v: any(_is_type(value, t) for t in ([v] if isinstance(v, str) else v)),
        "const": lambda v: value == v,
        "enum": lambda v: value in v,
        "format": lambda v: not is_str or {"date-time": _is_time}[v](value),
        "pattern": lambda v: not is_str or bool(re.search(v, value)),
        "minLength": lambda v: not is_str or len(value) >= v,
        "minimum": lambda v: not is_num or value >= v,
        "minItems": lambda v: not is_list or len(value) >= v,
        "uniqueItems": lambda v: not is_list or len(set(value)) == len(value),
        "items": lambda v: not is_list or all(conforms(x, v) for x in value),
        "required": lambda v: not is_obj or set(v) <= set(value),
        "properties": lambda v: not is_obj or all(conforms(value[k], s) for k, s in v.items() if k in value),
        "additionalProperties": lambda v: v or not is_obj or set(value) <= set(schema["properties"]),
        "oneOf": lambda v: sum(conforms(value, s) for s in v) == 1,
        "allOf": lambda v: all(conforms(value, s) for s in v),
        "if": lambda v: conforms(value, schema.get("then" if conforms(value, v) else "else", {})),
        "then": lambda v: True,
        "else": lambda v: True,
    }
    return all(checks[k](v) for k, v in schema.items())


def _check(name: str, value: dict) -> dict:
    assert conforms(value, _SCHEMAS[name]), value
    return value


# ── 1 作業 1 行へのまとめ方 ────────────────────────────────────────────────────

def _at(clock: str | None) -> datetime | None:
    return datetime.fromisoformat(f"2026-12-24T{clock}:00+09:00") if clock else None


def _line(*steps: tuple, **task) -> dict:
    """(時刻, 種類, 理由か担い手) の並びを 1 行にする。担い手は (種類, ...) で、先頭が代表。"""
    events = [TaskEvent(kind="task.created", task_id="tk", occurred_at=_at("09:58"),
                        body={"origin": "manual", "demand_ref": None, "due_at": None})]
    for clock, kind, *detail in steps:
        body = {"reason": detail[0] if detail else None}
        if kind == "assigned":
            workers = [{"worker_id": f"w{i}", "kind": k} for i, k in enumerate(detail[0] if detail else ("human",))]
            body = {"headcount": len(workers), "lead_worker_id": "w0", "workers": workers}
        events.append(TaskEvent(kind=f"task.{kind}", task_id="tk", occurred_at=_at(clock), body=body))
    task = ServiceTask(**{**READY, "task_id": "tk", "work_order_id": "w", **task})
    return _check("WorkRecord", json.loads(summarize(task, events, True).model_dump_json()))


def _brief(line: dict) -> tuple:
    return line["outcome"], line["work_minutes"], line["failure_reason"]


def _same(value: str | None, clock: str | None) -> bool:
    return (datetime.fromisoformat(value) if value else None) == _at(clock)


def _breaks(line: dict) -> list[tuple]:
    def clock(value: str | None) -> str | None:
        return datetime.fromisoformat(value).astimezone(JST).strftime("%H:%M") if value else None
    return [(i["reason"], clock(i["started_at"]), clock(i["ended_at"])) for i in line["interruptions"]]


def test_work_with_an_interruption():
    line = _line(("10:05", "assigned"), ("10:12", "started"), ("10:30", "interrupted", "waiting_parts"),
                 ("11:00", "resumed"), ("11:20", "completed"))
    assert _brief(line) == ("completed", 38, None)
    assert _breaks(line) == [("waiting_parts", "10:30", "11:00")]
    assert line["performer"] == {"kind": "human", "headcount": 1} and line["reassigned"] == 0
    for name, clock in (("created_at", "09:58"), ("assigned_at", "10:05"), ("started_at", "10:12"),
                        ("ended_at", "11:20")):
        assert _same(line[name], clock)


def test_unassigned_work_is_open():
    line = _line(work_type=None)
    assert _brief(line) == ("open", None, None)
    assert [line[k] for k in ("work_type", "performer", "assigned_at", "started_at", "ended_at")] == [None] * 5
    assert (line["reassigned"], line["interruptions"]) == (0, [])


@pytest.mark.parametrize(("steps", "brief"), [
    ([("10:00", "assigned")], ("open", None, None)),
    ([("10:00", "assigned"), ("10:10", "started")], ("open", None, None)),
    ([("10:00", "assigned"), ("10:10", "failed", "no_access")], ("failed", None, "no_access")),
    ([("10:00", "assigned"), ("10:10", "started"), ("10:25", "failed", "cannot_repair")],
     ("failed", 15, "cannot_repair")),
    ([("10:00", "assigned"), ("10:10", "failed", "no_access"), ("10:20", "assigned")], ("open", None, None)),
    ([("10:00", "assigned"), ("10:10", "failed", "no_access"), ("10:20", "assigned"), ("10:30", "withdrawn")],
     ("open", None, None)),
])
def test_outcome(steps, brief):
    line = _line(*steps)
    assert _brief(line) == brief
    assert _same(line["ended_at"], steps[-1][0] if brief[0] == "failed" else None)


@pytest.mark.parametrize(("steps", "started", "breaks"), [
    ([], None, []),
    ([("10:00", "assigned"), ("10:10", "failed", "no_access")], None, []),
    ([("10:00", "assigned"), ("10:10", "started"), ("10:20", "withdrawn")], "10:10", []),
    ([("10:00", "assigned"), ("10:10", "started"), ("10:20", "interrupted", "other"), ("10:30", "withdrawn")],
     "10:10", [("other", "10:20", "12:00")]),
])
def test_work_closed_by_the_operator(steps, started, breaks):
    line = _line(*steps, ("12:00", "closed"))
    assert _brief(line) == ("closed", None, None)
    assert _same(line["ended_at"], "12:00") and _same(line["started_at"], started)
    assert (line["performer"] is not None) is (line["assigned_at"] is not None) is bool(steps)
    assert _breaks(line) == breaks


def test_reassigned_work():
    line = _line(
        ("10:00", "assigned", ("human", "human")), ("10:10", "started"), ("10:20", "withdrawn"),
        ("10:30", "assigned"), ("10:40", "started"), ("10:45", "failed", "other"),
        ("10:50", "assigned", ("robot", "human", "human")), ("11:00", "started"), ("11:07", "completed"))
    assert _brief(line) == ("completed", 10 + 5 + 7, None)  # 人数は掛けない
    assert _same(line["assigned_at"], "10:00") and _same(line["started_at"], "10:10")
    assert (line["performer"], line["reassigned"]) == ({"kind": "robot", "headcount": 3}, 2)  # 種類は代表のもの


def test_interruption_ends_when_the_next_worker_starts():
    first = [("10:00", "assigned"), ("10:10", "started"), ("10:20", "interrupted", "end_of_work_hours")]
    handover = [*first, ("10:30", "withdrawn"), ("10:40", "assigned")]
    for steps in (first, handover):  # 取り下げと割り当て直しでは終わらない
        assert _breaks(_line(*steps)) == [("end_of_work_hours", "10:20", None)]
    line = _line(*handover, ("11:00", "started"), ("11:05", "completed"))
    assert _breaks(line) == [("end_of_work_hours", "10:20", "11:00")]
    assert _brief(line) == ("completed", 15, None)
    line = _line(*handover, ("11:00", "failed", "no_access"))
    assert _breaks(line) == [("end_of_work_hours", "10:20", "11:00")]
    assert _brief(line) == ("failed", 10, "no_access")


def test_clock_skew_and_fractions():
    # 端末の時計が進んでいて、開始より前に取り下げたことになる区間は 0 分
    skewed = [("10:00", "assigned"), ("10:05", "started"), ("10:03", "withdrawn"), ("10:10", "assigned")]
    assert _line(*skewed, ("10:20", "started"), ("10:30", "completed"))["work_minutes"] == 10
    task = ServiceTask(**READY, task_id="tk", work_order_id="w")
    start = _at("10:00")
    worker = {"headcount": 1, "lead_worker_id": "a", "workers": [{"worker_id": "a", "kind": "human"}]}
    steps = [("created", 0, {"origin": "manual", "demand_ref": None, "due_at": None}), ("assigned", 0, worker),
             ("started", 0, {}), ("completed", 90, {})]
    events = [TaskEvent(kind=f"task.{kind}", task_id="tk", occurred_at=start + timedelta(seconds=sec), body=body)
              for kind, sec, body in steps]
    assert summarize(task, events, False).work_minutes == 1.5


# ── 書き出し ──────────────────────────────────────────────────────────────────

@pytest.fixture
def out(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "data" / "exports"
    monkeypatch.setenv("WO_EXPORT_DIR", str(root))
    monkeypatch.setenv("WO_SYNTHETIC", "true")
    return root


async def _export(api, *buildings: str, headers=OPS, **period):  # noqa: F811
    body = {"period": {**ALWAYS, **period}, "building_ids": buildings or ["B1"]}
    return await api.post(URL, json=body, headers=headers)


async def _read(api, out: Path, *buildings: str, **period) -> tuple[list[dict], dict, dict]:  # noqa: F811
    """書き出して、行・meta・応答を返す。契約とファイルの決まりも確かめる。"""
    resp = await _export(api, *buildings, **period)
    assert resp.status_code == 201, resp.text
    result = resp.json()
    target = out / result["directory"]
    assert {p.name for p in target.iterdir()} == {RECORDS, META}
    data = (target / RECORDS).read_bytes()
    assert data == b"" or data.endswith(b"\n")
    assert b"\r" not in data
    lines = [_check("WorkRecord", json.loads(x)) for x in data.decode("utf-8").split("\n")[:-1]]
    meta = _check("ExportMeta", json.loads((target / META).read_text("utf-8")))
    assert meta["record_count"] == result["record_count"] == len(lines)
    assert meta["records_sha256"] == result["records_sha256"] == hashlib.sha256(data).hexdigest()
    assert {x["synthetic"] for x in lines} <= {meta["synthetic"]}
    return lines, meta, result


async def _report(api, assignment: str, kind: str, sub: str = "a", **over) -> None:  # noqa: F811
    now = datetime.now(timezone.utc).isoformat()
    body = {"report_id": str(uuid.uuid4()), "kind": kind, "occurred_at": now, **over}
    assert (await api.post(f"/my/assignments/{assignment}/reports", json=body, headers=me(sub))).status_code == 201


def _put(id_: str, at: str, building: str | None = "B1") -> None:
    """発生の時刻を決めた作業。"""
    state.service_tasks[id_] = ServiceTask(title="t", task_id=id_, work_order_id="w", building_id=building)
    state.task_events.append(TaskEvent(kind="task.created", task_id=id_, occurred_at=datetime.fromisoformat(at),
                                       body={"origin": "manual", "demand_ref": None, "due_at": None}))


async def test_export_of_real_operations_survives_a_restart(api, db, out):  # noqa: F811
    secret = "山田太郎 090-1234-5678"
    _inquiry_issue()
    ticket = (await api.post("/tickets", headers=OPS, json={
        "title": f"{secret} 000042", "due_at": "2027-01-01T09:00:00+09:00", "addresses_issue_ids": ["i1"],
    })).json()["ticket_id"]
    a, b = await _worker(api, "a"), await _worker(api, "b", "robot")
    place = {"performed_at": f"{SBR}R1", "performed_on": "urn:d1"}
    done, failed, closed, untouched = [
        await _task(api, ticket, title=secret, description=secret, **place) for _ in range(4)]
    for task in (done, failed, closed):
        id_ = (await _assign(api, task, a, b)).json()["assignment_id"]
        if task != closed:
            await _report(api, id_, "started")
            await _report(api, id_, *(["completed"] if task == done else ["failed"]),
                          **({} if task == done else {"reason": "no_access"}))
        else:
            await api.patch(f"/assignments/{id_}/withdraw", headers=OPS)
            wo = state.service_tasks[task].work_order_id
            assert (await api.patch(f"/work-orders/{wo}/tasks/{task}/complete", headers=OPS)).status_code == 200
    lines, meta, result = await _read(api, out)
    assert {x["record_id"]: x["outcome"] for x in lines} == {
        done: "completed", failed: "failed", closed: "closed", untouched: "open"}
    for line in lines:
        assert (line["origin"], line["space_iri"], line["equipment_iri"]) == ("inquiry", f"{SBR}R1", None)
        assert datetime.fromisoformat(line["due_at"]) == datetime(2027, 1, 1, tzinfo=timezone.utc)
    text = (out / result["directory"] / RECORDS).read_text("utf-8")
    assert not [s for s in (a, b, ticket, "山田", "090-1234", "000042") if s in text]

    db()
    again, meta2, _ = await _read(api, out)
    assert again == lines
    assert {**meta, "exported_at": None} == {**meta2, "exported_at": None}


async def test_period_buildings_and_order(api, out):  # noqa: F811
    _put("z", "2026-12-01T00:00:00+00:00")
    _put("b", "2026-12-02T00:00:00+00:00")
    _put("a", "2026-12-02T00:00:00+00:00")
    _put("early", "2026-11-30T23:59:59.999999+00:00")
    _put("end", "2026-12-03T00:00:00+00:00")
    _put("other", "2026-12-02T00:00:00+00:00", "B2")
    _put("unknown", "2026-12-02T00:00:00+00:00", None)
    _put("unknown-early", "2026-11-01T00:00:00+00:00", None)
    period = {"from": "2026-12-01T09:00:00+09:00", "to": "2026-12-03T00:00:00Z"}
    lines, meta, result = await _read(api, out, **period)
    assert [x["record_id"] for x in lines] == ["z", "a", "b"]
    assert result["unknown_building_count"] == 1
    assert meta["building_ids"] == ["B1"]
    assert {k: datetime.fromisoformat(v) for k, v in meta["period"].items()} == {
        k: datetime.fromisoformat(v) for k, v in period.items()}
    lines, meta, _ = await _read(api, out, "B2", "B9", **period)
    assert [x["record_id"] for x in lines] == ["other"]
    assert meta["building_ids"] == ["B2", "B9"]


async def test_unsaved_events_are_included_without_a_database(api, out):  # noqa: F811
    _put("new", "2026-12-01T00:00:00+00:00")
    store, state.store = state.store, None
    lines, _, _ = await _read(api, out)
    state.store = store
    assert [x["record_id"] for x in lines] == ["new"]


async def test_empty_export_and_new_directory_each_time(api, out):  # noqa: F811
    first = await _read(api, out)
    second = await _read(api, out)
    assert first[0] == second[0] == []
    assert first[2]["directory"] != second[2]["directory"]
    assert len(list(out.iterdir())) == 2


@pytest.mark.parametrize("name", ["true", "false"])
async def test_synthetic_and_version(api, out, monkeypatch, name):  # noqa: F811
    monkeypatch.setenv("WO_SYNTHETIC", name)
    _put("x", "2026-12-01T00:00:00+00:00")
    [line], meta, _ = await _read(api, out)
    assert line["synthetic"] is meta["synthetic"] is (name == "true")
    assert meta["source_version"] == version("workorder")
    monkeypatch.setenv("WO_VERSION", "abc123")
    assert (await _read(api, out))[1]["source_version"] == "abc123"


@pytest.mark.parametrize(("name", "value"), [
    *[("WO_SYNTHETIC", v) for v in (None, "", "True", "1", "yes", " true")],
    *[("WO_EXPORT_DIR", v) for v in (None, "", " ", "exports", "FILE", "FILE/below")],
])
async def test_missing_or_bad_setting_is_409(api, out, monkeypatch, tmp_path, name, value):  # noqa: F811
    (tmp_path / "file").write_text("x")
    monkeypatch.chdir(tmp_path)
    if value is None:
        monkeypatch.delenv(name)
    else:
        monkeypatch.setenv(name, value.replace("FILE", str(tmp_path / "file")))
    before = sorted(tmp_path.rglob("*"))
    resp = await _export(api)
    assert resp.status_code == 409 and name in resp.json()["detail"]
    assert sorted(tmp_path.rglob("*")) == before


@pytest.mark.parametrize("body", [
    {}, {"period": ALWAYS}, {"building_ids": ["B1"]},
    *[{"period": ALWAYS, "building_ids": b} for b in ([], [""], [" "], ["B1", "B1"], ["B1", " B1"], "B1", [1])],
    *[{"period": {**ALWAYS, **p}, "building_ids": ["B1"]} for p in (
        {"from": ALWAYS["to"]}, {"from": "2100-01-01T09:00:00+09:00"}, {"to": "1999-01-01T00:00:00Z"},
        {"from": "2026-01-01T00:00:00"}, {"to": "2026-01-01"}, {"to": None})],
    {"period": ALWAYS, "building_ids": ["B1"], "directory": "/tmp/x"},
])
async def test_malformed_request_is_422(api, out, body):  # noqa: F811
    assert (await api.post(URL, json=body, headers=OPS)).status_code == 422
    assert not out.exists()


@pytest.mark.parametrize("broken", ["records", "meta", "replace"])
async def test_failed_write_leaves_no_meta(api, out, monkeypatch, broken):  # noqa: F811
    _put("x", "2026-12-01T00:00:00+00:00")
    _, _, result = await _read(api, out)
    before = {p: p.read_bytes() for p in (out / result["directory"]).iterdir()}
    write = work_records._write_file

    def fail(*_):
        raise OSError("disk full")

    def partial(path: Path, data: bytes) -> None:
        if (META in path.name) is (broken == "meta"):
            path.write_bytes(data[:5])
            fail()
        write(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail) if broken == "replace" else patch.setattr(
            work_records, "_write_file", partial)
        assert (await _export(api)).status_code == 500
    assert [p.name for p in out.iterdir()] == [result["directory"]]
    assert {p: p.read_bytes() for p in (out / result["directory"]).iterdir()} == before
    assert (await _export(api)).status_code == 201


async def test_nothing_is_written_when_the_records_cannot_be_saved(api, out):  # noqa: F811
    _put("x", "2026-12-01T00:00:00+00:00")
    state.store.db.execute("CREATE TEMP TRIGGER broken BEFORE INSERT ON main.task_events"
                           " BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    assert (await _export(api)).status_code == 500
    assert not out.exists()
    state.store.db.execute("DROP TRIGGER broken")
    assert len((await _read(api, out))[0]) == 1


async def test_only_operators_can_export(api, out):  # noqa: F811
    await _worker(api, "a")
    for headers, status in ((bearer(token(VIEWER)), 403), (me("a"), 403), ({}, 401)):
        assert (await _export(api, headers=headers)).status_code == status
    assert not out.exists()
