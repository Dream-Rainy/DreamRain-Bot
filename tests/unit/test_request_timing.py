import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import threading
import time

from nonebot import logger
from nonebot.config import Config, Env
from nonebot.drivers.fastapi import Driver


async def test_should_log_an_event_loop_stall_only_while_the_driver_runs():
    from src.request_timing import install_loop_monitor

    # Arrange
    driver = Driver(Env(), Config())
    install_loop_monitor(driver)
    app = driver.server_app
    logs = []
    sink = logger.add(logs.append, format="{message}",
                      filter=lambda record: record["message"].startswith("[event loop lag]"))
    try:
        # Act
        async with app.router.lifespan_context(app):
            await asyncio.sleep(1.05)
            healthy_samples = len(logs)
            time.sleep(1.4)
            await asyncio.sleep(0.04)
        time.sleep(1.4)
        await asyncio.sleep(0.04)
    finally:
        logger.remove(sink)

    # Assert
    assert healthy_samples == 0
    assert len(logs) == 1
    assert float(logs[0].split("lag_ms=", 1)[1]) >= 250


async def test_watchdog_captures_main_thread_stall_stack_and_stops_cleanly(monkeypatch):
    from src import request_timing

    # Arrange
    monkeypatch.setattr(request_timing, "_LOOP_INTERVAL", 0.05)
    monkeypatch.setattr(request_timing, "_LOOP_LAG_SECONDS", 0.08)
    monkeypatch.setattr(request_timing, "_STALL_STACK_SECONDS", 0.12)
    monkeypatch.setattr(request_timing, "_WATCHDOG_INTERVAL", 0.02)
    monkeypatch.setattr(request_timing, "_THREADPOOL_PROBE_INTERVAL", 60.0)
    request_timing.reset_runtime_probe_state()

    driver = Driver(Env(), Config())
    request_timing.install_loop_monitor(driver)
    app = driver.server_app
    stall_logs: list[str] = []
    sink = logger.add(
        stall_logs.append,
        format="{message}",
        filter=lambda record: record["message"].startswith("[event loop stall]"),
    )

    def _simulate_sync_blocker() -> None:
        time.sleep(0.28)

    try:
        # Act
        async with app.router.lifespan_context(app):
            await asyncio.sleep(0.06)
            _simulate_sync_blocker()
            await asyncio.sleep(0.06)
            summary = request_timing.get_runtime_probe_summary()
    finally:
        logger.remove(sink)

    # Assert
    assert len(stall_logs) >= 1
    assert "_simulate_sync_blocker" in stall_logs[0]
    assert summary["counters"]["loop_stall"] >= 1
    assert summary["peaks"]["max_stall_ms"] >= 120
    assert not any(
        t.name == "dreamrain-loop-watchdog" and t.is_alive()
        for t in threading.enumerate()
    )


async def test_threadpool_probe_detects_executor_queue_congestion(monkeypatch):
    from src import request_timing

    # Arrange
    monkeypatch.setattr(request_timing, "_LOOP_INTERVAL", 0.04)
    monkeypatch.setattr(request_timing, "_STALL_STACK_SECONDS", 5.0)
    monkeypatch.setattr(request_timing, "_WATCHDOG_INTERVAL", 0.03)
    monkeypatch.setattr(request_timing, "_THREADPOOL_PROBE_INTERVAL", 0.04)
    monkeypatch.setattr(request_timing, "_THREADPOOL_LAG_SECONDS", 0.08)
    request_timing.reset_runtime_probe_state()

    loop = asyncio.get_running_loop()
    previous_executor = getattr(loop, "_default_executor", None)
    tiny_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="test-tp-probe")
    loop.set_default_executor(tiny_pool)

    driver = Driver(Env(), Config())
    request_timing.install_loop_monitor(driver)
    app = driver.server_app
    tp_logs: list[str] = []
    sink = logger.add(
        tp_logs.append,
        format="{message}",
        filter=lambda record: record["message"].startswith("[threadpool lag]"),
    )
    release = threading.Event()
    entered = threading.Event()

    def _hog_worker() -> None:
        entered.set()
        release.wait(timeout=1.0)

    try:
        # Act
        async with app.router.lifespan_context(app):
            hog = loop.run_in_executor(None, _hog_worker)
            while not entered.is_set():
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.22)
            release.set()
            await hog
            await asyncio.sleep(0.12)
            summary = request_timing.get_runtime_probe_summary()
    finally:
        release.set()
        logger.remove(sink)
        if previous_executor is not None:
            loop.set_default_executor(previous_executor)
        else:
            loop._default_executor = None
        tiny_pool.shutdown(wait=True)

    # Assert
    assert len(tp_logs) >= 1
    assert summary["counters"]["threadpool_lag"] >= 1
    assert summary["peaks"]["max_threadpool_queue_ms"] >= 80


