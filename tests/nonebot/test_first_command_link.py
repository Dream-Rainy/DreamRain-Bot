import asyncio
import json
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
import pytest_asyncio
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message, MessageSegment
from nonebot.adapters.qq.models.payload import Dispatch
from nonebot.drivers import Response
from nonebot.message import handle_event

from tests.nonebot.test_arcade_queries import _group_event
from tests.nonebot.test_binding_only_groups import onebot_wire


@pytest.fixture
def binding_bots(qq_transport, onebot_wire, monkeypatch, loaded_openid):
    from src.qq_first_command import clear_first_commands

    clear_first_commands()
    qq, qq_sent = qq_transport
    old = onebot_wire.bot
    monkeypatch.setattr(old.config, "openid_first_command_users", {}, raising=False)
    monkeypatch.setattr(old.config, "openid_auto_bind_all", True, raising=False)
    monkeypatch.setattr(old.config, "openid_official_uins", {qq.self_id: "22222"}, raising=False)
    rooms = {456: "音乐交流", 457: "另一群", "room-A": "音乐交流", "room-B": "另一群"}
    qq_http, ob_api = qq.adapter.request, Adapter._call_api

    async def request(req):
        if req.url.path.endswith("/info"):
            room = req.url.path.split("/")[-2]
            return Response(200, content=json.dumps({
                "group_openid": room, "group_name": rooms[room], "group_finger_memo": "",
                "group_class_text": "", "group_tags": [], "group_member_num": 10,
            }).encode())
        return await qq_http(req)

    async def transport(adapter, bot, api, **args):
        if api == "get_group_info":
            room = args["group_id"]
            return {"group_id": room, "group_name": rooms[room]}
        return await ob_api(adapter, bot, api, **args)

    monkeypatch.setattr(qq.adapter, "request", request)
    monkeypatch.setattr(Adapter, "_call_api", transport)
    yield SimpleNamespace(qq=qq, old=old, qq_sent=qq_sent, old_sent=onebot_wire.sent, rooms=rooms)
    clear_first_commands()


@pytest_asyncio.fixture
async def finish_collision_window(monkeypatch):
    from src.qq_first_command import COLLISION_WINDOW

    loop = asyncio.get_running_loop()
    real_time = loop.time
    call_later = loop.call_later
    elapsed = 0.0
    observers = []

    def track_timer(delay, callback, *args, context=None):
        timer = call_later(delay, callback, *args, context=context)
        if delay == COLLISION_WINDOW:
            task = asyncio.current_task()
            if task is not None:
                observers.append((timer, task))
        return timer

    monkeypatch.setattr(loop, "time", lambda: real_time() + elapsed)
    monkeypatch.setattr(loop, "call_later", track_timer)

    async def finish():
        nonlocal elapsed
        # Let observers register their timers before advancing the loop clock.
        await asyncio.sleep(0)
        elapsed += 4.5
        deadline = loop.time()
        ready = [task for timer, task in observers if timer.when() <= deadline]
        async with asyncio.timeout(5):
            await asyncio.gather(*ready)

    return finish


@pytest.fixture
def group_reads(seeded_song_db, monkeypatch):
    from tortoise import Tortoise

    db = Tortoise.get_connection("default")
    execute = db.execute_query
    reads = []

    async def record(sql, *args, **kwargs):
        if sql.lstrip().upper().startswith("SELECT") and 'FROM "qq_groups"' in sql:
            reads.append(sql)
        return await execute(sql, *args, **kwargs)

    monkeypatch.setattr(db, "execute_query", record)
    return reads


def old_post(text, now, *, mid=101, author=123, room=456, at=None, nickname="玩家", card="",
             target=None):
    data = _group_event("", mid).model_dump(exclude={"original_message"})
    message = Message(MessageSegment.text(text))
    if at:
        message = MessageSegment.at(at) + MessageSegment.text(" " + text)
    if target is not None:
        message += MessageSegment.at(target) + MessageSegment.text(" ")
    data.update(time=now, user_id=author, group_id=room, message=message,
                sender={"user_id": author, "nickname": nickname, "card": card})
    return GroupMessageEvent.model_validate(data)


