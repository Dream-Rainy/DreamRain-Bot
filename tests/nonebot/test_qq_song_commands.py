import asyncio
from base64 import b64decode
from contextlib import ExitStack
from io import BytesIO
import re
from urllib.parse import unquote
from xml.etree.ElementTree import fromstring
from unittest.mock import AsyncMock

import pytest
from diskcache import Cache
from nonebot import get_driver
from nonebot.adapters.onebot.v11 import Adapter as OneBotAdapter, Bot as OneBot
from nonebot.adapters.qq.models.payload import Dispatch
from PIL import Image

from tests.fixtures.qq import qq_message
from tests.fixtures.song_seed import CHUNI_SONG_ID
from tests.nonebot.test_arcade_queries import _group_event


@pytest.mark.parametrize(("group", "target"), [(True, "groups/group-007"), (False, "users/000123")])
async def test_missing_song_replies_with_text_in_the_originating_chat(
    app, loaded_chiffon_bot, seeded_song_db, qq_transport, group, target,
):
    bot, requests = qq_transport
    event = qq_message(group, "/mai.song 987654321")

    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(bot, event)

    (path, reply), = requests
    assert path == f"/v2/{target}/messages"
    assert (reply["msg_id"], reply["msg_type"], reply["content"]) == ("msg-0007", 0, "未找到该 maimai 乐曲")


@pytest.fixture
def rendered_card(loaded_chiffon_bot, monkeypatch, tmp_path):
    from src.plugins.chiffon_bot.domains.chunithm.views import chuni_bg_draw
    from src.plugins.chiffon_bot.domains.maimai.views import mai_bg_draw

    output = BytesIO()
    Image.new("RGB", (2, 2), "blue").save(output, format="JPEG")
    card = output.getvalue()
    with ExitStack() as stack:
        for view, cache_name in (
            (mai_bg_draw, "_song_info_img_cache"),
            (chuni_bg_draw, "_chuni_song_info_img_cache"),
        ):
            cache = stack.enter_context(Cache(tmp_path / cache_name))
            monkeypatch.setattr(view, cache_name, cache)
            monkeypatch.setattr(view, "template_to_pic", AsyncMock(return_value=card))
        yield card


@pytest.mark.parametrize(("group", "target"), [(True, "groups/group-007"), (False, "users/000123")])
async def test_song_hit_uploads_and_replies_with_the_card_in_the_originating_chat(
    app, loaded_chiffon_bot, seeded_song_db, qq_transport, rendered_card, group, target,
):
    bot, requests = qq_transport
    event = qq_message(group, f"/chuni.song {CHUNI_SONG_ID}")

    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(bot, event)

    (upload_path, upload), (send_path, reply) = requests
    assert (upload_path, send_path) == (f"/v2/{target}/files", f"/v2/{target}/messages")
    assert (upload["file_type"], upload["srv_send_msg"], b64decode(upload["file_data"])) == (1, False, rendered_card)
    assert (reply["msg_id"], reply["msg_type"], reply["media"]["file_info"]) == (
        "msg-0007", 7, "uploaded-song-card",
    )


async def test_should_reply_with_one_complete_card_for_a_catalog_only_chuni_song(
    app, loaded_chiffon_bot, seeded_song_db, qq_transport, rendered_card,
):
    from arcade_helper.catalog import CatalogRecord
    from arcade_helper.core.song import SongData
    from src.plugins.chiffon_bot.integrations.lxns.client import lxns_client

    # Arrange a source-only song, explicitly queried by its own catalog identifier.
    song = SongData(id=17511, title="1", artist="MOB CHOIR")
    row = CatalogRecord(song, song.model_dump(mode="json"), "only-one")
    import_result = await lxns_client.identities.import_records(
        "chunithm", [row], provider="arcade_songs", namespace="arcade_songs", complete=False,
    )
    source_id = import_result.song_ids["only-one"]
    bot, requests = qq_transport
    event = qq_message(True, f"/chuni song catalog:{source_id}")

    # Act
    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(bot, event)

    # Assert a native image reply, without a second caption or a standalone jacket.
    assert [path for path, _ in requests] == ["/v2/groups/group-007/files", "/v2/groups/group-007/messages"]
    upload, reply = (body for _, body in requests)
    assert b64decode(upload["file_data"]) == rendered_card
    assert (reply["msg_type"], reply["msg_id"], reply["media"]["file_info"]) == (7, event.id, "uploaded-song-card")


