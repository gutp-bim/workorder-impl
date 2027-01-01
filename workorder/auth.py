"""API の認証と認可。Keycloak（Building OS・テナントポータルと同じ realm）のアクセストークンを検証する。

同じ realm にはテナントの利用者もいるので、ログインできるだけでは通さない。realm ロールで分ける。
  workorder-viewer   … 読み取り
  workorder-operator … 読み取りと変更
  workorder-worker   … `/my` の下だけ。`/my` の下は、上の 2 つのロールだけでは使えない

設定（環境変数）:
  WO_AUTH_ISSUER    … トークンの `iss`。例: https://sso.example.com/realms/building-os
  WO_AUTH_CLIENT_ID … 画面のログインに使うクライアント。トークンの `aud` にも含まれていること
  WO_AUTH_JWKS_URL  … 公開鍵の取得先。コンテナから issuer の URL に届かないときだけ指定する
  WO_AUTH=off       … 認証しない。手元の確認用。指定も issuer も無ければ起動しない
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import jwt
from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse

from . import state

logger = logging.getLogger(__name__)

READ_ROLE = "workorder-viewer"
WRITE_ROLE = "workorder-operator"
WORKER_ROLE = "workorder-worker"

_ALGORITHMS = ["RS256", "PS256", "ES256"]
_LEEWAY_SEC = 30
_KEYS_TTL_SEC = 3600.0
_MIN_REFETCH_SEC = 10.0  # 知らない kid のトークンを送り続けられても、鍵の取得はこの間隔より詰めない


class KeysUnavailable(Exception):
    """公開鍵を取得できない。トークンの良し悪しを判断できない。"""


class Auth:
    def __init__(self, issuer: str = "", client_id: str = "workorder", jwks_url: str = "") -> None:
        self.issuer = issuer.rstrip("/")
        self.client_id = client_id
        self._jwks_url = jwks_url or f"{self.issuer}/protocol/openid-connect/certs"
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at = self._tried_at = float("-inf")
        self._lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        return bool(self.issuer)

    @classmethod
    def from_env(cls) -> Auth:
        mode, issuer = os.getenv("WO_AUTH", ""), os.getenv("WO_AUTH_ISSUER", "")
        if mode not in ("", "off"):
            raise RuntimeError("WO_AUTH accepts only 'off'")
        if bool(mode) == bool(issuer):
            raise RuntimeError("set WO_AUTH_ISSUER, or WO_AUTH=off to run without authentication (not both)")
        if mode:
            logger.warning("WO_AUTH=off: anyone who can reach this port can read and change every record")
        return cls(issuer, os.getenv("WO_AUTH_CLIENT_ID") or "workorder", os.getenv("WO_AUTH_JWKS_URL", ""))

    async def _key(self, kid: str) -> jwt.PyJWK | None:
        def usable() -> jwt.PyJWK | None:
            return self._keys.get(kid) if time.monotonic() - self._fetched_at < _KEYS_TTL_SEC else None

        if key := usable():
            return key
        async with self._lock:
            if key := usable():
                return key
            if time.monotonic() - self._tried_at >= _MIN_REFETCH_SEC:
                self._tried_at = time.monotonic()
                try:
                    await self._fetch_keys()
                except (httpx.HTTPError, jwt.PyJWTError, ValueError, KeyError) as exc:
                    logger.error("auth: reading the keys failed (%s: %s)", type(exc).__name__, exc)
            # 取り直せない間は、前に取った鍵で続ける
            if self._fetched_at == float("-inf"):
                raise KeysUnavailable
            return self._keys.get(kid)

    async def _fetch_keys(self) -> None:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(self._jwks_url)
        resp.raise_for_status()
        keys = {}
        for entry in resp.json()["keys"]:
            if entry.get("use", "sig") == "sig" and entry.get("alg") in _ALGORITHMS and entry.get("kid"):
                keys[entry["kid"]] = jwt.PyJWK(entry)
        self._keys, self._fetched_at = keys, time.monotonic()

    async def verify(self, token: str) -> dict[str, Any]:
        """アクセストークンの中身。受け付けられなければ `jwt.PyJWTError`。"""
        header = jwt.get_unverified_header(token)
        key = await self._key(str(header.get("kid", "")))
        if key is None:
            raise jwt.InvalidTokenError("unknown signing key")
        claims = jwt.decode(
            token, key, algorithms=[key.algorithm_name], audience=self.client_id, issuer=self.issuer,
            leeway=_LEEWAY_SEC, options={"require": ["exp", "iss", "aud", "sub"]},
        )
        if claims.get("typ", "Bearer") != "Bearer":  # Keycloak の ID トークンも aud が client_id になる
            raise jwt.InvalidTokenError("not an access token")
        return claims


def _is_public(request: Request) -> bool:
    # request.url は Host ヘッダーも使って組み立てられる。API の振り分けと同じ、scope のパスで決める
    path = request.scope["path"]
    return request.method in ("GET", "HEAD") and (
        path in ("/healthz", "/auth/config", "/dashboard") or path.startswith("/dashboard/")
    )


def _is_my(request: Request) -> bool:
    path = request.scope["path"]
    return path == "/my" or path.startswith("/my/")


def _refuse(status: int, detail: str) -> JSONResponse:
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    return JSONResponse({"detail": detail}, status, headers)


async def require_token(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    """画面のファイルとヘルスチェックのほかは、すべてトークンを求める。"""
    auth = state.auth
    if auth and not auth.enabled and _is_my(request):
        return _refuse(403, "Requires authentication to be enabled")  # 誰の割り当てか分からない
    if _is_public(request) or (auth and not auth.enabled):
        return await call_next(request)
    if auth is None:
        return _refuse(503, "Not ready")
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        return _refuse(401, "Authentication required")
    try:
        claims = await auth.verify(token.strip())
    except KeysUnavailable:
        return _refuse(503, "Cannot reach the identity provider")
    except jwt.PyJWTError as exc:
        logger.info("auth: token refused (%s: %s)", type(exc).__name__, exc)
        return _refuse(401, "Invalid token")

    access = claims.get("realm_access")
    roles = access.get("roles") if isinstance(access, dict) else None
    roles = roles if isinstance(roles, list) else []
    reading = request.method in ("GET", "HEAD")
    if _is_my(request):
        if WORKER_ROLE not in roles:
            return _refuse(403, f"Requires the {WORKER_ROLE} role")
    elif WRITE_ROLE not in roles and not (reading and READ_ROLE in roles):
        return _refuse(403, f"Requires the {READ_ROLE if reading else WRITE_ROLE} role")
    request.state.user, request.state.can_write = claims["sub"], WRITE_ROLE in roles
    response = await call_next(request)
    if not reading:
        logger.info("audit: %s %s by %s -> %d", request.method, request.url.path, claims["sub"], response.status_code)
    return response


async def require_operator(request: Request) -> None:
    """読み取りでも変更のロールを求め、見た人をログに残す（個人情報を返す API 用）。"""
    if state.auth and not state.auth.enabled:
        return
    if not getattr(request.state, "can_write", False):
        raise HTTPException(403, detail=f"Requires the {WRITE_ROLE} role")
    logger.info("audit: %s %s by %s", request.method, request.url.path, request.state.user)
