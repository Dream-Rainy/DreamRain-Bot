from types import SimpleNamespace

import nonebot
import pytest
from nonebot.adapters.onebot.v11 import (
    Adapter as OneBotAdapter,
    Bot as OneBotBot,
    PrivateMessageEvent,
)

from src.qq_identity import OfficialIdentity
from tests.nonebot.test_arcade_queries import _group_event
from tests.nonebot.test_entertainment import full_group


@pytest.fixture(autouse=True)
def _isolated_routing_db(seeded_song_db):
    return seeded_song_db


class FakeUplink:
    def __init__(self, ack=None, *, connected=True):
        self.connected = connected
        self.ack = ack or {"ok": True, "data": {}, "detail": ""}
        self.events = []

    async def send_event(self, event_name, payload, *, timeout=None):
        self.events.append((event_name, payload, timeout))
        return self.ack


def _private_event(text, message_id):
    data = _group_event(text, message_id).model_dump()
    data.pop("group_id")
    data.update(message_type="private", sub_type="friend", message_id=message_id)
    return PrivateMessageEvent(**data)


async def _onebot_subject(sessions):
    from src.plugins.platform_adapter import identity

    async with sessions.begin() as db:
        return await identity.verified_user(db, number="123")


async def _qq_subject(sessions, bot, event):
    from src.plugins.platform_adapter import identity

    who = OfficialIdentity(
        bot.self_id,
        event.author.member_openid,
        event.group_openid,
    )
    async with sessions.begin() as db:
        return await identity.verified_user(db, who=who)


async def _dispatch(
    app,
    uuid_storage,
    qq_transport,
    monkeypatch,
    *,
    transport,
    text,
    ack=None,
    connected=True,
    message_id=901,
):
    nonebot.require("src.plugins.management")
    from src.plugins import management

    sent = []

    async def send(bot, event, message):
        sent.append(message)

    uplink = FakeUplink(ack, connected=connected)
    monkeypatch.setattr(management, "send_to_event", send)
    monkeypatch.setattr(management, "uplink", uplink)
    monkeypatch.setattr(management.config, "management_web_enabled", True)
    monkeypatch.setattr(
        management.config,
        "management_web_relay_url",
        "https://manage.example",
    )

    async def _onebot_call_api(adapter, caller, api, **data):
        if api == "get_group_info":
            return {"group_id": int(data.get("group_id", 456)), "group_name": "test"}
        raise NotImplementedError(api)

    if transport == "onebot_group":
        event = _group_event(text, message_id)
        expected_subject = await _onebot_subject(uuid_storage)
        monkeypatch.setattr(OneBotAdapter, "_call_api", _onebot_call_api)
        bot = OneBotBot(OneBotAdapter(nonebot.get_driver()), "10000")
        async with app.test_matcher(management.web_command) as ctx:
            ctx.receive_event(bot, event)
        identity = {
            "subject_uuid": expected_subject,
            "adapter": "onebot",
            "bot_id": "10000",
            "platform_id": "123",
            "legacy_qq": "123",
            "display_name": "tester",
            "external_label": "QQ 123",
        }
    elif transport == "onebot_private":
        event = _private_event(text, message_id)
        expected_subject = await _onebot_subject(uuid_storage)
        monkeypatch.setattr(OneBotAdapter, "_call_api", _onebot_call_api)
        bot = OneBotBot(OneBotAdapter(nonebot.get_driver()), "10000")
        async with app.test_matcher(management.web_command) as ctx:
            ctx.receive_event(bot, event)
        identity = {
            "subject_uuid": expected_subject,
            "adapter": "onebot",
            "bot_id": "10000",
            "platform_id": "123",
            "legacy_qq": "123",
            "display_name": "tester",
            "external_label": "QQ 123",
        }
    else:
        official, _ = qq_transport
        event = full_group(official, text, str(message_id))
        expected_subject = await _qq_subject(uuid_storage, official, event)
        async with app.test_matcher(management.web_command) as ctx:
            ctx.receive_event(official, event)
        identity = {
            "subject_uuid": expected_subject,
            "adapter": "qq",
            "bot_id": "test-app",
            "platform_id": "member-A",
            "legacy_qq": None,
            "display_name": "member-A",
            "external_label": "qq:member-A",
        }

    return SimpleNamespace(
        sent=sent,
        uplink=uplink,
        management=management,
        identity=identity,
    )


@pytest.mark.parametrize("private", [False, True])
async def test_management_command_returns_fixed_entry_in_group_and_private(app, monkeypatch, private):
    # Arrange
    nonebot.require("src.plugins.management")
    from src.plugins import management

    sent = []

    async def send(bot, event, message):
        sent.append(message)

    monkeypatch.setattr(management, "send_to_event", send)
    monkeypatch.setattr(management.config, "management_web_enabled", True)
    monkeypatch.setattr(
        management.config,
        "management_web_relay_url",
        "https://manage.example/",
    )
    event = (
        _private_event("/管理后台", 902)
        if private
        else _group_event("/管理后台", 902)
    )

    # Act
    async with app.test_matcher(management.command) as ctx:
        adapter = ctx.create_adapter(base=OneBotAdapter)
        bot = ctx.create_bot(
            base=OneBotBot,
            adapter=adapter,
            self_id="10000",
        )
        ctx.receive_event(bot, event)

    # Assert
    assert len(sent) == 1
    assert "https://manage.example/manage/" in sent[0]
    assert "/web bind <验证码>" in sent[0]
    assert "临时" not in sent[0] and "#" not in sent[0]
    assert not management.portal.sessions.members


