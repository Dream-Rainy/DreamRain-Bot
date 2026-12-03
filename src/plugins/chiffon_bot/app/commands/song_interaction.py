"""Receive QQ song button clicks and return results to the originating conversation."""
import hmac
import re
from time import perf_counter

from cachetools import TTLCache
from nonebot.adapters.qq import Bot, C2CMessageCreateEvent, GroupMessageCreateEvent
from nonebot.adapters.qq.event import InteractionCreateEvent
from nonebot.message import event_preprocessor

from ...shared.bot_response import CommandChoice
from ...shared.game.registry import iter_searchable_adapters
from ...shared.handlers.generic_song_info import generic_song_info
from ...shared.search.timing import log_qq_song_timing
from ._response import send_qq_response, try_send_song_keyboard
from .arcade import query_arcade_song


# QQ accepts a single acknowledgement for each interaction. Claim locally before the first await.
_handled = TTLCache(maxsize=4096, ttl=3600)
_ARCADE_PREFIX = "song:arcade:"
_SONG_ID = re.compile(r"(?:catalog|id):[0-9]{1,19}")
_ARCADE_SELECTION = re.compile(r"([a-z0-9_.-]{1,32}):((?:catalog|id):[0-9]{1,19}):([0-9a-f]{24})")


def _button_data(bot, event, prefix):
    data = event.data.resolved.button_data
    if event.type == 11 and event.application_id == bot.self_id and data and data.startswith(prefix):
        return data[len(prefix):]
    return None


def _has_reply_target(event):
    return (
        event.event_id and event.chat_type in (1, 2) and event.get_user_id()
        and (event.chat_type != 1 or event.group_openid)
    )


async def _acknowledge(bot, event, *, valid: bool) -> float | None:
    receipt = (bot.self_id, event.id)
    if receipt in _handled:
        return None
    _handled[receipt] = True
    started = perf_counter()
    try:
        # Release the QQ client's loading state before any database or media work.
        await bot.put_interaction(interaction_id=event.id, code=0 if valid else 1)
    except BaseException:
        _handled.pop(receipt, None)
        raise
    acknowledged = perf_counter()
    log_qq_song_timing(event, ack=acknowledged - started)
    return acknowledged


async def _song_button_allowed(matcher, bot, event):
    from src.plugins.permission_admin.core import matcher_event_allowed
    return await matcher.permission(bot, event) and await matcher_event_allowed(matcher, bot, event)


async def _send_selection(bot, event, response, *, acknowledged, authorized):
    prepared = perf_counter()
    await send_qq_response(bot, event, response)
    log_qq_song_timing(event, access=authorized - acknowledged, prepare=prepared - authorized,
                       send=perf_counter() - prepared)


def register_song_buttons(adapter, matcher):
    prefix = f"song:{adapter.command_prefix}:"

    @event_preprocessor
    async def select_song(bot: Bot, event: InteractionCreateEvent):
        query = _button_data(bot, event, prefix)
        if query is None:
            return
        valid = bool(_has_reply_target(event) and _SONG_ID.fullmatch(query))
        acknowledged = await _acknowledge(bot, event, valid=valid)
        if acknowledged is None or not valid or not await _song_button_allowed(matcher, bot, event):
            return
        authorized = perf_counter()
        response = await generic_song_info(query, event.get_user_id(), None, adapter)
        await _send_selection(bot, event, response, acknowledged=acknowledged, authorized=authorized)


def _scope_signature(bot, event, key):
    # QQ uses the same session ID for incoming messages and clicks, including the group member.
    message = f"arcade-query\0{bot.self_id}\0{event.get_session_id()}\0{key}".encode()
    return hmac.digest(bot.bot_info.secret.encode(), message, "sha256").hex()[:24]


async def send_arcade_song_keyboard(bot, event, items: tuple[CommandChoice, ...], footer: str = "") -> bool:
    if not isinstance(bot, Bot) or not isinstance(event, (GroupMessageCreateEvent, C2CMessageCreateEvent)):
        return False
    started = perf_counter()
    sent = await try_send_song_keyboard(
        bot, event, items, footer, owner=event.get_user_id(),
        payload_for=lambda item: f"{_ARCADE_PREFIX}{item.key}:{_scope_signature(bot, event, item.key)}",
    )
    if sent:
        log_qq_song_timing(event, menu_send=perf_counter() - started)
    return sent


def register_arcade_song_buttons(matcher):
    @event_preprocessor
    async def select_arcade_song(bot: Bot, event: InteractionCreateEvent):
        data = _button_data(bot, event, _ARCADE_PREFIX)
        if data is None:
            return
        selection = _ARCADE_SELECTION.fullmatch(data)
        valid = bool(selection and _has_reply_target(event))
        acknowledged = await _acknowledge(bot, event, valid=valid)
        if acknowledged is None or not valid or selection is None:
            return
        game_code, query, signature = selection.groups()
        if not hmac.compare_digest(signature, _scope_signature(bot, event, f"{game_code}:{query}")):
            return
        if not await _song_button_allowed(matcher, bot, event):
            return
        authorized = perf_counter()
        adapter = next((a for a in iter_searchable_adapters() if a.game_code == game_code), None)
        if adapter is None:
            response = await query_arcade_song(game_code, query, None)
        else:
            response = await generic_song_info(query, event.get_user_id(), None, adapter)
        await _send_selection(bot, event, response, acknowledged=acknowledged, authorized=authorized)
