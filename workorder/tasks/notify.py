"""FUN-NOTIFY-001 — 通知の配信

操作の中では `enqueue()` で未送信の通知を記録するだけにし、背後の `delivery_loop()` が送る。通知は業務の記録と一緒に
保存されるので、送る前に止まっても次の起動で送る。送った直後に止まると、同じ通知をもう一度送ることがある。
"""
from __future__ import annotations

import asyncio
import logging
import os
import uuid
from datetime import datetime

import httpx

from .. import state
from ..domain.notification import DeliveryStatus, Notification

logger = logging.getLogger(__name__)

_KEEP_FINISHED = 1000  # 残しておく配信履歴の件数
_RETRY_SAVE_SEC = 5
_wake: asyncio.Event | None = None


async def _call_adapter(adapter: str, topic: str, payload: bytes) -> None:
    if adapter == "slack":
        url = os.getenv("SLACK_WEBHOOK_URL", "")
        if not url:
            raise RuntimeError("SLACK_WEBHOOK_URL not configured")
        async with httpx.AsyncClient() as client:
            r = await client.post(url, content=payload, headers={"Content-Type": "application/json"})
            r.raise_for_status()
    elif adapter == "webhook":
        url = os.getenv("WEBHOOK_URL", "")
        if not url:
            raise RuntimeError("WEBHOOK_URL not configured")
        async with httpx.AsyncClient() as client:
            r = await client.post(url, content=payload, headers={"Content-Type": "application/json"})
            r.raise_for_status()
    else:
        logger.info("notify[email] <- %s: %r", topic, payload[:120])


def enqueue(topic: str, payload: str) -> None:
    """通知を未送信として記録する。送るのは `delivery_loop()`。"""
    note = Notification(delivery_id=str(uuid.uuid4()), topic=topic, payload=payload)
    state.notifications[note.delivery_id] = note
    if _wake:
        _wake.set()


async def _deliver(note: Notification) -> None:
    """指数バックオフで 3 回まで試し、結果を記録する。"""
    adapter = os.getenv("NOTIFY_ADAPTER", "email")
    status = DeliveryStatus.ERROR
    attempt = 0
    for attempt in range(1, 4):
        try:
            await _call_adapter(adapter, note.topic, (note.payload or "").encode())
            status = DeliveryStatus.SUCCESS
            break
        except Exception as exc:
            logger.warning("delivery attempt %d/3 failed (%s): %s", attempt, note.topic, exc)
            if attempt < 3:
                await asyncio.sleep(2 ** (attempt - 1))
    note.adapter, note.status, note.attempt = adapter, status, attempt
    note.payload, note.timestamp = None, datetime.utcnow()


def _save() -> None:
    if state.store:
        state.store.flush()


async def deliver_pending() -> None:
    """未送信の通知を古い順に送る。きっかけになった記録を保存できるまでは送らない。"""
    while pending := [n for n in deliveries() if n.status == DeliveryStatus.PENDING]:
        _save()
        await _deliver(pending[0])
        finished = [n for n in deliveries() if n.status != DeliveryStatus.PENDING]
        for old in finished[:-_KEEP_FINISHED]:
            del state.notifications[old.delivery_id]
        _save()


async def delivery_loop() -> None:
    global _wake
    _wake = wake = asyncio.Event()
    while True:
        wake.clear()
        try:
            await deliver_pending()
        except Exception:
            logger.exception("notification delivery failed")
            await asyncio.sleep(_RETRY_SAVE_SEC)
            continue
        await wake.wait()


def deliveries() -> list[Notification]:
    return sorted(state.notifications.values(), key=lambda n: n.created_at)
