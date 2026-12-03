"""Protocol-neutral entry points for the installed Bilibili parsers."""

from pkgutil import extend_path

__path__ = extend_path(__path__, __name__)

import re
from urllib.parse import urlsplit

from aiohttp import ClientSession
from nonebot import on_regex
from nonebot.adapters import Bot, Event
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.adapters.qq import C2CMessageCreateEvent, GroupMessageCreateEvent
from nonebot.params import RegexGroup
from nonebot.plugin import PluginMetadata

from src import qq_identity as proof
from src.command_syntax import command_pattern
from src.plugin_routing import register_feature
from src.plugins.platform_adapter.context import get_group_id
from src.plugins.platform_adapter.sender import send_to_event

from .analysis_bilibili import b23_extract, bili_keyword, config, search_bili_by_title

__plugin_meta__ = PluginMetadata(
    name="analysis_bilibili",
    description="自动解析 B 站链接",
    usage="发送 B 站链接。启用视频搜索时可发送「搜视频 <标题>」。",
    homepage="https://github.com/mengshouer/nonebot_plugin_analysis_bilibili",
    supported_adapters={"~onebot.v11", "~qq"},
)


def _list(key):
    return {str(value) for value in getattr(config, f"analysis_{key}", ())}


_short_link = re.compile(r"(?:b23\.tv|bili(?:22|23|33|2233)\.cn)", re.I)
_image_extensions = (".jpg", ".jpeg", ".png", ".gif", ".bmp", ".jfif", ".webp")


async def _chat_ids(bot: Bot, event: Event):
    user, group = event.get_user_id(), get_group_id(event)
    users = {user}
    groups = {str(group)} if group is not None else set()
    if isinstance(event, (GroupMessageCreateEvent, C2CMessageCreateEvent)):
        keys = await proof.resolve_event(bot, event) if proof.store_ready() else None
        if keys and keys.qq:
            users.add(keys.qq)
        if keys and keys.group:
            groups.add(keys.group)
    return users, groups


async def is_allowed(bot: Bot, event: Event):
    allowed_users, allowed_groups = _list("whitelist"), _list("group_whitelist")
    blocked_users, blocked_groups = _list("blacklist"), _list("group_blacklist")
    if not (allowed_users or allowed_groups or blocked_users or blocked_groups):
        return True
    users, groups = await _chat_ids(bot, event)
    if allowed_users or allowed_groups:
        return bool(users & allowed_users or groups & allowed_groups)
    return not (users & blocked_users or groups & blocked_groups)


pattern = (
    r"^(?:(?:av|cv)\d+|BV[a-zA-Z0-9]{10})|"
    r"(?:b23\.tv|bili(?:22|23|33|2233)\.cn|\.bilibili\.com|QQ小程序(?:&amp;#93;|&#93;|\])哔哩哔哩).{0,500}"
)
analysis_bili = on_regex(pattern, rule=is_allowed, block=False, priority=11)
register_feature(analysis_bili, "bilibili", passive=True, stateless=True)


def _segments(result):
    for value in result:
        if isinstance(value, (list, tuple)):
            yield from _segments(value)
        elif value:
            url = urlsplit(value) if value.startswith(("http://", "https://")) else None
            if url and url.path.lower().endswith(_image_extensions):
                yield MessageSegment.image(value)
            else:
                yield MessageSegment.text(value)


async def _reply(bot, event, text, *, search=False):
    group = get_group_id(event)
    target = str(group) if group is not None else f"{bot.self_id}:{event.get_session_id()}"
    async with ClientSession(
        trust_env=bool(getattr(config, "analysis_trust_env", False)),
        headers={"User-Agent": "Mozilla/5.0"},
    ) as session:
        if search:
            text = await search_bili_by_title(text, session=session)
        elif _short_link.search(text):
            text = await b23_extract(text, session=session)
        result = await bili_keyword(target, text, session=session)
    if isinstance(result, str) and result:
        return await send_to_event(bot, event, result)
    if not result:
        return
    if (no_description := _list("desc_blacklist")) and (await _chat_ids(bot, event))[1] & no_description:
        if isinstance(result[-1], str) and result[-1].startswith("简介"):
            result = result[:-1]
    message = Message(_segments(result))
    if message:
        await send_to_event(bot, event, message)


@analysis_bili.handle()
async def handle_analysis(bot: Bot, event: Event):
    message = event.get_message()
    if getattr(config, "analysis_use_on_message", False) and any(s.type == "forward" for s in message):
        return
    await _reply(bot, event, str(message))


if getattr(config, "analysis_enable_search", False):
    search_bili = on_regex(command_pattern(r"搜视频\s*(.*)"), rule=is_allowed)
    register_feature(search_bili, "bilibili", stateless=True)

    @search_bili.handle()
    async def handle_search(bot: Bot, event: Event, match: tuple = RegexGroup()):
        await _reply(bot, event, match[0].strip(), search=True)