def qq_post(bot, text, now, *, mid="qq-1", author="member-A", room="room-A",
            kind="GROUP_MESSAGE_CREATE", at=False, nickname="玩家", card="", prefix=True,
            target=None, target_in_content=True):
    mention = {"scope": "single", "id": "bot-openid", "member_openid": "bot-openid",
               "username": "机器人", "bot": True, "is_you": True}
    mentions = [mention] if at else []
    if target is not None:
        if target_in_content:
            text += f"<@{target}> "
        mentions.append({"scope": "single", "id": target, "member_openid": target,
                         "username": "同一成员", "bot": False, "is_you": False})
    payload = {
        "id": mid, "timestamp": datetime.fromtimestamp(now, timezone.utc).isoformat(),
        "group_openid": room, "content": ("<@bot-openid> " if at and prefix else "") + text,
        "mentions": mentions, "message_type": 0,
        "author": {"id": author, "member_openid": author, "username": nickname,
                   "member_nickname": card, "bot": False, "member_role": "member"},
    }
    return bot.adapter.payload_to_event(Dispatch.model_validate({"op": 0, "t": kind, "d": payload}))


@pytest.mark.parametrize(("kind", "at", "prefix"), [
    ("GROUP_MESSAGE_CREATE", False, False),
    ("GROUP_AT_MESSAGE_CREATE", True, True),
    ("GROUP_MESSAGE_CREATE", True, True),
    ("GROUP_AT_MESSAGE_CREATE", True, False),
])
async def test_should_silently_merge_both_uuids_from_one_post_without_a_business_matcher(
    app, seeded_song_db, uuid_storage, binding_bots, finish_collision_window, kind, at, prefix,
):
    from src.platform_identity import active
    from src.plugins.platform_adapter.identity import subjects_for_event
    from src.qq_identity import OfficialIdentity, group_by_number, legacy_user

    # Arrange four independent subjects. Only one name field is usable on each path.
    b = binding_bots
    now, text = int(time.time()), "这是一句普通发言"
    old = old_post(text, now, at="22222" if at else None, card="群内昵称" if at else "")
    qq = qq_post(b.qq, text, now, kind=kind, at=at, prefix=prefix,
                 nickname="官方昵称" if at else "玩家", card="群内昵称" if at else "玩家")
    person = OfficialIdentity.from_event(b.qq, qq)
    before_old = await subjects_for_event(b.old, old)
    before_qq = await subjects_for_event(b.qq, qq)
    assert before_old.group != before_qq.group and before_old.user != before_qq.user

    # Act through both event pipelines, including the case where OneBot receives the @ first.
    ordered = [(b.old, old), (b.qq, qq)] if at else [(b.qq, qq), (b.old, old)]
    with app.provider.context({}):
        for bot, event in ordered:
            await handle_event(bot, event)
        for bot, event in reversed(ordered):
            await handle_event(bot, event)
        await finish_collision_window()

    # Assert the persisted redirects directly; resolving subjects here could perform a lazy merge.
    route = await group_by_number("456")
    stored_route = (route.app_id, route.group_openid, route.delivery) if route else None
    assert stored_route == (b.qq.self_id, person.group, "qq")
    assert await legacy_user(person) == "123"
    async with uuid_storage.begin() as db:
        assert await active(db, before_old.group, "group") == await active(db, before_qq.group, "group")
        assert await active(db, before_old.user, "user") == await active(db, before_qq.user, "user")
    assert (b.old_sent, b.qq_sent) == ([], [])


