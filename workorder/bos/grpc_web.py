"""gRPC-web のサーバーストリーミング呼び出し（httpx の上の最小の実装）。

Building OS の API は、平文の口では HTTP/1.1 だけを話すので、通常の gRPC クライアント（HTTP/2）ではつながらない。
gRPC-web なら、平文でも TLS でも同じ形で呼べる。
"""

from __future__ import annotations

import struct
from collections.abc import AsyncGenerator, Callable
from urllib.parse import unquote

import httpx

_TRAILER = 0x80
_COMPRESSED = 0x01
_MAX_MESSAGE_BYTES = 4 * 1024 * 1024

UNKNOWN = 2
INVALID_ARGUMENT = 3
PERMISSION_DENIED = 7
UNIMPLEMENTED = 12
UNAVAILABLE = 14
UNAUTHENTICATED = 16


class GrpcError(Exception):
    def __init__(self, code: int, message: str = "") -> None:
        super().__init__(f"grpc-status {code}: {message}")
        self.code = code
        self.message = message


def _raise_for_status(status: str | None, message: str | None) -> None:
    if status is None:
        raise GrpcError(UNAVAILABLE, "the stream ended without a grpc-status")
    code = int(status) if status.isdigit() else UNKNOWN
    if code != 0:
        raise GrpcError(code, unquote(message or ""))


async def server_stream(
    client: httpx.AsyncClient, path: str, request: bytes, on_open: Callable[[], None] | None = None
) -> AsyncGenerator[bytes, None]:
    """1 件の要求を送り、届いたメッセージを順に返す。正常に終われば抜け、失敗は GrpcError。

    `on_open` は、相手が要求を受け付けたとき（まだ何も届いていなくても）に呼ぶ。
    """
    headers = {
        "Content-Type": "application/grpc-web+proto",
        "Accept": "application/grpc-web+proto",
        "X-Grpc-Web": "1",
    }
    body = struct.pack(">BI", 0, len(request)) + request
    async with client.stream("POST", path, content=body, headers=headers) as resp:
        if resp.status_code != 200:
            code = {401: UNAUTHENTICATED, 403: PERMISSION_DENIED, 404: UNIMPLEMENTED}.get(resp.status_code, UNAVAILABLE)
            raise GrpcError(code, f"HTTP {resp.status_code}")
        if "grpc-status" in resp.headers:  # メッセージが無い応答は、状態をヘッダで返す
            _raise_for_status(resp.headers["grpc-status"], resp.headers.get("grpc-message"))
            return
        if on_open:
            on_open()
        buf = bytearray()
        async for chunk in resp.aiter_bytes():
            buf += chunk
            while len(buf) >= 5:
                flag, size = struct.unpack_from(">BI", buf)
                if size > _MAX_MESSAGE_BYTES:
                    raise GrpcError(UNKNOWN, f"message of {size} bytes is too large")
                if len(buf) < 5 + size:
                    break
                payload = bytes(buf[5 : 5 + size])
                del buf[: 5 + size]
                if flag & _TRAILER:
                    trailers = {}
                    for line in payload.decode("utf-8", "replace").splitlines():
                        key, _, value = line.partition(":")
                        trailers[key.strip().lower()] = value.strip()
                    _raise_for_status(trailers.get("grpc-status"), trailers.get("grpc-message"))
                    return
                if flag & _COMPRESSED:
                    raise GrpcError(UNKNOWN, "compressed messages are not supported")
                yield payload
    raise GrpcError(UNAVAILABLE, "the stream ended without a grpc-status")
