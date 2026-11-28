from base64 import b64decode

import nonebot
import pytest_asyncio
from nonebot.adapters.qq.models.payload import Dispatch

from tests.fixtures.qq import qq_message


def full_group(bot, text, message_id, *, role='member'):
    data = qq_message(True, text).model_dump(exclude={"group_id"})
    data["id"] = message_id
    data["author"]["member_role"] = role
    return bot.adapter.payload_to_event(Dispatch.model_validate({"op": 0, "t": "GROUP_MESSAGE_CREATE", "d": data}))


async def test_concurrent_dispatch_readers_share_one_uuid_transaction_per_message(uuid_storage, seeded_song_db, qq_transport):
    import asyncio
    from sqlalchemy import event as sql_events
    from src.plugin_adapters.context import group_subjects
    from src.plugins.platform_adapter import identity

    # Arrange a known identity and count real transactions opened by its consumers.
    bot, _ = qq_transport
    first = full_group(bot, "/chuni song 1", "first-read")
    second = full_group(bot, "/chuni song 1", "next-read")
    expected = await identity.subjects_for_event(bot, first)
    engine = uuid_storage.kw["bind"].sync_engine
    transactions = []

    def began(connection):
        transactions.append(connection)

    sql_events.listen(engine, "begin", began)
    try:
        # Act
        both = await asyncio.gather(group_subjects(bot, first), group_subjects(bot, first))
        first_count = len(transactions)
        again = await group_subjects(bot, second)
    finally:
        sql_events.remove(engine, "begin", began)

    # Assert a single read for the first delivery, and a fresh read for the next one.
    assert both == [expected, expected] and again == expected
    assert (first_count, len(transactions)) == (1, 2)


async def test_wordcloud_only_registers_an_authorized_source_change(app, uuid_storage, seeded_song_db, qq_transport):
    import src.bootstrap
    from datetime import datetime
    from sqlalchemy import select
    from src.platform_identity import ProviderAlias, ProviderKey, resolve
    from src.plugin_adapters.storage import CloudSource
    from src.plugin_routing import register_feature
    from src.plugins.permission_admin.store import set_rule
    from src.qq_identity import OfficialIdentity

    # Arrange a verified room with an existing OneBot source and wordcloud disabled.
    bot, _ = qq_transport
    watch = nonebot.require("nonebot_plugin_wordcloud").watch
    register_feature(watch, "wordcloud", native=True, passive=True)
    async with uuid_storage.kw["bind"].begin() as connection:
        await connection.run_sync(CloudSource.__table__.create)
    async with uuid_storage.begin() as db:
        key = ProviderKey.official(OfficialIdentity(bot.self_id, "member-A", "group-007"), "group")
        room = await resolve(db, key)
        db.add(CloudSource(room=room, since=datetime(2020, 1, 1), provider="onebot", bot="10000", address="456"))
        await set_rule(db, "blocked_groups", room, plugin="nonebot_plugin_wordcloud", enabled=True)

    async def deliver(label, member):
        ev = full_group(bot, "普通发言", label)
        ev.author.member_openid = member
        async with app.test_matcher([watch]) as ctx:
            ctx.receive_event(bot, ev)

    # Act through the same matcher used for ordinary group traffic.
    await deliver("denied-source", "denied-speaker")
    async with uuid_storage.begin() as db:
        denied_sources = list(await db.scalars(select(CloudSource.provider).order_by(CloudSource.id)))
        await set_rule(db, "blocked_groups", room, plugin="nonebot_plugin_wordcloud", enabled=False)
    await deliver("accepted-source", "allowed-speaker")
    await deliver("same-source", "same-source-speaker")

    # Assert the transition is recorded once, and a no-op observation creates no speaker account.
    async with uuid_storage() as db:
        sources = (await db.execute(select(CloudSource.provider, CloudSource.address).order_by(CloudSource.id))).all()
        untouched = await db.scalar(select(ProviderAlias.subject).filter_by(kind="user", external="same-source-speaker"))
    assert denied_sources == ["onebot"]
    assert sources == [("onebot", "456"), ("qq", "group-007")]
    assert untouched is None