@pytest.mark.parametrize("mismatch", ["same-name", "other-room", "other-mention", "one-sided"])
async def test_should_skip_an_ambiguous_or_unpaired_message_without_sending(
    app, seeded_song_db, uuid_storage, binding_bots, finish_collision_window, mismatch,
):
    from src.qq_identity import GroupBinding, UserBinding

    b = binding_bots
    now, text = int(time.time()), "晚安"
    old = old_post(text, now, at="777" if mismatch == "other-mention" else None)
    room = "room-B" if mismatch == "other-room" else "room-A"
    with app.provider.context({}):
        await handle_event(b.old, old)
        if mismatch != "one-sided":
            await handle_event(b.qq, qq_post(b.qq, text, now, room=room))
        if mismatch == "same-name":
            await handle_event(b.qq, qq_post(b.qq, text, now, mid="qq-2", author="member-B"))
        await finish_collision_window()

    assert (await GroupBinding.filter(legacy_group="456").count(), await UserBinding.all().count()) == (0, 0)
    assert (b.old_sent, b.qq_sent) == ([], [])


async def test_should_keep_existing_owners_and_limit_the_enrolled_pilot(
    app, seeded_song_db, uuid_storage, binding_bots, finish_collision_window, monkeypatch,
):
    from src.qq_identity import GroupBinding, OfficialIdentity, UserBinding, confirm_account, issue_account

    # Arrange an enrolled person who already owns an official identity and an unenrolled bystander.
    b = binding_bots
    monkeypatch.setattr(b.old.config, "openid_auto_bind_all", False)
    monkeypatch.setattr(b.old.config, "openid_first_command_users", {"456": ["123"]})
    await GroupBinding.create(legacy_group="456", app_id=b.qq.self_id, group_openid="room-A",
                              legacy_bot=b.old.self_id, legacy_member="old-bot", delivery="qq")
    owner = OfficialIdentity(b.qq.self_id, "existing-owner", "room-A")
    await confirm_account(await issue_account("123", owner), owner)

    now = int(time.time())
    with app.provider.context({}):
        for user, member in [(123, "different-owner"), (124, "not-enrolled")]:
            text = f"/查不到的命令 {user}"
            await handle_event(b.qq, qq_post(b.qq, text, now, author=member, mid=member))
            await handle_event(b.old, old_post(text, now, author=user, mid=user))
        await finish_collision_window()

    assert await UserBinding.all().values_list("qq", "openid") == [("123", "existing-owner")]
    assert (b.old_sent, b.qq_sent) == ([], [])


async def test_should_send_only_the_normal_song_reply_when_a_silent_link_matches_a_command(
    app, seeded_song_db, uuid_storage, loaded_chiffon_bot, binding_bots, finish_collision_window,
):
    from src.qq_identity import OfficialIdentity, legacy_user

    b = binding_bots
    now, cmd = int(time.time()), "/mai.song 987654321"
    official = qq_post(b.qq, cmd, now)
    with app.provider.context({}):
        await handle_event(b.old, old_post(cmd, now))
    async def receive():
        async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
            ctx.receive_event(b.qq, official)

    # The lookup replies while the four-second collision window is still open.
    await asyncio.wait_for(receive(), timeout=3)
    assert [data["content"] for _, data in b.qq_sent] == ["未找到该 maimai 乐曲"]
    await finish_collision_window()

    assert await legacy_user(OfficialIdentity.from_event(b.qq, official)) == "123"
    assert b.old_sent == []


async def test_should_skip_an_unrelated_battle_matcher_when_the_speaker_has_no_binding(
    app, seeded_song_db, uuid_storage, binding_bots,
):
    from nonebot import on_fullmatch

    from src.plugin_routing import register_feature
    from src.qq_identity import GroupBinding

    # Arrange an official-routed group with an unlinked speaker and no peer delivery.
    b = binding_bots
    await GroupBinding.create(app_id=b.qq.self_id, group_openid="room-A", legacy_group="456", delivery="qq")
    matcher = on_fullmatch("预约表", priority=5)
    register_feature(matcher, "clanbattle", native=True, command_match="预约表".__eq__)
    event = qq_post(b.qq, "/其他业务", int(time.time()))

    try:
        # Act. A rejected candidate should complete while the peer can still arrive.
        with app.provider.context({5: [matcher]}):
            await asyncio.wait_for(handle_event(b.qq, event), timeout=3)
    finally:
        matcher.destroy()

    # Assert
    assert (b.qq_sent, b.old_sent) == ([], [])


