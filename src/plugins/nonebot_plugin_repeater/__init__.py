import re

from nonebot import on_message, logger
from nonebot.adapters import Bot
from nonebot.adapters.onebot.v11 import GroupMessageEvent
from src.plugin_adapters.context import GroupEvent
from src.plugin_adapters.storage import subject_keys
from src.plugin_routing import register_feature
from src.plugins.platform_adapter import identity

from . import config

m = on_message(priority=10, block=False)

register_feature(m, "repeater", native=True, passive=True)

last_message = {}
message_times = {}


# 消息预处理
def message_preprocess(message: str):
    raw_message = message
    contained_images = {}
    images = re.findall(r'\[CQ:image.*?]', message)
    for i in images:
        file_match = re.findall(r'file=([^,\]]+)', i)
        if file_match:
            contained_images[i] = file_match[0]
        else:
            logger.warning(f'[复读姬] 图片消息解析失败: {i}')
    for i, file_value in contained_images.items():
        message = message.replace(i, f'[{file_value}]')
    return message, raw_message


@m.handle()
async def repeater(bot: Bot, event: GroupEvent):
    allowed = config.repeater_group
    if not allowed:
        return
    message = event.get_message()
    raw = str(message)
    if raw in config.blacklist or not raw.strip():
        return
    subjects = await identity.dispatch_subjects(bot, event)
    room = subjects.group
    if "all" not in allowed:
        async with identity.get_session() as db:
            ids, aliases = await subject_keys(db, room, "group")
        keys = set(ids) | {a.external for a in aliases if a.provider == "onebot"}
        if not keys.intersection(map(str, allowed)):
            return
    comparable = message_preprocess(raw)[0] if isinstance(event, GroupMessageEvent) else raw
    count = message_times.get(room, 0) + 1 if last_message.get(room) == comparable else 1
    last_message[room], message_times[room] = comparable, count
    if count == config.shortest_times:
        await bot.send(event, message)
