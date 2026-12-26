from __future__ import annotations

import re
from urllib.parse import unquote
from xml.etree.ElementTree import fromstring

import nonebot
import pytest
from nonebot.adapters.onebot.v11 import Adapter as OneBotAdapter, Bot as OneBotBot, GroupMessageEvent, Message
from nonebot.adapters.onebot.v11.event import Sender

from tests.conftest import load_nonebot_plugin
from tests.fixtures.qq import qq_message


def _parse_cmd_tags(markdown: str) -> list[tuple[str, str, str]]:
    tags = [fromstring(tag) for tag in re.findall(r"<qqbot-cmd-(?:input|enter)\b[^>]*?/>", markdown)]
    return [
        (tag.tag, unquote(tag.attrib["text"]), unquote(tag.attrib.get("show", "")))
        for tag in tags
    ]


def _onebot_group_event(text: str, message_id: int = 500) -> GroupMessageEvent:
    return GroupMessageEvent(
        time=1_700_000_000,
        self_id=10000,
        post_type="message",
        sub_type="normal",
        user_id=123456,
        message_type="group",
        group_id=987654,
        message_id=message_id,
        message=Message(text),
        original_message=Message(text),
        raw_message=text,
        font=0,
        sender=Sender(user_id=123456, nickname="Tester", card="Tester", role="member"),
    )


@pytest.mark.parametrize("group", [True, False], ids=["group", "private"])
@pytest.mark.parametrize(
    ("command", "expected_cmds"),
    [
        ("/mai", ["/mai.song ", "/mai.random", "/mai.b50"]),
        ("/chuni", ["/chuni.song ", "/chuni.alias ", "/chuni.random"]),
        ("/acc", ["/acc.list", "/acc.bind", "/acc.default show"]),
        ("/arcade", ["/arcade.list", "/mai.help", "/chuni.help", "/arcade.song "]),
    ],
)
async def test_bare_chiffon_parent_commands_trigger_clickable_help_on_qq(
    app, loaded_chiffon_bot, uuid_storage, qq_transport, group, command, expected_cmds
):
    # Arrange
    bot, requests = qq_transport
    event = qq_message(group, command)

    # Act
    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(bot, event)

    # Assert
    assert len(requests) == 1, requests
    _, body = requests[0]
    assert body["msg_type"] == 2, body
    md = body["markdown"]["content"]
    tags = _parse_cmd_tags(md)
    assert tags, md
    tag_cmds = [cmd for _, cmd, _ in tags]
    for expected in expected_cmds:
        assert expected in tag_cmds, (expected, tag_cmds)
    if group:
        assert all(tag_name == "qqbot-cmd-input" for tag_name, _, _ in tags)
    else:
        by_cmd = {cmd: tag_name for tag_name, cmd, _ in tags}
        for cmd in expected_cmds:
            expected_tag = "qqbot-cmd-input" if cmd.endswith(" ") else "qqbot-cmd-enter"
            assert by_cmd[cmd] == expected_tag


async def test_bare_event_and_admin_parent_commands_on_qq(
    app, loaded_chiffon_bot, qq_transport, monkeypatch
):
    # Arrange
    bot, requests = qq_transport
    monkeypatch.setattr(bot.config, "superusers", {f"qq:{bot.self_id}:000123"})

    # Act: /event (bare) -> suspended notice; /admin (bare as superuser) -> clickable admin help.
    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(bot, qq_message(False, "/event"))
        ctx.receive_event(bot, qq_message(False, "/admin"))

    # Assert
    assert len(requests) == 2, requests
    assert requests[0][1]["msg_type"] == 2
    assert "赛事已暂停" in requests[0][1]["markdown"]["content"]
    admin_body = requests[1][1]
    assert admin_body["msg_type"] == 2, admin_body
    tag_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(admin_body["markdown"]["content"])]
    assert "/admin.update" in tag_cmds
    assert "/admin.clean" in tag_cmds


