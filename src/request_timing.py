"""Slow clan battle replies and event-loop stalls in the Bot process."""

import asyncio
from collections import Counter, deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import wraps
import json
import os
from pathlib import Path
from secrets import token_hex
import sys
import threading
from time import perf_counter
import traceback
from typing import Any

from nonebot import logger, message
from nonebot.adapters import Event
from nonebot.drivers import Driver
from nonebot.matcher import Matcher, current_matcher
from nonebot.message import run_postprocessor, run_preprocessor
from nonebot.typing import T_State

from src.command_syntax import group_candidate_matches


_ARRIVAL = "_dreamrain_group_arrival"
_REPORT = "_dreamrain_report_timing"
_MATCHER_READY = "_dreamrain_matcher_ready_at"
_SLOW_SECONDS = 3.0
_LOOP_INTERVAL = 1.0
_LOOP_LAG_SECONDS = 0.25
_STALL_STACK_SECONDS = 1.5
_STALL_COOLDOWN_SECONDS = 5.0
_WATCHDOG_INTERVAL = 0.25
_THREADPOOL_PROBE_INTERVAL = 5.0
_THREADPOOL_LAG_SECONDS = 0.5
_SNAPSHOT_SLOW_SECONDS = 1.0
_RPC_SLOW_SECONDS = 3.0
_PROBE_HISTORY_LIMIT = 200
_PROBE_STALL_LIMIT = 20
_PROBE_FILE_MAX_BYTES = 5 * 1024 * 1024
_SLOWEST_CANDIDATES = 3

_PROBE_LOCK = threading.Lock()
_probe_started_at = datetime.now(timezone.utc)
_probe_started_mono = perf_counter()
_probe_counters: dict[str, int] = {
    "loop_lag": 0,
    "loop_stall": 0,
    "threadpool_lag": 0,
    "snapshot_slow": 0,
    "rpc_slow": 0,
}
_probe_peaks: dict[str, float] = {
    "max_loop_lag_ms": 0.0,
    "max_stall_ms": 0.0,
    "max_threadpool_queue_ms": 0.0,
    "max_snapshot_ms": 0.0,
    "max_rpc_ms": 0.0,
}
_probe_events: deque[dict[str, Any]] = deque(maxlen=_PROBE_HISTORY_LIMIT)
_probe_stalls: deque[dict[str, Any]] = deque(maxlen=_PROBE_STALL_LIMIT)
_probe_file_queue: deque[str] = deque(maxlen=1000)


def _probe_log_path() -> Path | None:
    raw = os.environ.get("PERF_PROBE_LOG_PATH", "").strip()
    return Path(raw) if raw else None


def reset_runtime_probe_state() -> None:
    global _probe_started_at, _probe_started_mono
    with _PROBE_LOCK:
        _probe_started_at = datetime.now(timezone.utc)
        _probe_started_mono = perf_counter()
        for key in _probe_counters:
            _probe_counters[key] = 0
        for key in _probe_peaks:
            _probe_peaks[key] = 0.0
        _probe_events.clear()
        _probe_stalls.clear()
        _probe_file_queue.clear()


def record_probe_event(kind: str, data: dict[str, Any]) -> dict[str, Any]:
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "kind": kind,
        **data,
    }
    log_enabled = _probe_log_path() is not None
    encoded = json.dumps(entry, ensure_ascii=False, separators=(",", ":")) if log_enabled else ""
    with _PROBE_LOCK:
        _probe_counters[kind] = _probe_counters.get(kind, 0) + 1
        if kind == "loop_lag":
            val = float(data.get("lag_ms") or 0.0)
            _probe_peaks["max_loop_lag_ms"] = max(_probe_peaks["max_loop_lag_ms"], val)
        elif kind == "loop_stall":
            val = float(data.get("blocked_ms") or 0.0)
            _probe_peaks["max_stall_ms"] = max(_probe_peaks["max_stall_ms"], val)
            _probe_stalls.append(entry)
        elif kind == "threadpool_lag":
            val = float(data.get("queue_ms") or 0.0)
            _probe_peaks["max_threadpool_queue_ms"] = max(_probe_peaks["max_threadpool_queue_ms"], val)
        elif kind == "snapshot_slow":
            val = float(data.get("total_ms") or max(float(data.get("build_ms") or 0.0), float(data.get("push_ms") or 0.0)))
            _probe_peaks["max_snapshot_ms"] = max(_probe_peaks["max_snapshot_ms"], val)
        elif kind == "rpc_slow":
            val = float(data.get("duration_ms") or 0.0)
            _probe_peaks["max_rpc_ms"] = max(_probe_peaks["max_rpc_ms"], val)
        _probe_events.append(entry)
        if encoded:
            _probe_file_queue.append(encoded)
    return entry


