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
    from urllib.parse import unquote

    [(path, payload)] = requests
    assert path == "/v2/groups/group-007/messages"
    assert payload["msg_id"] == "arcade-quick-help"
    text = payload.get("content") or unquote((payload.get("markdown") or {}).get("content", ""))
    assert "/arcade.song" in text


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
    ("kanna_note", "环奈笔记帮助", "活动日历"),
    ("priconne", "/自动报刀帮助", "开启本期登记"),
    ("nonebot_plugin_tarot", "塔罗牌 帮助", "得到单张塔罗牌回应"),
])
async def test_plugin_help_requires_no_legacy_member(app, seeded_song_db, qq_transport, plugin, command, response):
    from urllib.parse import unquote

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
    text = body.get("content") or unquote((body.get("markdown") or {}).get("content", ""))
    assert response in text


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
        from urllib.parse import unquote

        [(path, body)] = requests
        assert path == "/v2/users/000123/messages"
        text = body.get("content") or unquote((body.get("markdown") or {}).get("content", ""))
        assert "perm user on|off" in text


async def test_arena_screenshot_continues_only_in_the_original_group(
    app, seeded_song_db, qq_transport, monkeypatch,
):
    import httpx
    from nonebot.adapters.qq.models import Attachment
    from src.plugins.priconne.arena import homework_image, homework_lookup

    # Arrange identical images from the same sender in two different groups.
    bot, requests = qq_transport
    start = full_group(bot, "bjjc", "lineup-start")
    image = full_group(bot, "", "lineup-image")
    image.attachments = [Attachment(content_type="image/png", url="https://qq-media.invalid/team.png")]
    other = image.model_copy(update={"id": "other-group", "group_openid": "group-008"})

    async def unavailable(self, request, **kwargs):
        assert str(request.url) == "https://qq-media.invalid/team.png"
        raise httpx.ReadTimeout("测试下载超时")

    monkeypatch.setattr(httpx.AsyncClient, "send", unavailable)

    # Act through the registered command and screenshot handler.
    candidates = [homework_lookup, homework_image]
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


async def test_should_grant_revoke_list_perm_cap_and_user_block_for_plain_openid_across_c2c_and_group(
    app, seeded_song_db, uuid_storage, qq_transport, monkeypatch,
):
    from nonebot.matcher import Matcher
    from src.platform_identity import ProviderKey, resolve
    from src.plugins.permission_admin import _cmd, core, store
    from src.plugins.platform_adapter import identity
    from src.qq_identity import OfficialIdentity

    # Arrange a 32-hex plain OpenID user who shares the same openid in C2C and group.
    bot, requests = qq_transport
    openid = "0123456789ABCDEF0123456789ABCDEF"
    monkeypatch.setattr(bot.config, "superusers", {f"qq:{bot.self_id}:000123"})
    monkeypatch.setattr(Matcher, "run", Matcher.run)
    monkeypatch.setattr(Matcher, core._RUN_PATCH_FLAG, False, raising=False)
    monkeypatch.setattr(core, "_ORIGINAL_MATCHER_RUN", core._ORIGINAL_MATCHER_RUN)
    core.install_global_matcher_guard()

    # Act: grant, list, then block chiffon_bot using the plain OpenID directly.
    async with app.test_matcher(_cmd) as ctx:
        ctx.receive_event(bot, qq_message(False, f"/perm cap grant tournament.admin {openid}"))
        ctx.receive_event(bot, qq_message(False, "/perm cap list tournament.admin"))
        ctx.receive_event(bot, qq_message(False, f"/perm user off chiffon_bot {openid}"))

    # Assert capability applies across same-openid group scope too.
    async with identity.get_session() as db, db.begin():
        group_subject = await resolve(
            db, ProviderKey.official(OfficialIdentity(bot.self_id, openid, "group-007"), "user")
        )
        all_subjects = await identity.same_user_subjects(
            db, group_subject, app_id=bot.self_id, openid=openid
        )
        assert await store.has_capability(db, "tournament.admin", all_subjects) is True

    # Verify plain-openid user block takes effect in the official group.
    group_event = full_group(bot, "arcade help", "blocked-openid")
    group_event.author.member_openid = openid
    plugin = load_nonebot_plugin("src.plugins.chiffon_bot", "chiffon_bot")
    before_group = len(requests)
    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(bot, group_event)
    assert len(requests) == before_group

    # Act: revoke capability by plain OpenID and confirm cleanup across all scopes.
    async with app.test_matcher(_cmd) as ctx:
        ctx.receive_event(bot, qq_message(False, f"/perm cap revoke tournament.admin {openid}"))
    async with identity.get_session() as db, db.begin():
        assert await store.has_capability(db, "tournament.admin", all_subjects) is False

    contents = [body["content"] for _, body in requests]
    assert f"已授予 {openid} 全局能力 tournament.admin" in contents[0]
    assert "tournament.admin" in contents[1] and openid in contents[1]
    assert f"已对用户 {openid} 禁用：chiffon_bot" in contents[2]
    assert f"已撤销 {openid} 的全局能力 tournament.admin" in contents[3]


