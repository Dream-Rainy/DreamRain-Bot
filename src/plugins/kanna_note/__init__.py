import asyncio
import re
from contextlib import suppress
from typing import Any

from loguru import logger
from nonebot import get_driver, on_fullmatch
from nonebot.adapters import Event
from nonebot.matcher import Matcher
from src.command_syntax import command_names, strip_command_start
from src.plugin_adapters.context import BOT_ADMIN
from src.plugin_routing import register_feature
from src.plugins.platform_adapter.message import coerce_message

from . import subscriptions
from .push import SHANGHAI, daily_tick, check_expiring_events, deliver_pending
from .base import ServerType
from .download import update_pcr_database
from .util import (
    convert2gameid,
    get_chara,
    phase_dict,
)
from src.plugins.priconne.compat import Service, priv
from .handle import (
    get_boss_max_time_return_line,
    get_chara_skill,
    get_chara_story,
    get_chara_unique_equip,
    get_clan_battle_info,
    get_enemy_id,
    get_enemy_skill,
    get_schedule,
    get_chara_introduce,
)
from itertools import product

CQEvent = Any
HoshinoBot = Any

help_ = """
[@bot简介环奈] 角色简介
[@bot技能环奈] 角色技能
[@bot专武环奈] 角色专武
[@bot羁绊环奈] 角色羁绊
[@botBOSS技能] BOSS技能 后面跟会战ID和阶段ID
* 例：@botBOSS技能1064d5
[公会战信息] 公会战信息
[公会战信息2] 公会战信息第2页
[日程] 活动日历
[日程提醒设置 关闭/08:00] 开启/关闭定时推送（管理员）
[日程提醒状态] 查看推送设置
[日程提醒到期提醒 开启/关闭] 开启/关闭活动结束提醒（管理员）
[满补线] 满补线查询，后面可以跟会战数字指定期数
* 可以加上"台"或"日"来查询台服或日服数据
* 例：@bot台专武情姐 （看专2）
* 前面#号表示查询ID
* 例：@bot简介#1701
* 例：@bot技能#1064d5 (1064为公会战ID，d5为阶段id)
* 例：日日程 （查询日服日程）
会战ID可以使用公会战信息查询
不写会自动查找角色存在的服务器
优先级 国服>台服>日服
""".strip()

sv = Service(
    "环奈笔记",
    help_=help_,
    bundle="pcr查询",
)

data_type = ("", "台", "日")
type_dict = {"": "cn", "台": "tw", "日": "jp"}

introduce_query = tuple(
    f"{type_}{command}" for type_, command in product(data_type, ("简介", "介绍"))
)
unique_query = tuple(
    f"{type_}{command}" for type_, command in product(data_type, ("专武",))
)
kizuna_query = tuple(
    f"{type_}{command}" for type_, command in product(data_type, ("羁绊",))
)
skill_query = tuple(
    f"{type_}{command}" for type_, command in product(data_type, ("技能",))
)

clan_battle_query = tuple(
    f"{type_}{command}信息"
    for type_, command in product(data_type, ("公会战", "公会", "会战"))
)

enemy_skill_query = tuple(
    f"{type_}{command}技能" for type_, command in product(data_type, ("BOSS", "boss"))
)

schedule_query = tuple(
    f"{type_}{command}"
    for type_, command in product(data_type, ("日历", "日程", "活动", "活动日历"))
)

schedule_remind_query = tuple(
    f"{type_}{command}"
    for type_, command in product(
        data_type, ("日程提醒设置", "活动提醒设置", "活动日历提醒设置")
    )
)
max_time_line_query = tuple(
    f"{type_}{command}" for type_, command in product(data_type, ("满补线",))
)


