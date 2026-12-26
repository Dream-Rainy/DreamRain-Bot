from __future__ import annotations

from enum import StrEnum
from typing import Any

from nonebot.adapters.onebot.v11 import Bot as OneBot
from nonebot.adapters.qq import Bot as QQBot


class AdapterCapability(StrEnum):
    EVENT_SEND = "event_send"
    GROUP_SEND = "group_send"
    PRIVATE_SEND = "private_send"
    IMAGE = "image"
    MENTION = "mention"
    MARKDOWN = "markdown"
    MESSAGE_REFERENCE = "message_reference"
    GROUP_MEMBER_INFO = "group_member_info"


class UnsupportedCapabilityError(RuntimeError):
    def __init__(self, capability: AdapterCapability, platform: str = "unknown") -> None:
        super().__init__(f"{platform} adapter does not support {capability.value}")
        self.capability = capability
        self.platform = platform


def get_capabilities(bot: Any) -> set[AdapterCapability]:
    capabilities = {AdapterCapability.EVENT_SEND}
    if hasattr(bot, "send_group_msg"):
        capabilities.add(AdapterCapability.GROUP_SEND)
    if hasattr(bot, "send_private_msg"):
        capabilities.add(AdapterCapability.PRIVATE_SEND)
    if hasattr(bot, "get_group_member_info"):
        capabilities.add(AdapterCapability.GROUP_MEMBER_INFO)

    if isinstance(bot, (OneBot, QQBot)):
        capabilities.update((AdapterCapability.IMAGE, AdapterCapability.MENTION))
    if isinstance(bot, OneBot):
        capabilities.add(AdapterCapability.MESSAGE_REFERENCE)
    if _supports_markdown(bot):
        capabilities.add(AdapterCapability.MARKDOWN)
    return capabilities


def _supports_markdown(bot: Any) -> bool:
    if isinstance(bot, QQBot):
        return True
    if isinstance(bot, OneBot):
        return False
    # Dynamic Bot.__getattr__ is not evidence that an arbitrary flag exists.
    if getattr(type(bot), "supports_markdown", False):
        return True
    instance_vars = getattr(bot, "__dict__", None)
    if isinstance(instance_vars, dict) and instance_vars.get("supports_markdown"):
        return True
    adapter = getattr(bot, "adapter", None)
    get_name = getattr(adapter, "get_name", None)
    if not callable(get_name):
        return False
    name = str(get_name()).strip().lower()
    if "onebot" in name:
        return False
    return name in {"qq", "qqguild", "qq official"} or name.startswith("qq")


def require_capability(bot: Any, capability: AdapterCapability) -> None:
    if capability not in get_capabilities(bot):
        adapter = getattr(bot, "adapter", None)
        name = getattr(adapter, "get_name", None)
        platform = str(name()).lower() if callable(name) else "unknown"
        raise UnsupportedCapabilityError(capability, platform)
