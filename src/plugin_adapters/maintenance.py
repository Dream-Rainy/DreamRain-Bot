"""Short, single-use confirmations for authenticated maintenance commands."""
from secrets import token_urlsafe

from cachetools import TTLCache


CONFIRMATION_SUFFIX = r"(?:\s+确认\s+([A-Za-z0-9_-]{1,64}))?"
_requests = TTLCache(maxsize=512, ttl=120)


def _scope(bot, event, command):
    return bot.adapter.get_name(), bot.self_id, event.get_session_id(), command


def preview_confirmation(bot, event, command, preview, summary):
    code = token_urlsafe(12)
    _requests[_scope(bot, event, command)] = code, preview
    return f"{summary}\n请在两分钟内发送 {command} 确认 {code}"


def consume_confirmation(bot, event, command, code):
    key = _scope(bot, event, command)
    pending = _requests.get(key)
    if pending is None or pending[0] != code:
        raise ValueError("确认码无效或已过期，请重新预览。")
    del _requests[key]
    return pending[1]