async def test_qq_private_help_lists_the_registered_maimai_commands(app, loaded_chiffon_bot, qq_transport):
    # Arrange a friend requesting the newly available help.
    bot, requests = qq_transport
    event = qq_message(False, "/mai.help")

    # Act.
    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(bot, event)

    # Assert the examples use the same command group as the actual matchers.
    [(path, body)] = requests
    assert path == "/v2/users/000123/messages" and body["msg_id"] == event.id
    assert body["msg_type"] == 2
    content = unquote(body["markdown"]["content"])
    assert all(command in content for command in ("/mai.song", "/mai.alias", "/mai.random"))


async def test_group_at_matches_when_qq_includes_the_bot_in_mentions(
    app, loaded_chiffon_bot, seeded_song_db, qq_transport,
):
    bot, requests = qq_transport
    event = qq_message(True, "/mai.song 987654321")
    event = type(event).model_validate({
        **event.model_dump(),
        "mentions": [{"scope": "single", "id": "bot-openid", "member_openid": "bot-openid",
                      "username": "test", "is_you": True, "bot": True}],
    })

    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(bot, event)

    (path, reply), = requests
    assert (path, reply["msg_id"], reply["content"]) == (
        "/v2/groups/group-007/messages", "msg-0007", "未找到该 maimai 乐曲",
    )


async def test_group_at_replies_when_the_gateway_only_supplies_group_openid(
    app, loaded_chiffon_bot, seeded_song_db, qq_transport,
):
    bot, requests = qq_transport
    payload = Dispatch.model_validate({
        "op": 0, "t": "GROUP_AT_MESSAGE_CREATE", "d": {
            "id": "gateway-message", "group_openid": "group-007",
            "content": " /mai.song 987654321", "timestamp": "2026-07-21T10:00:00+08:00",
            "author": {"id": "member-A", "member_openid": "member-A", "member_role": "member", "bot": False},
        },
    })

    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(bot, bot.adapter.payload_to_event(payload))

    (path, reply), = requests
    assert (path, reply["msg_id"], reply["content"]) == (
        "/v2/groups/group-007/messages", "gateway-message", "未找到该 maimai 乐曲",
    )


@pytest.mark.parametrize("addressed", [True, False])
async def test_full_group_mode_answers_song_commands_with_or_without_a_mention(
    app, loaded_chiffon_bot, seeded_song_db, qq_transport, addressed,
):
    bot, requests = qq_transport
    data = qq_message(True, "/mai.song 987654321").model_dump()
    if addressed:
        data["mentions"] = [{"scope": "single", "id": "bot-openid", "member_openid": "bot-openid",
                             "username": "test", "is_you": True, "bot": True}]
    payload = Dispatch.model_validate({"op": 0, "t": "GROUP_MESSAGE_CREATE", "d": data})

    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(bot, bot.adapter.payload_to_event(payload))

    (path, reply), = requests
    assert (path, reply["msg_id"], reply["content"]) == (
        "/v2/groups/group-007/messages", "msg-0007", "未找到该 maimai 乐曲",
    )


