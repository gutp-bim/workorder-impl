"""IF-BSSP-035 — 実施記録の書き出し。

SQLite のファイルは動いているプロセスだけが開けるので、このプロセスの中で書く。
"""
from __future__ import annotations

import hashlib
import logging
import os
import shutil
import uuid
from collections import defaultdict
from contextlib import suppress
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path

from fastapi import APIRouter, HTTPException

from .. import state
from ..domain.task_event import TaskEvent, TaskEventKind
from ..domain.work_record import (
    ExportMeta,
    ExportRequest,
    ExportResult,
    Period,
    WorkRecord,
    summarize,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/work-records", tags=["work-records"])

RECORDS_FILE = "work-records.jsonl"
META_FILE = "work-records.meta.json"


def _settings() -> tuple[Path, bool]:
    """置き場所と synthetic。既定値は持たず、決まっていなければ 409。"""
    synthetic = os.getenv("WO_SYNTHETIC", "")
    if synthetic not in ("true", "false"):
        raise HTTPException(409, detail="WO_SYNTHETIC must be set to 'true' or 'false'")
    root = Path(os.getenv("WO_EXPORT_DIR", ""))
    # まだ無いディレクトリは作る。途中にファイルがあれば作れない
    if not root.is_absolute() or not next(p for p in (root, *root.parents) if p.exists()).is_dir():
        raise HTTPException(409, detail="WO_EXPORT_DIR must be set to an absolute path of a directory")
    return root, synthetic == "true"


def _collect(period: Period, building_ids: list[str], synthetic: bool) -> tuple[list[WorkRecord], int]:
    """期間内に発生した作業の行と、ビルが分からず出せなかった作業の件数。"""
    events: dict[str, list[TaskEvent]] = defaultdict(list)
    saved = state.store.read_events() if state.store else []
    for event in (*saved, *state.task_events):
        events[event.task_id].append(event)

    records, unknown = [], 0
    for task_id, history in events.items():
        if not any(e.kind == TaskEventKind.CREATED and e.occurred_at in period for e in history):
            continue
        task = state.service_tasks[task_id]
        if not task.building_id:
            unknown += 1
        elif task.building_id in building_ids:
            records.append(summarize(task, history, synthetic))
    return sorted(records, key=lambda r: (r.created_at, r.record_id)), unknown


def _write_file(path: Path, data: bytes) -> None:
    with path.open("xb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())


def _write(root: Path, name: str, records: bytes, meta: bytes) -> None:
    """新しいディレクトリに書く。meta は最後に置き、失敗したら、このディレクトリごと消す。"""
    root.mkdir(parents=True, exist_ok=True)
    target = root / name
    target.mkdir()
    try:
        _write_file(target / RECORDS_FILE, records)
        # 書きかけの meta が見えないように、別の名前で書き終えてから置く
        _write_file(target / f".{META_FILE}.tmp", meta)
        os.replace(target / f".{META_FILE}.tmp", target / META_FILE)
    except BaseException:
        with suppress(OSError):
            (target / META_FILE).unlink(missing_ok=True)
        shutil.rmtree(target, ignore_errors=True)
        raise


@router.post("/exports", status_code=201, responses={
    409: {"description": "WO_SYNTHETIC か WO_EXPORT_DIR が未設定か不正（何も書かない）"},
    500: {"description": "書き込みに失敗した（meta は残らない）"},
})
async def export_work_records(body: ExportRequest) -> ExportResult:
    """期間内に発生した作業を、1 作業 1 行で書き出す。"""
    root, synthetic = _settings()
    source_version = os.getenv("WO_VERSION", "").strip() or version("workorder")
    if state.store:
        state.store.flush()  # 保存できないなら書き出す前に失敗させ、保存した記録と食い違う書き出しを残さない
    records, unknown = _collect(body.period, body.building_ids, synthetic)

    data = "".join(f"{r.model_dump_json()}\n" for r in records).encode()
    now = datetime.now(timezone.utc)
    meta = ExportMeta(
        synthetic=synthetic, building_ids=body.building_ids, period=body.period, exported_at=now,
        record_count=len(records), records_sha256=hashlib.sha256(data).hexdigest(), source_version=source_version,
    )
    name = f"{now:%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:8]}"
    try:
        _write(root, name, data, f"{meta.model_dump_json(by_alias=True, indent=2)}\n".encode())
    except OSError as exc:
        logger.exception("work records: writing %s failed", name)
        raise HTTPException(500, detail="Writing the export failed") from exc
    logger.info("work records exported: %s (%d records, %d without a building)", name, len(records), unknown)
    return ExportResult(
        directory=name, record_count=meta.record_count, records_sha256=meta.records_sha256,
        unknown_building_count=unknown,
    )
