from importlib import import_module

import pytest
from nonebot.adapters.qq.models.payload import Dispatch

from tests.fixtures.qq import qq_message
from tests.nonebot.test_binding_only_groups import onebot_wire


@pytest.mark.parametrize("kind", ["GROUP_AT_MESSAGE_CREATE", "GROUP_MESSAGE_CREATE"])
def test_should_expose_both_sender_names_when_decoding_a_group_message(qq_transport, kind):
    import_module("src.qq_official")  # Register the same event types as the bot entry point.
    bot, _ = qq_transport
    data = qq_message(True, "今天有空").model_dump()
    data["author"].update(username="星野", member_nickname="值班员")
    dispatch = Dispatch.model_validate({"op": 0, "t": kind, "d": data})

    event = bot.adapter.payload_to_event(dispatch)

    assert (event.author.username, event.author.member_nickname) == ("星野", "值班员")


@pytest.mark.parametrize(("group", "expected"), [
    (False, {"AppID test-app", "user_openid 000123", '["test-app","c2c","000123"]'}),
    (True, {"AppID test-app", "group_openid group-007", "member_openid member-A", '["test-app","group","group-007","member-A"]'}),
])
async def test_openid_returns_the_authenticated_scoped_identity(app, qq_transport, loaded_openid, seeded_song_db, group, expected):
    bot, sent = qq_transport
    async with app.test_matcher(list(loaded_openid.matcher)) as ctx:
        ctx.receive_event(bot, qq_message(group, "/openid"))
    assert len(sent) == 1
    body = sent[0][1]
    text = body["markdown"]["content"] if body.get("msg_type") == 2 else body["content"]
    assert expected <= set(text.splitlines())


async def test_account_list_uses_the_verified_binding_from_a_private_message(uuid_storage, app, qq_transport, loaded_chiffon_bot, loaded_openid, seeded_song_db):
    from arcade_helper.storage.tortoise import TortoiseAccountStore
    from src.qq_identity import OfficialIdentity, issue_account

    who = OfficialIdentity("test-app", "000123")
    await TortoiseAccountStore().upsert_provider_account(identity_platform="qq", identity_account_key="34567",
        provider="lxns", account_key="existing", account_json={}, account_name="已有玩家")
    code = await issue_account("34567", who)
    bot, sent = qq_transport

    async with app.test_matcher([*loaded_openid.matcher, *loaded_chiffon_bot.matcher]) as ctx:
        ctx.receive_event(bot, qq_message(False, "/openid confirm " + code))
        ctx.receive_event(bot, qq_message(False, "/acc.list"))

    assert [r["content"] for _, r in sent] == ["身份绑定成功。", "已绑定账号：\n- existing *  "]


async def test_old_bot_requires_a_native_mention_of_itself_to_accept_the_group_proof(seeded_song_db, loaded_openid, uuid_storage):
    from nonebot.adapters.onebot.v11 import Message, MessageSegment
    from unittest.mock import AsyncMock
    from tests.nonebot.test_arcade_queries import _group_event
    from src.plugins.openid import observe_binding, GROUP_PROOF
    from src import qq_identity as links

    admin = links.OfficialIdentity("test-app", "admin", "room")
    code = await links.start_group("456", "789", "10000", admin.app, admin.group)
    proof = await links.prepare_group(code, admin, "old-bot-member", "123")
    bot = AsyncMock()
    bot.self_id = "10000"
    event = _group_event(GROUP_PROOF + proof, 1)
    for target in ("98765", "10000"):
        event.original_message = Message(event.message) + MessageSegment.at(target)
        await observe_binding(bot, event)
        assert bool(await links.group_by_number("456")) == (target == "10000")