@pytest.mark.parametrize("content", ["大家今天想听什么歌？", "/admin.search", "<@OTHER> /mai.song 987654321"])
async def test_full_group_mode_ignores_conversation_and_commands_reserved_for_onebot(
    app, loaded_chiffon_bot, seeded_song_db, qq_transport, monkeypatch, content,
):
    # Arrange a full-group event whose sender could satisfy the legacy SUPERUSER rule.
    bot, requests = qq_transport
    monkeypatch.setattr(bot.config, "superusers", {"member-A"})
    data = qq_message(True, content).model_dump()
    if "<@OTHER>" in content:
        data["mentions"] = [{"scope": "single", "id": "OTHER", "member_openid": "OTHER",
                             "username": "other", "is_you": False, "bot": True}]
    payload = Dispatch.model_validate({"op": 0, "t": "GROUP_MESSAGE_CREATE", "d": data})

    # Act.
    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(bot, bot.adapter.payload_to_event(payload))

    # Assert the event produced no reply.
    assert requests == []




async def import_choice_songs(game, songs):
    from arcade_helper.catalog import CatalogRecord
    from src.plugins.chiffon_bot.integrations.lxns.client import lxns_client

    rows = [CatalogRecord(song, song.model_dump(mode="json"), str(song.id)) for song in songs]
    result = await lxns_client.identities.import_records(
        game, rows, provider="arcade_songs", namespace="arcade_songs", complete=False,
    )
    return [result.song_ids[str(song.id)] for song in songs]


def button_event(bot, group, interaction, data, *, envelope=True):
    body = {
        "id": interaction, "application_id": bot.self_id, "type": 11, "version": 1,
        "timestamp": "2026-11-27T22:30:00+08:00", "scene": "group" if group else "c2c",
        "chat_type": 1 if group else 2, "data": {"type": 11, "resolved": {"button_data": data}},
    }
    if group:
        body.update(group_openid="group-007", group_member_openid="member-A")
    else:
        body.update(user_openid="000123")
    payload = {"op": 0, "t": "INTERACTION_CREATE", "d": body}
    if envelope:
        payload["id"] = "INTERACTION_CREATE:dispatch-" + interaction
    return bot.adapter.payload_to_event(Dispatch.model_validate(payload))


@pytest.mark.parametrize("group", [True, False], ids=["group", "private"])
async def test_should_send_a_keyboard_and_ack_each_selected_song_once_without_a_second_user_message(
    app, loaded_chiffon_bot, seeded_song_db, qq_transport, rendered_card, monkeypatch, group,
):
    from arcade_helper.core.song import SongData
    from src.plugins.chiffon_bot.domains.chunithm.views import chuni_bg_draw

    # Arrange two songs sharing an alias. Capture the PUT body separately from media uploads.
    songs = [SongData(id=7100, title="1", artist="MOB CHOIR", aliases=["选歌回调"]),
             SongData(id=7200, title="モニタリング", artist="DECO*27", aliases=["选歌回调"])]
    ids = await import_choice_songs("chunithm", songs)
    bot, requests = qq_transport
    monkeypatch.setattr(bot.bot_info.intent, "interaction", True)
    target = "/v2/groups/group-007" if group else "/v2/users/000123"
    ack = []
    transport = bot.adapter.request

    async def capture(req):
        if req.url.path.startswith("/interactions/"):
            ack.append((req.method, req.url.path, req.json))
        return await transport(req)

    monkeypatch.setattr(bot.adapter, "request", capture)
    async def receive(event):
        async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
            ctx.receive_event(bot, event)

    # Act through the normal message matcher, then deliver native button events directly.
    await receive(qq_message(group, "/chuni song 选歌回调"))
    (path, menu), = requests
    assert (path, menu["msg_type"]) == (target + "/messages", 2)
    buttons = [b for row in menu["keyboard"]["content"]["rows"] for b in row["buttons"]]
    assert [(b["action"]["type"], b["action"]["data"]) for b in buttons] == [
        (1, f"song:chuni:catalog:{sid}") for sid in ids
    ]
    assert all(s.title in b["render_data"]["label"] for s, b in zip(songs, buttons, strict=True))
    assert "<qqbot-cmd-input" not in menu["markdown"]["content"]
    requests.clear()
    for index in (1, 0):
        click = button_event(bot, group, f"click-{group}-{index}", buttons[index]["action"]["data"])
        await receive(click)
        await receive(click)

    # Assert acknowledgement precedes one image per distinct click and uses the two Tencent IDs correctly.
    expected = [f"click-{group}-{i}" for i in (1, 0)]
    assert ack == [("PUT", f"/interactions/{iid}", {"code": 0}) for iid in expected]
    assert [p for p, _ in requests] == [
        p for iid in expected for p in (f"/interactions/{iid}", target + "/files", target + "/messages")
    ]
    assert [(body["event_id"], body["msg_type"], body["media"]["file_info"], body.get("msg_id"))
            for p, body in requests if p.endswith("/messages")] == [
        ("INTERACTION_CREATE:dispatch-" + iid, 7, "uploaded-song-card", None) for iid in expected
    ]
    assert [c.kwargs["templates"]["song_info"]["title"] for c in chuni_bg_draw.template_to_pic.call_args_list] == [
        "モニタリング", "1",
    ]