async def test_should_support_perm_list_and_glob_for_group_openid_and_uuid_in_official_c2c(
    app, seeded_song_db, uuid_storage, qq_transport, monkeypatch,
):
    from src.plugins.permission_admin import _cmd
    from src.plugins.platform_adapter import identity

    # Arrange official C2C superuser and an official group_openid (32-hex).
    bot, requests = qq_transport
    group_openid = "ABCDEF0123456789ABCDEF0123456789"
    monkeypatch.setattr(bot.config, "superusers", {f"qq:{bot.self_id}:000123"})
    plugin = load_nonebot_plugin("src.plugins.chiffon_bot", "chiffon_bot")
    chiffon_matcher = next(m for m in plugin.matcher if m is not _cmd)
    matchers = [_cmd, chiffon_matcher]

    # Act: disable via plain group_openid, inspect with perm list, then re-enable via group UUID.
    async with app.test_matcher(matchers) as ctx:
        ctx.receive_event(bot, qq_message(False, f"/perm glob off chiffon_bot {group_openid}"))
        ctx.receive_event(bot, qq_message(False, f"/perm list {group_openid}"))

    async with identity.get_session() as db, db.begin():
        group_uuid, legacy_gid = await identity.resolve_group_target(
            db, group_openid, app_id=bot.self_id
        )
    assert legacy_gid is None

    async with app.test_matcher(matchers) as ctx:
        ctx.receive_event(bot, qq_message(False, f"/perm glob on chiffon_bot {group_uuid}"))
        ctx.receive_event(bot, qq_message(False, f"/perm list {group_uuid}"))

    # Assert disable/enable status reflects accurately for both group_openid and group UUID.
    contents = [body["content"] for _, body in requests]
    assert contents[0] == f"已在群 {group_openid} 禁用：chiffon_bot"
    assert "- chiffon_bot ✗" in contents[1]
    assert contents[2] == f"已在群 {group_uuid} 恢复：chiffon_bot"
    assert "- chiffon_bot ✓" in contents[3]


async def test_should_support_perm_list_and_toggle_for_official_group_superuser(
    app, seeded_song_db, uuid_storage, qq_transport, monkeypatch,
):
    from src.plugins.permission_admin import _cmd

    # Arrange official group superuser vs another app's superuser.
    bot, requests = qq_transport
    plugin = load_nonebot_plugin("src.plugins.chiffon_bot", "chiffon_bot")
    chiffon_matcher = next(m for m in plugin.matcher if m is not _cmd)
    matchers = [_cmd, chiffon_matcher]

    # Non-superuser (wrong app scope) in official group gets no response.
    monkeypatch.setattr(bot.config, "superusers", {"qq:other-app:member-A"})
    async with app.test_matcher(matchers) as ctx:
        ctx.receive_event(bot, qq_message(True, "/perm list"))
    assert requests == []

    # Current-app superuser in official group can run perm list / off / on for current group_openid.
    monkeypatch.setattr(bot.config, "superusers", {f"qq:{bot.self_id}:member-A"})
    async with app.test_matcher(matchers) as ctx:
        ctx.receive_event(bot, qq_message(True, "/perm list"))
        ctx.receive_event(bot, qq_message(True, "/perm off chiffon_bot"))
        ctx.receive_event(bot, qq_message(True, "/perm list"))
        ctx.receive_event(bot, qq_message(True, "/perm on chiffon_bot"))
        ctx.receive_event(bot, qq_message(True, "/perm list"))

    # Assert replies go to the official group and reflect current group toggles.
    assert [path for path, _ in requests] == ["/v2/groups/group-007/messages"] * 5
    contents = [body["content"] for _, body in requests]
    assert "当前群 group-007" in contents[0] and "- chiffon_bot ✓" in contents[0]
    assert contents[1] == "已在当前群禁用：chiffon_bot"
    assert "- chiffon_bot ✗" in contents[2]
    assert contents[3] == "已在当前群恢复：chiffon_bot"
    assert "- chiffon_bot ✓" in contents[4]


