"""workorder — ワークオーダー管理 （業務の API・BOS との連携・運用ダッシュボード）"""
from __future__ import annotations

import asyncio
import logging
import math
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import state
from .api import (
    assignments,
    auto_decisions,
    auto_reviews,
    building_settings,
    buildings,
    intake,
    issues,
    my,
    notify,
    obs,
    payments,
    schedules,
    tickets,
    work_records,
    workorders,
)
from .auth import Auth, require_token
from .auto import AutoConfig
from .dashboard import routes as dashboard
from .portal import PortalClient
from .store import Store
from .tasks import auto_assign, obs_analyzer, report, wo_scheduler
from .tasks import notify as notify_task
from .tasks.intake import IntakeService

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    state.auth = Auth.from_env()
    state.auto = AutoConfig.from_env()
    state.portal = PortalClient.from_env()
    state.reporter = report.from_env(state.portal)

    # 保存先。設定の誤りは、受付を取り込み始める前に起動の失敗で知らせる
    db_path = os.getenv("WO_DB_PATH", "")
    state.store = Store(db_path or ":memory:")
    state.store.load()
    state.intake = IntakeService.from_env(state.store)
    if state.intake and not db_path:
        raise RuntimeError("INTAKE_POINTS needs WO_DB_PATH: the intake must survive a restart")
    if state.reporter and not db_path:
        raise RuntimeError("SMTP_HOST needs WO_DB_PATH: unsent reports must survive a restart")
    if not db_path:
        logger.warning("WO_DB_PATH is not set: all records are lost on restart")

    # ビルトポロジー初回同期
    from .bos.building_os import BuildingOSClient
    try:
        async with BuildingOSClient() as c:
            await state.topology.sync_once(c)
    except Exception:
        logger.warning("Initial building sync failed — registry is empty")

    # バックグラウンドタスク起動
    async def _building_loop():
        from .bos.building_os import BuildingOSClient
        async with BuildingOSClient() as c:
            await state.topology.run_sync_loop(c)

    t_building = asyncio.create_task(_building_loop())
    t_escalation = asyncio.create_task(obs_analyzer.escalation_loop())
    t_scheduler = asyncio.create_task(wo_scheduler.cycle_loop())
    t_notify = asyncio.create_task(notify_task.delivery_loop())
    t_auto = asyncio.create_task(auto_assign.loop())
    tasks = [t_building, t_escalation, t_scheduler, t_notify, t_auto]
    if state.intake:
        tasks.append(asyncio.create_task(state.intake.run()))
    if state.reporter:
        tasks.append(asyncio.create_task(state.reporter.run()))

    yield

    for t in tasks:
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass

    state.store.flush()
    state.store.close()
    state.store = state.intake = state.auth = state.portal = state.reporter = None


app = FastAPI(title="workorder", version="0.1.0", lifespan=lifespan)

for r in (buildings.router, building_settings.router, intake.router, obs.router, issues.router, tickets.router,
          workorders.router, assignments.router, auto_decisions.router, auto_reviews.router, my.router,
          work_records.router, payments.router, schedules.router, notify.router, dashboard.router):
    app.include_router(r)

_STATIC = Path(__file__).parent / "dashboard" / "static"
app.mount("/dashboard", StaticFiles(directory=_STATIC, html=True), name="dashboard")


def _finite(value):
    """JSON に書けない数（無限大・NaN）を文字列にする。"""
    if isinstance(value, dict):
        return {k: _finite(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_finite(v) for v in value]
    return str(value) if isinstance(value, float) and not math.isfinite(value) else value


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
    """FastAPI の既定と同じ 422。既定は、入力に 1e999 などがあると応答を書けずに 500 になる。"""
    return JSONResponse({"detail": _finite(jsonable_encoder(exc.errors()))}, 422)


@app.middleware("http")
async def save_changes(request: Request, call_next):
    """変更を保存してから応答を返す。保存できなければ 500 になり、成功とは伝えない。"""
    response = await call_next(request)
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        if state.store:
            state.store.flush()
        auto_assign.run_if_due()  # 要求の変更は保存済み。方策が失敗しても、応答は変わらない
    return response


# 後に足したものほど外側で動く。認証は、保存を含むすべての処理より先に済ませる
app.middleware("http")(require_token)


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok"}


@app.get("/auth/config")
async def auth_config() -> dict:
    """画面がログインに使う設定。秘密は含まない。"""
    auth = state.auth
    if not auth or not auth.enabled:
        return {"enabled": False}
    return {"enabled": True, "issuer": auth.issuer, "client_id": auth.client_id}
