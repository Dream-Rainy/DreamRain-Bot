"""Bot-side OAuth callback dispatcher keyed by OAuth state."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import time
from typing import Any, Literal

from nonebot import logger

WebCallbackHandler = Callable[[str], Awaitable[dict[str, Any]]]


@dataclass
class _OAuthWaiter:
    state: str
    source: Literal["command", "web"]
    expires_at: float
    future: asyncio.Future[str] | None = None
    handler: WebCallbackHandler | None = None


_waiters: dict[str, _OAuthWaiter] = {}


def _cleanup_expired(now: float | None = None) -> None:
    ts = time.monotonic() if now is None else now
    for state, entry in list(_waiters.items()):
        if entry.expires_at <= ts:
            _waiters.pop(state, None)
            if entry.future is not None and not entry.future.done():
                entry.future.cancel()


def register_command_waiter(
    state: str, *, ttl_seconds: int = 600
) -> asyncio.Future[str]:
    """Register a one-shot Future waiting for an OAuth code from Management Uplink."""
    _cleanup_expired()
    old = _waiters.pop(state, None)
    if old is not None and old.future is not None and not old.future.done():
        old.future.cancel()
    future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    _waiters[state] = _OAuthWaiter(
        state=state,
        source="command",
        expires_at=time.monotonic() + max(int(ttl_seconds), 1),
        future=future,
    )
    return future


def register_web_handler(
    state: str,
    handler: WebCallbackHandler,
    *,
    ttl_seconds: int = 600,
) -> None:
    """Register a one-shot async completion handler for a Web self-service OAuth flow."""
    _cleanup_expired()
    old = _waiters.pop(state, None)
    if old is not None and old.future is not None and not old.future.done():
        old.future.cancel()
    _waiters[state] = _OAuthWaiter(
        state=state,
        source="web",
        expires_at=time.monotonic() + max(int(ttl_seconds), 1),
        handler=handler,
    )


def unregister_waiter(state: str) -> None:
    entry = _waiters.pop(state, None)
    if entry is not None and entry.future is not None and not entry.future.done():
        entry.future.cancel()


def clear_waiters() -> None:
    for entry in list(_waiters.values()):
        if entry.future is not None and not entry.future.done():
            entry.future.cancel()
    _waiters.clear()


async def handle_uplink_callback(state: str, code: str) -> dict[str, Any]:
    """Deliver an OAuth (state, code) callback from Management Uplink to the waiting user."""
    _cleanup_expired()
    entry = _waiters.pop(state, None)
    if entry is None:
        return {
            "matched": False,
            "source": "",
            "status": "not_found",
            "message": "未找到对应的待绑定会话，可能已过期或已完成，请重新发起绑定。",
        }

    if entry.source == "command":
        if entry.future is not None and not entry.future.done():
            entry.future.set_result(code)
            return {
                "matched": True,
                "source": "command",
                "status": "delivered",
                "message": "已收到授权回调，请返回聊天窗口查看绑定结果。",
            }
        return {
            "matched": False,
            "source": "command",
            "status": "expired",
            "message": "授权等待已结束，请重新在聊天中发起绑定。",
        }

    if entry.handler is not None:
        try:
            result = await entry.handler(code)
        except Exception as exc:
            logger.warning(f"Web OAuth uplink callback failed: {type(exc).__name__}")
            return {
                "matched": True,
                "source": "web",
                "status": "error",
                "message": str(exc) or "OAuth 绑定失败，请稍后重试。",
            }
        return {
            "matched": True,
            "source": "web",
            "status": str(result.get("status") or "error"),
            "message": str(result.get("message") or ""),
            "account_key": str(result.get("account_key") or ""),
        }

    return {
        "matched": False,
        "source": entry.source,
        "status": "not_found",
        "message": "未找到对应的授权处理器，请重新发起绑定。",
    }
