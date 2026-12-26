"""Route supported features before NoneBot runs their rules or handlers."""

import json
from collections.abc import Callable, Iterable
from typing import Literal

from nonebot import get_plugin_config
from nonebot.adapters import Bot, Event
from nonebot.adapters.onebot.v11 import (
    Bot as OneBot, Event as OneBotEvent, GroupDecreaseNoticeEvent, GroupIncreaseNoticeEvent, GroupMessageEvent,
)
from nonebot.adapters.qq import Bot as QQBot, C2CMessageCreateEvent, GroupMessageCreateEvent
from nonebot.adapters.qq.event import Event as QQEvent, InteractionCreateEvent
from nonebot.exception import IgnoredException
from nonebot.matcher import Matcher
from nonebot.message import event_preprocessor, run_preprocessor
from nonebot.permission import Permission
from nonebot.plugin import Plugin
from pydantic import BaseModel, Field, field_validator

from src.command_syntax import register_command_syntax, strip_command_start
from src.onebot_routing import binding_only_event, observe_onebot_robot_membership
from src.qq_first_command import first_command_ready, observe_first_command
from src.qq_official import is_qq_command_event
from src.qq_identity import group_for_event, resolve_event, store_ready
from src.request_timing import mark_matcher_check, mark_received, timed_stage

Protocol = Literal["onebot.v11", "qq"]
PilotFeature = Literal[
    "mai.song", "chuni.song", "whateat.eat", "openid", "accounts", "events", "clanbattle",
    "arena", "autopcr", "calendar", "management", "aliases", "arcade.query", "fortune",
    "memes", "wordcloud", "guess_song", "wordle", "tarot", "picstatus",
    "githubcard", "bilibili", "permission_admin", "tournament",
]
ENTERTAINMENT_PLUGINS = {key: "nonebot_plugin_" + key for key in ("fortune", "memes", "wordcloud", "guess_song")}
ENTERTAINMENT_PLUGINS["whateat.eat"] = "nonebot_plugin_whateat_pic"
ENTERTAINMENT = set(ENTERTAINMENT_PLUGINS)
BOUND_FEATURES = ENTERTAINMENT | {
    "accounts", "events", "clanbattle", "arena", "autopcr", "calendar",
    "management", "aliases", "wordle", "tournament",
}
NATIVE_FEATURES = {"accounts", "calendar", "management", "aliases", "tournament"}
SONG_LOOKUPS = {"mai.song", "chuni.song", "arcade.query"}


class RoutingConfig(BaseModel):
    bot_adapters: list[Protocol] | None = Field(default=None, min_length=1)
    # Accept retired plugin keys from existing deployments.
    plugin_adapters: dict[
        PilotFeature | Literal["repeater", "pokepoke", "crazy_thursday"], set[Protocol],
    ] = Field(default_factory=dict)

    @field_validator("bot_adapters", "plugin_adapters", mode="before")
    @classmethod
    def parse_env_json(cls, value):
        return json.loads(value) if isinstance(value, str) else value


class RoutedPermission(Permission):
    def __init__(
        self, original: Permission, protocols: set[Protocol], feature: str = "", *,
        native: bool = False, continuation: bool = False, passive: bool = False,
        member_target: bool = False, message_match: Callable[[str], bool] | None = None,
        command_match: Callable[[str], object] | None = None, stateless: bool = False,
    ):
        super().__init__(*original.checkers)
        self.original = original
        self.protocols = protocols
        self.passive = passive
        self.member_target = member_target
        self.feature = feature
        self.native = native
        self.continuation = continuation
        self.message_match = message_match
        self.command_match = command_match
        self.stateless = stateless

    async def __call__(self, bot: Bot, event: Event, stack=None, dependency_cache=None) -> bool:
        mark_matcher_check(event)
        if self.message_match is not None and event.get_type() == "message":
            if not self.message_match(event.get_plaintext()):
                return False
        elif self.command_match is not None and isinstance(event, (GroupMessageCreateEvent, C2CMessageCreateEvent)):
            # These QQ command rules match text with the configured prefix removed.
            if not self.command_match(strip_command_start(event.get_plaintext().strip())):
                return False
        if isinstance(event, QQEvent):
            button = (isinstance(event, InteractionCreateEvent) and event.type == 11
                      and event.chat_type in (1, 2) and self.feature in SONG_LOOKUPS)
            group = isinstance(event, GroupMessageCreateEvent) or (button and event.chat_type == 1)
            uses_bindings = self.feature in BOUND_FEATURES
            if "qq" not in self.protocols:
                return False
            if not (button or self.continuation or (self.passive and group) or is_qq_command_event(
                event, bot.config.command_start, allow_targets=uses_bindings or self.feature in {"openid", "permission_admin"},
                bare_targets=self.member_target or self.feature in {"openid", "memes", "permission_admin"},
            )):
                return False
            if self.stateless:
                if group and store_ready():
                    with timed_stage("route", event=event):
                        route = await group_for_event(bot, event)
                    if route and route.effective_delivery == "onebot":
                        return False
                return await self.original(bot, event, stack, dependency_cache)
            if isinstance(event, GroupMessageCreateEvent) and self.feature != "openid":
                if not await first_command_ready(bot, event, member_target=self.member_target):
                    return False
            if uses_bindings or button or (group and self.feature in SONG_LOOKUPS):
                if not store_ready():
                    return (self.native or not uses_bindings) and await self.original(bot, event, stack, dependency_cache)
                with timed_stage("route", event=event):
                    keys = await resolve_event(bot, event)
                if group and keys.delivery == "onebot":
                    return False
                if uses_bindings and not self.native and self.feature not in NATIVE_FEATURES:
                    if not keys.qq or (group and not keys.group):
                        return False
        elif isinstance(bot, OneBot):
            if "onebot.v11" not in self.protocols:
                return False
            if self.member_target and not await first_command_ready(bot, event, member_target=True):
                return False
            if self.feature != "openid" and await binding_only_event(bot, event):
                return False
        return await self.original(bot, event, stack, dependency_cache)