@pytest_asyncio.fixture
async def qq_wordcloud_settings(seeded_song_db, uuid_storage, qq_transport, monkeypatch):
    from nonebot.config import Config, Env
    from nonebot.drivers.fastapi import Driver

    import src.bootstrap
    from src.plugin_adapters.uninfo import install_group_supplier
    from src.plugin_routing import register_feature
    from src.request_timing import install_loop_monitor

    plugin = nonebot.require("nonebot_plugin_wordcloud")
    from nonebot_plugin_chatrecorder import MessageRecord
    from nonebot_plugin_chatrecorder.adapters import qq as recorder
    from nonebot_plugin_uninfo import orm as uninfo
    from nonebot_plugin_uninfo.adapters.qq.main import fetcher

    monkeypatch.setattr(fetcher, "endpoint", fetcher.endpoint.copy())
    monkeypatch.setattr(fetcher, "session_cache", {})
    install_group_supplier()
    async with uuid_storage.kw["bind"].begin() as connection:
        for model in (uninfo.BotModel, uninfo.SceneModel, uninfo.UserModel, uninfo.SessionModel, MessageRecord):
            await connection.run_sync(model.__table__.create)
    monkeypatch.setattr(uninfo, "get_session", uuid_storage)
    monkeypatch.setattr(recorder, "get_session", uuid_storage)
    for command in (plugin.set_mask_cmd, plugin.remove_mask_cmd, plugin.schedule_cmd):
        register_feature(command, "wordcloud", native=True)
    driver = Driver(Env(), Config())
    install_loop_monitor(driver)
    server = driver.server_app
    async with server.router.lifespan_context(server):
        yield plugin, *qq_transport


async def test_wordcloud_schedule_shortcuts_still_require_a_group_admin(app, uuid_storage, qq_wordcloud_settings):
    from datetime import time

    from sqlalchemy import select

    from src.plugin_adapters.storage import CloudSchedule

    # Arrange the real settings matcher with a fresh schedule store.
    plugin, bot, requests = qq_wordcloud_settings
    async with uuid_storage.kw["bind"].begin() as conn:
        await conn.run_sync(CloudSchedule.__table__.create)
    messages = (
        full_group(bot, "开启词云每日定时发送 23:59:00+08:00", "enable-schedule", role="admin"),
        full_group(bot, "关闭词云每日定时发送", "member-denied"),
        full_group(bot, "/词云定时发送 每日", "read-schedule", role="admin"),
    )

    # Act
    async with app.test_matcher([plugin.schedule_cmd]) as ctx:
        for event in messages:
            ctx.receive_event(bot, event)

    # Assert that both the shortcut and primary command work, with the member's change denied.
    replies = [(body["msg_id"], body["content"]) for path, body in requests if path.endswith("/messages")]
    assert [mid for mid, _ in replies] == ["enable-schedule", "read-schedule"]
    assert replies[0][1].startswith("词云每日定时发送已开启，发送时间为：")
    assert replies[1][1] == replies[0][1]
    async with uuid_storage() as db:
        schedule = (await db.scalars(select(CloudSchedule))).one()
        assert (schedule.enabled, schedule.utc_time) == (True, time(15, 59))


async def test_wordcloud_shape_dialogue_accepts_an_image_followup(app, qq_wordcloud_settings, monkeypatch, tmp_path):
    from io import BytesIO

    from nonebot.adapters.qq import MessageSegment
    from nonebot.drivers import Response
    from PIL import Image

    # Arrange only the image fetch and file destination outside the real matcher.
    plugin, bot, requests = qq_wordcloud_settings
    monkeypatch.setattr(plugin.config, "DATA_DIR", tmp_path)
    data = BytesIO()
    Image.new("RGB", (3, 2), (10, 20, 30)).save(data, format="PNG")
    transport = bot.adapter.request

    async def fetch(request):
        if request.url.host == "wordcloud-media.invalid":
            return Response(200, content=data.getvalue())
        return await transport(request)

    monkeypatch.setattr(bot.adapter, "request", fetch)
    start = full_group(bot, "设置词云形状", "mask-command", role="admin")
    image = full_group(bot, "", "mask-image", role="admin")
    image.content = ""
    image.get_message().append(MessageSegment.image("https://wordcloud-media.invalid/shape.png"))

    # Act through the command and the generated image continuation.
    async with app.test_matcher([plugin.set_mask_cmd]) as ctx:
        ctx.receive_event(bot, start)
        ctx.receive_event(bot, image)

    # Assert the prompt and the image saved for this group.
    replies = [(body["msg_id"], body["content"]) for path, body in requests if path.endswith("/messages")]
    assert replies == [("mask-command", "请发送一张图片作为词云形状"), ("mask-image", "词云形状设置成功")]
    mask, = tmp_path.glob("mask-*.png")
    with Image.open(mask) as stored:
        assert (stored.size, stored.getpixel((0, 0))) == ((3, 2), (10, 20, 30))


async def test_full_group_repeats_once_at_threshold_and_respects_selected_route(app, uuid_storage, seeded_song_db, qq_transport, monkeypatch):
    from src.qq_identity import GroupBinding
    from tests.conftest import load_nonebot_plugin

    bot, requests = qq_transport
    plugin = load_nonebot_plugin("src.plugins.nonebot_plugin_repeater", "nonebot_plugin_repeater")
    config = plugin.module.config
    monkeypatch.setattr(config, "repeater_group", ["70601"])
    monkeypatch.setattr(config, "shortest_times", 2)
    route = await GroupBinding.create(legacy_group="70601", app_id=bot.self_id, group_openid="group-007", delivery="onebot")
    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(bot, full_group(bot, "一条普通消息", "not-selected"))
    route.delivery = "qq"
    await route.save()

    async with app.test_matcher(list(plugin.matcher)) as ctx:
        for mid in ("first", "second", "third"):
            ctx.receive_event(bot, full_group(bot, "一条普通消息", mid))

    assert [(path, reply["content"], reply["msg_id"]) for path, reply in requests] == [
        ("/v2/groups/group-007/messages", "一条普通消息", "second")]