async def test_should_grant_and_revoke_perm_cap_by_mention_in_official_qq_group(
    app, seeded_song_db, uuid_storage, qq_transport, monkeypatch,
):
    from nonebot.adapters.qq.models.qq import GroupMentionUser
    from src.platform_identity import ProviderKey, resolve
    from src.plugins.permission_admin import _cmd, store
    from src.plugins.platform_adapter import identity
    from src.qq_identity import OfficialIdentity

    # Arrange official QQ group superuser and a human group member mention (plus bot @).
    bot, requests = qq_transport
    target_openid = "11223344556677889900AABBCCDDEEFF"
    monkeypatch.setattr(bot.config, "superusers", {f"qq:{bot.self_id}:member-A"})

    def mention_event(text: str):
        event = qq_message(True, text)
        event.mentions = [
            GroupMentionUser(
                scope="single",
                bot=True,
                is_you=True,
                id=bot.self_info.id,
                member_openid=bot.self_info.id,
                username="Bot",
            ),
            GroupMentionUser(
                scope="single",
                bot=False,
                is_you=False,
                id=target_openid,
                member_openid=target_openid,
                username="Alice",
            ),
        ]
        return event

    # Act: grant capability via @mention in official QQ group.
    async with app.test_matcher(_cmd) as ctx:
        ctx.receive_event(bot, mention_event("/perm cap grant tournament.admin"))

    # Assert: capability is stored for both C2C and current group scope immediately.
    async with identity.get_session() as db, db.begin():
        c2c_subject = await resolve(
            db, ProviderKey.official(OfficialIdentity(bot.self_id, target_openid), "user")
        )
        group_subject = await resolve(
            db,
            ProviderKey.official(
                OfficialIdentity(bot.self_id, target_openid, "group-007"), "user"
            ),
        )
        assert await store.has_capability(db, "tournament.admin", c2c_subject) is True
        assert await store.has_capability(db, "tournament.admin", group_subject) is True

    # Act: revoke capability via @mention in a full-message official QQ group (without @Bot).
    revoke_event = full_group(bot, "/perm cap revoke tournament.admin", "perm-revoke-full")
    revoke_event.author.member_openid = "member-A"
    revoke_event.mentions = [
        GroupMentionUser(
            scope="single",
            bot=False,
            is_you=False,
            id=target_openid,
            member_openid=target_openid,
            username="Alice",
        )
    ]
    async with app.test_matcher(_cmd) as ctx:
        ctx.receive_event(bot, revoke_event)

    async with identity.get_session() as db, db.begin():
        assert await store.has_capability(db, "tournament.admin", c2c_subject) is False
        assert await store.has_capability(db, "tournament.admin", group_subject) is False

    contents = [body["content"] for _, body in requests]
    assert contents[0] == f"已授予 {target_openid} 全局能力 tournament.admin"
    assert contents[1] == f"已撤销 {target_openid} 的全局能力 tournament.admin"


async def test_should_reject_invalid_or_plain_text_at_mentions_for_perm_cap_in_official_group(
    app, seeded_song_db, uuid_storage, qq_transport, monkeypatch,
):
    from nonebot.adapters.qq.models.qq import GroupMentionEveryone, GroupMentionUser
    from src.plugins.permission_admin import _cmd

    # Arrange official QQ group superuser.
    bot, requests = qq_transport
    target_openid = "11223344556677889900AABBCCDDEEFF"
    monkeypatch.setattr(bot.config, "superusers", {f"qq:{bot.self_id}:member-A"})

    plain_at = qq_message(True, "/perm cap grant tournament.admin @Alice")
    everyone_at = qq_message(True, "/perm cap grant tournament.admin")
    everyone_at.mentions = [
        GroupMentionEveryone(scope="all", is_you=True, username="全体")
    ]
    both_id_and_at = qq_message(True, f"/perm cap grant tournament.admin {target_openid}")
    both_id_and_at.mentions = [
        GroupMentionUser(
            scope="single",
            bot=False,
            is_you=False,
            id=target_openid,
            member_openid=target_openid,
            username="Alice",
        )
    ]

    # Act
    async with app.test_matcher(_cmd) as ctx:
        ctx.receive_event(bot, plain_at)
        ctx.receive_event(bot, everyone_at)
        ctx.receive_event(bot, both_id_and_at)

    # Assert
    contents = [body["content"] for _, body in requests]
    assert len(contents) == 3
    assert "/openid" in contents[0]
    assert "全体" in contents[1]
    assert "同时" in contents[2]


async def test_should_grant_and_revoke_perm_cap_by_at_segment_in_onebot_group(
    app, seeded_song_db, uuid_storage, onebot_wire, monkeypatch,
):
    from nonebot.adapters.onebot.v11 import Message as OBMessage
    from nonebot.adapters.onebot.v11 import MessageSegment as OBSegment
    from src.plugins.permission_admin import _cmd, get_permission_manager

    # Arrange OneBot v11 superuser in a group (_group_event uses user_id=123).
    monkeypatch.setattr(onebot_wire.bot.config, "superusers", {"123"})
    mgr = get_permission_manager()

    def ob_at_event(prefix: str, target_qq: int):
        event = _group_event(prefix, 10001)
        event.group_id = 457
        msg = OBMessage([OBSegment.text(prefix + " "), OBSegment.at(target_qq)])
        event.message = msg
        event.original_message = msg.copy()
        return event

    # Act: grant and revoke via OneBot @segment.
    async with app.test_matcher(_cmd) as ctx:
        ctx.receive_event(onebot_wire.bot, ob_at_event("/perm cap grant tournament.admin", 246810))
    assert mgr.has_capability(246810, "tournament.admin") is True

    async with app.test_matcher(_cmd) as ctx:
        ctx.receive_event(onebot_wire.bot, ob_at_event("/perm cap revoke tournament.admin", 246810))
    assert mgr.has_capability(246810, "tournament.admin") is False

    replies = [str(body["message"]) for _, body in onebot_wire.sent]
    assert replies[-2] == "已授予 246810 全局能力 tournament.admin"
    assert replies[-1] == "已撤销 246810 的全局能力 tournament.admin"



