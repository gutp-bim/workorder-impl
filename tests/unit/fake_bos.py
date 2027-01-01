"""本物の HTTP で動く、Building OS のフェイク。REST（構成・テレメトリ）と gRPC-web の WatchLatest を持つ。"""
from __future__ import annotations

import asyncio
import json
import socket
import struct
import threading
from datetime import datetime, timedelta

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from workorder import state
from workorder.bos.telemetry_notification_pb2 import LatestValueEvent, WatchLatestRequest

_STORES = ("iot_events", "reports", "pending_reports", "schedules", "issues", "tickets", "estimates",
           "work_orders", "service_tasks", "bookings", "payments", "notifications", "inquiry_reports",
           "issue_comments",
           "external_requests", "task_events", "workers", "assignments", "work_reports",
           "building_settings", "auto_decisions", "new_decisions")


def forget() -> None:
    """プロセスの再起動と同じように、メモリ上の記録を空にする。"""
    for name in _STORES:
        getattr(state, name).clear()
    state.topology = state.TopologyRegistry()
    state.auto = state.AutoConfig()
    state.auto_due = False
    state.store = state.intake = state.auth = state.portal = state.reporter = None


BUILDING = {"dtId": "urn:b1", "id": "B1", "name": "本館"}
FLOORS = {
    "urn:b1": [{"dtId": "urn:b1f1", "id": "F1", "name": "1階"}],
    "urn:b2": [{"dtId": "urn:b2f1", "id": "F1", "name": "1階"}],
}
SPACES = {
    "urn:b1f1": [{"dtId": "urn:b1r1", "id": "R101", "name": "会議室A"}],
    "urn:b2f1": [{"dtId": "urn:b2r1", "id": "R201", "name": "別館の部屋"}],
}


def _node(dt_id: str = "", id_: str = "", name: str = "") -> dict:
    return {"dtId": dt_id, "id": id_, "name": name}


def _detail(id_: str, building: dict | None, floor: dict | None, space: dict | None) -> dict:
    return {"point": _node(f"urn:{id_}", id_, "温度"), "building": building, "floor": floor, "space": space,
            "device": _node("urn:d1", "D1", "センサー")}


# 計測点の詳細。つながっていない階層を、本物は空の文字か null で返す
POINTS = {
    "T101": _detail("T101", BUILDING, FLOORS["urn:b1"][0], SPACES["urn:b1f1"][0]),
    "T-FLOOR": _detail("T-FLOOR", BUILDING, FLOORS["urn:b1"][0], _node()),
    "T-NOWHERE": _detail("T-NOWHERE", BUILDING, _node(), None),
    "T-NO-BUILDING": _detail("T-NO-BUILDING", None, None, None),
    "T201": _detail("T201", _node("urn:b2", "B2", "別館"), FLOORS["urn:b2"][0], SPACES["urn:b2f1"][0]),
}


def _frame(flag: int, payload: bytes) -> bytes:
    return struct.pack(">BI", flag, len(payload)) + payload


