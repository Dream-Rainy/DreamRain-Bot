"""通用命令工厂 — 基于 DomainAdapter 一键注册游戏命令。

每个游戏只需调用 ``register_game_commands(group, adapter)`` 即可获得：
help / song / alias / random + 自然语言随机查询
"""

from __future__ import annotations

import re

from nonebot import on_message, logger
from nonebot.adapters import Bot, Event, Message
from nonebot.adapters.qq import GroupMessageCreateEvent
from nonebot.params import CommandArg, EventPlainText, RawCommand

from src.command_syntax import bare_command_matcher
from src.plugins.platform_adapter.context import get_message_id
from src.plugin_routing import register_feature
from src.qq_markdown import HelpItem, render_help_markdown

from ...shared.bot_response import BotResponse
from ...shared.game.adapter import DomainAdapter
from ...shared.handlers.generic_random_song import generic_random_song
from ...shared.handlers.generic_song_info import generic_song_info
from ...integrations.lxns.client import lxns_client
from ._reaction import ack_message
from ._response import finish_with
from .song_interaction import register_song_buttons


def register_game_commands(
    group,
    adapter: DomainAdapter,
    *,
    extra_help_lines: list[str] | None = None,
    extra_help_items: list[HelpItem] | None = None,
) -> None:
    """为一组命令前缀注册该游戏的所有标准命令。

    Args:
        group: NoneBot 命令组（如 ``maimai_group`` / ``chuni_group``）。
        adapter: 该游戏的 ``DomainAdapter`` 实现。
    """
    gc = adapter.game_code
    command_group = ".".join(group.basecmd)
    feature = f"{command_group}.song"

    # ── help ──────────────────────────────────────────────────────────────
    help_cmd = group.command("help", force_whitespace=True)
    bare_cmd = bare_command_matcher(command_group)
    register_feature(help_cmd, feature, stateless=True)
    register_feature(bare_cmd, feature, stateless=True)

    help_items: list[HelpItem] = [
        HelpItem(f"/{command_group}.song ", "查询乐曲信息", label=f"/{command_group}.song [歌曲名/ID]"),
        HelpItem(f"/{command_group}.alias ", "查询乐曲别名", label=f"/{command_group}.alias [歌曲名/ID]"),
        HelpItem(f"/{command_group}.random", "随机乐曲（可附加难度范围）", auto_send=True),
        *(extra_help_items or ()),
    ]

    async def _send_help(event: Event):
        extra = ""
        if extra_help_lines:
            extra = "".join(f"{line}\n" for line in extra_help_lines)
        plain = (
            f"[{adapter.display_name}] 帮助\n"
            f"查询乐曲信息：/{command_group}.song [歌曲名/ID]\n"
            f"查询乐曲别名：/{command_group}.alias [歌曲名/ID]\n"
            f"随机乐曲：/{command_group}.random [难度范围]\n"
            f"{extra}"
            f"  示例：13(定数13.0~13.5) / 13+(13.6~13.9)\n"
            f"       12-13 / 13.5 / 12-13+\n"
        )
        markdown = render_help_markdown(
            f"{adapter.display_name} 帮助",
            help_items,
            group=isinstance(event, GroupMessageCreateEvent),
            footer="难度范围示例：13（13.0~13.5）/ 13+（13.6~13.9）/ 12-13 / 13.5 / 12-13+",
        )
        await finish_with(BotResponse(text=plain, markdown=markdown))

    @help_cmd.handle()
    async def _help(event: Event):
        await _send_help(event)

    @bare_cmd.handle()
    async def _bare_help(event: Event):
        await _send_help(event)

    # ── song ──────────────────────────────────────────────────────────────
    song_cmd = group.command("song", force_whitespace=True)
    register_feature(song_cmd, feature)

    @song_cmd.handle()
    async def _song(bot: Bot, event: Event, args: Message = CommandArg(), command: str = RawCommand()):
        query = args.extract_plain_text().strip()
        if not query:
            await song_cmd.finish(f"查询条件不可以为空哟，例如：/{gc}.song 1")
        await ack_message(event, bot)
        response = await generic_song_info(query, event.get_user_id(), get_message_id(event), adapter, song_command=command)
        await finish_with(response)

    register_song_buttons(adapter, song_cmd)

    # ── alias ─────────────────────────────────────────────────────────────
    alias_cmd = group.command("alias", force_whitespace=True)
    register_feature(alias_cmd, feature, stateless=True)

    @alias_cmd.handle()
    async def _alias(event: Event, args: Message = CommandArg()):
        query = args.extract_plain_text().strip()
        if not query:
            await alias_cmd.finish(f"请输入要查询的歌曲名或 ID，例如：/{gc}.alias 1")

        from .alias import alias_query_response
        await finish_with(
            await alias_query_response(
                gc,
                query,
                group=isinstance(event, GroupMessageCreateEvent),
                alias_command=f"/{command_group}.alias",
                reply_to=get_message_id(event),
            )
        )

    # ── random ────────────────────────────────────────────────────────────
    random_cmd = group.command("random", force_whitespace=True)
    register_feature(random_cmd, feature, stateless=True)

    @random_cmd.handle()
    async def _random(bot: Bot, event: Event, args: Message = CommandArg()):
        range_str = args.extract_plain_text().strip() or None
        await ack_message(event, bot)
        response = await generic_random_song(range_str, event.get_user_id(), get_message_id(event), adapter)
        await finish_with(response)

    # ── 自然语言随机查询 ──────────────────────────────────────────────────
    _register_natural_random(feature, adapter)


def _register_natural_random(feature, adapter: DomainAdapter) -> None:
    """注册该游戏的自然语言随机乐曲查询。"""
    gc = adapter.game_code
    patterns = [(re.compile(pattern.regex, re.IGNORECASE), pattern.extract_range)
                for pattern in adapter.natural_random_patterns]
    if not patterns:
        return

    def matches(text: str) -> bool:
        return any(regex.match(text.strip()) for regex, _ in patterns)

    natural = on_message(priority=10, block=False)
    register_feature(natural, feature, message_match=matches, stateless=True)

    @natural.handle()
    async def _natural_random(bot: Bot, event: Event, plain_text: str = EventPlainText()):
        text = plain_text.strip()

        for regex, extract_range in patterns:
            m = regex.match(text)
            if not m:
                continue

            range_str = extract_range(m)

            logger.info(f"[{gc}] 自然语言随机乐曲: {text!r} -> 难度: {range_str!r}")
            await ack_message(event, bot)
            response = await generic_random_song(range_str, event.get_user_id(), get_message_id(event), adapter)
            await finish_with(response)
