"""計画の番号（external_ref）による、作成の要求の送り直しの見分け。

最初の要求を、作ったものとは別に残して比べる。作ったものは後から変わるので、比べる相手にできない。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import HTTPException

from . import state
from .domain.external_request import ExternalRequest
from .domain.ticket import DEFAULT_PRIORITY, TicketCreate
from .domain.workorder import WorkOrderCreate

Target = Literal["ticket", "work_order"]

#: 作成の口の OpenAPI に足す応答
RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {"description": "同じ external_ref・同じ内容の送り直し。前に作ったものを返す"},
    409: {"description": "external_ref が、内容の違う要求で使われている"},
}


def _comparable(value: Any) -> Any:
    """時差の無い時刻を UTC とみなす。時差のある時刻は、同じ瞬間なら Python の比較で等しい。"""
    if isinstance(value, dict):
        return {k: _comparable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_comparable(v) for v in value]
    if isinstance(value, datetime) and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def find(target: Target, body: TicketCreate | WorkOrderCreate) -> str | None:
    """同じ要求で前に作ったものの ID。番号が無いか初めてなら None。同じ番号で内容が違えば 409。"""
    if body.external_ref is None:
        return None
    first = state.external_requests.get(f"{target}:{body.external_ref}")
    if first is None:
        return None
    before = type(body).model_validate_json(first.body)
    now = body.model_dump()
    if first.version == 1 and target == "ticket" and now["priority"] is None:
        now["priority"] = DEFAULT_PRIORITY  # 古い記録では、省いた要求と 50 の要求を区別できない
    if _comparable(before.model_dump()) != _comparable(now):
        raise HTTPException(409, detail="external_ref is already used by a different request")
    return first.target_id


def remember(target: Target, body: TicketCreate | WorkOrderCreate, target_id: str) -> None:
    if body.external_ref is not None:
        state.external_requests[f"{target}:{body.external_ref}"] = ExternalRequest(
            target_id=target_id, body=body.model_dump_json(), version=2,
        )