async def test_should_ack_before_slow_route_lookup_and_only_send_in_an_authorized_chat(
    app, loaded_chiffon_bot, seeded_song_db, qq_transport, monkeypatch,
):
    from src.qq_identity import GroupBinding

    from tortoise import connections

    # Arrange a revoked group route and a database read that we control at the I/O boundary.
    bot, requests = qq_transport
    monkeypatch.setattr(bot.bot_info.intent, "interaction", True)
    route = await GroupBinding.create(legacy_group="456", app_id=bot.self_id, group_openid="group-007", delivery="onebot")
    wire = []
    transport = bot.adapter.request

    async def capture(req):
        if req.url.path.startswith("/interactions/"):
            wire.append((req.url.path, req.json))
        return await transport(req)

    monkeypatch.setattr(bot.adapter, "request", capture)
    db = connections.get("default")
    select = db.execute_query
    lookup_started = asyncio.Event()
    allow_lookup = asyncio.Event()

    async def delayed_read(sql, *args, **kwargs):
        if "qq_groups" in sql and sql.lstrip().upper().startswith("SELECT"):
            lookup_started.set()
            await allow_lookup.wait()
        return await select(sql, *args, **kwargs)

    monkeypatch.setattr(db, "execute_query", delayed_read)

    async def click(event):
        async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
            ctx.receive_event(bot, event)

    # Act and observe the actual HTTP acknowledgement while the DB is still unavailable.
    pending = asyncio.create_task(click(button_event(bot, True, "switched", "song:mai:id:181")))
    try:
        await asyncio.wait_for(lookup_started.wait(), timeout=5)
        acknowledged_before_database = list(wire)
    finally:
        allow_lookup.set()
        try:
            await pending
            await click(button_event(bot, False, "no-envelope", "song:chuni:id:1", envelope=False))
            await click(button_event(bot, False, "foreign", "other:action"))
        finally:
            await route.delete()

    # Assert receipt, then denial of card delivery. Malformed clicks still get an error.
    assert acknowledged_before_database == [("/interactions/switched", {"code": 0})]
    assert wire == [("/interactions/switched", {"code": 0}), ("/interactions/no-envelope", {"code": 1})]
    assert all(path.startswith("/interactions/") for path, _ in requests)


async def test_should_keep_a_working_list_after_tencent_explicitly_denies_custom_keyboards(
    app, loaded_chiffon_bot, seeded_song_db, qq_transport, monkeypatch,
):
    from arcade_helper.core.song import SongData
    from nonebot.drivers import Response

    # Arrange a valid ambiguous query and Tencent's keyboard permission refusal.
    await import_choice_songs("maimai", [SongData(id=7210, title="181", artist="数字曲师")])
    bot, requests = qq_transport
    monkeypatch.setattr(bot.bot_info.intent, "interaction", True)
    transport = bot.adapter.request
    rejected = []

    async def reject_keyboard(req):
        if req.json and req.json.get("keyboard"):
            rejected.append(req.url.path)
            return Response(403, content=b'{"code":304057,"message":"not allowd custom keyborad"}')
        return await transport(req)

    monkeypatch.setattr(bot.adapter, "request", reject_keyboard)
    # Act
    for _ in range(2):
        async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
            ctx.receive_event(bot, qq_message(True, "/mai.song 181"))

    # Assert one definitive denial, then one usable reply to each query.
    assert rejected == ["/v2/groups/group-007/messages"]
    assert [(p, len(command_tags(menu))) for p, menu in requests] == [("/v2/groups/group-007/messages", 2)] * 2


