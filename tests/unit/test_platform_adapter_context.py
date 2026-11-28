from __future__ import annotations

from types import SimpleNamespace

from src.plugins.platform_adapter.context import PlatformContext, get_group_id, get_user_id


class DummyMessageEvent:
    user_id = "10001"
    group_id = "20002"
    message_id = 30003

    def get_plaintext(self) -> str:
        return "hello"


def test_context_reads_common_onebot_like_fields():
    ctx = PlatformContext.from_event(DummyMessageEvent())

    assert ctx.user_id == 10001
    assert ctx.group_id == 20002
    assert ctx.message_id == "30003"
    assert ctx.raw_message == "hello"
    assert ctx.is_group is True
    assert ctx.is_private is False


def test_context_reads_nested_chat_id_for_other_adapters():
    event = SimpleNamespace(
        chat=SimpleNamespace(id="9988"),
        user_id="7788",
        text="telegram text",
    )

    assert get_user_id(event) == 7788
    assert get_group_id(event) == 9988
    assert PlatformContext.from_event(event).raw_message == "telegram text"


def test_context_marks_private_when_group_is_missing():
    event = SimpleNamespace(user_id="1", raw_message="direct")
    ctx = PlatformContext.from_event(event)

    assert ctx.group_id is None
    assert ctx.is_group is False
    assert ctx.is_private is True


def test_qq_group_at_keeps_the_group_and_member_openids():
    from tests.fixtures.qq import qq_message

    event = qq_message(True, "/mai.song missing")

    ctx = PlatformContext.from_event(event)

    assert (ctx.platform, ctx.is_group, ctx.is_private) == ("qq", True, False)
    assert (ctx.group_id, ctx.user_id, ctx.message_id) == ("group-007", "member-A", "msg-0007")


def test_qq_private_keeps_leading_zeroes_in_the_friend_openid():
    from tests.fixtures.qq import qq_message

    event = qq_message(False, "/chuni.song 1")

    ctx = PlatformContext.from_event(event)

    assert (ctx.platform, ctx.is_group, ctx.is_private) == ("qq", False, True)
    assert (ctx.group_id, ctx.user_id, ctx.message_id) == (None, "000123", "msg-0007")


def test_official_numeric_openid_does_not_inherit_a_onebot_superuser():
    from nonebot.adapters.qq import Adapter
    from src.plugins.permission_admin.core import PermissionManager
    from src.plugins.permission_admin.privilege import PrivilegeLevel, resolve_user_level
    from tests.fixtures.qq import qq_message

    event = qq_message(False, "/mai.song 1")
    event.author.id = event.author.user_openid = "123"
    bot = SimpleNamespace(adapter=Adapter, config=SimpleNamespace(superusers={"123"}))

    level = resolve_user_level(event, PermissionManager(), bot)

    assert level == PrivilegeLevel.PRIVATE


def test_group_identity_keeps_the_receiving_app_and_the_member_scope(qq_transport):
    from tests.fixtures.qq import qq_message

    bot, _ = qq_transport
    event = qq_message(True, "/今天吃什么")

    ctx = PlatformContext.from_event(event, bot)

    assert (ctx.platform, ctx.bot_id, ctx.group_id, ctx.user_id) == (
        "qq", "test-app", "group-007", "member-A",
    )