async def test_bare_parent_command_does_not_intercept_chat_or_unknown_subcommands(
    app, loaded_chiffon_bot, qq_transport
):
    # Arrange
    bot, requests = qq_transport

    # Act: unknown subcommands and normal chat starting with parent names must NOT trigger bare help.
    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(bot, qq_message(True, "/mai unknown_subcmd"))
        ctx.receive_event(bot, qq_message(True, "/arcade.unknown"))
        ctx.receive_event(bot, qq_message(True, "mai is cool"))

    # Assert
    assert requests == []


async def test_global_help_and_web_tour_perm_clanbattle_kanna_clickable_on_qq(
    app, seeded_song_db, qq_transport, monkeypatch
):
    # Arrange
    bot, requests = qq_transport
    monkeypatch.setattr(bot.config, "superusers", {f"qq:{bot.self_id}:000123"})
    management = load_nonebot_plugin("src.plugins.management", "management")
    kanna_note = load_nonebot_plugin("src.plugins.kanna_note", "kanna_note")
    from src.plugins.permission_admin import _cmd as perm_cmd
    from src.plugins.priconne.clanbattle import query_help
    from src.plugins.tournament.commands.handlers import tour_command

    # Act 1: /help and 帮助
    async with app.test_matcher(list(management.matcher)) as ctx:
        ctx.receive_event(bot, qq_message(True, "/help"))
        ctx.receive_event(bot, qq_message(False, "帮助"))
        ctx.receive_event(bot, qq_message(True, "/web"))

    assert len(requests) == 3
    for idx in (0, 1):
        assert requests[idx][1]["msg_type"] == 2
        cmds = [cmd for _, cmd, _ in _parse_cmd_tags(requests[idx][1]["markdown"]["content"])]
        assert "/arcade.help" in cmds
        assert "/mai.help" in cmds
        assert "/tour help" in cmds
        assert "/web help" in cmds
    web_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(requests[2][1]["markdown"]["content"])]
    assert "/web status" in web_cmds
    assert "/web bind " in web_cmds
    requests.clear()

    # Act 2: /tour (bare)
    async with app.test_matcher(tour_command) as ctx:
        ctx.receive_event(bot, qq_message(True, "/tour"))
    assert len(requests) == 1 and requests[0][1]["msg_type"] == 2
    tour_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(requests[0][1]["markdown"]["content"])]
    assert "/tour list" in tour_cmds
    assert "/tour info " in tour_cmds
    requests.clear()

    # Act 3: /perm (bare as superuser)
    async with app.test_matcher(perm_cmd) as ctx:
        ctx.receive_event(bot, qq_message(False, "/perm"))
    assert len(requests) == 1 and requests[0][1]["msg_type"] == 2
    perm_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(requests[0][1]["markdown"]["content"])]
    assert any(cmd.startswith("/perm list") for cmd in perm_cmds)
    requests.clear()

    # Act 4: 自动报刀帮助 & 环奈笔记帮助
    from tests.nonebot.test_qq_legacy_commands import _legacy_matcher

    cb_matcher = _legacy_matcher(query_help)
    async with app.test_matcher([cb_matcher, *list(kanna_note.matcher)]) as ctx:
        ctx.receive_event(bot, qq_message(True, "/自动报刀帮助"))
        ctx.receive_event(bot, qq_message(True, "环奈笔记帮助"))
    assert len(requests) == 2
    assert requests[0][1]["msg_type"] == 2
    cb_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(requests[0][1]["markdown"]["content"])]
    assert "/出刀监控" in cb_cmds
    assert "/当前战报" in cb_cmds
    assert requests[1][1]["msg_type"] == 2
    kanna_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(requests[1][1]["markdown"]["content"])]
    assert "/日程" in kanna_cmds


