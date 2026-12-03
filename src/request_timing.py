"""Slow clan battle replies and event-loop stalls in the Bot process."""

import asyncio
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import wraps
from secrets import token_hex
from time import perf_counter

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
_SLOWEST_CANDIDATES = 3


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

    @driver.on_startup
    async def start() -> None:
        nonlocal timer, original_check, timed_check
        loop = asyncio.get_running_loop()
        original_check = message._check_matcher
        timed_check = _time_priority_checks(original_check)
        message._check_matcher = timed_check

        def sample(deadline: float) -> None:
            nonlocal timer
            now = loop.time()
            lag = now - deadline
            if lag >= _LOOP_LAG_SECONDS:
                logger.warning("[event loop lag] lag_ms={:.1f}", lag * 1000)
            next_deadline = now + _LOOP_INTERVAL
            timer = loop.call_at(next_deadline, sample, next_deadline)

        deadline = loop.time() + _LOOP_INTERVAL
        timer = loop.call_at(deadline, sample, deadline)
        logger.info("[request timing] clanbattle_slow_ms={:.0f} loop_lag_ms={:.0f}",
                    _SLOW_SECONDS * 1000, _LOOP_LAG_SECONDS * 1000)

    @driver.on_shutdown
    async def stop() -> None:
        nonlocal timer
        if original_check is not None and message._check_matcher is timed_check:
            message._check_matcher = original_check
        if timer is not None:
            timer.cancel()
            timer = None