@sv.on_fullmatch("环奈笔记帮助", feature="calendar", stateless=True)
async def help(bot: HoshinoBot, ev: CQEvent):
    from nonebot.adapters.qq import Bot as QQBot, GroupMessageCreateEvent
    from src.plugins.platform_adapter import send_rendered
    from src.qq_markdown import HelpItem, render_help_markdown

    raw_bot = getattr(bot, "_bot", bot)
    raw_event = getattr(ev, "_event", ev)
    if isinstance(raw_bot, QQBot):
        markdown = render_help_markdown(
            "环奈笔记帮助",
            [
                HelpItem("/日程", "查看国服活动日历", auto_send=True),
                HelpItem("/日日程", "查看日服活动日历", auto_send=True),
                HelpItem("/台日程", "查看台服活动日历", auto_send=True),
                HelpItem("/公会战信息", "查询公会战排期与信息", auto_send=True),
                HelpItem("/满补线", "查询当前会战满补线", auto_send=True),
                HelpItem("/日程提醒状态", "查看本群定时推送设置", auto_send=True),
                HelpItem("/日程提醒设置 ", "开启或关闭定时推送（管理员）", label="/日程提醒设置 关闭/08:00"),
                HelpItem("/简介", "查询角色简介（需 @bot，如 简介环奈）", label="简介<角色名>"),
                HelpItem("/技能", "查询角色技能（需 @bot，如 技能环奈）", label="技能<角色名>"),
                HelpItem("/专武", "查询角色专武（需 @bot，如 专武环奈）", label="专武<角色名>"),
            ],
            group=isinstance(raw_event, GroupMessageCreateEvent),
            footer="角色查询支持在前缀加「台」或「日」切换服务器，优先级 国服 > 台服 > 日服。",
        )
        await send_rendered(raw_bot, raw_event, plain_text=help_, markdown=markdown)
        return
    await bot.send(ev, help_)


@sv.on_prefix(introduce_query, only_to_me=True, feature="calendar", stateless=True)
async def introduce(bot: HoshinoBot, ev: CQEvent):
    name = ev.message.extract_plain_text().strip()
    if not name:
        await bot.send(ev, '请发送"简介"+别称，如"简介环奈“')
        return
    _id, msg = get_chara(name)
    if msg:
        await bot.send(ev, msg)
        return
    type_ = ""
    if "台" in ev.prefix:
        type_ = "tw"
    elif "日" in ev.prefix:
        type_ = "jp"
    await bot.send(ev, coerce_message(await get_chara_introduce(convert2gameid(_id), type_=type_)))


@sv.on_prefix(unique_query, only_to_me=True, feature="calendar", stateless=True)
async def unique(bot: HoshinoBot, ev: CQEvent):
    name = ev.message.extract_plain_text().strip()
    if not name:
        await bot.send(ev, '请发送"专武"+别称，如"专武环奈“')
        return
    _id, msg = get_chara(name)
    if msg:
        await bot.send(ev, msg)
        return
    type_ = ""
    if "台" in ev.prefix:
        type_ = "tw"
    elif "日" in ev.prefix:
        type_ = "jp"
    await bot.send(ev, coerce_message(await get_chara_unique_equip(convert2gameid(_id), type_=type_)))


@sv.on_prefix(kizuna_query, only_to_me=True, feature="calendar", stateless=True)
async def kizuna(bot: HoshinoBot, ev: CQEvent):
    name = ev.message.extract_plain_text().strip()
    if not name:
        await bot.send(ev, '请发送"羁绊"+别称，如"羁绊环奈“')
        return
    _id, msg = get_chara(name)
    if msg:
        await bot.send(ev, msg)
        return
    type_ = ""
    if "台" in ev.prefix:
        type_ = "tw"
    elif "日" in ev.prefix:
        type_ = "jp"
    await bot.send(ev, coerce_message(await get_chara_story(convert2gameid(_id), type_=type_)))


@sv.on_prefix(skill_query, only_to_me=True, feature="calendar", stateless=True)
async def skill(bot, ev: CQEvent):
    name = ev.message.extract_plain_text().strip()
    if not name:
        await bot.send(ev, '请发送"技能"+别称，如"技能环奈“')
        return
    _id, msg = get_chara(name)
    if msg:
        await bot.send(ev, msg)
        return
    type_ = ""
    if "台" in ev.prefix:
        type_ = "tw"
    elif "日" in ev.prefix:
        type_ = "jp"
    await bot.send(ev, coerce_message(await get_chara_skill(convert2gameid(_id), type_=type_)))


