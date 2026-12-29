from __future__ import annotations

import inspect
import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from nonebot import get_bots, get_plugin_config
from nonebot.log import logger
from nonebot.adapters.onebot.v11 import Bot as OneBot, Message, MessageSegment
from nonebot.adapters.qq import Bot as QQBot, GroupMessageCreateEvent, Message as QQMessage, MessageSegment as QQSegment

from nonebot.adapters.qq.exception import ActionFailed as QQActionFailed
from nonebot.exception import ActionFailed, ApiNotAvailable, NetworkError

from src.onebot_routing import PushDisabled, official_member_present
from src.qq_identity import BindingError, GroupBinding, group_by_number, group_for, member_for_qq, OfficialIdentity, store_ready
from src.request_timing import timed_stage

from .capability import AdapterCapability, get_capabilities, require_capability
from .message import coerce_message, prepend_at, to_qq_message


def connected_onebots() -> list[OneBot]:
    return [bot for bot in get_bots().values() if isinstance(bot, OneBot)]


async def send_to_event(bot: Any, event: Any, message: Any, *, at_sender: bool = False) -> Any:
    if isinstance(bot, QQBot):
        with timed_stage("qq_prepare"):
            if isinstance(event, GroupMessageCreateEvent) and isinstance(message, (Message, MessageSegment)) and Message(message)["at"]:
                route = await group_for(OfficialIdentity.from_event(bot, event)) if store_ready() else None
                msg = await _group_message(bot, message, route)
            else:
                msg = await to_qq_message(bot, message)
            if at_sender and isinstance(event, GroupMessageCreateEvent):
                msg = QQSegment.mention_user(event.get_user_id()) + QQSegment.text(" ") + msg
        with timed_stage("qq_bot_send"):
            return await bot.send(event, msg)
    user_id = getattr(event, "user_id", None) if at_sender else None
    msg = prepend_at(message, user_id)
    return await bot.send(event=event, message=msg)


async def send_rendered(
    bot: Any,
    event: Any,
    *,
    plain_text: str,
    markdown: str | None = None,
    image: bytes | None = None,
    at_sender: bool = False,
) -> Any:
    has_markdown = AdapterCapability.MARKDOWN in get_capabilities(bot)
    if image is not None:
        if has_markdown:
            try:
                message = QQMessage(QQSegment.file_image(image))
                if markdown:
                    message += _build_markdown_message(bot, markdown)
                return await bot.send(event=event, message=message)
            except Exception as exc:
                logger.warning(
                    "图片 Markdown 消息发送失败，已回退文本: {}", type(exc).__name__
                )
        else:
            try:
                return await send_to_event(
                    bot, event, MessageSegment.image(image), at_sender=at_sender
                )
            except Exception as exc:
                logger.warning(
                    "图片消息发送失败，已回退文本: {}", type(exc).__name__
                )
    if markdown and has_markdown:
        try:
            message = _build_markdown_message(bot, markdown)
            return await bot.send(event=event, message=message)
        except Exception as exc:
            logger.warning(
                "Markdown 消息发送失败，已回退纯文本: {}", type(exc).__name__
            )
    return await send_to_event(bot, event, plain_text, at_sender=at_sender)


def _build_markdown_message(bot: Any, markdown: str) -> Any:
    instance_vars = getattr(bot, "__dict__", None)
    if isinstance(instance_vars, dict):
        hook = instance_vars.get("build_markdown_message")
        if callable(hook):
            return hook(markdown)
    descriptor = inspect.getattr_static(type(bot), "build_markdown_message", None)
    hook = descriptor.__get__(bot, type(bot)) if descriptor is not None else None
    if callable(hook):
        return hook(markdown)
    return QQSegment.markdown(markdown)


async def send_private(bot: Any, user_id: int | str, message: Any) -> Any:
    require_capability(bot, AdapterCapability.PRIVATE_SEND)
    return await bot.send_private_msg(user_id=int(user_id), message=coerce_message(message))


async def send_group(bot: Any, group_id: int | str, message: Any, **kwargs: Any) -> Any:
    if isinstance(bot, QQBot):
        return await send_bound_group(group_id, message, preferred=bot)
    require_capability(bot, AdapterCapability.GROUP_SEND)
    kwargs.pop("self_id", None)
    return await bot.send_group_msg(group_id=int(group_id), message=coerce_message(message), **kwargs)


async def _group_message(bot, message, route):
    if not isinstance(message, (Message, MessageSegment)) or not Message(message)["at"]:
        return await to_qq_message(bot, message)
    result = QQMessage()
    for segment in Message(message):
        if segment.type == "at":
            member = await member_for_qq(str(segment.data["qq"]), route) if route else None
            if not member:
                raise BindingError("被 @ 的成员尚未在该官方群绑定。")
            result.append(QQSegment.mention_user(member))
        else:
            result.extend(await to_qq_message(bot, segment))
    return result


class PushUnavailable(BindingError):
    """This process has no connection to the selected bot."""


class ReceiptDestination:
    forbidden_state = "failed"

    @property
    def sender(self):
        protocol = "qq" if isinstance(self.bot, QQBot) else "onebot.v11"
        return f"{protocol}:{self.bot.self_id}"

    async def send_with_receipt(self, message):
        """Called after a durable claim. A broken connection can hide a successful POST."""
        try:
            receipt = await self.send(message)
        except PushDisabled:
            return "blocked", None
        except QQActionFailed as error:
            if error.status_code == 429:
                return "retry", None
            if error.status_code == 403:
                return self.forbidden_state, None
            return ("failed" if 400 <= error.status_code < 500 else "uncertain"), None
        except (ActionFailed, ApiNotAvailable):
            return "failed", None
        except Exception:
            return "uncertain", None
        ack = receipt.get("message_id") if isinstance(receipt, dict) else getattr(receipt, "id", None)
        if ack is None or ack == "":
            return "uncertain", None
        return "sent", str(ack)

