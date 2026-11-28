"""Let acknowledged QQ group media return while chat history is persisted."""
import asyncio
from contextlib import asynccontextmanager
from time import perf_counter

from nonebot import get_plugin, logger
from nonebot.adapters.qq import Bot

from src.request_timing import current_report_trace, timed_stage


_MAX_PENDING_RECORDS = 32


@asynccontextmanager
async def defer_group_media_records(adapter):
    if get_plugin("nonebot_plugin_chatrecorder") is None:
        yield
        return

    from nonebot_plugin_chatrecorder.adapters import qq

    recorder = getattr(qq, "record_send_msg", None)
    # NoneBot exposes hook registration, but removing a registered hook uses this set.
    hooks = Bot._called_api_hook
    if recorder not in hooks:
        yield
        return

    pending: set[asyncio.Task[None]] = set()

    async def persist(bot, api, data, receipt, trace, enqueued):
        started = perf_counter()
        try:
            await recorder(bot, None, api, data, receipt)
        except Exception as error:
            result = type(error).__name__
            logger.warning("QQ 群媒体消息记录写入失败，错误类型={}", result)
        else:
            result = "ok"
        if trace is not None:
            logger.info("[qq record timing] trace={} queue_ms={:.1f} write_ms={:.1f} result={}",
                        trace, (started - enqueued) * 1000, (perf_counter() - started) * 1000, result)

    async def record_after_receipt(bot, error, api, data, receipt):
        if (bot.adapter is not adapter or api != "post_group_messages" or data.get("msg_type") != 7
                or error is not None or receipt is None):
            await recorder(bot, error, api, data, receipt)
            return

        job = persist(bot, api, data, receipt, current_report_trace(), perf_counter())
        if len(pending) >= _MAX_PENDING_RECORDS:
            with timed_stage("qq_record_backpressure"):
                await job
            return
        task = asyncio.create_task(job)
        pending.add(task)
        task.add_done_callback(pending.discard)

    hooks.remove(recorder)
    hooks.add(record_after_receipt)
    try:
        yield
    finally:
        hooks.remove(record_after_receipt)
        hooks.add(recorder)
        await asyncio.gather(*pending)
