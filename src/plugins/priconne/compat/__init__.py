from __future__ import annotations

from typing import Any, Iterable
import re

from nonebot import get_bot, get_driver, logger, require
from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, MessageEvent, NoticeEvent
from nonebot.adapters import Bot as BaseBot
from nonebot.adapters.qq import Bot as QQBot, C2CMessageCreateEvent, GroupMessageCreateEvent
from types import SimpleNamespace
from src.qq_identity import (
    BindingError, GroupBinding, OfficialIdentity, business_group, business_user,
    native_group,
)
from src.command_syntax import command_start
from src.plugin_routing import register_feature
from src.plugins.platform_adapter.legacy import command_message, command_text, OfficialGroupMembers
from src.request_timing import start_report, timed_stage
from nonebot.matcher import Matcher
from nonebot.plugin import on_message, on_notice
from nonebot.rule import Rule
from nonebot.typing import T_State

from src.plugins.platform_adapter.context import PlatformContext
from src.plugins.platform_adapter.message import Message, MessageSegment, coerce_message, prepend_at
from src.plugins.platform_adapter.sender import send_group, send_private, send_to_event

from . import aiorequests

require("nonebot_plugin_apscheduler")

try:
    from nonebot_plugin_apscheduler import scheduler
except Exception:
    scheduler = None


def on_startup(func):
    get_driver().on_startup(func)
    return func


def _flatten_patterns(items: Iterable[Any]) -> list[str]:
    result: list[str] = []
    for item in items:
        if isinstance(item, (tuple, list, set)):
            result.extend(str(x) for x in item)
        else:
            result.append(str(item))
    return result


def _strip_prefix_message(message: Message, prefix: str) -> Message:
    copied = Message(message)
    if copied and copied[0].type == "text":
        text = copied[0].data.get("text", "")
        if text.startswith(prefix):
            copied[0] = MessageSegment.text(text[len(prefix) :].lstrip())
            return copied
    return Message(str(message).replace(prefix, "", 1).lstrip())


class LegacyEvent:
    def __init__(
        self,
        event: MessageEvent | NoticeEvent,
        *,
        message: Message | None = None,
        raw_message: str | None = None,
        prefix: str | None = None,
        match: re.Match[str] | None = None,
        room: GroupBinding | None = None,
        subjects=None,
        stateless: bool = False,
    ):
        self._event = event
        self.room = room
        self.subjects = subjects
        if subjects is not None:
            self.group_id, self.user_id = subjects.group, subjects.user
        elif isinstance(event, GroupMessageCreateEvent):
            if stateless:
                self.group_id = self.user_id = None
            else:
                self.group_id = room.group_openid if room else int(business_group(event))
                self.user_id = event.author.member_openid if room else int(business_user(event))
        if isinstance(event, GroupMessageCreateEvent):
            self.sender = SimpleNamespace(role=event.author.member_role, nickname=event.author.username or str(self.user_id), card="")
        self.message = message if message is not None else getattr(event, "message", Message())
        self.raw_message = raw_message if raw_message is not None else str(self.message)
        self.prefix = prefix
        self.platform = PlatformContext.from_event(event).platform
        self._extras = {
            "message": self.message,
            "raw_message": self.raw_message,
            "match": match,
        }

    def __getattr__(self, item):
        return getattr(self._event, item)

    def __getitem__(self, item):
        if item in self._extras:
            return self._extras[item]
        return getattr(self, item)

    def __setitem__(self, key, value):
        self._extras[key] = value


