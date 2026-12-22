"""Persistent outbound WebSocket uplink between the management backend and Bot."""
from __future__ import annotations

import asyncio
import hmac
import json
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

from fastapi import HTTPException, WebSocket, WebSocketDisconnect


_MAX_FRAME_BYTES = 600_000


class UplinkOfflineError(RuntimeError):
    pass


class UplinkHub:
    def __init__(self, token: str, *, rpc_timeout: float = 15.0, max_pending: int = 64):
        if not isinstance(token, str) or len(token) < 32 or not token.isascii():
            raise ValueError("Management token must contain at least 32 ASCII characters")
        self._token = token
        self._rpc_timeout = rpc_timeout
        self._max_pending = max_pending
        self._websocket: WebSocket | None = None
        self._pending: dict[str, asyncio.Future[tuple[int, dict[str, Any]]]] = {}
        self._event_handlers: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]] = {}
        self._send_lock = asyncio.Lock()
        self._connection_lock = asyncio.Lock()

    @property
    def connected(self) -> bool:
        return self._websocket is not None

    def register_event_handler(
        self,
        event_name: str,
        handler: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]],
    ) -> None:
        self._event_handlers[event_name] = handler

    async def handle_websocket(self, websocket: WebSocket) -> None:
        supplied = websocket.headers.get("x-management-token", "")
        if not supplied.isascii() or not hmac.compare_digest(supplied, self._token):
            await websocket.close(code=1008)
            return

        await websocket.accept()
        stale: WebSocket | None = None
        async with self._connection_lock:
            stale = self._websocket
            if stale is not None and stale is not websocket:
                self._fail_pending()
            self._websocket = websocket

        try:
            if stale is not None and stale is not websocket:
                await self._close_websocket(stale)
            await self._send_json(websocket, {"type": "hello_ack", "status": "ok"})
            while True:
                message = await websocket.receive()
                if message.get("type") == "websocket.disconnect":
                    break
                if message.get("type") != "websocket.receive":
                    continue
                raw_text = message.get("text")
                if raw_text is None:
                    raw_bytes = message.get("bytes") or b""
                    if len(raw_bytes) > _MAX_FRAME_BYTES:
                        await self._close_websocket(websocket, code=1009)
                        break
                    try:
                        raw_text = raw_bytes.decode("utf-8")
                    except UnicodeDecodeError:
                        await self._close_websocket(websocket, code=1008)
                        break
                elif len(raw_text.encode("utf-8")) > _MAX_FRAME_BYTES:
                    await self._close_websocket(websocket, code=1009)
                    break

                try:
                    frame = json.loads(raw_text)
                except (TypeError, ValueError):
                    await self._close_websocket(websocket, code=1008)
                    break
                if not isinstance(frame, dict):
                    await self._close_websocket(websocket, code=1008)
                    break
                await self._handle_frame(websocket, frame)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            async with self._connection_lock:
                if self._websocket is websocket:
                    self._websocket = None
                    self._fail_pending()

    async def call_rpc(
        self,
        action: str,
        payload: dict[str, Any],
        *,
        timeout: float | None = None,
    ) -> tuple[int, dict[str, Any]]:
        socket = self._websocket
        if socket is None:
            raise UplinkOfflineError("Bot 当前离线，请稍后重试")
        if len(self._pending) >= self._max_pending:
            raise HTTPException(503, "请求繁忙，请稍后重试")

        request_id = uuid4().hex
        future: asyncio.Future[tuple[int, dict[str, Any]]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        effective_timeout = self._rpc_timeout if timeout is None else timeout
        try:
            await self._send_json(
                socket,
                {
                    "type": "rpc",
                    "id": request_id,
                    "action": action,
                    "payload": payload,
                },
            )
            return await asyncio.wait_for(future, timeout=effective_timeout)
        except asyncio.TimeoutError:
            raise HTTPException(504, "Bot 响应超时，请稍后重试")
        except (WebSocketDisconnect, RuntimeError):
            raise UplinkOfflineError("Bot 当前离线，请稍后重试")
        finally:
            self._pending.pop(request_id, None)
            if not future.done():
                future.cancel()

    async def close(self) -> None:
        async with self._connection_lock:
            websocket = self._websocket
            self._websocket = None
            self._fail_pending()
        if websocket is not None:
            await self._close_websocket(websocket)

    async def _send_json(self, websocket: WebSocket, frame: dict[str, Any]) -> None:
        async with self._send_lock:
            await websocket.send_json(frame)

    async def _close_websocket(self, websocket: WebSocket, *, code: int = 1000) -> None:
        try:
            await websocket.close(code=code)
        except (RuntimeError, WebSocketDisconnect):
            pass

    def _fail_pending(self) -> None:
        pending = list(self._pending.values())
        self._pending.clear()
        for future in pending:
            if not future.done():
                future.set_exception(UplinkOfflineError("Bot 当前离线，请稍后重试"))

    async def _handle_frame(self, websocket: WebSocket, frame: dict[str, Any]) -> None:
        frame_type = frame.get("type")
        if frame_type == "ping":
            await self._send_json(websocket, {"type": "pong"})
            return

        if frame_type == "rpc_result":
            request_id = frame.get("id")
            if not isinstance(request_id, str):
                return
            future = self._pending.pop(request_id, None)
            if future is None or future.done():
                return
            status = frame.get("status", 200)
            if not isinstance(status, int) or isinstance(status, bool):
                status = 502
            data = frame.get("data", {})
            if not isinstance(data, dict):
                data = {}
            future.set_result((status, data))
            return

        if frame_type == "event":
            event_id = frame.get("id")
            event_name = frame.get("event")
            payload = frame.get("payload", {})
            if not isinstance(payload, dict):
                payload = {}
            handler = self._event_handlers.get(event_name) if isinstance(event_name, str) else None
            if handler is None:
                ack = {
                    "type": "event_ack",
                    "id": event_id,
                    "ok": False,
                    "data": {},
                    "detail": "未知事件",
                }
            else:
                try:
                    result = await handler(payload)
                except Exception:
                    ack = {
                        "type": "event_ack",
                        "id": event_id,
                        "ok": False,
                        "data": {},
                        "detail": "事件处理失败",
                    }
                else:
                    if not isinstance(result, dict):
                        ack = {
                            "type": "event_ack",
                            "id": event_id,
                            "ok": False,
                            "data": {},
                            "detail": "事件处理结果不正确",
                        }
                    else:
                        detail = result.get("detail")
                        ack = {
                            "type": "event_ack",
                            "id": event_id,
                            "ok": bool(result.get("ok")),
                            "data": {
                                key: value
                                for key, value in result.items()
                                if key not in {"ok", "detail"}
                            },
                            "detail": "" if detail is None else str(detail),
                        }
            await self._send_json(websocket, ack)
