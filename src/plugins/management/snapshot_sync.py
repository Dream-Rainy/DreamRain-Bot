"""Debounced asynchronous snapshot synchronization from Bot to management_web."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from time import monotonic, perf_counter
from typing import Any

from nonebot import logger

from src.request_timing import _SNAPSHOT_SLOW_SECONDS, record_probe_event


SnapshotProvider = Callable[[str | None], Awaitable[list[dict[str, Any]]]]


class SnapshotSync:
    def __init__(
        self,
        get_uplink: Callable[[], Any],
        *,
        debounce_seconds: float = 1.0,
        periodic_interval: float = 60.0,
    ):
        self._get_uplink = get_uplink
        self._debounce_seconds = debounce_seconds
        self._periodic_interval = periodic_interval
        self._providers: dict[str, SnapshotProvider] = {}
        self._periodic_modules: set[str] = set()
        self._periodic_intervals: dict[str, float] = {}
        self._last_periodic_run: dict[str, float] = {}
        self._pending: dict[tuple[str, str | None], asyncio.Task] = {}
        self._periodic_task: asyncio.Task | None = None
        self._closed = False

    def register_provider(
        self,
        module: str,
        provider: SnapshotProvider,
        *,
        periodic: bool = False,
        periodic_interval: float | None = None,
    ) -> None:
        self._providers[module] = provider
        if periodic:
            self._periodic_modules.add(module)
            self._periodic_intervals[module] = max(
                1.0,
                float(
                    periodic_interval
                    if periodic_interval is not None
                    else self._periodic_interval
                ),
            )

    def start_periodic(self) -> None:
        self._closed = False
        if self._periodic_task is not None and not self._periodic_task.done():
            return
        if self._periodic_interval <= 0:
            return
        self._periodic_task = asyncio.create_task(
            self._periodic_loop(),
            name="management-snapshot-periodic",
        )

    async def run_due_periodic(self, *, now: float | None = None) -> list[str]:
        uplink = self._get_uplink()
        if uplink is None or not uplink.connected:
            return []
        current = monotonic() if now is None else float(now)
        ran: list[str] = []
        for module in sorted(self._periodic_modules):
            interval = self._periodic_intervals.get(module, self._periodic_interval)
            last = self._last_periodic_run.get(module, 0.0)
            if current - last < interval:
                continue
            self._last_periodic_run[module] = current
            await self.push_now(module)
            ran.append(module)
        return ran

    async def _periodic_loop(self) -> None:
        try:
            while not self._closed:
                intervals = [
                    self._periodic_intervals.get(m, self._periodic_interval)
                    for m in self._periodic_modules
                ]
                tick = min(
                    [self._periodic_interval, 60.0, *intervals]
                    if intervals
                    else [self._periodic_interval]
                )
                await asyncio.sleep(max(1.0, tick))
                if self._closed:
                    return
                await self.run_due_periodic()
        except asyncio.CancelledError:
            raise

    def schedule(
        self,
        module: str,
        scope: str | None = None,
        *,
        delay: float | None = None,
    ) -> None:
        if self._closed or module not in self._providers:
            return
        uplink = self._get_uplink()
        if uplink is None or not uplink.connected:
            return
        key = (module, scope)
        existing = self._pending.get(key)
        if existing is not None and not existing.done():
            existing.cancel()
        wait = self._debounce_seconds if delay is None else max(0.0, delay)

        async def _run() -> None:
            try:
                if wait > 0:
                    await asyncio.sleep(wait)
                await self.push_now(module, scope)
            except asyncio.CancelledError:
                raise
            finally:
                if self._pending.get(key) is asyncio.current_task():
                    self._pending.pop(key, None)

        self._pending[key] = asyncio.create_task(
            _run(),
            name=f"management-snapshot-{module}-{scope or 'all'}",
        )

    async def push_now(self, module: str, scope: str | None = None) -> bool:
        provider = self._providers.get(module)
        uplink = self._get_uplink()
        if provider is None or uplink is None or not uplink.connected:
            return False
        build_started = perf_counter()
        try:
            items = await provider(scope)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                f"Management snapshot build failed for {module}({scope or 'all'}): {type(exc).__name__}: {exc}"
            )
            return False
        build_ms = (perf_counter() - build_started) * 1000
        if not items:
            if build_ms >= _SNAPSHOT_SLOW_SECONDS * 1000:
                record_probe_event(
                    "snapshot_slow",
                    {
                        "module": module,
                        "scope": scope or "all",
                        "build_ms": round(build_ms, 1),
                        "push_ms": 0.0,
                        "total_ms": round(build_ms, 1),
                        "items": 0,
                    },
                )
                logger.warning(
                    "[snapshot slow] module={} scope={} build_ms={:.1f} push_ms=0.0 items=0",
                    module,
                    scope or "all",
                    build_ms,
                )
            return True
        push_started = perf_counter()
        try:
            ok = await uplink.push_snapshots(items)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                f"Management snapshot push failed for {module}({scope or 'all'}): {type(exc).__name__}: {exc}"
            )
            return False
        push_ms = (perf_counter() - push_started) * 1000
        if build_ms >= _SNAPSHOT_SLOW_SECONDS * 1000 or push_ms >= _SNAPSHOT_SLOW_SECONDS * 1000:
            record_probe_event(
                "snapshot_slow",
                {
                    "module": module,
                    "scope": scope or "all",
                    "build_ms": round(build_ms, 1),
                    "push_ms": round(push_ms, 1),
                    "total_ms": round(build_ms + push_ms, 1),
                    "items": len(items),
                },
            )
            logger.warning(
                "[snapshot slow] module={} scope={} build_ms={:.1f} push_ms={:.1f} items={}",
                module,
                scope or "all",
                build_ms,
                push_ms,
                len(items),
            )
        return ok

    async def push_all(self) -> None:
        for module in list(self._providers):
            await self.push_now(module, None)

    async def close(self) -> None:
        self._closed = True
        periodic, self._periodic_task = self._periodic_task, None
        if periodic is not None and not periodic.done():
            periodic.cancel()
            with suppress(asyncio.CancelledError):
                await periodic
        tasks = list(self._pending.values())
        self._pending.clear()
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