def command_tags(reply):
    assert reply["msg_type"] == 2, reply
    return [fromstring(tag) for tag in re.findall(r"<qqbot-cmd-(?:input|enter)\b[^>]*?/>", reply["markdown"]["content"])]


@pytest.mark.parametrize("group", [True, False], ids=["group", "private"])
async def test_should_open_each_selected_chuni_card_from_the_same_choice_list(
    app, loaded_chiffon_bot, seeded_song_db, qq_transport, rendered_card, group,
):
    from arcade_helper.core.song import SongData
    from src.plugins.chiffon_bot.domains.chunithm.views import chuni_bg_draw

    # Arrange two source-only songs with the same exact alias, including a numeric title.
    first = SongData(id=17511, title="1", artist="MOB CHOIR「モブサイコ100 Ⅲ」", aliases=["合测选曲"])
    second = SongData(id=17628, title="モニタリング", artist="DECO*27", aliases=["合测选曲"])
    ids = await import_choice_songs("chunithm", [first, second])
    bot, requests = qq_transport
    target = "/v2/groups/group-007" if group else "/v2/users/000123"
    async def send(command):
        async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
            ctx.receive_event(bot, qq_message(group, command))

    # Act through the registered matcher, then replay the commands the QQ client would send.
    await send("/chuni song 合测选曲")
    (path, menu), = requests
    tags = command_tags(menu)
    assert path == target + "/messages"
    assert [tag.tag for tag in tags] == ["qqbot-cmd-input" if group else "qqbot-cmd-enter"] * 2
    commands = [unquote(tag.attrib["text"]) for tag in tags]
    assert commands == [f"/chuni song catalog:{sid}" for sid in ids]
    if group:
        for tag, song in zip(tags, (first, second), strict=True):
            assert song.title in unquote(tag.attrib["show"])
            assert song.artist in unquote(menu["markdown"]["content"])
    else:
        assert all(song.title in menu["markdown"]["content"] for song in (first, second))
    # QQ decodes action labels before display (the artist contains "100 Ⅲ").
    visible_content = unquote(menu["markdown"]["content"])
    assert visible_content.count("100%") == 2
    requests.clear()
    for command in reversed(commands):
        await send(command)

    # Assert the selected titles reached the HTML renderer, each followed by exactly one native image reply.
    assert [(call.kwargs["template_name"], call.kwargs["templates"]["song_info"]["title"])
            for call in chuni_bg_draw.template_to_pic.call_args_list] == [
        ("chuni_song_info.html", second.title), ("chuni_song_info.html", first.title),
    ]
    assert [p for p, _ in requests] == [target + "/files", target + "/messages"] * 2
    assert [(body["msg_type"], body["media"]["file_info"]) for _, body in requests[1::2]] == [
        (7, "uploaded-song-card"), (7, "uploaded-song-card"),
    ]


