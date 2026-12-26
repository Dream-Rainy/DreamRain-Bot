from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.plugins.platform_adapter.capability import AdapterCapability, get_capabilities
from src.plugins.platform_adapter.sender import send_rendered


class DynamicBot:
    def __init__(self, adapter_name: str) -> None:
        self.adapter = SimpleNamespace(get_name=lambda: adapter_name)
        self.sent: list[object] = []

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        return lambda *args, **kwargs: None

    async def send(self, *, event, message):
        self.sent.append(message)
        return message


class MarkdownBot(DynamicBot):
    def __init__(self, adapter_name: str = "QQ", *, fail_markdown: bool = False) -> None:
        super().__init__(adapter_name)
        self.fail_markdown = fail_markdown

    def build_markdown_message(self, markdown: str):
        return ("markdown", markdown)

    async def send(self, *, event, message):
        if isinstance(message, tuple) and self.fail_markdown:
            raise RuntimeError("markdown rejected")
        return await super().send(event=event, message=message)


class Event:
    user_id = 123


def test_onebot_adapter_has_no_markdown_even_with_dynamic_attributes():
    bot = DynamicBot("OneBot V11")

    capabilities = get_capabilities(bot)

    assert AdapterCapability.EVENT_SEND in capabilities
    assert AdapterCapability.MARKDOWN not in capabilities


def test_official_qq_adapter_declares_markdown():
    bot = DynamicBot("QQ")

    capabilities = get_capabilities(bot)

    assert AdapterCapability.MARKDOWN in capabilities


@pytest.mark.asyncio
async def test_send_rendered_prefers_markdown_when_supported():
    bot = MarkdownBot()

    await send_rendered(
        bot,
        Event(),
        plain_text="纯文本榜单",
        markdown="## Markdown 榜单",
    )

    assert bot.sent == [("markdown", "## Markdown 榜单")]


@pytest.mark.asyncio
async def test_send_rendered_falls_back_to_plain_text_when_markdown_send_fails():
    bot = MarkdownBot(fail_markdown=True)

    await send_rendered(
        bot,
        Event(),
        plain_text="纯文本榜单",
        markdown="## Markdown 榜单",
    )

    assert len(bot.sent) == 1
    assert str(bot.sent[0]) == "纯文本榜单"


@pytest.mark.asyncio
async def test_send_rendered_uses_plain_text_when_markdown_unsupported():
    bot = DynamicBot("OneBot V11")

    await send_rendered(
        bot,
        Event(),
        plain_text="纯文本榜单",
        markdown="## Markdown 榜单",
    )

    assert len(bot.sent) == 1
    assert str(bot.sent[0]) == "纯文本榜单"
