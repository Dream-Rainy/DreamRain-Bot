import asyncio
from datetime import date

from nonebot import on_command, on_regex, require
from nonebot.adapters import Bot
from nonebot.adapters.onebot.v11 import MessageSegment
from nonebot.adapters.qq import GroupMessageCreateEvent
from nonebot.log import logger
from nonebot.matcher import Matcher
from nonebot.plugin import PluginMetadata

from src.platform_identity import active
from src.plugin_adapters.context import GROUP_ADMIN, Group, GroupEvent
from src.plugin_adapters.fortune import existing_slip, room_theme, set_theme
from src.command_syntax import command_pattern, strip_command_start
from src.plugin_routing import register_feature
from src.plugins.platform_adapter import identity, send_rendered, send_to_event
from src.qq_markdown import HelpItem, render_help_markdown
from .config import FortuneConfig, FortuneThemesDict, fortune_config
from .data_source import FortuneManager, fortune_manager
from .utils import drawing

require("nonebot_plugin_apscheduler")
from nonebot_plugin_apscheduler import scheduler

__fortune_version__ = "v0.4.12"
__fortune_usages__ = f"""
[今日运势/抽签/运势] 一般抽签
[xx抽签]     指定主题抽签
[指定xx签] 指定特殊角色签底，需要自己尝试哦~
[设置xx签] 设置群抽签主题
[重置主题] 重置群抽签主题
[主题列表] 查看可选的抽签主题
[查看主题] 查看群抽签主题""".strip()

__plugin_meta__ = PluginMetadata(
    name="今日运势",
    description="抽签！占卜你的今日运势🙏",
    usage=__fortune_usages__,
    type="application",
    homepage="https://github.com/MinatoAquaCrews/nonebot_plugin_fortune",
    config=FortuneConfig,
    extra={
        "author": "KafCoppelia <k740677208@gmail.com>",
        "version": __fortune_version__,
    },
)

general_divine = on_command("今日运势", aliases={"抽签", "运势", "jrrp", "jrys"}, priority=8)
specific_divine = on_regex(command_pattern(r"([^/\s]+)抽签"), priority=8)
limit_setting = on_regex(command_pattern(r"指定(.+?)签"), priority=8)
change_theme = on_regex(command_pattern(r"设置(.+?)签"), permission=GROUP_ADMIN, priority=8, block=True)
reset_themes = on_regex(command_pattern(r"重置(?:抽签)?主题"), permission=GROUP_ADMIN, priority=8, block=True)
themes_list = on_regex(command_pattern(r"主题列表"), priority=8, block=True)
show_themes = on_regex(command_pattern(r"查看(?:抽签)?主题"), priority=8, block=True)
for command in (general_divine, specific_divine, limit_setting, change_theme, reset_themes, themes_list, show_themes):
    register_feature(command, "fortune", native=True)


def _fortune_help_markdown(*, group: bool) -> str:
    return render_help_markdown(
        "今日运势帮助",
        [
            HelpItem("/今日运势", "抽取今日运势（别名：抽签 / 运势 / jrrp / jrys）", auto_send=True),
            HelpItem("/主题列表", "查看可选抽签主题（点击可直接按主题抽签）", auto_send=True),
            HelpItem("/查看主题", "查看当前群抽签主题", auto_send=True),
            HelpItem("/重置主题", "重置当前群抽签主题为随机（管理员）", auto_send=True),
            HelpItem("/设置", "设置当前群抽签主题（管理员，如 设置原神签）", label="/设置<主题>签"),
            HelpItem("/指定", "指定特殊角色签底（如 指定可莉签）", label="/指定<角色>签"),
        ],
        group=group,
        footer="也可以直接发送「<主题>抽签」进行指定主题抽签。",
    )


def _themes_list_markdown(*, group: bool) -> str:
    items = [
        HelpItem(f"/{FortuneThemesDict[theme][0]}抽签", label=FortuneThemesDict[theme][0], auto_send=True)
        for theme in FortuneThemesDict
        if theme != "random" and FortuneManager.theme_enable_check(theme)
    ]
    return render_help_markdown(
        "可选抽签主题",
        items,
        group=group,
        footer="点击任一主题即可发起对应主题抽签。",
    )


@themes_list.handle()
async def _(bot: Bot, event: GroupEvent):
    plain = FortuneManager.get_available_themes()
    await send_rendered(
        bot,
        event,
        plain_text=plain,
        markdown=_themes_list_markdown(group=isinstance(event, GroupMessageCreateEvent)),
    )
    await themes_list.finish()


@show_themes.handle()
async def _(subjects: Group):
    async with identity.get_session() as db:
        theme = await room_theme(db, fortune_config.fortune_path, subjects.group)
    await show_themes.finish(f"当前群抽签主题：{FortuneThemesDict[theme][0]}")


def find_theme(value):
    return next((name for name, aliases in FortuneThemesDict.items() if value in aliases), None)


@change_theme.handle()
@reset_themes.handle()
async def _(matcher: Matcher, subjects: Group, event: GroupEvent):
    reset = type(matcher) is reset_themes
    theme = "random" if reset else find_theme(strip_command_start(event.get_plaintext().strip())[2:-1])
    if not theme:
        await matcher.finish("还没有这种抽签主题哦~")
    if not FortuneManager.theme_enable_check(theme):
        await matcher.finish("该抽签主题未启用~")
    async with identity.get_session() as db, db.begin():
        await set_theme(db, subjects.group, theme)
    await matcher.finish("已重置当前群抽签主题为随机~" if reset else "已设置当前群抽签主题~")


@general_divine.handle()
@specific_divine.handle()
@limit_setting.handle()
async def _(matcher: Matcher, bot: Bot, event: GroupEvent, subjects: Group):
    text = strip_command_start(event.get_plaintext().strip())
    theme = specific = None
    if type(matcher) is general_divine and text.endswith("帮助"):
        await send_rendered(
            bot,
            event,
            plain_text=__fortune_usages__,
            markdown=_fortune_help_markdown(group=isinstance(event, GroupMessageCreateEvent)),
        )
        await matcher.finish()
    if type(matcher) is specific_divine:
        theme = find_theme(text[:-2])
        if not theme or not FortuneManager.theme_enable_check(theme):
            await matcher.finish("还没有这种抽签主题或该主题未启用~")
    if type(matcher) is limit_setting and text[2:-1] != "随机":
        specific = fortune_manager.specific_check(text[2:-1])
        if not specific:
            await matcher.finish("还不可以指定这种签哦，请确认该签底对应主题开启或图片路径是否存在~")
    root = fortune_config.fortune_path
    async with identity.get_session() as db, db.begin():
        room = await active(db, subjects.group, "group")
        user = await active(db, subjects.user, "user")
        today = date.today()
        path = await existing_slip(db, root, room, user, today)
        repeat = path is not None
        if not repeat:
            theme = theme or await room_theme(db, root, room)
            try:
                drawn = await asyncio.to_thread(drawing, room, user, theme, specific)
                path = drawn.rename(drawn.with_name(f"{today}_{room}_{user}.png"))
            except (OSError, ValueError):
                logger.exception("运势图片生成失败")
                await matcher.finish("今日运势生成出错……")
        data = path.read_bytes()
    message = MessageSegment.text("你今天抽过签了，再给你看一次哦🤗\n" if repeat else "✨今日运势✨\n")
    await send_to_event(bot, event, message + MessageSegment.image(data), at_sender=True)
    await matcher.finish()


@scheduler.scheduled_job("cron", hour=0, minute=0, misfire_grace_time=60)
async def expire_slips():
    FortuneManager.clean_out_pics()
