from nonebot.adapters import Bot
from nonebot.adapters.onebot.v11 import GroupMessageEvent, MessageSegment
from nonebot.adapters.qq import GroupMessageCreateEvent
from nonebot.params import RegexGroup
from nonebot.plugin import on_regex, PluginMetadata

from src.plugin_routing import register_feature
from src.plugins.platform_adapter.sender import send_to_event

from .data_source import get_github_reposity_information

__plugin_meta__ = PluginMetadata(
    name="githubcard",
    description="检测GitHub仓库链接并自动发送卡片信息",
    usage='通过正则表达式检测Github链接',
    type='application',
    homepage='https://github.com/ElainaFanBoy/nonebot_plugin_githubcard',
    supported_adapters={"~onebot.v11", "~qq"},
    extra={
        "unique_name": "githubcard",
        "author": "Nanako <demo0929@vip.qq.com>",
        "version": "0.2.1",
    },
)

github = on_regex(r"https?://github\.com/([A-Za-z0-9-]+/[A-Za-z0-9_.-]+)", priority=10, block=False)
register_feature(github, "githubcard", passive=True, stateless=True)


@github.handle()
async def github_handle(bot: Bot, event: GroupMessageEvent | GroupMessageCreateEvent, match: tuple = RegexGroup()):
    image_url = await get_github_reposity_information("https://github.com/" + match[0])
    await send_to_event(bot, event, MessageSegment.image(image_url))