@dataclass(frozen=True)
class GroupDestination(ReceiptDestination):
    bot: OneBot | QQBot
    address: int | str
    route: GroupBinding | None

    async def check_proactive(self):
        if isinstance(self.bot, QQBot):
            state = await self.bot.get_group_bot_state(group_id=self.address)
            if not state.allow_proactive_msg:
                raise PushDisabled("该群未允许官方 Bot 主动推送。")

    async def proactive_state(self):
        try:
            await self.check_proactive()
        except PushDisabled:
            return "blocked"
        except QQActionFailed as error:
            return "retry" if error.status_code == 429 or error.status_code >= 500 else "failed"
        except (NetworkError, TimeoutError, OSError):
            return "retry"
        except ApiNotAvailable:
            return "failed"
        return "send"

    async def send(self, message):
        if isinstance(self.bot, QQBot):
            return await self.bot.send_to_group(self.address, await _group_message(self.bot, message, self.route))
        return await send_group(self.bot, self.address, message)


@dataclass(frozen=True)
class PrivateDestination(ReceiptDestination):
    bot: OneBot | QQBot
    address: str
    forbidden_state = "blocked"

    async def send(self, message):
        if isinstance(self.bot, QQBot):
            return await self.bot.send_to_c2c(self.address, message)
        return await send_private(self.bot, self.address, message)


def check_push_protocol(feature, protocol):
    from src.plugin_routing import RoutingConfig
    selected = get_plugin_config(RoutingConfig).plugin_adapters.get(feature)
    if selected is not None and protocol not in selected:
        raise PushDisabled(f"未启用 {feature} 的 {protocol} 推送。")


async def group_address(db, room):
    """Resolve the selected provider address for a canonical group UUID."""
    from src.platform_identity import ProviderAlias

    aliases = (await db.execute(select(ProviderAlias.provider, ProviderAlias.scope, ProviderAlias.external)
                                .filter_by(subject=room, kind="group"))).all()
    number = next((int(value) for provider, scope, value in aliases if provider == "onebot" and not scope), None)
    if store_ready() and number is not None and (route := await group_by_number(number)):
        return route
    official = [(json.loads(scope)[0], value) for provider, scope, value in aliases if provider == "qq"]
    if official:
        if not store_ready():
            raise PushUnavailable("群投递配置尚未就绪。")
        routes = []
        for app, group in official:
            route = await group_for(OfficialIdentity(app, "", group))
            if route and route.effective_delivery == "qq":
                routes.append(route)
        if len(routes) == 1:
            return routes[0]
        if len(routes) > 1 or number is None:
            raise PushUnavailable("无法确定唯一的官方群投递端。")
    if number is None:
        raise PushUnavailable("群还没有可投递的地址。")
    return number



async def group_destination(group_id, *, preferred=None, feature=None):
    """Resolve one destination used both for scoped mentions and the eventual POST."""
    if isinstance(group_id, GroupBinding):
        route = group_id
        legacy = route.legacy_group
    elif str(group_id).startswith("g:"):
        route = await GroupBinding.get_or_none(id=int(group_id[2:]))
        if route is None:
            raise PushDisabled("找不到订阅对应的群。")
        legacy = route.legacy_group
    else:
        route = await group_by_number(group_id) if store_ready() else None
        legacy = group_id
    if route and route.effective_delivery == "qq":
        if not route.official_present:
            raise PushUnavailable("官方 Bot 已离开该群。")
        bot = preferred if isinstance(preferred, QQBot) and preferred.self_id == route.app_id else get_bots().get(route.app_id)
        if not isinstance(bot, QQBot):
            raise PushUnavailable("该群的官方 Bot 离线。")
        destination = GroupDestination(bot, route.group_openid, route)
    else:
        if legacy is None:
            raise PushDisabled("该群尚未核验 OneBot 群号。")
        pinned = route.legacy_bot if route else None
        if route and route.delivery == "qq" and str(preferred) == route.app_id:
            preferred = None
        if isinstance(preferred, OneBot) and (not pinned or preferred.self_id == pinned):
            bot = preferred
        elif pinned or isinstance(preferred, (str, int)):
            bot = get_bots().get(str(pinned or preferred))
        else:
            bots = connected_onebots()
            bot = bots[0] if len(bots) == 1 else None
        if not isinstance(bot, OneBot):
            raise PushUnavailable("无法确定该群的在线 OneBot。")
        if route is None and await official_member_present(bot, int(legacy)):
            raise PushDisabled("官方 Bot 已在群内，核验旧群后可将旧订阅投递到官方端。")
        destination = GroupDestination(bot, legacy, route)
    if feature:
        from src.plugins.permission_admin.core import get_permission_manager
        plugins = {"calendar": "kanna_note", "clanbattle": "priconne", "arena": "nonebot_plugin_pcrjjc",
                   "wordcloud": "nonebot_plugin_wordcloud", "guess_song": "nonebot_plugin_guess_song"}
        check_push_protocol(feature, "qq" if isinstance(bot, QQBot) else "onebot.v11")
        permission_group = int(legacy) if legacy is not None else route.storage_key
        if not get_permission_manager().is_context_allowed(plugins[feature], None, permission_group):
            raise PushDisabled(f"该群已停用 {feature}。")
    return destination


async def send_bound_group(group_id, message, *, preferred=None, feature=None):
    destination = await group_destination(group_id, preferred=preferred, feature=feature)
    await destination.check_proactive()
    return await destination.send(message)
