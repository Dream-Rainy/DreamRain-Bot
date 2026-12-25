"""发送 BotResponse，QQ 官方 Bot 通过当前事件被动回复。"""

from __future__ import annotations

from collections.abc import Callable
from time import perf_counter
from typing import NoReturn
from weakref import WeakKeyDictionary

from nonebot import logger

from nonebot.adapters.qq import C2CMessageCreateEvent, GroupMessageCreateEvent, Message as QQMessage, MessageSegment as QQSegment
from nonebot.adapters.qq.exception import ActionFailed
from nonebot.adapters.qq.models import Action, Button, InlineKeyboard, InlineKeyboardRow, MessageKeyboard, Permission, RenderData
from nonebot.matcher import Matcher, current_bot, current_event
from nonebot_plugin_saa import MessageFactory, Text, Image as SaaImage, Reply
from nonebot_plugin_saa.adapters.onebot_v11 import OB11MessageId
from src.plugins.platform_adapter import send_to_event
from src.qq_markdown import markdown_command_choice, markdown_text

from ...shared.bot_response import BotResponse, CommandChoice
from ...shared.search.timing import log_qq_song_timing, stage


def _reply(message_id: int) -> Reply:
    return Reply(OB11MessageId(message_id=message_id))


def _build(response: BotResponse) -> list:
    segs: list = []
    if response.reply_to is not None:
        segs.append(_reply(int(response.reply_to)))
    if response.text is not None:
        segs.append(Text(response.text))
    if response.image is not None:
        segs.append(SaaImage(response.image))
    if response.suffix is not None:
        segs.append(Text(response.suffix))
    return segs


# A permission refusal is scoped to the connected bot and the group/C2C scene.
_keyboard_denied = WeakKeyDictionary()


def _command_choice_message(choices, *, group: bool) -> QQMessage:
    lines = ["找到多个结果，点选曲目后发送。" if group else "找到多个结果，点击对应指令查询。"]
    for item in choices.items:
        line = markdown_command_choice(f"{choices.command} {item.key}", item.label, group=group)
        lines.append(f"{line}　{item.detail}")
    if choices.footer:
        lines.append(choices.footer)
    return QQMessage(QQSegment.markdown("\n\n".join(lines)))


async def try_send_song_keyboard(
    bot, event, items: tuple[CommandChoice, ...], footer: str, *,
    payload_for: Callable[[CommandChoice], str], owner: str | None = None,
) -> bool:
    group = isinstance(event, GroupMessageCreateEvent)
    if not bot.bot_info.intent.interaction or group in _keyboard_denied.get(bot, ()):
        return False
    permission = Permission(type=0, specify_user_ids=[owner]) if owner is not None else Permission(type=2)
    lines = ["找到多个结果，点下方按钮查看曲卡。"]
    buttons = []
    for index, item in enumerate(items, 1):
        label = f"{index} · {item.title}"
        buttons.append(Button(
            id=f"song-{index}", render_data=RenderData(label=label, visited_label=label, style=1),
            action=Action(type=1, permission=permission, data=payload_for(item),
                          unsupport_tips="可按列表中的歌曲编号查歌"),
        ))
        lines.append(f"{index}. {markdown_text(item.label)}　{item.detail}")
    if footer:
        lines.append(footer)
    columns = 1 if len(buttons) <= 5 else 2
    rows = [InlineKeyboardRow(buttons=buttons[i:i + columns]) for i in range(0, len(buttons), columns)]
    message = QQMessage(QQSegment.markdown("\n\n".join(lines)))
    message.append(QQSegment.keyboard(MessageKeyboard(content=InlineKeyboard(rows=rows))))
    try:
        await send_to_event(bot, event, message)
    except ActionFailed as error:
        if error.code != 304057:
            raise
        _keyboard_denied.setdefault(bot, set()).add(group)
        logger.warning("QQ 拒绝自定义查歌键盘，错误码 {}，改用文字选歌", error.code)
        return False
    return True


async def send_qq_response(bot, event, response: BotResponse) -> None:
    if choices := response.choices:
        started = perf_counter()
        if not await try_send_song_keyboard(
            bot, event, choices.items, choices.footer,
            payload_for=lambda item: f"song:{choices.game}:{item.key}",
        ):
            await send_to_event(bot, event, _command_choice_message(
                choices, group=isinstance(event, GroupMessageCreateEvent),
            ))
        log_qq_song_timing(event, menu_send=perf_counter() - started)
        return
    if response.markdown and response.image is None:
        await send_to_event(bot, event, QQMessage(QQSegment.markdown(response.markdown)))
        return
    message = QQMessage()
    if response.text:
        message.append(QQSegment.text(response.text))
    if response.image is not None:
        message.append(QQSegment.file_image(response.image))
    if response.suffix:
        message.append(QQSegment.text(("\n" if response.text and response.image is None else "") + response.suffix))
    if message:
        await send_to_event(bot, event, message)


async def _send(response: BotResponse) -> None:
    event = current_event.get()
    if isinstance(event, (GroupMessageCreateEvent, C2CMessageCreateEvent)):
        await send_qq_response(current_bot.get(), event, response)
        return
    await MessageFactory(_build(response)).send()


async def finish_with(response: BotResponse) -> NoReturn:
    """发送 BotResponse 并结束当前 matcher。"""
    with stage("message.finish"):
        await _send(response)
        await Matcher.finish()


async def send_with(response: BotResponse) -> None:
    """在当前 matcher 中发送 BotResponse。"""
    with stage("message.send"):
        await _send(response)