async def test_help_remains_plain_text_on_onebot(app, loaded_chiffon_bot, monkeypatch):
    # Arrange
    management = load_nonebot_plugin("src.plugins.management", "management")
    from src.plugins.chiffon_bot.app.commands import game_command_factory

    sent_texts: list[str] = []

    async def capture_finish_with(response):
        sent_texts.append(response.text or "")

    monkeypatch.setattr(game_command_factory, "finish_with", capture_finish_with)

    async with app.test_matcher([*list(loaded_chiffon_bot.matcher), *list(management.matcher)]) as ctx:
        adapter = ctx.create_adapter(base=OneBotAdapter)
        bot = ctx.create_bot(base=OneBotBot, adapter=adapter, self_id="10000")

        async def capture_send(event, message, **kwargs):
            sent_texts.append(str(message))

        bot.send = capture_send  # type: ignore[assignment]
        ctx.receive_event(bot, _onebot_group_event("/mai", 501))
        ctx.receive_event(bot, _onebot_group_event("/help", 502))

    # Assert
    assert len(sent_texts) == 2
    assert "/mai.song" in sent_texts[0]
    assert "<qqbot-cmd-" not in sent_texts[0]
    assert "/arcade.help" in sent_texts[1]
    assert "<qqbot-cmd-" not in sent_texts[1]


async def test_perm_unknown_subcommand_and_management_entry_clickable_on_qq(
    app, seeded_song_db, qq_transport, monkeypatch
):
    # Arrange
    bot, requests = qq_transport
    monkeypatch.setattr(bot.config, "superusers", {f"qq:{bot.self_id}:000123"})
    management = load_nonebot_plugin("src.plugins.management", "management")
    monkeypatch.setattr(management.module.config, "management_web_enabled", True)
    monkeypatch.setattr(management.module.config, "management_web_relay_url", "https://manage.example")
    from src.plugins.permission_admin import _cmd as perm_cmd

    # Act: unknown /perm subcommand (previously raised NameError) + /管理后台 + /help
    async with app.test_matcher([perm_cmd, *list(management.matcher)]) as ctx:
        ctx.receive_event(bot, qq_message(False, "/perm unknown_action"))
        ctx.receive_event(bot, qq_message(True, "/管理后台"))
        ctx.receive_event(bot, qq_message(True, "/help"))

    # Assert
    assert len(requests) == 3, requests
    assert requests[0][1]["msg_type"] == 2
    perm_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(requests[0][1]["markdown"]["content"])]
    assert any(cmd.startswith("/perm list") for cmd in perm_cmds)

    assert requests[1][1]["msg_type"] == 2
    mgmt_md = requests[1][1]["markdown"]["content"]
    assert "https://manage.example/manage/" in mgmt_md
    mgmt_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(mgmt_md)]
    assert "/web bind " in mgmt_cmds
    assert "/web status" in mgmt_cmds

    help_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(requests[2][1]["markdown"]["content"])]
    assert "/#帮助" in help_cmds
    assert "/今日运势帮助" in help_cmds
    assert "/塔罗牌 帮助" in help_cmds


async def test_openid_admin_search_alias_and_event_clickable_on_qq(
    app, loaded_chiffon_bot, loaded_openid, uuid_storage, qq_transport, monkeypatch
):
    # Arrange
    bot, requests = qq_transport
    monkeypatch.setattr(bot.config, "superusers", {f"qq:{bot.self_id}:000123"})

    # Act
    async with app.test_matcher([*loaded_openid.matcher, *loaded_chiffon_bot.matcher]) as ctx:
        ctx.receive_event(bot, qq_message(True, "/openid"))
        ctx.receive_event(bot, qq_message(True, "/openid unknown_sub"))
        ctx.receive_event(bot, qq_message(False, "/admin.search"))
        ctx.receive_event(bot, qq_message(True, "/arcade.alias"))
        ctx.receive_event(bot, qq_message(False, "/admin.alias"))
        ctx.receive_event(bot, qq_message(True, "/event"))

    # Assert
    assert len(requests) == 6, requests
    for idx, (_, body) in enumerate(requests):
        assert body["msg_type"] == 2, (idx, body)

    openid_md = requests[0][1]["markdown"]["content"]
    assert '["test-app","group","group-007","member-A"]' in openid_md
    openid_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(openid_md)]
    assert "/openid uuid" in openid_cmds
    assert "/openid status" in openid_cmds

    openid_err_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(requests[1][1]["markdown"]["content"])]
    assert "/openid" in openid_err_cmds
    assert "/openid link " in openid_err_cmds

    search_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(requests[2][1]["markdown"]["content"])]
    assert "/admin.search pending" in search_cmds
    assert "/admin.search embedding status" in search_cmds

    arcade_alias_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(requests[3][1]["markdown"]["content"])]
    assert "/arcade.alias add " in arcade_alias_cmds

    admin_alias_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(requests[4][1]["markdown"]["content"])]
    assert "/admin.alias pending" in admin_alias_cmds
    assert "/admin.alias sync " in admin_alias_cmds

    event_md = requests[5][1]["markdown"]["content"]
    assert "赛事已暂停" in event_md
    event_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(event_md)]
    assert "/tour help" in event_cmds