async def test_perf_probe_persists_jsonl_with_size_rotation(monkeypatch, tmp_path):
    from src import request_timing

    # Arrange
    log_file = tmp_path / "perf_probe.jsonl"
    monkeypatch.setenv("PERF_PROBE_LOG_PATH", str(log_file))
    monkeypatch.setattr(request_timing, "_PROBE_FILE_MAX_BYTES", 280)
    monkeypatch.setattr(request_timing, "_WATCHDOG_INTERVAL", 0.02)
    monkeypatch.setattr(request_timing, "_THREADPOOL_PROBE_INTERVAL", 60.0)
    request_timing.reset_runtime_probe_state()

    driver = Driver(Env(), Config())
    request_timing.install_loop_monitor(driver)
    app = driver.server_app

    # Act
    async with app.router.lifespan_context(app):
        for idx in range(6):
            request_timing.record_probe_event(
                "snapshot_slow",
                {
                    "module": "clanbattle",
                    "scope": f"group-{idx}",
                    "build_ms": 1500.0 + idx,
                    "push_ms": 20.0,
                    "items": 6,
                },
            )
        await asyncio.sleep(0.06)

    # Assert
    backup_file = tmp_path / "perf_probe.jsonl.1"
    assert log_file.is_file()
    assert backup_file.is_file()
    records = []
    for path in (backup_file, log_file):
        for line in path.read_text(encoding="utf-8").splitlines():
            records.append(json.loads(line))
    assert len(records) >= 2
    assert all(r["kind"] == "snapshot_slow" and r["module"] == "clanbattle" and "ts" in r for r in records)


async def test_ops_runtime_probe_endpoint_returns_structured_summary(app):
    import nonebot
    from src import request_timing

    # Arrange
    nonebot.require("src.plugins.management")
    from src.plugins.management import ops_adapter

    request_timing.reset_runtime_probe_state()
    request_timing.record_probe_event(
        "rpc_slow",
        {
            "action": "auth.resolve_permissions",
            "module": "",
            "path": "",
            "status": 200,
            "duration_ms": 4200.5,
        },
    )

    # Act
    payload = await ops_adapter.dispatch(None, "GET", "runtime/probe", {"limit": "5"}, None)

    # Assert
    assert payload["started_at"]
    assert payload["uptime_seconds"] >= 0
    assert payload["counters"]["rpc_slow"] == 1
    assert payload["peaks"]["max_rpc_ms"] == 4200.5
    assert payload["current_tasks_total"] >= 1
    assert len(payload["recent_events"]) == 1
    assert payload["recent_events"][0]["kind"] == "rpc_slow"
    assert payload["recent_events"][0]["action"] == "auth.resolve_permissions"


def test_recent_stalls_are_not_evicted_by_other_probe_events():
    from src import request_timing

    # Arrange
    request_timing.reset_runtime_probe_state()
    request_timing.record_probe_event(
        "loop_stall",
        {"blocked_ms": 1614.6, "stack": "catalog_store.py:171:import_records"},
    )
    for idx in range(250):
        request_timing.record_probe_event(
            "snapshot_slow",
            {"module": "clanbattle", "scope": f"g{idx}", "build_ms": 1200.0, "push_ms": 50.0, "total_ms": 1250.0, "items": 14},
        )

    # Act
    summary = request_timing.get_runtime_probe_summary(limit=20)

    # Assert: recent_events was evicted by 250 snapshot_slow events, but recent_stalls preserves the stall stack
    assert all(ev["kind"] == "snapshot_slow" for ev in summary["recent_events"])
    assert len(summary["recent_stalls"]) == 1
    assert summary["recent_stalls"][0]["blocked_ms"] == 1614.6
    assert "import_records" in summary["recent_stalls"][0]["stack"]