@pytest.mark.parametrize("transport", ["onebot_group", "onebot_private", "qq_group"])
async def test_web_bind_sends_identity_event_and_reply(
    app,
    uuid_storage,
    qq_transport,
    monkeypatch,
    transport,
):
    # Arrange
    ack = {"ok": True, "data": {"username": "Alice"}, "detail": ""}

    # Act
    result = await _dispatch(
        app,
        uuid_storage,
        qq_transport,
        monkeypatch,
        transport=transport,
        text="/web bind ABCD-2345",
        ack=ack,
    )

    # Assert
    assert len(result.uplink.events) == 1
    event_name, payload, timeout = result.uplink.events[0]
    assert event_name == "bind.submit"
    assert payload == {"code": "ABCD-2345", **result.identity}
    assert timeout is None
    assert result.sent == [
        "已核验身份，请回到管理后台网页点击【确认绑定】以完成与账号 Alice 的绑定。"
    ]


@pytest.mark.parametrize("transport", ["onebot_group", "onebot_private", "qq_group"])
async def test_web_reset_sends_subject_and_reply(
    app,
    uuid_storage,
    qq_transport,
    monkeypatch,
    transport,
):
    # Arrange
    ack = {"ok": True, "data": {"username": "Alice"}, "detail": ""}

    # Act
    result = await _dispatch(
        app,
        uuid_storage,
        qq_transport,
        monkeypatch,
        transport=transport,
        text="/web reset WXYZ-6789",
        ack=ack,
    )

    # Assert
    event_name, payload, _ = result.uplink.events[0]
    assert event_name == "reset.submit"
    assert payload == {
        "code": "WXYZ-6789",
        "subject_uuid": result.identity["subject_uuid"],
    }
    assert result.sent == [
        "已核验账号 Alice 的密码重置请求，请回到管理后台网页设置新密码。"
    ]


@pytest.mark.parametrize("transport", ["onebot_group", "onebot_private", "qq_group"])
async def test_web_status_reports_bound_state(
    app,
    uuid_storage,
    qq_transport,
    monkeypatch,
    transport,
):
    # Arrange
    ack = {
        "ok": True,
        "data": {"bound": True, "username": "Alice", "bound_at": "2026-01-01T00:00:00+00:00"},
        "detail": "",
    }

    # Act
    result = await _dispatch(
        app,
        uuid_storage,
        qq_transport,
        monkeypatch,
        transport=transport,
        text="/web status",
        ack=ack,
    )

    # Assert
    event_name, payload, _ = result.uplink.events[0]
    assert event_name == "bind.status"
    assert payload == {"subject_uuid": result.identity["subject_uuid"]}
    assert result.sent == ["当前身份已绑定管理后台账号：Alice"]


@pytest.mark.parametrize("transport", ["onebot_group", "onebot_private", "qq_group"])
async def test_web_unbind_reports_unbound_state(
    app,
    uuid_storage,
    qq_transport,
    monkeypatch,
    transport,
):
    # Arrange
    ack = {"ok": True, "data": {"unbound": True, "username": "Alice"}, "detail": ""}

    # Act
    result = await _dispatch(
        app,
        uuid_storage,
        qq_transport,
        monkeypatch,
        transport=transport,
        text="/web unbind",
        ack=ack,
    )

    # Assert
    event_name, payload, _ = result.uplink.events[0]
    assert event_name == "bind.unbind"
    assert payload == {"subject_uuid": result.identity["subject_uuid"]}
    assert result.sent == ["已解除与管理后台账号 Alice 的绑定。"]


@pytest.mark.parametrize("command", ["/web", "/web help"])
async def test_web_help_returns_entry_and_bind_usage(app, uuid_storage, monkeypatch, command):
    # Arrange
    nonebot.require("src.plugins.management")
    from src.plugins import management

    sent = []

    async def send(bot, event, message):
        sent.append(message)

    monkeypatch.setattr(management, "send_to_event", send)
    monkeypatch.setattr(management.config, "management_web_relay_url", "https://manage.example")
    event = _group_event(command, 903)

    # Act
    async with app.test_matcher(management.web_command) as ctx:
        adapter = ctx.create_adapter(base=OneBotAdapter)
        bot = ctx.create_bot(
            base=OneBotBot,
            adapter=adapter,
            self_id="10000",
        )
        ctx.receive_event(bot, event)

    # Assert
    assert "https://manage.example/manage/" in sent[0]
    for usage in ("/web bind <验证码>", "/web reset <验证码>", "/web status", "/web unbind"):
        assert usage in sent[0]


async def test_web_command_reports_disconnected_uplink(app, monkeypatch):
    # Arrange
    nonebot.require("src.plugins.management")
    from src.plugins import management

    sent = []

    async def send(bot, event, message):
        sent.append(message)

    uplink = FakeUplink(connected=False)
    monkeypatch.setattr(management, "send_to_event", send)
    monkeypatch.setattr(management, "uplink", uplink)
    monkeypatch.setattr(management.config, "management_web_enabled", True)
    monkeypatch.setattr(management.config, "management_web_relay_url", "https://manage.example")
    event = _private_event("/web bind ABCD-2345", 904)

    # Act
    async with app.test_matcher(management.web_command) as ctx:
        adapter = ctx.create_adapter(base=OneBotAdapter)
        bot = ctx.create_bot(
            base=OneBotBot,
            adapter=adapter,
            self_id="10000",
        )
        ctx.receive_event(bot, event)

    # Assert
    assert uplink.events == []
    assert sent == ["管理后台暂未连接，请稍后再试。"]