class LegacyBot:
    def __init__(self, bot: Bot, matcher: Matcher):
        self._bot = bot
        self._matcher = matcher

    async def send(self, ev: LegacyEvent, message: Any, at_sender: bool = False):
        with timed_stage("send"):
            return await send_to_event(self._bot, ev._event, message, at_sender=at_sender)

    async def finish(self, ev: LegacyEvent, message: Any, at_sender: bool = False):
        if isinstance(self._bot, QQBot):
            await self.send(ev, message, at_sender)
            await self._matcher.finish()
        msg = prepend_at(message, getattr(ev._event, "user_id", None) if at_sender else None)
        await self._matcher.finish(msg)

    async def send_private_msg(self, **kwargs):
        return await send_private(self._bot, kwargs["user_id"], kwargs.get("message"))

    async def send_group_msg(self, **kwargs):
        group_id = kwargs.pop("group_id")
        message = kwargs.pop("message", None)
        return await send_group(self._bot, group_id, message, **kwargs)

    async def get_group_member_info(self, **kwargs):
        if isinstance(self._bot, QQBot):
            return await OfficialGroupMembers(self._bot).get_group_member_info(**kwargs)
        return await self._bot.get_group_member_info(**kwargs)


class LegacySession:
    def __init__(
        self,
        bot: Bot,
        matcher: Matcher,
        event: MessageEvent | NoticeEvent,
        *,
        current_arg_text: str = "",
        match: re.Match[str] | None = None,
    ):
        message = getattr(event, "message", Message())
        self.bot = bot
        self.matcher = matcher
        self.event = event
        self.current_arg_text = current_arg_text
        self.platform = PlatformContext.from_event(event, bot).platform
        self.ctx = {
            "user_id": getattr(event, "user_id", None),
            "group_id": getattr(event, "group_id", None),
            "message": message,
            "raw_message": str(message),
            "match": match,
        }

    async def send(self, message: Any):
        return await send_to_event(self.bot, self.event, message)

    async def finish(self, message: Any):
        await self.matcher.finish(coerce_message(message))


class _Priv:
    ADMIN = "admin"

    @staticmethod
    def check_priv(ev: LegacyEvent, level: str):
        if level != _Priv.ADMIN:
            return False
        sender = getattr(ev, "sender", None)
        role = getattr(sender, "role", None) if sender is not None else None
        return role in {"admin", "owner"}


priv = _Priv()


