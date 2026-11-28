from nonebot.matcher import Matcher
from nonebot.adapters import Event
from nonebot.adapters.qq import C2CMessageCreateEvent
from nonebot.adapters.onebot.v11 import PrivateMessageEvent
from src.plugin_adapters.context import BOT_ADMIN, GROUP_ADMIN
from nonebot.permission import SUPERUSER, Permission
from nonebot_plugin_alconna import Alconna, Args, on_alconna
from nonebot_plugin_uninfo import Uninfo

from ..manager import MemeMode, meme_manager
from .utils import UserId, find_meme


def private_scene(event: Event):
    return isinstance(event, (PrivateMessageEvent, C2CMessageCreateEvent))


PERM_EDIT = BOT_ADMIN | GROUP_ADMIN | Permission(private_scene)
PERM_GLOBAL = BOT_ADMIN


block_matcher = on_alconna(
    Alconna("禁用表情", Args["meme_name", str]),
    block=True,
    priority=11,
    use_cmd_start=True,
    permission=PERM_EDIT,
)
unblock_matcher = on_alconna(
    Alconna("启用表情", Args["meme_name", str]),
    block=True,
    priority=11,
    use_cmd_start=True,
    permission=PERM_EDIT,
)
block_gl_matcher = on_alconna(
    Alconna("全局禁用表情", Args["meme_name", str]),
    block=True,
    priority=11,
    use_cmd_start=True,
    permission=PERM_GLOBAL,
)
unblock_gl_matcher = on_alconna(
    Alconna("全局启用表情", Args["meme_name", str]),
    block=True,
    priority=11,
    use_cmd_start=True,
    permission=PERM_GLOBAL,
)


@block_matcher.handle()
async def _(matcher: Matcher, user_id: UserId, meme_name: str):
    meme = await find_meme(matcher, meme_name)
    await meme_manager.set_access(user_id, meme.key, False)
    await matcher.finish(f"表情 {meme.key} 禁用成功")


@unblock_matcher.handle()
async def _(matcher: Matcher, user_id: UserId, meme_name: str):
    meme = await find_meme(matcher, meme_name)
    await meme_manager.set_access(user_id, meme.key, True)
    await matcher.finish(f"表情 {meme.key} 启用成功")


@block_gl_matcher.handle()
async def _(matcher: Matcher, meme_name: str):
    meme = await find_meme(matcher, meme_name)
    await meme_manager.change_mode(MemeMode.WHITE, meme.key)
    await matcher.finish(f"表情 {meme.key} 已设为白名单模式")


@unblock_gl_matcher.handle()
async def _(matcher: Matcher, meme_name: str):
    meme = await find_meme(matcher, meme_name)
    await meme_manager.change_mode(MemeMode.BLACK, meme.key)
    await matcher.finish(f"表情 {meme.key} 已设为黑名单模式")