@pytest.mark.parametrize("delivery", ["qq", "onebot"])
async def test_should_route_the_mai_choice_list_once_and_distinguish_a_native_id_from_a_numeric_title(
    app, loaded_chiffon_bot, seeded_song_db, qq_transport, rendered_card, monkeypatch, delivery,
):
    from arcade_helper.core.song import SongData
    from src.plugins.chiffon_bot.domains.maimai.views import mai_bg_draw
    from src.plugins.chiffon_bot.integrations.lxns.client import lxns_client
    from tests.fixtures.song_seed import MAI_SONG_TITLE

    # Arrange a title that collides with the seeded song's native ID.
    (catalog_id,) = await import_choice_songs("maimai", [SongData(id=9050, title="181", artist="数字曲师")])
    official, requests = qq_transport
    onebot = OneBot(OneBotAdapter(get_driver()), self_id="10000")
    old_replies = []

    async def record_onebot_api(bot, api, **params):
        if api.startswith("send_"):
            old_replies.append("".join(seg.data["text"] for seg in params["message"] if seg.type == "text"))
            return {"message_id": 4321}
        if api == "set_msg_emoji_like":
            return {}
        raise NotImplementedError(api)

    monkeypatch.setattr(onebot.adapter, "_call_api", record_onebot_api)
    monkeypatch.setattr(lxns_client.catalog, "fetch_maimai_song_collections", AsyncMock(return_value=[]))

    # Act with both bots receiving the same message.
    async def send(command):
        await dispatch_unmentioned_group_command(app, loaded_chiffon_bot, official, onebot, command, delivery)
    await send("mai.song 181")

    # Assert the routed bot owns the list. Selecting the native song bypasses the numeric title.
    if delivery == "onebot":
        assert requests == []
        (plain,) = old_replies
        assert f"[181] {MAI_SONG_TITLE}" in plain and f"[catalog:{catalog_id}] 181" in plain
        assert "<qqbot-cmd-" not in plain
        return
    assert old_replies == []
    (path, menu), = requests
    assert path == "/v2/groups/group-007/messages"
    tags = command_tags(menu)
    commands = {unquote(tag.attrib["text"]) for tag in tags}
    assert commands == {"mai.song id:181", f"mai.song catalog:{catalog_id}"}
    requests.clear()
    await send("mai.song id:181")
    assert old_replies == []
    assert [p for p, _ in requests] == ["/v2/groups/group-007/files", "/v2/groups/group-007/messages"]
    assert mai_bg_draw.template_to_pic.call_args.kwargs["templates"]["song_info"]["title"] == MAI_SONG_TITLE


async def dispatch_unmentioned_group_command(app, plugin, official, onebot, text, delivery):
    from src.qq_identity import GroupBinding

    old_event = _group_event(text, 31)
    data = {
        "id": "msg-0007", "timestamp": "2026-01-01T12:00:00+08:00",
        "content": text, "group_openid": "group-007",
        "author": {"id": "member-A", "member_openid": "member-A", "member_role": "member", "bot": False},
    }
    official_event = official.adapter.payload_to_event(
        Dispatch.model_validate({"op": 0, "t": "GROUP_MESSAGE_CREATE", "d": data})
    )
    route = await GroupBinding.create(
        legacy_group=str(old_event.group_id), app_id=official.self_id,
        group_openid=official_event.group_openid, delivery=delivery,
    )
    try:
        async with app.test_matcher(list(plugin.matcher)) as ctx:
            ctx.receive_event(onebot, old_event)
            ctx.receive_event(official, official_event)
    finally:
        await route.delete()


@pytest.mark.parametrize(("command", "game_code"), [("mai.song", "maimai"), ("chuni.song", "chunithm")])
@pytest.mark.parametrize("delivery", ["qq", "onebot"])
async def test_only_the_selected_bot_replies_when_both_receive_a_verified_groups_song_command(
    app, loaded_chiffon_bot, seeded_song_db, qq_transport, monkeypatch, command, game_code, delivery,
):
    official, requests = qq_transport
    onebot = OneBot(OneBotAdapter(get_driver()), self_id="10000")
    replies = []

    async def record_onebot_send(self, event, message, **kwargs):
        replies.append(("onebot", str(message)))

    monkeypatch.setattr(OneBot, "send", record_onebot_send)
    await dispatch_unmentioned_group_command(app, loaded_chiffon_bot, official, onebot, f"/{command}", delivery)

    replies.extend(("qq", data["content"]) for path, data in requests if path.endswith("/messages"))
    assert replies == [(delivery, f"查询条件不可以为空哟，例如：/{game_code}.song 1")]