@pytest.mark.parametrize(("text", "known_group"), [
    ("/旧账号查询", True),
    ("/旧账号查询 セツナトリップ是什么歌", False),
])
async def test_should_admit_the_first_legacy_account_command_and_reuse_the_completed_link(
    app, seeded_song_db, uuid_storage, binding_bots, text, known_group,
):
    from nonebot import on_command
    from nonebot.adapters.qq import GroupMessageCreateEvent
    from src.plugin_routing import register_feature
    from src.qq_identity import GroupBinding, business_group, business_user

    # Arrange an unlinked member, in either an established or a newly linked group.
    b = binding_bots
    if known_group:
        await GroupBinding.create(app_id=b.qq.self_id, group_openid="room-A", legacy_group="456", delivery="qq")
    matcher = on_command("旧账号查询", priority=1)
    register_feature(matcher, "arena")
    received = []

    @matcher.handle()
    async def read_account(event: GroupMessageCreateEvent):
        received.append((event.id, business_user(event), business_group(event)))

    try:
        # Act. The second request comes from a verified member and should run immediately on its own.
        now = int(time.time())
        with app.provider.context({1: [matcher]}):
            await handle_event(b.old, old_post(text, now))
            await handle_event(b.qq, qq_post(b.qq, text, now))
            await asyncio.wait_for(handle_event(b.qq, qq_post(
                b.qq, text, int(time.time()), mid="qq-2",
            )), timeout=2)
    finally:
        matcher.destroy()

    # Assert the first handler sees both relationships, including the previously unknown room.
    assert received == [("qq-1", "123", "456"), ("qq-2", "123", "456")]


@pytest.mark.parametrize("merged", [True, False], ids=["verified-uuids", "stored-proof-only"])
async def test_should_use_committed_uuids_on_the_first_command_without_a_peer_post(
    app, seeded_song_db, uuid_storage, binding_bots, group_reads, merged,
):
    from nonebot import on_command
    from nonebot.adapters.qq import GroupMessageCreateEvent
    from sqlalchemy import event as database_event
    from src.platform_identity import ProviderKey, active, merge_verified, resolve
    from src.plugin_routing import register_feature
    from src.plugins.platform_adapter.identity import dispatch_subjects
    from src.qq_identity import GroupBinding, OfficialIdentity, UserBinding, business_user

    # Arrange durable QQ evidence with both the complete and interrupted-migration states.
    b = binding_bots
    message = qq_post(b.qq, "/UUID核对", int(time.time()))
    who = OfficialIdentity.from_event(b.qq, message)
    legacy = ProviderKey.onebot("user", "123")
    qq_user = ProviderKey.official(who, "user")
    async with uuid_storage.begin() as db:
        room = await merge_verified(db, ProviderKey.onebot("group", "456"), ProviderKey.official(who, "group"))
        old_user = await resolve(db, legacy)
        user = await merge_verified(db, legacy, qq_user) if merged else await resolve(db, qq_user)
    await GroupBinding.create(app_id=who.app, group_openid=who.group, legacy_group="456", delivery="qq")
    await UserBinding.create(app_id=who.app, room=who.group, openid=who.member, qq="123", source="fixture")
    matcher = on_command("UUID核对", priority=1)
    register_feature(matcher, "clanbattle", native=True)
    received = []

    @matcher.handle()
    async def report_identity(event: GroupMessageCreateEvent):
        subjects = await dispatch_subjects(b.qq, event)
        received.append((subjects.user, subjects.group, business_user(event)))

    statements = []

    def record_statement(_conn, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement)

    engine = uuid_storage.kw["bind"].sync_engine
    database_event.listen(engine, "before_cursor_execute", record_statement)
    try:
        # Act. The official Bot is the only delivery, as it can be immediately after restart.
        with app.provider.context({1: [matcher]}):
            await handle_event(b.qq, message)
    finally:
        database_event.remove(engine, "before_cursor_execute", record_statement)
        matcher.destroy()

    # Assert routing and UUID resolution consume the same observed group binding.
    assert received == [(user, room, "123")]
    assert len(group_reads) == 1
    if merged:
        assert len(statements) == 1
        assert statements[0].lstrip().upper().startswith("SELECT")
    async with uuid_storage.begin() as db:
        assert await active(db, old_user, "user") == user