@sv.on_prefix(enemy_skill_query, only_to_me=True, feature="calendar", stateless=True)
async def enemy_skill(bot, ev: CQEvent):
    args = ev.message.extract_plain_text().strip()
    type_ = ""
    if "台" in ev.prefix:
        type_ = "tw"
    elif "日" in ev.prefix:
        type_ = "jp"
    if "#" in args:
        enemy_id = int(args[1:])
        _id = enemy_id
    else:
        matches = re.match(r"(\d+)([a-zA-Z])(\d+)", args)
        if not matches:
            await bot.send(ev, "请输入正确的格式,如1064d5")
            return

        _id, enemy_id = await get_enemy_id(
            int(matches[1]),
            phase_dict[matches[2].upper()],
            int(matches[3]),
            type_=type_,
        )  # enemy_id 是实际的敌人ID，_id 更像是种类。例如今年的金牛座和去年的金牛座种类一样，数值技能什么不同

    await bot.send(ev, coerce_message(await get_enemy_skill(_id, enemy_id=enemy_id, type_=type_)))


@sv.on_prefix(clan_battle_query, feature="calendar", stateless=True)
async def clan_battle(bot: HoshinoBot, ev: CQEvent):
    page: str = ev.message.extract_plain_text().strip()
    if not page:
        page = 1
    elif not page.isdigit():
        await bot.send(ev, "请输入正确页码")
        return
    else:
        page = int(page)
    type_ = ""
    if "台" in ev.prefix:
        type_ = "tw"
    elif "日" in ev.prefix:
        type_ = "jp"
    await bot.send(ev, coerce_message(await get_clan_battle_info(page, type_=type_)))


@sv.on_fullmatch(schedule_query, feature="calendar", stateless=True)
async def schedule(bot: HoshinoBot, ev: CQEvent):
    command = (ev.prefix or ev.raw_message).replace("日历", "").replace("日程", "")
    type_ = ""
    if "台" in command:
        type_ = "tw"
    elif "日" in command:
        type_ = "jp"
    await bot.send(ev, coerce_message(await get_schedule(type_=type_)))


@sv.on_prefix(max_time_line_query, feature="calendar", stateless=True)
async def max_time_line(bot: HoshinoBot, ev: CQEvent):
    clan_id = ev.message.extract_plain_text().strip()
    type_ = ""
    if "台" in ev.prefix:
        type_ = "tw"
    elif "日" in ev.prefix:
        type_ = "jp"
    rendered = await get_boss_max_time_return_line(type_=type_, clan_battle_id=clan_id)
    await bot.send(ev, coerce_message(rendered))


@sv.on_prefix(schedule_remind_query, feature="calendar", uuid_scope="both")
async def schedule_remind(bot, ev: CQEvent):
    if not priv.check_priv(ev, priv.ADMIN):
        await bot.send(ev, "权限不足")
        return
    command = ev.message.extract_plain_text().strip()
    type_ = ""
    prefix = ev.prefix.strip().replace("日历", "").replace("日程", "")
    if "台" in prefix:
        type_ = "tw"
    elif "日" in prefix:
        type_ = "jp"
    else:
        type_ = "cn"

    if not command:
        return
    elif command == "关闭":
        await subscriptions.configure(ev.group_id, enabled=False)
        await bot.send(ev, "日程推送已关闭")
        return
    else:
        match = re.match(r"(\d{1,2}):(\d{1,2})", command)
        if not match:
            await bot.send(ev, "请输入正确的时间，例如: 日程提醒设置 08:00")
            return
        hour = int(match.group(1))
        minute = int(match.group(2))
        if hour < 0 or hour > 23 or minute < 0 or minute > 59:
            await bot.send(ev, "请输入正确的时间，例如: 日程提醒设置 08:00")
            return
        await subscriptions.configure(ev.group_id, server=type_, hour=hour, minute=minute)
        await bot.send(ev, f"日程推送时间已设置为: {hour}:{minute:02d}")


@sv.on_prefix("日程提醒到期提醒", feature="calendar", uuid_scope="both")
async def schedule_remind_expire(bot: HoshinoBot, ev: CQEvent):
    if not priv.check_priv(ev, priv.ADMIN):
        await bot.send(ev, "权限不足")
        return
    command = ev.message.extract_plain_text().strip()
    if not command:
        return
    elif command == "开启":
        await subscriptions.configure(ev.group_id, expire=True)
        await bot.send(ev, "活动结束提醒已开启")
        return
    elif command == "关闭":
        await subscriptions.configure(ev.group_id, expire=False)
        await bot.send(ev, "活动结束提醒已关闭")
        return
    else:
        await bot.send(ev, "请输入正确的指令，例如: 日程提醒到期提醒 开启/关闭")
        return