async def test_arcade_structured_lists_and_maipic_candidates_clickable_on_qq(
    app, loaded_chiffon_bot, qq_transport, monkeypatch
):
    # Arrange
    from types import SimpleNamespace
    from arcade_helper.search import MatchType, SongQueryResult
    from src.plugins.chiffon_bot.app.commands import arcade as arcade_cmd

    bot, requests = qq_transport

    # 1. /arcade.list
    monkeypatch.setattr(
        arcade_cmd.lxns_client.data.catalog.arcade_songs,
        "sites",
        lambda: _async_value([{"gameCode": "sdvx"}, {"gameCode": "ongeki"}]),
    )
    # 2. /arcade.artist
    fake_songs = {
        101: SimpleNamespace(title="Song Alpha", artist="t+pazolite"),
        102: SimpleNamespace(title="Song Beta", artist="t+pazolite"),
    }
    monkeypatch.setattr(
        arcade_cmd.lxns_client.catalog,
        "load_search_songs",
        lambda game_code: _async_value(fake_songs),
    )

    # Act: /arcade.list and /arcade.artist via real matchers
    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(bot, qq_message(True, "/arcade.list"))
        ctx.receive_event(bot, qq_message(True, "/arcade.artist sdvx t+pazolite"))

    # Assert matcher responses
    assert len(requests) == 2, requests
    assert requests[0][1]["msg_type"] == 2
    list_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(requests[0][1]["markdown"]["content"])]
    assert "/arcade.song sdvx " in list_cmds
    assert "/arcade.song ongeki " in list_cmds

    assert requests[1][1]["msg_type"] == 2
    artist_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(requests[1][1]["markdown"]["content"])]
    assert "/arcade.song sdvx 101" in artist_cmds
    assert "/arcade.song sdvx 102" in artist_cmds

    # 3. build_arcade_song_response multi-result Markdown
    multi = await arcade_cmd.build_arcade_song_response(
        "sdvx",
        [
            SongQueryResult(
                song_id=101,
                title="Song Alpha",
                match_type=MatchType.FUZZY_TITLE,
                match_score=88.0,
                matched_text="Song Alpha",
                song_data=SimpleNamespace(artist="t+pazolite", catalog_only=False),
            ),
            SongQueryResult(
                song_id=102,
                title="Song Beta",
                match_type=MatchType.FUZZY_TITLE,
                match_score=80.0,
                matched_text="Song Beta",
                song_data=SimpleNamespace(artist="t+pazolite", catalog_only=True),
            ),
        ],
        message_id=1,
    )
    assert multi.markdown is not None
    multi_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(multi.markdown)]
    assert "/arcade.song sdvx 101" in multi_cmds
    assert "/arcade.song sdvx catalog:102" in multi_cmds


async def _async_value(value):
    return value