def _flush_probe_file() -> None:
    path = _probe_log_path()
    with _PROBE_LOCK:
        if not _probe_file_queue:
            return
        pending = list(_probe_file_queue)
        _probe_file_queue.clear()
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        backup = path.with_name(path.name + ".1")
        for line in pending:
            if path.exists() and path.stat().st_size >= _PROBE_FILE_MAX_BYTES:
                os.replace(path, backup)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except OSError:
        pass


def _short_file(filename: str) -> str:
    parts = Path(filename).parts
    return "/".join(parts[-2:]) if len(parts) >= 2 else filename


def _format_frame_stack(frame: Any, limit: int = 12) -> str:
    if frame is None:
        return "unavailable"
    extracted = traceback.extract_stack(frame, limit=limit)
    return " -> ".join(f"{_short_file(f.filename)}:{f.lineno}:{f.name}" for f in extracted)


def _task_label(task: asyncio.Task[Any]) -> str:
    name = task.get_name()
    if name and not name.startswith("Task-"):
        return name
    coro = task.get_coro()
    qualname = getattr(coro, "__qualname__", None) or getattr(coro, "__name__", None)
    return str(qualname or name or "task")


def _summarize_tasks(loop: asyncio.AbstractEventLoop, limit: int = 5) -> tuple[int, str]:
    try:
        tasks = list(asyncio.all_tasks(loop))
    except RuntimeError:
        return 0, ""
    counts = Counter(_task_label(t) for t in tasks)
    top = ",".join(f"{name}:{count}" for name, count in counts.most_common(limit))
    return len(tasks), top


def _summarize_worker_threads(main_thread_id: int, watchdog_thread_id: int | None) -> str:
    frames = sys._current_frames()
    summaries: list[str] = []
    for thread in threading.enumerate():
        tid = thread.ident
        if tid is None or tid == main_thread_id or tid == watchdog_thread_id or not thread.is_alive():
            continue
        frame = frames.get(tid)
        if frame is None:
            continue
        extracted = traceback.extract_stack(frame, limit=4)
        top = "->".join(f"{_short_file(f.filename)}:{f.lineno}:{f.name}" for f in extracted[-2:])
        summaries.append(f"{thread.name}({top})")
        if len(summaries) >= 6:
            break
    return "; ".join(summaries) or "none"


def get_runtime_probe_summary(*, limit: int = 100) -> dict[str, Any]:
    clamped = max(1, min(int(limit), _PROBE_HISTORY_LIMIT))
    tasks_total = 0
    top_tasks = ""
    try:
        loop = asyncio.get_running_loop()
        tasks_total, top_tasks = _summarize_tasks(loop, limit=8)
    except RuntimeError:
        pass
    log_path = _probe_log_path()
    with _PROBE_LOCK:
        started_at = _probe_started_at.isoformat()
        uptime = round(max(0.0, perf_counter() - _probe_started_mono), 1)
        counters = dict(_probe_counters)
        peaks = {k: round(v, 1) for k, v in _probe_peaks.items()}
        recent = list(reversed(_probe_events))[:clamped]
        stalls = list(reversed(_probe_stalls))
    return {
        "started_at": started_at,
        "uptime_seconds": uptime,
        "thresholds": {
            "loop_lag_ms": round(_LOOP_LAG_SECONDS * 1000, 1),
            "stall_stack_ms": round(_STALL_STACK_SECONDS * 1000, 1),
            "threadpool_lag_ms": round(_THREADPOOL_LAG_SECONDS * 1000, 1),
            "snapshot_slow_ms": round(_SNAPSHOT_SLOW_SECONDS * 1000, 1),
            "rpc_slow_ms": round(_RPC_SLOW_SECONDS * 1000, 1),
        },
        "counters": counters,
        "peaks": peaks,
        "current_tasks_total": tasks_total,
        "top_tasks": top_tasks,
        "log_file": str(log_path) if log_path is not None else None,
        "recent_stalls": stalls,
        "recent_events": recent,
    }


