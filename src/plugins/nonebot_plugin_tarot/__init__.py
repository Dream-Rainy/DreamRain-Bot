from nonebot import on_command, on_regex
from nonebot.adapters import Bot, Event
from nonebot.adapters.onebot.v11.event import GroupMessageEvent
from nonebot.matcher import Matcher
from nonebot.params import RegexGroup
from nonebot.adapters.qq import C2CMessageCreateEvent, GroupMessageCreateEvent
from nonebot.plugin import PluginMetadata

from src.command_syntax import command_pattern
from src.plugin_adapters.context import BOT_ADMIN
from src.plugin_routing import register_feature
from src.plugins.platform_adapter.sender import send_rendered, send_to_event
from src.qq_markdown import HelpItem, render_help_markdown

from .data_source import tarot_manager

__tarot_version__ = "v0.4.0.post4"
__tarot_usages__ = f'''
塔罗牌 {__tarot_version__}
[占卜] 随机选取牌阵进行占卜
[塔罗牌] 得到单张塔罗牌回应
[开启/启用/关闭/禁用]群聊转发 开启或关闭全局群聊转发'''.strip()

__plugin_meta__ = PluginMetadata(
    name="塔罗牌",
    description="塔罗牌！魔法占卜🔮",
    usage=__tarot_usages__,
    extra={
        "author": "KafCoppelia <k740677208@gmail.com>",
        "version": __tarot_version__
    }
)

divine = on_command(cmd="占卜", priority=7)
tarot = on_command(cmd="塔罗牌", priority=7)
register_feature(divine, "tarot", stateless=True)
register_feature(tarot, "tarot", stateless=True)
chain_reply_switch = on_regex(
    pattern=command_pattern(r"(开启|启用|关闭|禁用)群聊转发(?:模式)?"),
    permission=BOT_ADMIN, priority=7, block=True)
register_feature(chain_reply_switch, "tarot", stateless=True)


def _tarot_help_markdown(*, group: bool) -> str:
    return render_help_markdown(
        f"塔罗牌帮助（{__tarot_version__}）",
        [
            HelpItem("/占卜", "随机选取牌阵进行占卜", auto_send=True),
            HelpItem("/塔罗牌", "得到单张塔罗牌回应", auto_send=True),
        ],
        group=group,
        footer="管理员可使用「开启/关闭群聊转发」控制 OneBot 群聊合并转发模式。",
    )


@divine.handle()
async def general_divine(bot: Bot, matcher: Matcher, event: Event):
    arg: str = event.get_plaintext()

    if "帮助" in arg[-2:]:
        await send_rendered(
            bot,
            event,
            plain_text=__tarot_usages__,
            markdown=_tarot_help_markdown(group=isinstance(event, GroupMessageCreateEvent)),
        )
        await matcher.finish()

    await tarot_manager.divine(bot, matcher, event)


@tarot.handle()
async def _(bot: Bot, matcher: Matcher, event: Event):
    arg: str = event.get_plaintext()

    if "帮助" in arg[-2:]:
        await send_rendered(
            bot,
            event,
            plain_text=__tarot_usages__,
            markdown=_tarot_help_markdown(group=isinstance(event, GroupMessageCreateEvent)),
        )
        await matcher.finish()

    msg = await tarot_manager.onetime_divine()
    await send_to_event(bot, event, msg)


@chain_reply_switch.handle()
async def set_chain_reply(event: GroupMessageEvent | C2CMessageCreateEvent, group: tuple = RegexGroup()):
    enabled = group[0] in {"开启", "启用"}
    tarot_manager.switch_chain_reply(enabled)
    mode = "开启" if enabled else "关闭"
    if isinstance(event, C2CMessageCreateEvent):
        await chain_reply_switch.finish(f"OneBot 占卜群聊转发模式已{mode}。")
    await chain_reply_switch.finish(f"占卜群聊转发模式已{mode}~")
