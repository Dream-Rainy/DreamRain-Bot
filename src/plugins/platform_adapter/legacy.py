"""Translate verified business identifiers at legacy plugin boundaries."""
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.adapters.qq import C2CMessageCreateEvent, GroupMessageCreateEvent

from src.command_syntax import strip_command_start
from src.qq_identity import BindingError, OfficialIdentity, group_by_number, legacy_user


def command_text(event, *, normalize_onebot=False):
    text = event.get_plaintext().strip()
    return strip_command_start(text) if normalize_onebot or isinstance(event, (GroupMessageCreateEvent, C2CMessageCreateEvent)) else text


async def command_message(bot, event, *, text=None, legacy_mentions=True):
    if not isinstance(event, (GroupMessageCreateEvent, C2CMessageCreateEvent)):
        return event.get_message()
    msg = Message(MessageSegment.text(command_text(event) if text is None else text))
    for attachment in event.attachments or ():
        if attachment.url and attachment.content_type.startswith("image/"):
            msg.append(MessageSegment("image", {"file": attachment.url, "url": attachment.url}))
    if not legacy_mentions:
        return msg
    for m in (event.mentions or ()) if isinstance(event, GroupMessageCreateEvent) else ():
        if m.scope == "single" and m.is_you:
            continue
        if m.scope != "single" or m.bot:
            raise BindingError("请仅 @ 已核验的群成员。")
        qq = await legacy_user(OfficialIdentity(bot.self_id, m.member_openid, event.group_openid))
        if qq is None:
            raise BindingError("被 @ 的成员尚未绑定旧 QQ。")
        msg.append(MessageSegment.at(qq))
    return msg


class OfficialGroupMembers:
    """Serve the member lookup used by legacy services from the verified QQ group."""
    def __init__(self, bot, *, group_openid=None):
        self.group_openid = group_openid
        self.bot = bot
        self.self_id = bot.self_id

    async def get_group_member_info(self, *, group_id, user_id, **kwargs):
        from . import identity
        from src.platform_identity import ProviderKey

        room = self.group_openid
        if str(group_id).isdecimal() and str(group_id) != room:
            group = await group_by_number(group_id)
            if not group or group.app_id != self.self_id or (room and room != group.group_openid):
                raise BindingError("无法核验该群。")
            room = group.group_openid
        if not room:
            raise BindingError("无法核验该群。")
        async with identity.get_session() as db, db.begin():
            user = (await identity.verified_user(db, number=str(user_id)) if str(user_id).isdecimal()
                    else str(user_id))
            scope = ProviderKey.official_user_scope(self.self_id, room)
            member = await identity.provider_address(db, user, "user", "qq", scope)
        if not member:
            raise BindingError("成员尚未在该群绑定。")
        try:
            profile = await self.bot.get_group_member(group_openid=room, member_openid=member)
        except Exception as exc:
            from src.qq_group_members import (
                is_observed_group_member,
                is_qq_group_api_unavailable,
                observed_member_nicknames,
            )

            if is_qq_group_api_unavailable(exc) and await is_observed_group_member(
                self.self_id, room, member
            ):
                nicks = await observed_member_nicknames(self.self_id, room, [member])
                return {
                    "user_id": user_id,
                    "nickname": nicks.get(member) or str(user_id),
                    "card": "",
                    "role": "member",
                }
            raise
        if profile.member_openid != member or profile.bot:
            raise BindingError("群成员身份不匹配。")
        return {"user_id": user_id, "nickname": profile.username or str(user_id),
                "card": "", "role": profile.member_role}
