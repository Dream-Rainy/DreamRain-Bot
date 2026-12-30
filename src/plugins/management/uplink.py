"""Persistent outbound WebSocket uplink from the Bot to the management backend."""
from __future__ import annotations

import asyncio
import inspect
import json
from contextlib import suppress
from time import monotonic
from typing import Any
from uuid import uuid4

import websockets
from nonebot import logger

from src.request_timing import _RPC_SLOW_SECONDS, record_probe_event

from .session import Identity


class UplinkDisconnectedError(RuntimeError):
    pass


def build_uplink_url(relay_url: str) -> str:
    base = relay_url.rstrip("/")
    if base.endswith("/manage"):
        base = base[: -len("/manage")]
    if base.startswith("https://"):
        base = "wss://" + base[len("https://") :]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://") :]
    return f"{base}/manage/internal/uplink"


class ManagementUplink:
    def __init__(
        self,
        portal,
        relay_url: str,
        token: str,
        *,
        reconnect_min: float = 1.0,
        reconnect_max: float = 30.0,
        heartbeat_interval: float = 25.0,
        pong_timeout: float = 15.0,
        event_timeout: float = 10.0,
        connector=None,
        on_connected=None,
    ):
        self.portal = portal
        self.url = build_uplink_url(relay_url)
        self.token = token
        self.reconnect_min = reconnect_min
        self.reconnect_max = reconnect_max
        self.heartbeat_interval = heartbeat_interval
        self.pong_timeout = pong_timeout
        self.event_timeout = event_timeout
        self._connector = connector or websockets.connect
        self._on_connected = on_connected
        self._ws = None
        self._ready = False
        self._closed = False
        self._task: asyncio.Task | None = None
        self._send_lock = asyncio.Lock()
        self._pending_events: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._rpc_tasks: set[asyncio.Task] = set()
        self._bg_tasks: set[asyncio.Task] = set()
        self._last_rtt_ms: float | None = None

    @property
    def connected(self) -> bool:
        return self._ws is not None and self._ready

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._closed = False
        self._task = asyncio.create_task(
            self._connect_and_serve(),
            name="management-uplink",
        )

    async def _connect_and_serve(self) -> None:
        delay = self.reconnect_min
        while not self._closed:
            hello_received = False
            try:
                hello_received = await self._open_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if not self._closed:
                    logger.warning(
                        f"Management uplink connection failed: {type(exc).__name__}: {exc}"
                    )
            if self._closed:
                break
            if hello_received:
                delay = self.reconnect_min
            await asyncio.sleep(delay)
            if not hello_received:
                delay = min(max(delay * 2, self.reconnect_min), self.reconnect_max)

    async def _open_once(self) -> bool:
        connection = self._connector(
            self.url,
            additional_headers={"X-Management-Token": self.token},
            max_size=600_000,
            ping_interval=None,
        )
        if hasattr(connection, "__aenter__"):
            async with connection as websocket:
                return await self._serve(websocket)
        if inspect.isawaitable(connection):
            websocket = await connection
        else:
            websocket = connection
        try:
            return await self._serve(websocket)
        finally:
            await self._close_socket(websocket)

    async def _serve(self, websocket) -> bool:
        self._ws = websocket
        self._ready = False
        heartbeat_task: asyncio.Task | None = None
        pong_event = asyncio.Event()
        hello_received = False
        try:
            while True:
                raw = await websocket.recv()
                if isinstance(raw, (bytes, bytearray)):
                    raw = raw.decode("utf-8")
                frame = json.loads(raw)
                if not isinstance(frame, dict):
                    raise ValueError("Management uplink frame must be an object")

                frame_type = frame.get("type")
                if frame_type == "hello_ack":
                    self._ready = True
                    hello_received = True
                    logger.info("Management uplink connected")
                    modules = (
                        sorted(self.portal.modules.keys())
                        if self.portal is not None and hasattr(self.portal, "modules")
                        else []
                    )
                    try:
                        await self._send_frame(websocket, {"type": "hello", "modules": modules})
                    except Exception:
                        pass
                    if heartbeat_task is None or heartbeat_task.done():
                        heartbeat_task = asyncio.create_task(
                            self._heartbeat(websocket, pong_event),
                            name="management-uplink-heartbeat",
                        )
                    if callable(self._on_connected):
                        bg = asyncio.create_task(
                            self._run_on_connected(),
                            name="management-uplink-on-connected",
                        )
                        self._bg_tasks.add(bg)
                        bg.add_done_callback(self._bg_tasks.discard)
                elif frame_type == "pong":
                    pong_event.set()
                elif frame_type == "rpc":
                    task = asyncio.create_task(self._handle_rpc(websocket, frame))
                    self._rpc_tasks.add(task)
                    task.add_done_callback(self._rpc_tasks.discard)
                elif frame_type == "event_ack":
                    self._resolve_event_ack(frame)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not self._closed:
                logger.warning(
                    f"Management uplink connection closed: {type(exc).__name__}: {exc}"
                )
        finally:
            if self._ws is websocket:
                self._ws = None
                self._ready = False
                self._fail_pending_events()
            if heartbeat_task is not None:
                heartbeat_task.cancel()
                with suppress(asyncio.CancelledError):
                    await heartbeat_task
            rpc_tasks = list(self._rpc_tasks)
            self._rpc_tasks.clear()
            for task in rpc_tasks:
                task.cancel()
            if rpc_tasks:
                await asyncio.gather(*rpc_tasks, return_exceptions=True)
            bg_tasks = list(self._bg_tasks)
            self._bg_tasks.clear()
            for task in bg_tasks:
                task.cancel()
            if bg_tasks:
                await asyncio.gather(*bg_tasks, return_exceptions=True)
        return hello_received

    async def _run_on_connected(self) -> None:
        if not callable(self._on_connected):
            return
        try:
            result = self._on_connected()
            if inspect.isawaitable(result):
                await result
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                f"Management uplink on_connected hook failed: {type(exc).__name__}: {exc}"
            )

    async def _heartbeat(self, websocket, pong_event: asyncio.Event) -> None:
        try:
            while self._ws is websocket:
                await asyncio.sleep(self.heartbeat_interval)
                if self._ws is not websocket or not self._ready:
                    return
                pong_event.clear()
                ping_frame: dict[str, Any] = {"type": "ping"}
                if self._last_rtt_ms is not None:
                    ping_frame["last_rtt_ms"] = self._last_rtt_ms
                started = monotonic()
                await self._send_frame(websocket, ping_frame)
                try:
                    await asyncio.wait_for(pong_event.wait(), timeout=self.pong_timeout)
                    self._last_rtt_ms = round((monotonic() - started) * 1000, 1)
                except asyncio.TimeoutError:
                    logger.warning("Management uplink heartbeat pong timed out; closing connection")
                    await self._close_socket(websocket)
                    return
        except asyncio.CancelledError:
            raise
        except Exception:
            await self._close_socket(websocket)

    async def _handle_rpc(self, websocket, frame: dict[str, Any]) -> None:
        request_id = frame.get("id")
        if not isinstance(request_id, str):
            return
        payload = frame.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        started = monotonic()
        action = frame.get("action")
        try:
            if action == "auth.resolve_permissions":
                member = Identity.from_actor(payload)
                data = await self.portal.resolve_member_permissions(member)
                status = 200
            elif action == "module.dispatch":
                module_id = payload.get("module")
                method = payload.get("method")
                subpath = payload.get("path")
                query = payload.get("query")
                body = payload.get("body")
                actor = payload.get("actor")
                if (
                    not isinstance(module_id, str)
                    or not isinstance(method, str)
                    or not isinstance(subpath, str)
                    or not isinstance(query, dict)
                    or (body is not None and not isinstance(body, dict))
                    or not isinstance(actor, dict)
                ):
                    raise ValueError("Management dispatch payload is invalid")
                status, data = await self.portal.dispatch_actor(
                    module_id,
                    method,
                    subpath,
                    query,
                    body,
                    actor,
                )
            elif action == "oauth.callback":
                state = payload.get("state")
                code = payload.get("code")
                if (
                    not isinstance(state, str)
                    or not state.strip()
                    or not isinstance(code, str)
                    or not code.strip()
                ):
                    status, data = 400, {
                        "matched": False,
                        "status": "error",
                        "message": "缺少有效的授权参数",
                    }
                else:
                    from .oauth_callback import handle_uplink_callback

                    data = await handle_uplink_callback(state.strip(), code.strip())
                    status = 200
            else:
                status, data = 404, {"detail": "未知动作"}
        except Exception:
            logger.exception("Management uplink RPC failed")
            status, data = 503, {"detail": "服务暂时不可用，请稍后重试"}
        elapsed_ms = (monotonic() - started) * 1000
        if elapsed_ms >= _RPC_SLOW_SECONDS * 1000:
            mod = str(payload.get("module") or "") if action == "module.dispatch" else ""
            subpath_str = str(payload.get("path") or "") if action == "module.dispatch" else ""
            record_probe_event(
                "rpc_slow",
                {
                    "action": str(action or ""),
                    "module": mod,
                    "path": subpath_str,
                    "status": status,
                    "duration_ms": round(elapsed_ms, 1),
                },
            )
            logger.warning(
                "[uplink rpc slow] action={} module={} path={} status={} duration_ms={:.1f}",
                action,
                mod or "-",
                subpath_str or "-",
                status,
                elapsed_ms,
            )
        try:
            await self._send_frame(
                websocket,
                {
                    "type": "rpc_result",
                    "id": request_id,
                    "status": status,
                    "data": data,
                },
            )
        except Exception:
            logger.debug("Management uplink RPC response could not be sent")

    def _resolve_event_ack(self, frame: dict[str, Any]) -> None:
        event_id = frame.get("id")
        if not isinstance(event_id, str):
            return
        future = self._pending_events.pop(event_id, None)
        if future is None or future.done():
            return
        data = frame.get("data")
        detail = frame.get("detail")
        future.set_result(
            {
                "ok": bool(frame.get("ok")),
                "data": data if isinstance(data, dict) else {},
                "detail": "" if detail is None else str(detail),
            }
        )

    async def _send_frame(self, websocket, frame: dict[str, Any]) -> None:
        async with self._send_lock:
            if self._ws is not websocket:
                raise UplinkDisconnectedError("管理后台暂未连接，请稍后再试")
            await websocket.send(json.dumps(frame, ensure_ascii=False))

    async def send_event(
        self,
        event_name: str,
        payload: dict[str, Any],
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        websocket = self._ws
        if websocket is None or not self._ready:
            raise UplinkDisconnectedError("管理后台暂未连接，请稍后再试")

        event_id = uuid4().hex
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending_events[event_id] = future
        effective_timeout = self.event_timeout if timeout is None else timeout
        try:
            await self._send_frame(
                websocket,
                {
                    "type": "event",
                    "id": event_id,
                    "event": event_name,
                    "payload": payload,
                },
            )
            return await asyncio.wait_for(future, timeout=effective_timeout)
        except (asyncio.TimeoutError, UplinkDisconnectedError):
            raise
        except Exception as exc:
            raise UplinkDisconnectedError("管理后台暂未连接，请稍后再试") from exc
        finally:
            self._pending_events.pop(event_id, None)
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                future.exception()

    async def notify_permissions_invalidated(self, subject_uuid: str | None = None) -> None:
        if not self.connected:
            return
        try:
            await self.send_event(
                "permissions.invalidated",
                {"subject_uuid": subject_uuid},
                timeout=3.0,
            )
        except (UplinkDisconnectedError, asyncio.TimeoutError, OSError) as exc:
            logger.debug(f"Management permission invalidation was not delivered: {type(exc).__name__}")

    async def push_snapshots(
        self,
        items: list[dict[str, Any]],
        *,
        timeout: float = 10.0,
        max_batch_bytes: int = 420_000,
    ) -> bool:
        if not items or not self.connected:
            return False
        batches: list[list[dict[str, Any]]] = []
        current: list[dict[str, Any]] = []
        current_bytes = 64
        for item in items:
            try:
                encoded = json.dumps(item, ensure_ascii=False).encode("utf-8")
            except (TypeError, ValueError) as exc:
                logger.warning(
                    "Management snapshot skipped because payload is not JSON-serializable: "
                    f"{item.get('module')}:{item.get('resource_key')} ({type(exc).__name__}: {exc})"
                )
                continue
            size = len(encoded) + 2
            if size > max_batch_bytes:
                logger.warning(
                    "Management snapshot skipped because payload exceeds frame limit: "
                    f"{item.get('module')}:{item.get('resource_key')} ({size} bytes)"
                )
                continue
            if current and current_bytes + size > max_batch_bytes:
                batches.append(current)
                current = [item]
                current_bytes = 64 + size
            else:
                current.append(item)
                current_bytes += size
        if current:
            batches.append(current)

        ok = True
        for batch in batches:
            try:
                ack = await self.send_event(
                    "snapshot.upsert",
                    {"items": batch},
                    timeout=timeout,
                )
                ok = ok and bool(ack.get("ok"))
            except (UplinkDisconnectedError, asyncio.TimeoutError, OSError) as exc:
                logger.debug(f"Management snapshot push failed: {type(exc).__name__}")
                return False
        return ok

    async def invalidate_snapshots(
        self,
        *,
        module: str | None = None,
        resource_keys: list[str] | None = None,
        prefix: str | None = None,
        timeout: float = 5.0,
    ) -> bool:
        if not self.connected:
            return False
        payload: dict[str, Any] = {}
        if module is not None:
            payload["module"] = module
        if resource_keys is not None:
            payload["resource_keys"] = resource_keys
        if prefix is not None:
            payload["prefix"] = prefix
        try:
            ack = await self.send_event("snapshot.invalidate", payload, timeout=timeout)
            return bool(ack.get("ok"))
        except (UplinkDisconnectedError, asyncio.TimeoutError, OSError) as exc:
            logger.debug(f"Management snapshot invalidation failed: {type(exc).__name__}")
            return False

    async def close(self) -> None:
        self._closed = True
        websocket = self._ws
        if websocket is not None:
            await self._close_socket(websocket)
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        self._ws = None
        self._ready = False
        self._fail_pending_events()

    def _fail_pending_events(self) -> None:
        pending = list(self._pending_events.values())
        self._pending_events.clear()
        for future in pending:
            if not future.done():
                future.set_exception(
                    UplinkDisconnectedError("管理后台暂未连接，请稍后再试")
                )

    @staticmethod
    async def _close_socket(websocket) -> None:
        try:
            await websocket.close()
        except Exception:
            pass