class Service:
    def __init__(self, name: str, **kwargs):
        self.name = name
        self.help_ = kwargs.get("help_", "")
        self.visible = kwargs.get("visible", True)
        self.enable_on_default = kwargs.get("enable_on_default", True)

    def _message_decorator(self, rule_factory, session_mode: bool = False, feature=None, uuid_scope=None,
                           group_only=False, member_target=False, command_match=None, report_timing=None,
                           stateless=False, passive=False):
        matcher = on_message(priority=5, block=False, rule=Rule(rule_factory))
        if feature:
            register_feature(matcher, feature, native=bool(uuid_scope), command_match=command_match,
                             member_target=member_target, stateless=stateless, passive=passive)

        def decorator(func):
            @matcher.handle()
            async def _handle(bot: BaseBot, event: MessageEvent | GroupMessageCreateEvent | C2CMessageCreateEvent,
                              matcher: Matcher, state: T_State):
                if report_timing is not None:
                    start_report(event, matcher, report_timing)
                if group_only:
                    if not isinstance(event, (GroupMessageCreateEvent, GroupMessageEvent)):
                        await send_to_event(bot, event, "请在公会群中使用会战现场登记命令。")
                        return
                    if not member_target:
                        from src.platform_identity import IdentityConflict
                        from src.plugins.platform_adapter.identity import group_member_mention

                        try:
                            target = group_member_mention(bot, event)
                        except IdentityConflict as exc:
                            await send_to_event(bot, event, str(exc))
                            return
                        if target:
                            await send_to_event(bot, event, "该命令无需指定成员，请移除成员 @ 后重试。")
                            return
                if isinstance(event, (GroupMessageCreateEvent, C2CMessageCreateEvent)):
                    if not feature:
                        return
                    try:
                        message = await command_message(bot, event, legacy_mentions=not (uuid_scope or stateless))
                    except BindingError as exc:
                        await matcher.finish(str(exc))
                    if prefix := state.get("legacy_prefix"):
                        message = _strip_prefix_message(message, prefix)
                    state["legacy_message"] = message
                    state["legacy_raw_message"] = str(message)
                if session_mode:
                    session = LegacySession(
                        bot,
                        matcher,
                        event,
                        current_arg_text=state.get("legacy_current_arg_text", ""),
                        match=state.get("legacy_match"),
                    )
                    await func(session)
                    return

                room = None
                if feature == "calendar" and not stateless:
                    if isinstance(event, GroupMessageCreateEvent):
                        room = await native_group(OfficialIdentity.from_event(bot, event))
                    elif not isinstance(event, GroupMessageEvent):
                        return
                subjects = None
                if ((uuid_scope and isinstance(event, GroupMessageCreateEvent))
                        or (uuid_scope == "both" and isinstance(event, GroupMessageEvent))):
                    from src.platform_identity import IdentityConflict
                    from src.plugins.platform_adapter.identity import dispatch_subjects

                    try:
                        with timed_stage("identity"):
                            subjects = await dispatch_subjects(bot, event)
                        if feature == "clanbattle":
                            from ..clanbattle import ownership, sql

                            with timed_stage("history"):
                                async with sql.get_session() as session, session.begin():
                                    await ownership.import_subject_history(session, subjects.group)
                    except IdentityConflict as exc:
                        await matcher.finish(str(exc))
                legacy_event = LegacyEvent(
                    event,
                    room=room,
                    subjects=subjects,
                    message=state.get("legacy_message"),
                    raw_message=state.get("legacy_raw_message"),
                    prefix=state.get("legacy_prefix"),
                    match=state.get("legacy_match"),
                    stateless=stateless,
                )
                await func(LegacyBot(bot, matcher), legacy_event)

            return func

        return decorator

    def on_fullmatch(self, *patterns, only_to_me: bool = False, **kwargs):
        fullmatches = frozenset(_flatten_patterns(patterns))
        group_only = kwargs.get("group_only", False)
        stateless = kwargs.get("stateless", False)

        async def rule_factory(event: MessageEvent | GroupMessageCreateEvent | C2CMessageCreateEvent, state: T_State):
            if isinstance(event, C2CMessageCreateEvent) and not (group_only or stateless):
                return False
            if isinstance(event, GroupMessageCreateEvent) and not kwargs.get("feature"):
                return False
            if only_to_me and not getattr(event, "to_me", False):
                return False
            normalize_onebot = group_only or stateless or kwargs.get("feature") == "calendar"
            text = command_text(event, normalize_onebot=normalize_onebot)
            if text not in fullmatches:
                return False
            if normalize_onebot and isinstance(event, MessageEvent):
                start = command_start(event.get_plaintext().strip(), get_driver().config.command_start)
                if start:
                    message = _strip_prefix_message(event.message, start)
                    state["legacy_message"] = message
                    state["legacy_raw_message"] = str(message)
            return True

        return self._message_decorator(
            rule_factory, feature=kwargs.get("feature"), uuid_scope=kwargs.get("uuid_scope"),
            group_only=group_only, member_target=kwargs.get("member_target", False),
            command_match=fullmatches.__contains__, report_timing=kwargs.get("report_timing"), stateless=stateless,
        )

    def on_prefix(self, *prefixes, only_to_me: bool = False, **kwargs):
        prefix_list = tuple(sorted(_flatten_patterns(prefixes), key=len, reverse=True))
        stateless = kwargs.get("stateless", False)

        async def rule_factory(event: MessageEvent | GroupMessageCreateEvent | C2CMessageCreateEvent, state: T_State):
            if isinstance(event, C2CMessageCreateEvent) and not (stateless or kwargs.get("group_only")):
                return False
            if isinstance(event, GroupMessageCreateEvent) and not kwargs.get("feature"):
                return False
            if only_to_me and not getattr(event, "to_me", False):
                return False
            plain = command_text(event)
            start = ""
            if isinstance(event, MessageEvent) and kwargs.get("feature"):
                start = command_start(plain, get_driver().config.command_start) or ""
            for prefix in prefix_list:
                trigger = start + prefix
                if plain.startswith(trigger):
                    if isinstance(event, MessageEvent):
                        message = _strip_prefix_message(event.message, trigger)
                        state["legacy_message"] = message
                        state["legacy_raw_message"] = str(message)
                    state["legacy_prefix"] = prefix
                    return True
            return False

        return self._message_decorator(rule_factory, feature=kwargs.get("feature"), uuid_scope=kwargs.get("uuid_scope"),
                                       command_match=lambda text: text.startswith(prefix_list),
                                       group_only=kwargs.get("group_only", False),
                                       report_timing=kwargs.get("report_timing"), stateless=stateless)

    def on_rex(self, pattern: str, only_to_me: bool = False, **kwargs):
        regex = re.compile(pattern)
        group_only = kwargs.get("group_only", False)
        stateless = kwargs.get("stateless", False)

        async def rule_factory(event: MessageEvent | GroupMessageCreateEvent | C2CMessageCreateEvent, state: T_State):
            if isinstance(event, C2CMessageCreateEvent) and not (group_only or stateless):
                return False
            if isinstance(event, GroupMessageCreateEvent) and not kwargs.get("feature"):
                return False
            if only_to_me and not getattr(event, "to_me", False):
                return False
            match = regex.match(command_text(event, normalize_onebot=group_only or stateless))
            if match is None:
                return False
            state["legacy_match"] = match
            return True

        return self._message_decorator(rule_factory, feature=kwargs.get("feature"), uuid_scope=kwargs.get("uuid_scope"),
                                       group_only=group_only, member_target=kwargs.get("member_target", False),
                                       command_match=regex.match, stateless=stateless)

    def on_command(self, command: str, aliases=(), only_to_me: bool = False, **kwargs):
        commands = sorted([command, *aliases], key=len, reverse=True)

        async def rule_factory(event: MessageEvent, state: T_State):
            if only_to_me and not getattr(event, "to_me", False):
                return False
            plain = event.get_plaintext().strip()
            for item in commands:
                if plain == item:
                    state["legacy_current_arg_text"] = ""
                    return True
                if plain.startswith(f"{item} "):
                    state["legacy_current_arg_text"] = plain[len(item) :].strip()
                    return True
            return False

        return self._message_decorator(rule_factory, session_mode=True)

    def on_message(self, rule=None, *, feature=None, uuid_scope=None, passive=False, stateless=False):
        """匹配所有消息，可选额外 rule(event, state) -> bool"""

        async def rule_factory(event: MessageEvent | GroupMessageCreateEvent | C2CMessageCreateEvent, state: T_State):
            if isinstance(event, (GroupMessageCreateEvent, C2CMessageCreateEvent)) and not feature:
                return False
            if rule is not None:
                from asyncio import iscoroutinefunction
                if iscoroutinefunction(rule):
                    return await rule(event, state)
                return rule(event, state)
            return True

        return self._message_decorator(
            rule_factory, feature=feature, uuid_scope=uuid_scope, passive=passive, stateless=stateless,
        )

    def on_notice(self, notice_type: str, **kwargs):
        async def rule_factory(event: NoticeEvent, state: T_State):
            return getattr(event, "notice_type", None) == notice_type

        matcher = on_notice(priority=5, block=False, rule=Rule(rule_factory))

        def decorator(func):
            @matcher.handle()
            async def _handle(bot: Bot, event: NoticeEvent, matcher: Matcher, state: T_State):
                session = LegacySession(
                    bot,
                    matcher,
                    event,
                    match=state.get("legacy_match"),
                )
                await func(session)

            return func

        return decorator

    def scheduled_job(self, *args, **kwargs):
        if scheduler is None:
            def passthrough(func):
                logger.warning("nonebot_plugin_apscheduler unavailable, skip scheduled job {}", func.__name__)
                return func

            return passthrough
        return scheduler.scheduled_job(*args, **kwargs)


__all__ = [
    "Service",
    "aiorequests",
    "get_bot",
    "logger",
    "on_startup",
    "priv",
]
