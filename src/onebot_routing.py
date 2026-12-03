"""Select the OneBot role in a numeric group, including sends outside a matcher."""
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic
from weakref import WeakKeyDictionary, WeakValueDictionary

from cachetools import LRUCache
from nonebot import get_plugin_config, logger
from nonebot.adapters.onebot.v11 import Adapter, Bot, GroupDecreaseNoticeEvent, GroupIncreaseNoticeEvent, GroupMessageEvent
from nonebot.exception import ActionFailed, ApiNotAvailable, NetworkError
from pydantic import BaseModel, Field

from src.qq_identity import BindingError, clear_event_keys, group_by_number, group_for_event, record_group_presence, store_ready


class PinConfig(BaseModel):
    openid_official_uins: dict[str, str] = Field(default_factory=dict)


class PushDisabled(BindingError):
    """The selected protocol or group policy prohibits delivery."""


class OfficialMembers:
    """Keep only the configured official accounts found in each group's roster."""

    def __init__(self, pins):
        self.pins = frozenset(pins)
        self.groups = LRUCache(maxsize=4096)
        self.locks = WeakValueDictionary()

    async def present(self, bot, group, event=None):
        if not self.pins:
            return False
        lock = self.locks.setdefault(group, asyncio.Lock())
        async with lock:
            until, known = self.groups.get(group, (0, frozenset()))
            sender = str(getattr(event, "user_id", ""))
            if sender in self.pins:
                if isinstance(event, (GroupIncreaseNoticeEvent, GroupMessageEvent)):
                    self.groups[group] = monotonic() + 300, known | {sender}
                    return True
                if isinstance(event, GroupDecreaseNoticeEvent):
                    until, known = 0, known - {sender}
            if monotonic() >= until:
                try:
                    members = await bot.get_group_member_list(group_id=group, no_cache=True)
                except (ActionFailed, ApiNotAvailable, NetworkError, TimeoutError) as exc:
                    logger.debug("OneBot 群成员查询暂不可用 ({})", type(exc).__name__)
                    self.groups[group] = monotonic() + 15, known
                else:
                    known = self.pins.intersection(str(member["user_id"]) for member in members)
                    self.groups[group] = monotonic() + 300, known
            return bool(known)


_members = WeakKeyDictionary()


async def official_member_present(bot, group, event=None):
    if bot not in _members:
        _members[bot] = OfficialMembers(get_plugin_config(PinConfig).openid_official_uins.values())
    return await _members[bot].present(bot, group, event)


def is_official_number(user_id: int) -> bool:
    return str(user_id) in get_plugin_config(PinConfig).openid_official_uins.values()


async def observe_onebot_robot_membership(bot, event: GroupDecreaseNoticeEvent | GroupIncreaseNoticeEvent):
    if not store_ready() or not is_official_number(event.user_id):
        return
    pins = get_plugin_config(PinConfig).openid_official_uins
    route = await group_for_event(bot, event)
    if route is None or pins.get(route.app_id) != str(event.user_id):
        return
    if route.legacy_bot and route.legacy_bot != bot.self_id:
        return
    present = isinstance(event, GroupIncreaseNoticeEvent)
    stamp = event.time * 1_000_000
    if stamp < route.official_presence_at:
        return
    if stamp == route.official_presence_at and present != route.official_present:
        # OneBot's event time is in seconds. Resolve contradictory events with the roster.
        try:
            members = await bot.get_group_member_list(group_id=event.group_id, no_cache=True)
        except (ActionFailed, ApiNotAvailable, NetworkError, TimeoutError):
            return
        present = any(str(member["user_id"]) == str(event.user_id) for member in members)
    await record_group_presence(route.app_id, route.group_openid, present=present, observed_at=stamp)
    clear_event_keys(event)


async def binding_only(bot, group, event=None):
    if event is not None:
        route = await group_for_event(bot, event)
    else:
        route = await group_by_number(group) if store_ready() else None
    if route is not None:
        return route.effective_delivery == "qq"
    return await official_member_present(bot, group, event)


async def binding_only_event(bot, event):
    group = getattr(event, "group_id", None)
    if group is None or getattr(event, "message_type", None) == "private":
        return False
    lookup = getattr(event, "_dreamrain_binding_only", None)
    if lookup is None or lookup[0] is not bot or lookup[1] != id(event):
        lookup = (bot, id(event), asyncio.create_task(binding_only(bot, group, event)))
        object.__setattr__(event, "_dreamrain_binding_only", lookup)
    return await asyncio.shield(lookup[2])


_binding_recipient = ContextVar("onebot_binding_recipient", default=None)


@contextmanager
def binding_reply(bot, group):
    token = _binding_recipient.set((bot.self_id, int(group)))
    try:
        yield
    finally:
        _binding_recipient.reset(token)


class GroupRoutedAdapter(Adapter):
    async def _call_api(self, bot: Bot, api: str, **data):
        group = data.get("group_id")
        action = api.removesuffix("_async").removesuffix("_rate_limited")
        group_send = (action.startswith("send_group_") or action in {"upload_group_file", "group_poke", "_send_group_notice"}
                      or (action in {"send_msg", "send_forward_msg"} and data.get("message_type") != "private"))
        if group is not None and group_send and _binding_recipient.get() != (bot.self_id, int(group)):
            if await binding_only(bot, int(group)):
                raise PushDisabled("该群由官方 Bot 处理，OneBot 仅用于身份绑定。")
        return await super()._call_api(bot, api, **data)