async def test_should_query_the_group_once_per_onebot_delivery_when_routing_changes(app, binding_bots, group_reads):
    from nonebot import on_message
    from src.qq_identity import GroupBinding

    # Arrange a numeric group served by OneBot.
    b = binding_bots
    route = await GroupBinding.create(app_id=b.qq.self_id, group_openid="room-A", legacy_group="456", delivery="onebot")
    matcher = on_message(priority=5)
    accepted = []

    @matcher.handle()
    async def ordinary(event: GroupMessageEvent):
        accepted.append(event.message_id)

    try:
        # Act on two distinct deliveries with a routing change in between.
        with app.provider.context({5: [matcher]}):
            await handle_event(b.old, old_post("第一条发言", int(time.time()), mid=201))
            route.delivery = "qq"
            await route.save(update_fields=["delivery"])
            await handle_event(b.old, old_post("第二条发言", int(time.time()), mid=202))
    finally:
        matcher.destroy()

    # Assert the second event sees the current route and each event reads the group once.
    assert accepted == [201]
    assert len(group_reads) == 2


@pytest.mark.parametrize(("text", "mentioned", "result"), [
    ("mai song 987654321", False, "未找到该 maimai 乐曲"),
    ("/chuni.song 987654321", True, "未找到该 CHUNITHM 乐曲"),
    ("セツナトリップ是什么歌", False, "未找到匹配的歌曲"),
])
async def test_should_serve_an_official_only_song_command_when_no_peer_arrives(
    app, seeded_song_db, loaded_chiffon_bot, binding_bots, text, mentioned, result,
):
    from src.qq_identity import OfficialIdentity, group_by_number, legacy_user

    # Arrange a fresh event. The unpaired gateway observation window is still open.
    b = binding_bots
    event = qq_post(b.qq, text, time.time(), at=mentioned, prefix=False,
                    kind="GROUP_AT_MESSAGE_CREATE" if mentioned else "GROUP_MESSAGE_CREATE")

    async def receive():
        async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
            ctx.receive_event(b.qq, event)

    # Act without a matching OneBot event. Allow the regular dispatch time, well below the binding delay.
    await asyncio.wait_for(receive(), timeout=3)

    # Assert the selected command can reply without creating an identity link.
    assert [data["content"] for _, data in b.qq_sent] == [result]
    assert await group_by_number("456") is None
    assert await legacy_user(OfficialIdentity.from_event(b.qq, event)) is None


@pytest.mark.parametrize("at_only", [False, True])
async def test_should_limit_all_member_linking_to_the_configured_numeric_group(
    app, seeded_song_db, uuid_storage, binding_bots, finish_collision_window, monkeypatch, at_only,
):
    from src.qq_identity import GroupBinding, UserBinding

    b = binding_bots
    monkeypatch.setattr(b.old.config, "openid_auto_bind_all", False)
    monkeypatch.setattr(b.old.config, "openid_auto_bind_groups", {"456"}, raising=False)
    now = int(time.time())
    # Both rooms contain both bots. Neither has a previous binding. The at-only gateway
    # can supply its event type without repeating the mention inside content or mentions.
    with app.provider.context({}):
        for room, remote, author in [(457, "room-B", "outside"), (456, "room-A", "inside")]:
            text = "有人在吗"
            await handle_event(b.old, old_post(text, now, room=room, at="22222" if at_only else None))
            await handle_event(b.qq, qq_post(b.qq, text, now, room=remote, author=author,
                                            kind="GROUP_AT_MESSAGE_CREATE" if at_only else "GROUP_MESSAGE_CREATE"))
        await finish_collision_window()

    assert await GroupBinding.all().values_list("legacy_group", "group_openid") == [("456", "room-A")]
    assert await UserBinding.all().values_list("qq", "openid") == [("123", "inside")]
    assert (b.old_sent, b.qq_sent) == ([], [])