async def test_recovery_code_delivery_requires_the_scoped_operator(app, seeded_song_db, qq_transport, loaded_openid, monkeypatch):
    from src import qq_identity as links

    who = links.OfficialIdentity("test-app", "member-A", "group-007")
    request = await links.recovery_request(who, "12345")
    bot, replies = qq_transport
    message = "/openid issue " + request + " 12345"
    monkeypatch.setattr(bot.config, "superusers", {"000123"})
    async with app.test_matcher(list(loaded_openid.matcher)) as ctx:
        ctx.receive_event(bot, qq_message(False, message))
    assert [data["content"] for _, data in replies] == ["此操作需要当前应用的超管私聊。"]

    monkeypatch.setattr(bot.config, "superusers", {"qq:test-app:000123", "qq:test-app:member-A"})
    async with app.test_matcher(list(loaded_openid.matcher)) as ctx:
        ctx.receive_event(bot, qq_message(True, message))
    assert replies[-1][1]["content"] == "此操作需要当前应用的超管私聊。"

    async with app.test_matcher(list(loaded_openid.matcher)) as ctx:
        ctx.receive_event(bot, qq_message(False, message))
    import re
    code = re.search(r"/openid confirm ([\w-]{24})", replies[-1][1]["content"])[1]
    await links.confirm_account(code, who)
    assert await links.legacy_user(who) == "12345"


@pytest.mark.parametrize("command", ["/acc.bind", "/mai.bind"])
async def test_conflicting_friend_code_is_reported_without_changing_ownership(app, seeded_song_db, qq_transport, loaded_chiffon_bot, command):
    from src import qq_identity as links
    from src.plugins.chiffon_bot.integrations.lxns.client import lxns_client
    from arcade_helper.users import PlatformIdentity

    friend = "100020003000400"
    owner = PlatformIdentity.qq("45678")
    await lxns_client.data.users.bind_lxns_by_friend_code(identity=owner, friend_code=friend)
    who = links.OfficialIdentity("test-app", "000123")
    await links.confirm_account(await links.issue_account("12345", who), who)
    bot, replies = qq_transport

    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(bot, qq_message(False, command + " " + friend))

    assert [data["content"] for _, data in replies] == ["该 LXNS 账号已绑定其他用户。"]
    assert await lxns_client.data.users.has_lxns_account(owner)


async def test_old_bot_does_not_answer_an_official_group_confirmation(app, seeded_song_db, loaded_openid):
    from nonebot.adapters.onebot.v11 import Adapter, Bot
    from tests.nonebot.test_arcade_queries import _group_event

    event = _group_event("/openid group-confirm some-request", 19)
    async with app.test_matcher(list(loaded_openid.matcher)) as ctx:
        adapter = ctx.create_adapter(base=Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter, self_id="10000")
        ctx.receive_event(bot, event)


async def test_should_restore_the_old_uuid_and_lxns_from_a_private_qq_email(
    app, loaded_chiffon_bot, loaded_openid, seeded_song_db, qq_transport, uuid_storage, qq_mailbox,
):
    import re
    from arcade_helper.storage.tortoise import TortoiseAccountStore
    from src.platform_identity import ProviderKey, active, resolve
    from src.plugins.platform_adapter.identity import subjects_for_event

    bot, replies = qq_transport
    await TortoiseAccountStore().upsert_provider_account(
        identity_platform="qq", identity_account_key="34567", provider="lxns",
        account_key="mail-player", account_json={}, account_name="旧玩家",
    )
    async with uuid_storage.begin() as session:
        old = await resolve(session, ProviderKey.onebot("user", "34567"))
    event = qq_message(False, "/openid email 34567")
    new = (await subjects_for_event(bot, event)).user

    async with app.test_matcher([*loaded_openid.matcher, *loaded_chiffon_bot.matcher]) as ctx:
        ctx.receive_event(bot, event)
    assert [str(m["To"]) for m in qq_mailbox] == ["34567@qq.com"]
    command = re.search(r"/openid confirm [0-9]{6}\b", qq_mailbox[0].get_content())[0]
    async with app.test_matcher([*loaded_openid.matcher, *loaded_chiffon_bot.matcher]) as ctx:
        ctx.receive_event(bot, qq_message(False, command))
        ctx.receive_event(bot, qq_message(False, "/acc.list"))

    assert "验证码" in replies[0][1]["content"] and command[-6:] not in replies[0][1]["content"]
    assert [r["content"] for _, r in replies[1:]] == ["身份绑定成功。", "已绑定账号：\n- mail-player *  "]
    async with uuid_storage.begin() as session:
        assert await active(session, old, "user") == new


async def test_should_redirect_group_email_requests_to_private_chat(
    app, loaded_openid, seeded_song_db, qq_transport, qq_mailbox,
):
    bot, replies = qq_transport

    async with app.test_matcher(list(loaded_openid.matcher)) as ctx:
        ctx.receive_event(bot, qq_message(True, "/openid email 34567"))
        ctx.receive_event(bot, qq_message(True, "/openid confirm 123456"))

    assert len(replies) == 2 and all("私聊" in r["content"] for _, r in replies)
    assert qq_mailbox == []


