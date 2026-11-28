import asyncio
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
