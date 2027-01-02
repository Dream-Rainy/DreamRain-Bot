"""Event-scoped capabilities shared by the entertainment matchers."""
from typing import Annotated

from nonebot.adapters import Bot, Event
from nonebot.adapters.onebot.v11 import GroupMessageEvent, PrivateMessageEvent
from nonebot.adapters.qq import C2CMessageCreateEvent, GroupMessageCreateEvent
from nonebot.params import Depends
from nonebot.permission import Permission, SUPERUSER

from src import qq_identity as proof
from src.plugins.platform_adapter import identity

GroupEvent = GroupMessageEvent | GroupMessageCreateEvent


async def group_subjects(bot: Bot, event: GroupEvent):
    return await identity.dispatch_subjects(bot, event)


Group = Annotated[identity.EventSubjects, Depends(group_subjects)]


async def is_admin(bot: Bot, event: GroupEvent):
    if isinstance(event, GroupMessageCreateEvent):
        return event.author.member_role in {"owner", "admin"}
    return event.sender.role in {"admin", "owner"} or await SUPERUSER(bot, event)


async def is_superuser(bot: Bot, event: Event):
    if isinstance(event, C2CMessageCreateEvent):
        return proof.official_superuser(bot, event)
    if isinstance(event, GroupMessageCreateEvent):
        return False
    return await SUPERUSER(bot, event)


async def is_private_superuser(bot: Bot, event: Event):
    if isinstance(event, C2CMessageCreateEvent) or (
        isinstance(event, PrivateMessageEvent) and event.sub_type == "friend"
    ):
        return await is_superuser(bot, event)
    return False


GROUP_ADMIN = Permission(is_admin)
BOT_ADMIN = Permission(is_superuser)
PRIVATE_BOT_ADMIN = Permission(is_private_superuser)


async def enable_push_address(bot: Bot, event: GroupEvent):
    if isinstance(event, GroupMessageCreateEvent):
        await proof.native_group(proof.OfficialIdentity.from_event(bot, event))