async def test_guess_audio_uses_the_official_group_upload_and_reply(qq_transport, tmp_path):
    from nonebot.adapters.onebot.v11 import MessageSegment
    from src.plugin_adapters.guess_song import send_game_message

    bot, requests = qq_transport
    sample = tmp_path / "sample.mp3"
    sample.write_bytes(b"fixture audio")
    event = full_group(bot, "/听歌猜曲", "request-song")

    await send_game_message(bot, event, MessageSegment.record(sample.as_uri()))

    (upload_path, upload), (send_path, reply) = requests
    assert (upload_path, upload["file_type"], b64decode(upload["file_data"])) == (
        "/v2/groups/group-007/files", 3, b"fixture audio")
    assert (send_path, reply["media"]["file_info"], reply["msg_id"]) == (
        "/v2/groups/group-007/messages", "uploaded-song-card", "request-song")


async def test_disabled_group_cannot_use_the_guess_ranking_command_on_official_qq(app, uuid_storage, seeded_song_db, qq_transport):
    import src.bootstrap  # Configure the plugin packages as in bot.py.
    from src.plugin_routing import register_feature
    from src.plugins.platform_adapter import identity
    from src.plugins.permission_admin.store import set_rule

    bot, requests = qq_transport
    plugin = nonebot.require("nonebot_plugin_guess_song")
    register_feature(plugin.top_three, "guess_song", native=True)
    event = full_group(bot, "/前三", "disabled")
    subjects = await identity.subjects_for_event(bot, event)
    async with uuid_storage.begin() as db:
        await set_rule(db, "blocked_groups", subjects.group, plugin="nonebot_plugin_guess_song", enabled=True)
    from src.plugin_adapters.storage import GuessScore
    async with uuid_storage.kw["bind"].begin() as connection:
        await connection.run_sync(GuessScore.__table__.create)

    async with app.test_matcher([plugin.top_three]) as ctx:
        ctx.receive_event(bot, event)

    assert requests == []


async def test_official_ranking_reply_uses_the_current_uuid_score(app, uuid_storage, seeded_song_db, qq_transport):
    import src.bootstrap  # Configure the plugin packages as in bot.py.
    from src.plugin_adapters.guess_song import today
    from src.plugin_adapters.storage import GuessScore, score
    from src.plugin_routing import register_feature
    from src.plugins.platform_adapter import identity

    bot, requests = qq_transport
    plugin = nonebot.require("nonebot_plugin_guess_song")
    register_feature(plugin.top_three, "guess_song", native=True)
    event = full_group(bot, "/前三", "rank")
    who = await identity.subjects_for_event(bot, event)
    async with uuid_storage.kw["bind"].begin() as connection:
        await connection.run_sync(GuessScore.__table__.create)
    async with uuid_storage.begin() as db:
        await score(db, who.group, who.user, "cover", today(), "小明")

    async with app.test_matcher([plugin.top_three]) as ctx:
        ctx.receive_event(bot, event)

    (path, reply), = requests
    assert (path, reply["content"], reply["msg_id"]) == ("/v2/groups/group-007/messages", "猜曲绘 今日前三\n1. 小明　1 题", "rank")


async def test_official_group_admin_can_disable_a_game_and_a_member_cannot_reenable_it(
    app, uuid_storage, seeded_song_db, qq_transport,
):
    import src.bootstrap  # Configure the plugin packages as in bot.py.
    from src.plugin_adapters.guess_song import game_disabled
    from src.plugin_adapters.storage import GuessSettings
    from src.plugin_routing import register_feature
    from src.plugins.platform_adapter import identity

    bot, requests = qq_transport
    plugin = nonebot.require("nonebot_plugin_guess_song")
    commands = [plugin.disable_guess_game, plugin.enable_guess_game]
    for command in commands:
        register_feature(command, "guess_song", native=True)
    async with uuid_storage.kw["bind"].begin() as db:
        await db.run_sync(GuessSettings.__table__.create)
    admin = full_group(bot, "/关闭猜歌 猜曲绘", "disable", role="admin")
    member = full_group(bot, "/开启猜歌 猜曲绘", "enable")
    room = (await identity.subjects_for_event(bot, admin)).group

    async with app.test_matcher(commands) as ctx:
        ctx.receive_event(bot, admin)
        ctx.receive_event(bot, member)

    assert [data["msg_id"] for path, data in requests if path.endswith("/messages")] == ["disable"]
    assert await game_disabled(room, "cover") is True