@dataclass(slots=True)
class _PriorityTiming:
    started: float
    checked_until: float
    checked: int = 0
    skipped: int = 0
    slowest: list[tuple[float, type[Matcher], bool]] = field(default_factory=list)


@dataclass(slots=True)
class _Arrival:
    event_id: int
    started: float
    protocol: str
    stages: dict[str, float] = field(default_factory=dict)
    first_matcher: float | None = None
    priorities: dict[int, _PriorityTiming] = field(default_factory=dict)


@dataclass(slots=True)
class _ReportTiming:
    started: float
    protocol: str
    command: str
    stages: dict[str, float]
    candidates: list[str]
    trace: str = field(default_factory=lambda: token_hex(6))


def mark_received(event: Event, protocol: str) -> None:
    arrival = getattr(event, _ARRIVAL, None)
    if arrival is None or arrival.event_id != id(event):
        object.__setattr__(event, _ARRIVAL, _Arrival(id(event), perf_counter(), protocol))


def mark_matcher_check(event: Event) -> None:
    arrival = getattr(event, _ARRIVAL, None)
    if arrival is not None and arrival.first_matcher is None:
        arrival.first_matcher = perf_counter()


def _time_priority_checks(check):
    @wraps(check)
    async def timed_check(Matcher, bot, event, state, *args, **kwargs):
        arrival = getattr(event, _ARRIVAL, None)
        if arrival is None:
            if not group_candidate_matches(Matcher, event, state):
                return False
            return await check(Matcher, bot, event, state, *args, **kwargs)

        level = Matcher.priority
        started = perf_counter()
        timing = arrival.priorities.get(level)
        if timing is None:
            timing = arrival.priorities[level] = _PriorityTiming(started, started)
        if not group_candidate_matches(Matcher, event, state):
            timing.skipped += 1
            timing.checked_until = perf_counter()
            return False
        timing.checked += 1
        matched = False
        try:
            matched = await check(Matcher, bot, event, state, *args, **kwargs)
            return matched
        finally:
            timing.checked_until = perf_counter()
            duration = timing.checked_until - started
            slowest = timing.slowest
            if len(slowest) < _SLOWEST_CANDIDATES or duration > slowest[-1][0]:
                slowest.append((duration, Matcher, matched))
                slowest.sort(key=lambda candidate: candidate[0], reverse=True)
                del slowest[_SLOWEST_CANDIDATES:]

    return timed_check


def _candidate_name(matcher: type[Matcher]) -> str:
    call = matcher.handlers[0].call if matcher.handlers else next(
        (dep.call for dep in matcher.rule.checkers), None,
    )
    if name := getattr(call, "__name__", None):
        return f"{call.__module__}.{name}"
    return matcher.module_name or matcher.__name__


@run_preprocessor
async def mark_matcher_ready(event: Event, matcher: Matcher) -> None:
    if getattr(event, _ARRIVAL, None) is not None:
        matcher.state[_MATCHER_READY] = perf_counter()