@pytest.mark.parametrize(("text", "delivery"), [
    ("/mai.song 181", "qq"), ("/mai song 181", "onebot"),
    ("/chuni.song 1", "onebot"), ("/chuni song 1", "qq"),
    ("mai.song 181", "qq"), ("mai song 181", "qq"),
])
async def test_only_the_routed_bot_replies_with_a_card_when_a_group_uses_either_separator_without_mentions(
    app, loaded_chiffon_bot, seeded_song_db, qq_transport, rendered_card, monkeypatch, text, delivery,
):
    # Arrange
    from src.plugins.chiffon_bot.integrations.lxns.client import lxns_client

    official, requests = qq_transport
    onebot = OneBot(OneBotAdapter(get_driver()), self_id="10000")
    messages = []

    async def record_onebot_api(bot, api, **params):
        if api == "set_msg_emoji_like":
            return {}
        if api.startswith("send_"):
            messages.append(params)
            return {"message_id": 4321}
        raise NotImplementedError(api)

    monkeypatch.setattr(onebot.adapter, "_call_api", record_onebot_api)
    monkeypatch.setattr(lxns_client.catalog, "fetch_maimai_song_collections", AsyncMock(return_value=[]))

    # Act
    await dispatch_unmentioned_group_command(app, loaded_chiffon_bot, official, onebot, text, delivery)

    # Assert
    if delivery == "qq":
        assert messages == []
        (upload_path, upload), (reply_path, reply) = requests
        assert (upload_path, upload["srv_send_msg"], b64decode(upload["file_data"])) == (
            "/v2/groups/group-007/files", False, rendered_card,
        )
        assert (reply_path, reply["msg_id"], reply["msg_type"], reply["media"]["file_info"]) == (
            "/v2/groups/group-007/messages", "msg-0007", 7, "uploaded-song-card",
        )
    else:
        assert requests == []
        (send,) = messages
        assert send["group_id"] == 456
        reply_segment, image_segment = send["message"]
        assert (reply_segment.type, str(reply_segment.data["id"])) == ("reply", "31")
        scheme, encoded = image_segment.data["file"].split("://", 1)
        assert (image_segment.type, scheme, b64decode(encoded)) == ("image", "base64", rendered_card)


