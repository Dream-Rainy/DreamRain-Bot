"""Exercise the migrated commands through the real QQ and OneBot matchers."""

from contextlib import asynccontextmanager
from types import SimpleNamespace

from nonebot.matcher import matchers
import pytest

from tests.conftest import load_nonebot_plugin
from tests.fixtures.qq import qq_message
from tests.nonebot.test_arcade_queries import _group_event
from tests.nonebot.test_binding_only_groups import onebot_wire
from tests.nonebot.test_entertainment import full_group
from tests.nonebot.test_priconne_reports import _legacy_matcher


@pytest.mark.parametrize(("delivery", "command"), [("qq", "cal 700 30s"), ("onebot", "/合刀 700 30s")])
async def test_calculator_answers_once_on_the_selected_bot(
    app, seeded_song_db, qq_transport, onebot_wire, delivery, command,
):
    from src.plugins.priconne import clanbattle  # Load the actual legacy service handlers.
    from src.qq_identity import GroupBinding, UserBinding

    # Arrange a shared room with no personal association.
    official, requests = qq_transport
    await GroupBinding.create(legacy_group="456", app_id=official.self_id,
                              group_openid="group-007", delivery=delivery)
    candidates = [m for group in matchers.values() for m in group
                  if m.module_name == clanbattle.sv.__class__.__module__]

    # Act with both providers receiving the same command.
    async with app.test_matcher(candidates) as ctx:
        ctx.receive_event(official, full_group(official, command, "calc"))
        ctx.receive_event(onebot_wire.bot, _group_event(command, 77))

    # Assert delivery and the calculator's existing result.
    replies = [("qq", body["content"]) for path, body in requests if path.endswith("/messages")]
    replies.extend(("onebot", str(body["message"])) for _, body in onebot_wire.sent)
    [(provider, text)] = replies
    assert provider == delivery
    assert "boss血量=700w" in text and "使用了60s，返还50s" in text
    assert await UserBinding.all().count() == 0


async def test_arcade_help_accepts_configured_separator_on_a_native_qq_group(
    app, seeded_song_db, loaded_chiffon_bot, qq_transport,
):
    # Arrange an official group carrying no legacy identifiers.
    official, requests = qq_transport
    event = full_group(official, "arcade help", "arcade-quick-help")

    # Act through the loaded Chiffon plugin.
    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(official, event)

    # Assert a usable help response in the original group.
    [(path, payload)] = requests
    assert path == "/v2/groups/group-007/messages"
    assert payload["msg_id"] == "arcade-quick-help"
    assert "/arcade.song" in payload["content"]


async def test_calculator_keeps_an_english_word_starting_with_cal_as_chat(app, seeded_song_db, qq_transport):
    from src.plugins.priconne.clanbattle import pcr_calculator_interface

    # Arrange an unaddressed word in a full-message group.
    bot, requests = qq_transport

    # Act.
    async with app.test_matcher(_legacy_matcher(pcr_calculator_interface)) as ctx:
        ctx.receive_event(bot, full_group(bot, "calendar", "not-a-calculation"))

    # Assert no calculator reply.
    assert requests == []


async def test_calculator_rejects_operations_outside_its_arithmetic_syntax(app, seeded_song_db, qq_transport):
    from src.plugins.priconne.clanbattle import pcr_calculator_interface

    # Arrange an expression using an operator outside the four documented operations.
    bot, requests = qq_transport

    # Act.
    async with app.test_matcher(_legacy_matcher(pcr_calculator_interface)) as ctx:
        ctx.receive_event(bot, full_group(bot, "cal 700 3**2s", "not-arithmetic-pack"))

    # Assert the input gets a usage error.
    [(_, body)] = requests
    assert "只接受数字、单位、括号和四则运算" in body["content"]


@pytest.mark.parametrize(("command", "response"), [
    ("chuni alias", "请输入要查询的歌曲名或 ID"),
    ("/mai.pic", "并附带选曲截图"),
])
async def test_game_queries_respond_in_an_official_friend_chat(
    app, loaded_chiffon_bot, qq_transport, command, response,
):
    # Arrange a friend asking without an old account.
    bot, requests = qq_transport
    event = qq_message(False, command)

    # Act.
    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(bot, event)

    # Assert the usage prompt is delivered to the same chat.
    [(path, body)] = requests
    assert path == "/v2/users/000123/messages"
    assert body["msg_id"] == event.id and response in body["content"]


