from __future__ import annotations

import asyncio
import re

from tests.fixtures.qq import qq_message


def test_priconne_manual_validate_single_pending(app):
    from src.plugins.priconne import captcha

    captcha._pending.clear()
    req = captcha.ManualCaptchaRequest(
        token="abc123",
        challenge="challenge",
        gt="gt",
        userid="userid",
        event=asyncio.Event(),
    )
    captcha._pending[req.token] = req

    token = captcha.submit_manual_validate("validate-value")

    assert token == "abc123"
    assert req.validate == "validate-value"
    assert req.event.is_set()


def test_priconne_manual_validate_requires_token_when_multiple_pending(app):
    from src.plugins.priconne import captcha

    captcha._pending.clear()
    captcha._pending["one"] = captcha.ManualCaptchaRequest("one", "c", "gt", "u", asyncio.Event())
    captcha._pending["two"] = captcha.ManualCaptchaRequest("two", "c", "gt", "u", asyncio.Event())

    try:
        captcha.submit_manual_validate("validate-value")
    except ValueError as e:
        assert "多个等待中的验证码" in str(e)
    else:
        raise AssertionError("submit_manual_validate should require token with multiple pending requests")


def test_priconne_captcha_mode_toggle(app):
    from src.plugins.priconne import captcha

    captcha.set_captcha_auto(False)
    assert not captcha.is_captcha_auto_enabled()

    captcha.set_captcha_auto(True)
    assert captcha.is_captcha_auto_enabled()


async def test_should_show_verification_steps_in_the_account_holders_friend_chat(
    app, uuid_storage, qq_transport,
):
    from src.platform_identity import ProviderKey, resolve
    from src.qq_identity import OfficialIdentity
    from src.plugins.priconne import monitor_accounts as accounts
    from src.plugins.priconne.login import account_matcher

    # Arrange a pending login for the friend who requested it.
    bot, requests = qq_transport
    holder = qq_message(False, "/priconne.validate")
    another_friend = type(holder).model_validate({
        "id": "msg-0008",
        "timestamp": holder.timestamp,
        "content": "/priconne.validate",
        "author": {"id": "000124", "user_openid": "000124"},
    })
    who = OfficialIdentity(bot.self_id, holder.author.user_openid)
    async with uuid_storage.begin() as db:
        owner = await resolve(db, ProviderKey.official(who, "user"))
    link = "https://example.test/holder-verification"
    code = await accounts.open_challenge(owner, f"qq:{bot.self_id}:private", "login", link, ttl=120)

    # Act.
    async with app.test_matcher(account_matcher) as ctx:
        ctx.receive_event(bot, holder)
        ctx.receive_event(bot, another_friend)

    # Assert.
    [(holder_path, holder_reply), (other_path, other_reply)] = requests
    assert holder_path == "/v2/users/000123/messages"
    lines = holder_reply["content"].splitlines()
    assert len(lines) == 3, holder_reply["content"]
    deadline, url, instructions = lines
    assert 0 < int(re.fullmatch(r"请在 (\d+) 秒内打开链接完成会战账号验证。", deadline)[1]) <= 120
    assert url == link
    assert instructions == f"完成后在本好友私聊发送 /priconne.validate {code} <验证结果>。"
    assert other_path == "/v2/users/000124/messages"
    assert other_reply["content"] == (
        "本会话没有待处理的会战验证码。请在处理本次登录的 Bot 好友私聊查询。"
        "若已超时，请重新发起绑定或出刀监控。"
    )