class FakeBos:
    def __init__(self) -> None:
        self.rows: list[dict] = []
        self.valid_tokens = {"t1"}
        self.next_token = "t1"
        self.token_requests = 0
        self.watch_requests: list[list[str]] = []
        self.watch_status: int | None = None  # 0 以外なら、購読をこの grpc-status で断る
        self.close_streams = 0
        self.fail_queries = False
        self.point_status: int | None = None  # 計測点の詳細を、この HTTP の状態で断る
        self.point_requests: list[str] = []
        self.hide_from_range: set[int] = set()
        self.partial_from: datetime | None = None
        self.range_queries: list[tuple[datetime, datetime]] = []
        self.app = self._build()
        self._server: uvicorn.Server | None = None

    def put(self, point_id: str, seq: float, at: datetime, receipt: str | None = None, **over) -> None:
        data = {
            "schema": "inquiry-intake/1", "receiptNo": receipt or f"{seq:06d}", "category": "hvac",
            "severity": "2", "locationId": "R101", "status": "received", **over,
        }
        self.rows.append({"pointId": point_id, "value": seq, "at": at, "data": json.dumps(data)})

    def latest(self, point_id: str) -> dict | None:
        """最新値の置き場は、時刻がいちばん新しい値だけを持つ。"""
        rows = [r for r in self.rows if r["pointId"] == point_id]
        return max(rows, key=lambda r: r["at"]) if rows else None

    @staticmethod
    def _wire(row: dict) -> dict:
        return {"pointId": row["pointId"], "value": row["value"], "data": row["data"],
                "datetime": row["at"].strftime("%Y-%m-%dT%H:%M:%S.%f") + "0Z"}

    def _build(self) -> FastAPI:
        app = FastAPI()

        @app.middleware("http")
        async def auth(request: Request, call_next):
            token = request.headers.get("authorization", "").removeprefix("Bearer ")
            if request.url.path != "/token" and token not in self.valid_tokens:
                return JSONResponse({}, 401)
            return await call_next(request)

        @app.post("/token")
        async def token():
            self.token_requests += 1
            return {"access_token": self.next_token, "expires_in": 300}

        @app.get("/api/v1/buildings")
        async def buildings():
            return [BUILDING, {"dtId": "urn:b2", "id": "B2", "name": "別館"}]

        @app.get("/api/v1/floors")
        async def floors(buildingDtId: str):
            return FLOORS[buildingDtId]

        @app.get("/api/v1/spaces")
        async def spaces(floorDtId: str | None = None):
            return SPACES[floorDtId] if floorDtId else Response(status_code=403)

        @app.get("/api/v1/device-details")
        async def devices(buildingDtId: str):
            return []

        @app.get("/api/v1/point-details")
        async def point_list():
            return [POINTS["T101"]]

        @app.get("/api/v1/point-details/{point_id}")
        async def point(point_id: str):
            self.point_requests.append(point_id)
            if self.point_status:
                return Response(status_code=self.point_status)
            # 無い点は、読めない点と同じ 403 になる（admin でないとき）
            return POINTS.get(point_id) or Response(status_code=403)

        @app.get("/api/v1/telemetries/query")
        async def query(pointId: str, latest: bool = False, start: datetime | None = None, end: datetime | None = None):
            if self.fail_queries:
                return Response(status_code=500)
            if latest:
                row = self.latest(pointId)
                return [self._wire(row)] if row else []
            self.range_queries.append((start, end))
            headers = {}
            if self.partial_from and start < self.partial_from < end:
                start = self.partial_from
                headers = {"X-Partial-Result": "true", "X-Covered-From": start.strftime("%Y-%m-%dT%H:%M:%S.%f") + "0Z"}
            rows = [r for r in self.rows if r["pointId"] == pointId and start <= r["at"] <= end
                    and r["value"] not in self.hide_from_range]
            return JSONResponse([self._wire(r) for r in rows], headers=headers)

        @app.post("/telemetrynotification.TelemetryNotificationService/WatchLatest")
        async def watch(request: Request):
            body = await request.body()
            points = list(WatchLatestRequest.FromString(body[5:]).point_ids)
            self.watch_requests.append(points)
            media = "application/grpc-web+proto"
            if self.watch_status:
                headers = {"grpc-status": str(self.watch_status), "grpc-message": "Not%20allowed"}
                return Response(headers=headers, media_type=media)
            opened = self.close_streams

            async def stream():
                sent: dict[str, dict] = {}
                snapshot = True
                while self.close_streams == opened:
                    for p in points:
                        row = self.latest(p)
                        if row and sent.get(p) is not row:
                            sent[p] = row
                            wire = self._wire(row)
                            event = LatestValueEvent(
                                point_id=p, number_value=row["value"], datetime=wire["datetime"], snapshot=snapshot)
                            data = _frame(0, event.SerializeToString())
                            yield data[:3]  # 枠の途中で切れて届くことがある
                            yield data[3:]
                    snapshot = False
                    await asyncio.sleep(0.01)
                yield _frame(0x80, b"grpc-status: 0\r\n")

            return StreamingResponse(stream(), media_type=media)

        return app

    def start(self) -> str:
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self._server = uvicorn.Server(uvicorn.Config(self.app, log_level="error", timeout_graceful_shutdown=1))
        self._thread = threading.Thread(target=self._server.run, kwargs={"sockets": [sock]}, daemon=True)
        self._thread.start()
        return f"http://127.0.0.1:{sock.getsockname()[1]}"

    def stop(self) -> None:
        self.close_streams += 1
        self._server.should_exit = self._server.force_exit = True
        self._thread.join(5)


def minutes(n: float) -> timedelta:
    return timedelta(minutes=n)
