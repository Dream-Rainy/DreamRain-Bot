"""Short-lived requests for a defense screenshot after a bjjc command."""

from cachetools import TTLCache

from src.plugins.platform_adapter.context import get_platform
from src.plugins.platform_adapter.identity import dispatch_subjects


SCREENSHOT_TIMEOUT = 60
_Conversation = tuple[str, str, str | None, str]
waiting_for_screenshot: TTLCache[_Conversation, bool] = TTLCache(
    maxsize=4096, ttl=SCREENSHOT_TIMEOUT,
)


async def conversation(bot, event) -> _Conversation:
    subjects = await dispatch_subjects(bot, event)
    return get_platform(bot, event), bot.self_id, subjects.group, subjects.user
