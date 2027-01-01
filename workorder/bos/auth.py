"""Building OS への認証。client credentials（Keycloak）のトークンを取り、期限の前に取り直す。

設定（環境変数）:
  BUILDING_OS_TOKEN_URL / BUILDING_OS_CLIENT_ID / BUILDING_OS_CLIENT_SECRET … 3 つそろえて指定する
  BUILDING_OS_TOKEN … 上が無いときに使う固定のトークン（手元の確認用。期限が来たら使えない）
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import AsyncGenerator

import httpx

_REFRESH_MARGIN_SEC = 30.0


class BuildingOSAuth(httpx.Auth):
    """要求にトークンを付ける。401 が返ったら 1 回だけ取り直して送り直す。"""

    def __init__(
        self,
        token_url: str = "",
        client_id: str = "",
        client_secret: str = "",
        static_token: str = "",
    ) -> None:
        given = [bool(v) for v in (token_url, client_id, client_secret)]
        if any(given) and not all(given):
            raise ValueError(
                "BUILDING_OS_TOKEN_URL, BUILDING_OS_CLIENT_ID, BUILDING_OS_CLIENT_SECRET must be set together"
            )
        self._token_url = token_url
        self._client_id = client_id
        self._client_secret = client_secret
        self._token = static_token
        self._expires_at = 0.0
        self._lock = asyncio.Lock()

    @classmethod
    def from_env(cls) -> BuildingOSAuth:
        return cls(
            token_url=os.getenv("BUILDING_OS_TOKEN_URL", ""),
            client_id=os.getenv("BUILDING_OS_CLIENT_ID", ""),
            client_secret=os.getenv("BUILDING_OS_CLIENT_SECRET", ""),
            static_token=os.getenv("BUILDING_OS_TOKEN", ""),
        )

    async def _get_token(self, rejected: str | None = None) -> str:
        """今のトークン。`rejected` は 401 になったトークンで、まだそれを持っていれば取り直す。"""
        if not self._token_url:
            return self._token
        async with self._lock:
            if self._token and self._token != rejected and time.monotonic() < self._expires_at:
                return self._token
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    self._token_url,
                    data={
                        "grant_type": "client_credentials",
                        "client_id": self._client_id,
                        "client_secret": self._client_secret,
                    },
                )
            resp.raise_for_status()
            body = resp.json()
            lifetime = float(body.get("expires_in", 60))
            self._token = body["access_token"]
            # 寿命の短いトークンでも、毎回取り直しにならないように、余裕は寿命の半分までにする
            self._expires_at = time.monotonic() + lifetime - min(_REFRESH_MARGIN_SEC, lifetime / 2)
            return self._token

    async def async_auth_flow(self, request: httpx.Request) -> AsyncGenerator[httpx.Request, httpx.Response]:
        token = await self._get_token()
        if token:
            request.headers["Authorization"] = f"Bearer {token}"
        response = yield request
        if response.status_code == 401 and self._token_url:
            request.headers["Authorization"] = f"Bearer {await self._get_token(rejected=token)}"
            yield request