@pytest.mark.parametrize(("plugin", "command", "response"), [
    ("kanna_note", "环奈笔记帮助", "[日程] 活动日历"),
    ("priconne", "/自动报刀帮助", "开启本期登记"),
    ("nonebot_plugin_tarot", "塔罗牌 帮助", "得到单张塔罗牌回应"),
])
async def test_plugin_help_requires_no_legacy_member(app, seeded_song_db, qq_transport, plugin, command, response):
    # Arrange a group where only the official API identifiers are known.
    bot, requests = qq_transport
    if plugin == "priconne":
        from src.plugins.priconne.clanbattle import query_help

        candidates = [_legacy_matcher(query_help)]
    else:
        candidates = list(load_nonebot_plugin("src.plugins." + plugin, plugin).matcher)

    # Act.
    async with app.test_matcher(candidates) as ctx:
        ctx.receive_event(bot, full_group(bot, command, "plugin-help"))

    # Assert a single actual response.
    [(path, body)] = requests
    assert path == "/v2/groups/group-007/messages"
    assert response in body["content"]


async def test_member_cannot_correct_a_knife_from_an_official_group(app, seeded_song_db, qq_transport):
    # Arrange a member event in a QQ-only room.
    bot, requests = qq_transport
    from src.plugins.priconne.clanbattle import correct_dao

    # Act.
    async with app.test_matcher(_legacy_matcher(correct_dao)) as ctx:
        ctx.receive_event(bot, full_group(bot, "修正出刀 123 补偿", "knife"))

    # Assert an explicit refusal from the normal entry point.
    [(path, body)] = requests
    assert path == "/v2/groups/group-007/messages"
    assert body["content"] == "仅群管理员可修正出刀。"


@pytest.mark.parametrize(("prefix", "reply"), [
    ("qq:test-app:", True),
    ("qq:another-app:", False),
    ("", False),
])
async def test_perm_requires_a_superuser_of_the_current_app_in_private(
    app, seeded_song_db, qq_transport, monkeypatch, prefix, reply,
):
    # Arrange the same openid in different superuser scopes.
    bot, requests = qq_transport
    monkeypatch.setattr(bot.config, "superusers", {prefix + "000123"})
    from src.plugins.permission_admin import _cmd

    # Act.
    async with app.test_matcher(_cmd) as ctx:
        ctx.receive_event(bot, qq_message(False, "/perm help"))

    # Assert only this app's configured private superuser gets help.
    assert len(requests) == int(reply)
    if reply:
        [(path, body)] = requests
        assert path == "/v2/users/000123/messages"
        assert "perm user on|off" in body["content"]


async def test_arena_screenshot_continues_only_in_the_original_group(
    app, seeded_song_db, qq_transport, monkeypatch,
):
    from nonebot.adapters.qq.models import Attachment
    from src.plugins.priconne.arena import QueryArenaMessageContextInterface, QueryBilibiliInterface, old_main

    # Arrange identical images from the same sender in two different groups.
    bot, requests = qq_transport
    start = full_group(bot, "bjjc", "lineup-start")
    image = full_group(bot, "", "lineup-image")
    image.attachments = [Attachment(content_type="image/png", url="https://qq-media.invalid/team.png")]
    other = image.model_copy(update={"id": "other-group", "group_openid": "group-008"})

    async def unavailable(url, **kwargs):
        assert url == "https://qq-media.invalid/team.png"
        raise TimeoutError

    monkeypatch.setattr(old_main.aiorequests, "get", unavailable)

    # Act through the registered command and screenshot handler.
    candidates = [_legacy_matcher(QueryBilibiliInterface), _legacy_matcher(QueryArenaMessageContextInterface)]
    async with app.test_matcher(candidates) as ctx:
        for event in (start, other, image):
            ctx.receive_event(bot, event)

    # Assert the other group did not consume the request.
    assert [(path, body["msg_id"], body["content"]) for path, body in requests] == [
        ("/v2/groups/group-007/messages", "lineup-start", "已收到查作业（B服）请求，请在 60 秒内发送防守队伍截图"),
        ("/v2/groups/group-007/messages", "lineup-image", "图片下载或解析失败，请重试。"),
    ]


async def test_wordle_accepts_the_configured_prefix_on_official_qq(app, seeded_song_db, qq_transport):
    # Arrange a command with an invalid difficulty on a QQ-only group.
    bot, requests = qq_transport
    plugin = load_nonebot_plugin("src.plugins.nonebot_plugin_wordle", "nonebot_plugin_wordle")

    # Act.
    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(bot, full_group(bot, "/wordle -l 2", "wordle"))

    # Assert the command is recognized and validated.
    [(path, body)] = requests
    assert path == "/v2/groups/group-007/messages"
    assert body["content"] == "单词长度应在3~8之间"