async def test_should_match_the_dedicated_at_prefix_when_tencent_omits_mention_details(
    app, seeded_song_db, uuid_storage, binding_bots, finish_collision_window,
):
    from src.qq_identity import OfficialIdentity, legacy_user

    b = binding_bots
    now = int(time.time())
    room_bot_openid = "A" * 32
    # The bot's group-scoped member OpenID can differ from its self_info.id.
    old = old_post("在吗", now, at="22222")
    qq = qq_post(b.qq, f"<@{room_bot_openid}> 在吗", now, kind="GROUP_AT_MESSAGE_CREATE")
    with app.provider.context({}):
        await handle_event(b.old, old)
        await handle_event(b.qq, qq)
        await finish_collision_window()

    assert await legacy_user(OfficialIdentity.from_event(b.qq, qq)) == "123"
    assert (b.old_sent, b.qq_sent) == ([], [])


async def test_should_preserve_an_existing_uuid_owner_even_if_it_has_no_legacy_binding_row(
    app, seeded_song_db, uuid_storage, binding_bots, finish_collision_window,
):
    from src.platform_identity import ProviderKey, merge_verified
    from src.qq_identity import GroupBinding, OfficialIdentity, UserBinding

    b = binding_bots
    prior = OfficialIdentity(b.qq.self_id, "other-owner", "room-A")
    async with uuid_storage.begin() as db:
        await merge_verified(db, ProviderKey.onebot("user", 123), ProviderKey.official(prior, "user"))

    now = int(time.time())
    with app.provider.context({}):
        await handle_event(b.old, old_post("普通发言", now))
        await handle_event(b.qq, qq_post(b.qq, "普通发言", now))
        await finish_collision_window()

    assert await GroupBinding.filter(legacy_group="456").count() == 0
    assert await UserBinding.all().count() == 0
    assert (b.old_sent, b.qq_sent) == ([], [])


@pytest.mark.parametrize("evidence", ["ambiguous", "one-sided", "existing-owner", "different-sender"])
async def test_should_leave_target_bindings_intact_when_the_two_mentions_cannot_prove_ownership(
    app, seeded_song_db, binding_bots, finish_collision_window, evidence,
):
    from tests.conftest import load_nonebot_plugin
    from src.qq_identity import GroupBinding, OfficialIdentity, UserBinding, confirm_account, issue_account

    # Arrange a linked room, a speaker and independently delivered mention events.
    load_nonebot_plugin("src.plugins.nonebot_plugin_pcrjjc", "nonebot_plugin_pcrjjc")
    b = binding_bots
    await GroupBinding.create(app_id=b.qq.self_id, group_openid="room-A", legacy_group="456",
                              legacy_bot=b.old.self_id, delivery="qq")
    senders_qq = "999" if evidence == "different-sender" else "123"
    speaker = OfficialIdentity(b.qq.self_id, "member-A", "room-A")
    await confirm_account(await issue_account(senders_qq, speaker), speaker)
    if evidence == "existing-owner":
        target = OfficialIdentity(b.qq.self_id, "other-target", "room-A")
        await confirm_account(await issue_account("444", target), target)
    before = set(await UserBinding.all().values_list("qq", "openid"))
    text, now = "竞技场查询", int(time.time())
    deliveries = [(b.old, old_post(text, now, target=444))]
    if evidence != "one-sided":
        deliveries.append((b.qq, qq_post(b.qq, text, now, target="A" * 32)))
    if evidence == "ambiguous":
        deliveries.extend([(b.qq, qq_post(b.qq, text, now, mid="qq-2", target="B" * 32)),
                           (b.old, old_post(text, now, mid=102, target=555))])

    # Act. No business handler runs, so this observes the automatic proof path alone.
    with app.provider.context({}):
        for bot, event in deliveries:
            await handle_event(bot, event)
        await finish_collision_window()

    # Assert that neither the existing speaker nor any target has changed owners.
    assert set(await UserBinding.all().values_list("qq", "openid")) == before
    assert (b.old_sent, b.qq_sent) == ([], [])