def start_report(event: Event, matcher: Matcher, command: str) -> None:
    if arrival := getattr(event, _ARRIVAL, None):
        started = perf_counter()
        stages = {"dispatch": started - arrival.started, **arrival.stages}
        candidates = []
        ready = matcher.state.pop(_MATCHER_READY, None)
        if ready is not None:
            priorities = [(level, timing) for level, timing in arrival.priorities.items() if timing.started <= ready]
            first = priorities[0][1].started if priorities else arrival.first_matcher
            if first is not None:
                stages.update(pre_matchers=first - arrival.started,
                              matchers=ready - first,
                              before_handler=started - ready)
            # NoneBot finishes a whole priority before starting the next one.
            for i, (level, timing) in enumerate(priorities):
                boundary = priorities[i + 1][1].started if i + 1 < len(priorities) else ready
                stages[f"priority_{level}"] = boundary - timing.started
                stages[f"priority_{level}_checks"] = min(timing.checked_until, boundary) - timing.started
                candidates.extend((f"priority_{level}_checked={timing.checked}", f"priority_{level}_skipped={timing.skipped}"))
                if timing.slowest:
                    slowest = ",".join(f"{_candidate_name(candidate)}:{duration * 1000:.1f}:{'hit' if matched else 'miss'}"
                                       for duration, candidate, matched in timing.slowest)
                    candidates.append(f"priority_{level}_slowest={slowest}")
        matcher.state[_REPORT] = _ReportTiming(arrival.started, arrival.protocol, command, stages, candidates)


def current_report_trace() -> str | None:
    matcher = current_matcher.get(None)
    timing = matcher.state.get(_REPORT) if matcher is not None else None
    return timing.trace if timing is not None else None


@contextmanager
def timed_stage(name: str, *, event: Event | None = None):
    if event is None:
        matcher = current_matcher.get(None)
        timing = matcher.state.get(_REPORT) if matcher is not None else None
    else:
        timing = getattr(event, _ARRIVAL, None)
    if timing is None:
        yield
        return

    started = perf_counter()
    try:
        yield
    finally:
        elapsed = perf_counter() - started
        previous = timing.stages.get(name, 0.0)
        # Multiple matcher permission checks can await the same event-level work concurrently.
        timing.stages[name] = max(previous, elapsed) if event is not None else previous + elapsed


async def timed_to_thread(name, function, *args):
    matcher = current_matcher.get(None)
    timing = matcher.state.get(_REPORT) if matcher is not None else None
    if timing is None:
        return await asyncio.to_thread(function, *args)

    queued_at = perf_counter()

    def run():
        timing.stages[f"{name}_queue"] = perf_counter() - queued_at
        with timed_stage(f"{name}_work"):
            return function(*args)

    with timed_stage(name):
        return await asyncio.to_thread(run)


@run_postprocessor
async def report_finished(state: T_State, exception: Exception | None) -> None:
    timing = state.pop(_REPORT, None)
    if timing is None:
        return
    total = perf_counter() - timing.started
    if total < _SLOW_SECONDS and exception is None:
        return
    durations = " ".join(f"{name}_ms={seconds * 1000:.1f}" for name, seconds in timing.stages.items())
    logger.warning("[clanbattle timing] trace={} command={} protocol={} total_ms={:.1f} result={} {}",
                   timing.trace, timing.command, timing.protocol, total * 1000,
                   type(exception).__name__ if exception is not None else "ok", " ".join((durations, *timing.candidates)))


