import pytest
from nonebot.adapters.onebot.v11 import Adapter, Bot
from nonebot import get_driver

from tests.conftest import load_nonebot_plugin
from tests.fixtures.qq import qq_message
from tests.nonebot.test_clanbattle_registration import _group_event


@pytest.mark.parametrize("provider", ["qq", "onebot"])
async def test_should_disable_both_roster_commands_without_remote_account_calls(app, uuid_storage, seeded_song_db, qq_transport, monkeypatch, provider):
    plugin = load_nonebot_plugin("src.plugins.autopcr", "autopcr")
    from src.plugins.autopcr import handlers
    calls, texts = [], []
    async def transport(*args, **kwargs):
        calls.append(args)
        raise AssertionError("unexpected remote call")
    async def receive(self, event, message, **kwargs):
        texts.append(str(message))
    monkeypatch.setattr(handlers.remote, "_send", transport)
    monkeypatch.setattr(Bot, "send", receive)
    official, sent = qq_transport
    bot = official if provider == "qq" else Bot(Adapter(get_driver()), "10000")

    for name in ("查内鬼", "清内鬼"):
        cmd = handlers.prefix + name
        event = qq_message(True, "/" + cmd) if provider == "qq" else _group_event(cmd, 450)
        async with app.test_matcher(list(plugin.matcher)) as ctx:
            ctx.receive_event(bot, event)

    texts += [body["content"] for path, body in sent if path.endswith("/messages")]
    assert len(texts) == 2 and all("停用" in text for text in texts)
    assert calls == []


async def test_should_explain_missing_remote_ownership_to_an_openid_only_player(app, uuid_storage, seeded_song_db, qq_transport, monkeypatch):
    plugin = load_nonebot_plugin("src.plugins.autopcr", "autopcr")
    from src.plugins.autopcr import handlers
    calls = []
    async def transport(*args, **kwargs):
        calls.append(args)
        raise AssertionError("unexpected remote call")
    monkeypatch.setattr(handlers.remote, "_send", transport)
    bot, sent = qq_transport

    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(bot, qq_message(False, "/" + handlers.prefix + "日常记录"))

    assert len(sent) == 1 and "/openid" in sent[0][1]["content"]
    assert calls == []


async def test_should_bind_a_game_account_only_in_the_owners_friend_conversation(app, uuid_storage, seeded_song_db, qq_transport, monkeypatch):
    from src.plugins.priconne import login
    calls = []
    class Game:
        async def login(self):
            calls.append("login")
            self.uid, self.access_key = "901", "test-access"
    monkeypatch.setenv("PRICONNE_CREDENTIAL_KEY", "test-only")
    monkeypatch.setattr(login, "pcrclient", lambda sdk: Game())
    bot, sent = qq_transport

    for group in (True, False):
        async with app.test_matcher([login.account_matcher]) as ctx:
            ctx.receive_event(bot, qq_message(group, "/绑定账号 test-user test-password"))

    assert calls == ["login"]
    assert len(sent) == 2
    texts = [body["markdown"]["content"] if body.get("msg_type") == 2 else body["content"] for _, body in sent]
    assert "私聊" in texts[0] and "绑定成功" in texts[1]
    assert all("test-password" not in text for text in texts)


@pytest.mark.parametrize("role", ["admin", "member"])
async def test_should_allow_only_current_group_admins_to_use_a_verified_remote_group_account(
    app, uuid_storage, seeded_song_db, qq_transport, monkeypatch, role,
):
    from tests.integration.test_migrated_plugins import connected_group
    plugin = load_nonebot_plugin("src.plugins.autopcr", "autopcr")
    from src.plugins.autopcr import handlers
    from src.plugins.autopcr.remote import RemoteResult, RemoteMessage
    bot, sent = qq_transport
    await connected_group(bot, qq_message(True, "/"))
    event = qq_message(True, "/" + handlers.prefix + "群查心碎")
    event.author.member_openid = "another-admin"
    event.author.member_role = role
    calls = []
    async def user_info(qq):
        calls.append(qq)
        return {"accounts": []}
    async def run_tool(**args):
        calls.append((args["qq"], args["context"]["group_id"]))
        return RemoteResult([RemoteMessage(kind="text", text="群账号结果")])
    monkeypatch.setattr(handlers.remote, "user_info", user_info)
    monkeypatch.setattr(handlers.remote, "run_tool", run_tool)

    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(bot, event)

    if role == "admin":
        assert calls == ["g12345", ("g12345", "12345")]
        assert sent[-1][1]["content"] == "群账号结果"
    else:
        assert calls == [] and "管理员" in sent[-1][1]["content"]


async def test_should_limit_group_forbidden_accounts_to_verified_members_of_the_current_room(
    app, uuid_storage, seeded_song_db, qq_transport, monkeypatch,
):
    from tests.integration.test_migrated_plugins import connected_group
    plugin = load_nonebot_plugin("src.plugins.autopcr", "autopcr")
    from src.plugins.autopcr import handlers
    from src.plugins.autopcr.remote import RemoteResult, RemoteMessage
    from types import SimpleNamespace
    bot, _ = qq_transport
    known_member = qq_message(True, "/")
    await connected_group(bot, known_member)
    event = qq_message(True, "/" + handlers.prefix + "查禁用")
    event.author.member_openid = "admin-without-personal-binding"
    event.author.member_role = "admin"
    calls = []
    async def members(**params):
        assert params["group_openid"] == event.group_openid
        return SimpleNamespace(next_cursor=None, members=[SimpleNamespace(member_openid=openid, bot=False)
                                                        for openid in (known_member.author.member_openid, event.author.member_openid)])
    async def user_info(qq):
        return {"qq": qq}
    async def command(**kwargs):
        calls.append((kwargs["command"], kwargs["qq"], kwargs["context"].get("visible_user_ids")))
        return RemoteResult([RemoteMessage(kind="text", text="已查询")])
    monkeypatch.setattr(bot, "get_group_members", members)
    monkeypatch.setattr(handlers.remote, "user_info", user_info)
    monkeypatch.setattr(handlers.remote, "run_command", command)

    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(bot, event)

    assert calls == [("visible_clan_forbid", "g12345", ["56789"])]