@pytest.mark.parametrize("group", [True, False], ids=["group", "private"])
async def test_cross_game_candidates_open_the_exact_song_on_one_click(
    app, loaded_chiffon_bot, seeded_song_db, qq_transport, rendered_card, monkeypatch, group,
):
    from arcade_helper.core.song import SongData
    from nonebot.message import handle_event
    from src.plugins.chiffon_bot.domains.chunithm.views import chuni_bg_draw
    from src.qq_identity import GroupBinding

    # Arrange two songs from distinct games with the same searchable title.
    title = "跨游戏选择测试"
    (chuni_id,) = await import_choice_songs("chunithm", [SongData(id=7210, title=title, artist="曲师 A")])
    (arcade_id,) = await import_choice_songs("sdvx", [SongData(id=7220, title=title, artist="曲师 B")])
    bot, sent = qq_transport
    monkeypatch.setattr(bot.bot_info.intent, "interaction", True)
    route = await GroupBinding.create(
        legacy_group="456", app_id=bot.self_id, group_openid="group-007", delivery="qq",
    ) if group else None
    transport = bot.adapter.request

    async def record_requests(request):
        response = await transport(request)
        if request.url.path.startswith("/interactions/"):
            sent[-1] = (request.url.path, request.json)
        if request.url.path.endswith("/messages") and "回复选项序号" in request.json.get("content", ""):
            await handle_event(bot, qq_message(group, "取消"))
        return response

    monkeypatch.setattr(bot.adapter, "request", record_requests)

    async def receive(event):
        async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
            ctx.receive_event(bot, event)

    # Act through the actual query and its QQ callbacks, without a user message for each selection.
    try:
        await receive(qq_message(group, f"{title}是什么歌"))
        (target, menu), = sent
        assert menu["msg_type"] == 2
        buttons = [b for row in menu["keyboard"]["content"]["rows"] for b in row["buttons"]]
        assert [b["action"]["type"] for b in buttons] == [1, 1]
        assert {"chunithm", "sdvx"} <= set(re.findall(r"chunithm|sdvx", menu["markdown"]["content"].lower()))
        chuni = next(b["action"]["data"] for b in buttons if f"chunithm:catalog:{chuni_id}" in b["action"]["data"])
        arcade = next(b["action"]["data"] for b in buttons if f"sdvx:catalog:{arcade_id}" in b["action"]["data"])
        sent.clear()
        wrong_user = button_event(bot, group, f"natural-wrong-user-{group}", chuni)
        if group:
            wrong_user.group_member_openid = "member-B"
        else:
            wrong_user.user_openid = "000999"
        await receive(wrong_user)
        if group:
            wrong_room = button_event(bot, group, "natural-wrong-room", chuni)
            wrong_room.group_openid = "group-other"
            await receive(wrong_room)

        click = button_event(bot, group, f"natural-first-{group}", chuni)
        await receive(click)
        await receive(click)
        await receive(button_event(bot, group, f"natural-second-{group}", arcade))
    finally:
        if route:
            await route.delete()

    # Assert only the originator received one result for each distinct selection.
    replies = [body for path, body in sent if path == target]
    assert [(body["event_id"], body["msg_type"]) for body in replies] == [
        (f"INTERACTION_CREATE:dispatch-natural-first-{group}", 7),
        (f"INTERACTION_CREATE:dispatch-natural-second-{group}", 0),
    ]
    assert f"曲名: {title} ({arcade_id})" in replies[1]["content"]
    assert "艺术家: 曲师 B" in replies[1]["content"]
    assert chuni_bg_draw.template_to_pic.call_args.kwargs["templates"]["song_info"]["title"] == title
    expected = [f"natural-wrong-user-{group}"]
    if group:
        expected += ["natural-wrong-room"]
    expected += [f"natural-first-{group}", f"natural-second-{group}"]
    acknowledgements = [(path, body) for path, body in sent if path.startswith("/interactions/")]
    assert acknowledgements == [(f"/interactions/{iid}", {"code": 0}) for iid in expected]
    assert [p for p, _ in sent].index(f"/interactions/natural-first-{group}") < [p for p, _ in sent].index(target)


async def test_cross_game_keyboard_shows_ten_results_in_five_rows(
    app, loaded_chiffon_bot, seeded_song_db, qq_transport, monkeypatch,
):
    from arcade_helper.core.song import SongData
    from nonebot.message import handle_event

    # Arrange eleven results from the same alias, with the last result outside the visible limit.
    alias = "同名候选测试"
    songs = [SongData(id=8000 + i, title=f"候选曲{i}", artist="曲师", aliases=[alias]) for i in range(11)]
    await import_choice_songs("sdvx", songs)
    bot, sent = qq_transport
    monkeypatch.setattr(bot.bot_info.intent, "interaction", True)
    transport = bot.adapter.request

    async def finish_legacy_menu(request):
        receipt = await transport(request)
        if request.url.path.endswith("/messages") and "回复选项序号" in request.json.get("content", ""):
            await handle_event(bot, qq_message(False, "取消"))
        return receipt

    monkeypatch.setattr(bot.adapter, "request", finish_legacy_menu)

    # Act
    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(bot, qq_message(False, f"{alias}是什么歌"))

    # Assert the route sends a single keyboard within QQ's row limit, with a visible remainder.
    (path, menu), = sent
    assert path == "/v2/users/000123/messages" and menu["msg_type"] == 2
    assert [len(row["buttons"]) for row in menu["keyboard"]["content"]["rows"]] == [2] * 5
    assert "还有 1 个收录" in menu["markdown"]["content"]
