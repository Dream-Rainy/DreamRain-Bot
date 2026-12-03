from __future__ import annotations

import base64
import io
from typing import Any

from PIL import Image
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.adapters.qq import Bot as QQBot, Message as QQMessage, MessageSegment as QQSegment

from .capability import AdapterCapability, UnsupportedCapabilityError


def text(content: Any) -> MessageSegment:
    return MessageSegment.text(str(content))


def image(data: str | bytes) -> MessageSegment:
    return MessageSegment.image(data)


def at(user_id: int | str) -> MessageSegment:
    return MessageSegment.at(user_id)


def coerce_message(message: Any) -> Message:
    if isinstance(message, Message):
        return message
    if isinstance(message, MessageSegment):
        return Message(message)
    if isinstance(message, bytes):
        return Message(image(message))
    if isinstance(message, Image.Image):
        buffer = io.BytesIO()
        message.save(buffer, format="PNG")
        data = "base64://" + base64.b64encode(buffer.getvalue()).decode()
        return Message(image(data))
    if message is None:
        return Message()
    return Message(str(message))


def prepend_at(message: Any, user_id: int | str | None) -> Message:
    msg = coerce_message(message)
    if user_id is None:
        return msg
    return Message(at(user_id)) + Message(" ") + msg


async def to_qq_message(bot: QQBot, message: Any) -> QQMessage:
    if isinstance(message, (QQMessage, QQSegment)):
        return QQMessage(message)
    if isinstance(message, Image.Image):
        buffer = io.BytesIO()
        message.save(buffer, format="PNG")
        message = buffer.getvalue()
    if isinstance(message, bytes):
        return QQMessage(QQSegment.file_image(message))
    if isinstance(message, str):
        return QQMessage(QQSegment.text(message))
    if isinstance(message, (Message, MessageSegment)):
        from nonebot_plugin_alconna import UniMessage

        legacy = Message(message)
        if not legacy:
            return QQMessage()
        # A OneBot quote or mention carries a protocol-local ID, even when it is all digits.
        if legacy["reply"]:
            raise UnsupportedCapabilityError(AdapterCapability.MESSAGE_REFERENCE, "OneBot V11 → QQ")
        if legacy["at"]:
            raise UnsupportedCapabilityError(AdapterCapability.MENTION, "OneBot V11 → QQ")
        if any(s.type == "image" and str(s.data.get("file", "")).startswith("base64://") for s in legacy):
            out = QQMessage()
            for segment in legacy:
                file = segment.data.get("file")
                if segment.type == "image" and isinstance(file, str) and file.startswith("base64://"):
                    out.append(QQSegment.file_image(base64.b64decode(file[9:], validate=True)))
                else:
                    out.extend(await to_qq_message(bot, str(segment.data["text"]) if segment.type == "text" else segment))
            return out
        parts = UniMessage.generate_sync(message=legacy, adapter="OneBot V11")
        return await parts.export(bot=bot, fallback=False)
    raise TypeError(f"QQ 不支持发送 {type(message).__name__}")