def dialogue_permission(origin_bot, origin_event, routed):
    origin = (origin_bot.adapter.get_name(), origin_bot.self_id, origin_event.get_session_id())

    async def same_chat(bot: Bot, event: Event):
        return ((bot.adapter.get_name(), bot.self_id, event.get_session_id()) == origin
                and await routed.original(bot, event))

    return RoutedPermission(Permission(same_chat), routed.protocols, routed.feature, native=True, continuation=True)


def register_feature(
    matcher: type[Matcher], name: PilotFeature, *, native: bool = False, passive: bool = False,
    command_match: Callable[[str], object] | None = None,
    member_target: bool = False, message_match: Callable[[str], bool] | None = None,
    stateless: bool = False,
) -> None:
    routes = get_plugin_config(RoutingConfig).plugin_adapters
    original = matcher.permission
    if isinstance(original, RoutedPermission):
        original = original.original
    matcher.permission = RoutedPermission(
        original, routes.get(name, {"onebot.v11", "qq"}), name,
        native=native, passive=passive, member_target=member_target,
        message_match=message_match, command_match=command_match, stateless=stateless,
    )
    trigger = message_match
    if trigger is None and command_match is not None:
        def trigger(text: str):
            return command_match(strip_command_start(text.strip()))

    register_command_syntax(
        matcher, "qq" in matcher.permission.protocols, trigger,
        observe=not passive, wait_for_link=not stateless and name not in SONG_LOOKUPS,
    )
    if name in {"whateat.eat", "wordcloud"}:
        @matcher.permission_updater
        async def continue_dialogue(bot: Bot, event: Event):
            return dialogue_permission(bot, event, matcher.permission)


def restrict_legacy_matchers(plugins: Iterable[Plugin]) -> None:
    for plugin in plugins:
        for matcher in plugin.matcher:
            if not isinstance(matcher.permission, RoutedPermission):
                matcher.permission = RoutedPermission(matcher.permission, {"onebot.v11"})


@run_preprocessor
async def _require_qq_registration(event: QQEvent, matcher: Matcher) -> None:
    # Also cover matchers created after startup, e.g. legacy dialogue continuations.
    if not isinstance(matcher.permission, RoutedPermission):
        raise IgnoredException("该功能尚未接入 QQ 官方 Bot")


@event_preprocessor
async def _admit_onebot_event(bot: OneBot, event: OneBotEvent) -> None:
    if isinstance(event, (GroupDecreaseNoticeEvent, GroupIncreaseNoticeEvent)):
        await observe_onebot_robot_membership(bot, event)
    if isinstance(event, GroupMessageEvent):
        mark_received(event, "onebot.v11")
        with timed_stage("binding_observe", event=event):
            post = await observe_first_command(bot, event)
        if post is not None and post.target is not None:
            object.__setattr__(event, "_dreamrain_first_command", post)
    with timed_stage("route", event=event):
        binding_only = await binding_only_event(bot, event)
    if isinstance(event, GroupDecreaseNoticeEvent):
        # Let silent member cleanup finish. The matcher and send guards still select the reply bot.
        return
    if not binding_only:
        return
    if isinstance(event, GroupMessageEvent):
        words = event.get_plaintext().lstrip().split(maxsplit=1)
        if words and (words[0] == "DR-OPENID-GROUP" or any(words[0] == start + "openid" for start in bot.config.command_start)):
            return
    raise IgnoredException("该群的业务由官方 Bot 处理")


@event_preprocessor
async def _capture_official_command(bot: QQBot, event: GroupMessageCreateEvent) -> None:
    mark_received(event, "qq")
    with timed_stage("binding_observe", event=event):
        post = await observe_first_command(bot, event)
    if post is not None and post.matched is not None:
        object.__setattr__(event, "_dreamrain_first_command", post)


@run_preprocessor
async def _require_onebot_binding_handler(bot: OneBot, event: OneBotEvent, matcher: Matcher) -> None:
    # A late-registered plugin can also match the text of a binding command.
    if not isinstance(matcher.permission, RoutedPermission) and await binding_only_event(bot, event):
        raise IgnoredException("该群的 OneBot 仅用于身份绑定")


@run_preprocessor
async def _check_subject_access(bot: Bot, event: Event, matcher: Matcher) -> None:
    permission = matcher.permission
    if not isinstance(permission, RoutedPermission) or permission.feature not in ENTERTAINMENT | {"accounts", "aliases"}:
        return
    from src.plugins.permission_admin.store import is_allowed
    from src.plugins.platform_adapter import identity
    subjects = await identity.dispatch_subjects(bot, event)
    async with identity.get_session() as db, db.begin():
        plugin = ENTERTAINMENT_PLUGINS.get(permission.feature, "chiffon_bot")
        if not await is_allowed(db, plugin, user=subjects.user, group=subjects.group):
            raise IgnoredException("当前用户或群已禁用此插件")