def install_loop_monitor(driver: Driver) -> None:
    timer: asyncio.TimerHandle | None = None
    original_check = timed_check = None
    stop_event: threading.Event | None = None
    watchdog: threading.Thread | None = None

    @driver.on_startup
    async def start() -> None:
        nonlocal timer, original_check, timed_check, stop_event, watchdog
        loop = asyncio.get_running_loop()
        original_check = message._check_matcher
        timed_check = _time_priority_checks(original_check)
        message._check_matcher = timed_check

        main_thread_id = threading.get_ident()
        state = {
            "last_heartbeat": perf_counter(),
            "last_stall_at": 0.0,
            "stall_reported_hb": 0.0,
            "last_tp_probe_at": 0.0,
            "tp_pending": False,
        }
        stop_event = threading.Event()
        local_stop = stop_event

        def _watchdog_loop() -> None:
            while not local_stop.wait(_WATCHDOG_INTERVAL):
                _flush_probe_file()
                now_mono = perf_counter()
                hb = state["last_heartbeat"]
                blocked = now_mono - hb
                if (
                    blocked >= _STALL_STACK_SECONDS
                    and hb != state["stall_reported_hb"]
                    and now_mono - state["last_stall_at"] >= _STALL_COOLDOWN_SECONDS
                ):
                    state["stall_reported_hb"] = hb
                    state["last_stall_at"] = now_mono
                    frame = sys._current_frames().get(main_thread_id)
                    stack = _format_frame_stack(frame)
                    blocked_ms = round(blocked * 1000, 1)
                    record_probe_event(
                        "loop_stall",
                        {"blocked_ms": blocked_ms, "stack": stack},
                    )
                    logger.warning(
                        "[event loop stall] blocked_ms={:.0f} stack={}",
                        blocked_ms,
                        stack,
                    )
                    _flush_probe_file()
            _flush_probe_file()

        watchdog = threading.Thread(
            target=_watchdog_loop,
            name="dreamrain-loop-watchdog",
            daemon=True,
        )
        watchdog.start()

        def _schedule_threadpool_probe(now_mono: float) -> None:
            if state["tp_pending"] or now_mono - state["last_tp_probe_at"] < _THREADPOOL_PROBE_INTERVAL:
                return
            state["tp_pending"] = True
            state["last_tp_probe_at"] = now_mono
            submitted = perf_counter()
            try:
                fut = loop.run_in_executor(None, perf_counter)
            except RuntimeError:
                state["tp_pending"] = False
                return

            def _on_probe_done(done_fut: asyncio.Future[float]) -> None:
                state["tp_pending"] = False
                if done_fut.cancelled():
                    return
                try:
                    started_in_thread = done_fut.result()
                except Exception:
                    return
                queue_ms = max(0.0, (started_in_thread - submitted) * 1000)
                if queue_ms >= _THREADPOOL_LAG_SECONDS * 1000:
                    wd_id = watchdog.ident if watchdog is not None else None
                    workers = _summarize_worker_threads(main_thread_id, wd_id)
                    record_probe_event(
                        "threadpool_lag",
                        {"queue_ms": round(queue_ms, 1), "workers": workers},
                    )
                    logger.warning(
                        "[threadpool lag] queue_ms={:.1f} workers={}",
                        queue_ms,
                        workers,
                    )

            fut.add_done_callback(_on_probe_done)

        def sample(deadline: float) -> None:
            nonlocal timer
            state["last_heartbeat"] = perf_counter()
            now = loop.time()
            lag = now - deadline
            if lag >= _LOOP_LAG_SECONDS:
                tasks_total, top_tasks = _summarize_tasks(loop)
                record_probe_event(
                    "loop_lag",
                    {
                        "lag_ms": round(lag * 1000, 1),
                        "tasks_total": tasks_total,
                        "top_tasks": top_tasks,
                    },
                )
                logger.warning(
                    "[event loop lag] tasks={} top_tasks={} lag_ms={:.1f}",
                    tasks_total,
                    top_tasks or "none",
                    lag * 1000,
                )
            _schedule_threadpool_probe(state["last_heartbeat"])
            next_deadline = now + _LOOP_INTERVAL
            timer = loop.call_at(next_deadline, sample, next_deadline)

        deadline = loop.time() + _LOOP_INTERVAL
        timer = loop.call_at(deadline, sample, deadline)
        log_path = _probe_log_path()
        logger.info(
            "[request timing] clanbattle_slow_ms={:.0f} loop_lag_ms={:.0f} stall_ms={:.0f} threadpool_lag_ms={:.0f} probe_file={}",
            _SLOW_SECONDS * 1000,
            _LOOP_LAG_SECONDS * 1000,
            _STALL_STACK_SECONDS * 1000,
            _THREADPOOL_LAG_SECONDS * 1000,
            str(log_path) if log_path is not None else "disabled",
        )

    @driver.on_shutdown
    async def stop() -> None:
        nonlocal timer, stop_event, watchdog
        if original_check is not None and message._check_matcher is timed_check:
            message._check_matcher = original_check
        if timer is not None:
            timer.cancel()
            timer = None
        if stop_event is not None:
            stop_event.set()
            stop_event = None
        if watchdog is not None:
            watchdog.join(timeout=1.0)
            watchdog = None
        _flush_probe_file()