@pytest.mark.parametrize("group", [False, True])
def test_should_redact_email_confirmation_in_official_event_logs(qq_transport, group):
    import_module("src.qq_official")
    bot, _ = qq_transport
    kind = "GROUP_MESSAGE_CREATE" if group else "C2C_MESSAGE_CREATE"
    data = qq_message(group, "/openid confirm 012345").model_dump()
    dispatch = Dispatch.model_validate({"op": 0, "t": kind, "d": data})

    event = bot.adapter.payload_to_event(dispatch)

    assert event.get_plaintext().strip() == "/openid confirm 012345"
    assert "012345" not in event.get_log_string() and "核验" in event.get_log_string()


async def test_should_offer_manual_recovery_when_mail_is_unconfigured(
    app, loaded_openid, seeded_song_db, qq_transport, monkeypatch,
):
    bot, replies = qq_transport
    monkeypatch.setattr(bot.config, "openid_mail", None, raising=False)

    async with app.test_matcher(list(loaded_openid.matcher)) as ctx:
        ctx.receive_event(bot, qq_message(False, "/openid email 34567"))
        ctx.receive_event(bot, qq_message(False, "/openid recover 34567"))

    assert "/openid recover" in replies[0][1]["content"]
    assert "申请号" in replies[1][1]["content"]



@pytest.mark.parametrize(("role", "expected_group_request"), [
    ("member", "请由当前官方群的群主或管理员操作。"),
    ("admin", "申请号"),
])
async def test_openid_survives_a_group_disable_and_keeps_group_permissions(
    app, seeded_song_db, loaded_openid, qq_transport, uuid_storage, onebot_wire, monkeypatch, role, expected_group_request,
):
    from nonebot.matcher import Matcher

    from src.plugins.permission_admin import core, store
    from src.plugins.platform_adapter.identity import verified_group
    from src.qq_identity import GroupBinding
    from tests.nonebot.test_arcade_queries import _group_event

    # Arrange the same group-level disable as the local installation.
    import_module("src.qq_official")
    bot, sent = qq_transport
    await GroupBinding.create(app_id=bot.self_id, group_openid="group-007", legacy_group="456", delivery="qq")
    async with uuid_storage.begin() as db:
        room = await verified_group(db, number="456")
        await store.set_rule(db, "blocked_groups", room, plugin="chiffon_bot", enabled=True)
    monkeypatch.setattr(Matcher, "run", Matcher.run)
    monkeypatch.setattr(Matcher, core._RUN_PATCH_FLAG, False, raising=False)
    monkeypatch.setattr(core, "_ORIGINAL_MATCHER_RUN", core._ORIGINAL_MATCHER_RUN)
    core.install_global_matcher_guard()

    def full_group(text, number):
        data = qq_message(True, text).model_dump(exclude={"group_id", "to_me"})
        data["id"] = f"blocked-group-{number}"
        data["content"] = text
        data["author"]["member_role"] = role
        return bot.adapter.payload_to_event(Dispatch.model_validate({"op": 0, "t": "GROUP_MESSAGE_CREATE", "d": data}))

    # Act with two protocols, without selecting either Bot in the group.
    async with app.test_matcher() as ctx:
        for number, text in enumerate(("/openid", "/openid group-request 456", "/mai.song 987654321"), 1):
            old = _group_event(text, number)
            old.sender.role = role
            ctx.receive_event(onebot_wire.bot, old)
            ctx.receive_event(bot, full_group(text, number))

    # Assert the identity reply and the scoped binding result both come from the official Bot.
    replies = [
        (path, body["markdown"]["content"] if body.get("msg_type") == 2 else body["content"])
        for path, body in sent
        if path.endswith("/messages")
    ]
    assert [path for path, _ in replies] == ["/v2/groups/group-007/messages"] * 2
    identity_reply, group_reply = [text for _, text in replies]
    assert {"group_openid group-007", "member_openid member-A"} <= set(identity_reply.splitlines())
    assert expected_group_request in group_reply
    assert onebot_wire.sent == []