@sv.on_fullmatch("日程提醒状态", feature="calendar", uuid_scope="both")
async def schedule_remind_status(bot: HoshinoBot, ev: CQEvent):
    config = await subscriptions.settings(ev.group_id)
    servers = "、".join(ServerType.get(s).name for s in config["server_list"]) or "无"
    expire_status = "开启" if config.get("expire_remind") else "关闭"
    msg = (
        f"订阅区服: {servers}\n"
        f"推送时间: {config['hour']}:{config['minute']:02d}\n"
        f"活动结束提醒: {expire_status}"
    )
    await bot.send(ev, msg)


_wiki_update: asyncio.Task[dict[str, bool]] | None = None


def _request_wiki_update():
    global _wiki_update
    if _wiki_update is not None and not _wiki_update.done():
        return _wiki_update, False
    _wiki_update = asyncio.create_task(update_pcr_database(), name="wiki-database-update")
    return _wiki_update, True


def _wiki_update_status():
    if _wiki_update is None:
        return "还没有 Wiki 更新结果。"
    if not _wiki_update.done():
        return "Wiki 更新进行中。"
    if _wiki_update.cancelled():
        return "Wiki 更新已取消。"
    names = {"cn": "国服", "tw": "台服", "jp": "日服"}
    results = _wiki_update.result()
    return "Wiki 更新结果\n" + "\n".join(
        f"{name}：{'更新成功' if results[code] else '更新失败，保留现有数据'}"
        for code, name in names.items()
    )


@sv.scheduled_job("cron", hour="11", minute="45", jitter=14)
async def update_data_base():
    task, _ = _request_wiki_update()
    await asyncio.shield(task)


@get_driver().on_shutdown
async def stop_database_update():
    if _wiki_update is not None and not _wiki_update.done():
        _wiki_update.cancel()
        await asyncio.gather(_wiki_update, return_exceptions=True)


wiki_update_cmd = on_fullmatch(command_names("更新wiki数据库", "wiki更新状态"), permission=BOT_ADMIN)
register_feature(wiki_update_cmd, "management", stateless=True)


@wiki_update_cmd.handle()
async def wiki_update_command(matcher: Matcher, event: Event):
    if strip_command_start(event.get_plaintext()) == "wiki更新状态":
        await matcher.finish(_wiki_update_status())
    _, started = _request_wiki_update()
    status = "已受理 Wiki 更新。" if started else "Wiki 更新进行中。"
    await matcher.finish(status + " 可发送 wiki更新状态 查询结果。")


sv.scheduled_job("cron", minute="*", timezone=SHANGHAI, misfire_grace_time=60, coalesce=True,
                 id="pcr_calendar_daily")(daily_tick)
sv.scheduled_job("cron", minute=0, timezone=SHANGHAI, id="pcr_calendar_expiry")(check_expiring_events)
sv.scheduled_job("interval", seconds=10, id="pcr_calendar_pending")(deliver_pending)


_waiting_for_proof_store = False


@get_driver().on_startup
async def startup():
    from apscheduler.jobstores.base import JobLookupError
    from nonebot_plugin_apscheduler import scheduler

    global _waiting_for_proof_store
    for job in scheduler.get_jobs():
        if re.fullmatch(r"pcr_wiki_schedule_(?:g:)?[0-9]+", job.id):
            with suppress(JobLookupError):
                job.remove()
    report = await subscriptions.import_legacy()
    _waiting_for_proof_store = report.waiting_for_store
    if report.shadowed:
        logger.info(f"日程旧配置已被生效配置覆盖，原件保留 keys={report.shadowed}")
    if report.unresolved:
        logger.warning(f"日程旧配置暂无法关联群 keys={report.unresolved}")
    return report


@get_driver().on_bot_connect
async def resume_legacy_import(bot):
    from src.qq_identity import store_ready

    if _waiting_for_proof_store and store_ready():
        await startup()