async def test_priconne_login_arena_autopcr_tarot_fortune_clickable_on_qq(
    app, arena_storage, seeded_song_db, qq_transport, monkeypatch
):
    # Arrange
    bot, requests = qq_transport
    pcrjjc = load_nonebot_plugin("src.plugins.nonebot_plugin_pcrjjc", "nonebot_plugin_pcrjjc")
    autopcr = load_nonebot_plugin("src.plugins.autopcr", "autopcr")
    tarot = load_nonebot_plugin("src.plugins.nonebot_plugin_tarot", "nonebot_plugin_tarot")
    fortune = load_nonebot_plugin("src.plugins.nonebot_plugin_fortune", "nonebot_plugin_fortune")
    from pathlib import Path
    import matplotlib
    from src.plugins.nonebot_plugin_pcrjjc import text2img
    from src.plugins.priconne import login as pcr_login

    dejavu_font = str(Path(matplotlib.get_data_path()) / "fonts/ttf/DejaVuSans.ttf")
    monkeypatch.setattr(text2img, "font_path", dejavu_font)
    monkeypatch.delenv("IMAGE_SOURCE", raising=False)
    monkeypatch.delenv("VCS_REF", raising=False)

    # Act
    matchers = [
        pcr_login.account_matcher,
        *list(pcrjjc.matcher),
        *list(autopcr.matcher),
        *list(tarot.matcher),
        *list(fortune.matcher),
    ]
    async with app.test_matcher(matchers) as ctx:
        ctx.receive_event(bot, qq_message(True, "/绑定账号帮助"))
        ctx.receive_event(bot, qq_message(True, "/竞技场帮助"))
        ctx.receive_event(bot, qq_message(True, "/#帮助"))
        ctx.receive_event(bot, qq_message(True, "/塔罗牌 帮助"))
        ctx.receive_event(bot, qq_message(True, "/今日运势帮助"))
        ctx.receive_event(bot, qq_message(True, "/主题列表"))

    # Assert
    messages = [body for path, body in requests if path.endswith("/messages")]
    assert len(messages) == 6, messages
    for idx, body in enumerate(messages):
        assert body["msg_type"] == 2, (idx, body)

    login_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(messages[0]["markdown"]["content"])]
    assert "/web" in login_cmds
    assert "/会战账号" in login_cmds

    arena_md = messages[1]["markdown"]["content"]
    assert "qqbot-media://image/" in arena_md
    arena_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(arena_md)]
    assert "/竞技场查询" in arena_cmds
    assert "/竞技场订阅状态" in arena_cmds
    assert "/竞技场绑定 " in arena_cmds

    autopcr_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(messages[2]["markdown"]["content"])]
    assert "#配置日常" in autopcr_cmds
    assert "#清日常" in autopcr_cmds
    assert "#卡池" in autopcr_cmds

    tarot_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(messages[3]["markdown"]["content"])]
    assert "/占卜" in tarot_cmds
    assert "/塔罗牌" in tarot_cmds

    fortune_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(messages[4]["markdown"]["content"])]
    assert "/今日运势" in fortune_cmds
    assert "/主题列表" in fortune_cmds

    theme_cmds = [cmd for _, cmd, _ in _parse_cmd_tags(messages[5]["markdown"]["content"])]
    assert any(cmd.endswith("抽签") for cmd in theme_cmds), theme_cmds


def test_suspended_event_handler_has_valid_typed_signature(loaded_chiffon_bot):
    # Arrange
    from nonebot.adapters import Event
    from nonebot.dependencies.utils import get_typed_signature
    from src.plugins.chiffon_bot.app.commands import event as event_module

    # Act: locate the suspended /event handler registered by chiffon_bot
    paused_handlers = [
        dep.call
        for matcher in loaded_chiffon_bot.matcher
        for dep in matcher.handlers
        if getattr(dep.call, "__name__", "") == "paused"
        and getattr(dep.call, "__module__", "") == event_module.__name__
    ]

    # Assert: annotation resolves cleanly to Event (no unresolved ForwardRef NameError)
    assert paused_handlers
    sig = get_typed_signature(paused_handlers[0])
    assert sig.parameters["event"].annotation is Event