async def test_perm_updates_a_query_for_an_openid_only_user(app, seeded_song_db, qq_transport, monkeypatch):
    from nonebot.matcher import Matcher
    from src.platform_identity import ProviderKey, resolve
    from src.plugins.platform_adapter import identity
    from src.plugins.permission_admin import _cmd, core
    from src.qq_identity import OfficialIdentity

    # Arrange a target with an official address only, and a different verified app admin.
    bot, requests = qq_transport
    monkeypatch.setattr(bot.config, "superusers", {"qq:test-app:000123"})
    event = full_group(bot, "arcade help", "denied")
    async with identity.get_session() as db, db.begin():
        user = await resolve(db, ProviderKey.official(OfficialIdentity.from_event(bot, event), "user"))
    monkeypatch.setattr(Matcher, "run", Matcher.run)
    monkeypatch.setattr(Matcher, core._RUN_PATCH_FLAG, False, raising=False)
    monkeypatch.setattr(core, "_ORIGINAL_MATCHER_RUN", core._ORIGINAL_MATCHER_RUN)
    core.install_global_matcher_guard()

    # Act through the admin command and then through the actual Chiffon command.
    async with app.test_matcher(_cmd) as ctx:
        ctx.receive_event(bot, qq_message(False, f"/perm user off chiffon_bot {user}"))
    plugin = load_nonebot_plugin("src.plugins.chiffon_bot", "chiffon_bot")
    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(bot, event)

    # Assert a successful admin response and no group response to the blocked user.
    [(path, data)] = requests
    assert path == "/v2/users/000123/messages"
    assert data["content"] == f"已对用户 {user} 禁用：chiffon_bot"


async def test_official_link_preview_inherits_a_legacy_group_blocklist(
    app, seeded_song_db, qq_transport, monkeypatch,
):
    from aiohttp import ClientSession
    import nonebot
    import src.bootstrap
    from src.qq_identity import GroupBinding

    # Arrange one blocked shared group and one normal official group.
    bot, requests = qq_transport
    monkeypatch.setattr(nonebot.get_driver().config, "analysis_group_blacklist", [456], raising=False)
    plugin = load_nonebot_plugin("nonebot_plugin_analysis_bilibili", "nonebot_plugin_analysis_bilibili")
    await GroupBinding.create(app_id=bot.self_id, group_openid="group-007", legacy_group="456", delivery="qq")
    blocked = full_group(bot, "https://www.bilibili.com/video/av123", "blocked")
    allowed = blocked.model_copy(update={"id": "allowed", "group_openid": "group-008"})

    @asynccontextmanager
    async def get(_session, url, **kwargs):
        assert url == "https://api.bilibili.com/x/web-interface/view?aid=123"
        async def json():
            return {"data": {
                "aid": 123, "title": "测试视频", "pubdate": 1800000000, "tname": "音乐",
                "owner": {"name": "曲师"},
                "stat": {key: 1 for key in ("view", "danmaku", "favorite", "like", "coin", "reply")},
                "desc": "描述",
            }}
        yield SimpleNamespace(json=json)

    monkeypatch.setattr(ClientSession, "get", get)

    # Act through actual Bilibili extraction and QQ sending.
    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(bot, blocked)
        ctx.receive_event(bot, allowed)

    # Assert only the unrestricted group receives a link description.
    [(path, body)] = requests
    assert path == "/v2/groups/group-008/messages"
    assert body["msg_id"] == "allowed" and "标题：测试视频" in body["content"]


async def test_should_send_one_poke_help_reply_from_the_selected_bot(app, seeded_song_db, qq_transport, onebot_wire):
    from src.qq_identity import GroupBinding

    # Arrange a shared room where the official account is selected for business replies.
    plugin = load_nonebot_plugin("src.plugins.pokepoke_miss", "pokepoke_miss")
    qq, requests = qq_transport
    await GroupBinding.create(legacy_group="456", app_id=qq.self_id, group_openid="group-007", delivery="qq")

    # Act through both providers using an ordinary message.
    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(qq, full_group(qq, "pokehelp", "poke-help"))
        ctx.receive_event(onebot_wire.bot, _group_event("pokehelp", 77))

    # Assert that the selected bot explains the supported way to use poke.
    assert onebot_wire.sent == []
    [(path, reply)] = requests
    assert path == "/v2/groups/group-007/messages"
    assert "OneBot 的戳一戳" in reply["content"]
