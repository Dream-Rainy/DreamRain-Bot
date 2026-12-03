import asyncio
import tempfile
from pathlib import Path

from nonebot import get_driver, logger, on_fullmatch
from nonebot.adapters import Event
from nonebot.matcher import Matcher

from src.command_syntax import command_names, strip_command_start
from src.plugin_adapters.context import PRIVATE_BOT_ADMIN
from src.plugin_routing import register_feature
from src.plugins.platform_adapter.sender import connected_onebots

from . import chara
from .compat import Service, aiorequests
from .pcr_data_runtime import parse_pcr_data, publish_pcr_data
from .storage import PCR_DATA_FILE

sv = Service("pcr-data-updater", visible=False)
_update: asyncio.Task[str] | None = None


async def pull_chara() -> str:
    try:
        response = await aiorequests.get(
            "https://raw.githubusercontent.com/Ice9Coffee/LandosolRoster/master/_pcr_data.py",
            timeout=300,
        )
        response.raise_for_status()
        text = await response.text
        data = parse_pcr_data(text)
        roster = chara.Roster(data["CHARA_NAME"])

        PCR_DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", prefix=".roster-", dir=PCR_DATA_FILE.parent, delete=False,
        ) as stream:
            staged = Path(stream.name)
            try:
                stream.write(text)
                stream.close()
                staged.replace(PCR_DATA_FILE)
            finally:
                staged.unlink(missing_ok=True)
        publish_pcr_data(data)
        chara.roster = roster
    except Exception:
        logger.exception("角色花名册更新失败")
        return "角色花名册更新失败，继续使用原名册。"

    message = f"角色花名册更新成功，{len(data['CHARA_NAME'])} 个角色、{roster.alias_count} 个别称。"
    logger.info(message)
    return message


def _request_update():
    global _update
    if _update is not None and not _update.done():
        return _update, False
    _update = asyncio.create_task(pull_chara(), name="pcr-roster-update")
    return _update, True


def _update_status():
    if _update is None:
        return "还没有角色花名册更新结果。"
    if not _update.done():
        return "角色花名册更新进行中。"
    if _update.cancelled():
        return "角色花名册更新已取消。"
    return _update.result()


@sv.scheduled_job("cron", hour=5, jitter=300)
async def scheduled_roster_update():
    task, started = _request_update()
    result = await asyncio.shield(task)
    if started:
        bots = connected_onebots()
        admin = next((uid for uid in get_driver().config.superusers if uid.isdecimal()), None)
        if bots and admin:
            try:
                await bots[0].send_private_msg(user_id=int(admin), message=result)
            except Exception:
                logger.exception("发送定时花名册更新结果失败")


@get_driver().on_shutdown
async def stop_roster_update():
    if _update is not None and not _update.done():
        _update.cancel()
        await asyncio.gather(_update, return_exceptions=True)


roster_update = on_fullmatch(command_names("更新花名册", "重载花名册", "花名册更新状态"),
                             permission=PRIVATE_BOT_ADMIN)
register_feature(roster_update, "management", stateless=True)


@roster_update.handle()
async def roster_update_command(matcher: Matcher, event: Event):
    if strip_command_start(event.get_plaintext()) == "花名册更新状态":
        await matcher.finish(_update_status())
    _, started = _request_update()
    message = "已受理角色花名册更新。" if started else "角色花名册更新进行中。"
    await matcher.finish(message + " 可发送 花名册更新状态 查询结果。")
