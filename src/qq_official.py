"""QQ 官方 Bot 首期接入，处理群查歌命令和好友私聊。"""

import re

from nonebot.adapters.qq import Bot, C2CMessageCreateEvent, GroupAtMessageCreateEvent, GroupMessageCreateEvent
from nonebot.adapters.qq.event import (
    Event,
    GroupAddRobotEvent,
    GroupDelRobotEvent,
    GroupMemberAddEvent,
    GroupMemberRemoveEvent,
    InteractionCreateEvent,
    register_event_class,
)
from nonebot.adapters.qq.models.qq import GroupMemberAuthor
from nonebot.message import event_preprocessor

from src.command_syntax import command_start, strip_command_start
from src.qq_identity import record_group_presence, store_ready
from nonebot.adapters.onebot.v11 import Adapter as OneBotAdapter, GroupMessageEvent, PrivateMessageEvent


class QQGroupMemberAuthor(GroupMemberAuthor):
    # adapter-qq 1.7.4 的作者模型尚未声明腾讯下发的群名片。
    member_nickname: str | None = None


class _GameAccountLog:
    def get_event_description(self):
        if re.match(r"(?:绑定账号|priconne\.validate|公主连结验证码|自动报刀验证码)\s", strip_command_start(self.get_plaintext().lstrip()), re.I):
            return "[会战账号验证内容已隐藏]"
        return super().get_event_description()


class _PrivateGameLog(_GameAccountLog, PrivateMessageEvent):
    pass


class _GroupGameLog(_GameAccountLog, GroupMessageEvent):
    pass


OneBotAdapter.event_models.add_model(_PrivateGameLog, _GroupGameLog)


class _BindingLog(_GameAccountLog):
    def get_event_description(self):
        if re.search(r"(?<!\w)/?openid\s+(?:email|confirm)\b", strip_command_start(self.get_plaintext().lstrip()), re.IGNORECASE):
            return f"Message {self.id}: [身份核验内容已隐藏]"
        return super().get_event_description()


@register_event_class
class QQPrivateMessageEvent(_BindingLog, C2CMessageCreateEvent):
    """Hide private recovery codes before NoneBot logs the incoming event."""


@register_event_class
class QQGroupAtEvent(_BindingLog, GroupAtMessageCreateEvent):
    # 两种群事件都只保证 group_openid，adapter-qq 1.7.4 还要求旧 group_id。
    group_id: str | None = None
    author: QQGroupMemberAuthor


@register_event_class
class QQGroupMessageEvent(_BindingLog, GroupMessageCreateEvent):
    group_id: str | None = None
    author: QQGroupMemberAuthor


@event_preprocessor
async def _strip_group_bot_mention(bot: Bot, event: GroupMessageCreateEvent) -> None:
    # adapter-qq 1.7.4 有时保留群 @ 的首段，NoneBot 的命令前缀只匹配文本。
    message = event.get_message()
    if not message or message[0].type != "mention_user":
        return
    mention = message[0].data
    if mention.get("is_bot") or mention["user_id"] == bot.self_info.id:
        message.pop(0)
        if message and message[0].is_text():
            message[0].data["text"] = message[0].data["text"].lstrip()


@event_preprocessor
async def observe_group_robot_membership(bot: Bot, event: GroupAddRobotEvent | GroupDelRobotEvent):
    present = isinstance(event, GroupAddRobotEvent)
    if store_ready():
        await record_group_presence(
            bot.self_id, event.group_openid, present=present,
            observed_at=int(event.timestamp.timestamp() * 1_000_000),
        )
    if not present:
        from src.qq_group_members import mark_group_members_absent

        await mark_group_members_absent(bot.self_id, event.group_openid)


@event_preprocessor
async def observe_group_member_activity(
    bot: Bot,
    event: (
        GroupMessageCreateEvent
        | GroupAtMessageCreateEvent
        | GroupMemberAddEvent
        | GroupMemberRemoveEvent
        | InteractionCreateEvent
    ),
):
    from src.qq_group_members import record_observed_member

    if isinstance(event, (GroupMessageCreateEvent, GroupAtMessageCreateEvent)):
        group_openid = getattr(event, "group_openid", None)
        author = getattr(event, "author", None)
        member_openid = getattr(author, "member_openid", None)
        nickname = getattr(author, "member_nickname", None) or getattr(author, "username", None)
        if group_openid and member_openid:
            await record_observed_member(
                bot.self_id,
                group_openid,
                member_openid,
                present=True,
                nickname=nickname,
            )
    elif isinstance(event, (GroupMemberAddEvent, GroupMemberRemoveEvent)):
        await record_observed_member(
            bot.self_id,
            event.group_openid,
            event.member_openid,
            present=isinstance(event, GroupMemberAddEvent),
            force=True,
        )
    elif isinstance(event, InteractionCreateEvent) and event.chat_type == 1:
        group_openid = getattr(event, "group_openid", None)
        member_openid = getattr(event, "group_member_openid", None)
        if group_openid and member_openid:
            await record_observed_member(
                bot.self_id,
                group_openid,
                member_openid,
                present=True,
            )


def is_qq_command_event(event: Event, starts, *, allow_targets=False, bare_targets=False) -> bool:
    if isinstance(event, (GroupAtMessageCreateEvent, C2CMessageCreateEvent)):
        return True
    if not isinstance(event, GroupMessageCreateEvent):
        return False
    if any(m.scope == "single" and m.is_you for m in event.mentions or ()):
        return True
    text = event.content.lstrip()
    if not text or text.startswith("<@"):
        return False
    start = command_start(text, starts)
    if event.mentions:
        return start is not None and allow_targets and (bool(start) or bare_targets)
    return start is not None
