import asyncio
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from tests.conftest import load_nonebot_plugin
from tests.fixtures.qq import qq_message
from tests.nonebot.test_binding_only_groups import onebot_wire
from tests.nonebot.test_first_command_link import binding_bots, old_post, qq_post

UID = 1000000000001


@pytest.mark.parametrize("protocol", ["qq", "onebot"])
async def test_should_offer_versioned_source_with_arena_help_for_members(
    app, arena_storage, seeded_song_db, qq_transport, onebot_wire, monkeypatch, protocol,
):
    from nonebot.adapters.onebot.v11 import Message, PrivateMessageEvent

    # Arrange a distributed image with a known source revision and an ordinary user.
    repository = "https://github.com/Dream-Rainy/DreamRain-Bot"
    revision = "a" * 40
    monkeypatch.setenv("IMAGE_SOURCE", repository)
    monkeypatch.setenv("VCS_REF", revision)
    plugin = load_nonebot_plugin("src.plugins.nonebot_plugin_pcrjjc", "nonebot_plugin_pcrjjc")
    from src.plugins.nonebot_plugin_pcrjjc import text2img

    monkeypatch.setattr(text2img, "font_path", "DejaVuSans.ttf")
    command = "/竞技场帮助"
    if protocol == "qq":
        bot, requests = qq_transport
        event = qq_message(True, command)
    else:
        bot = onebot_wire.bot
        event = PrivateMessageEvent(
            time=1, self_id=10000, post_type="message", sub_type="friend", user_id=321,
            message_type="private", message_id=99, message=Message(command),
            raw_message=command, font=0, sender={"user_id": 321},
        )

    # Act through the real help command and the normal media sender.
    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(bot, event)

    # Assert the exact revision is available as text in the same reply as the help image.
    url = f"{repository}/tree/{revision}"
    if protocol == "qq":
        (path, reply), = [(path, body) for path, body in requests if path.endswith("/messages")]
        content = reply.get("markdown", {}).get("content", "")
        assert url in content
        assert (path, reply["msg_type"]) == ("/v2/groups/group-007/messages", 2)
        assert "qqbot-media://image/" in content
    else:
        (api, reply), = onebot_wire.sent
        assert url in reply["message"].extract_plain_text()
        assert (api, reply["user_id"], len(reply["message"]["image"])) == ("send_msg", 321, 1)


async def test_should_limit_the_daily_login_window_to_superuser_friend_chats(
    app, arena_storage, seeded_song_db, qq_transport, onebot_wire, monkeypatch,
):
    from nonebot.adapters.onebot.v11 import Message, PrivateMessageEvent

    # Arrange two authorized friend identities, a group owner and an unrelated QQ application.
    plugin = load_nonebot_plugin("src.plugins.nonebot_plugin_pcrjjc", "nonebot_plugin_pcrjjc")
    official, requests = qq_transport
    monkeypatch.setattr(official.config, "superusers", {"qq:test-app:000123", "qq:other-app:stranger", "123"})
    monkeypatch.setattr(onebot_wire.bot.config, "superusers", set(official.config.superusers))
    clock = datetime(2026, 12, 1, 10, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp()
    monkeypatch.setattr(time, "time", lambda: clock)
    set_command = "/pcrjjc上线时段 10:00-11:00"
    group = qq_message(True, "/pcrjjc上线时段 09:00-10:00")
    group.author.member_role = "owner"
    stranger = qq_message(False, "/pcrjjc上线时段 08:00-09:00")
    stranger.author.user_openid = "stranger"
    read = PrivateMessageEvent(
        time=1, self_id=10000, post_type="message", sub_type="friend", user_id=123,
        message_type="private", message_id=99, message=Message("/pcrjjc上线时段"),
        raw_message="/pcrjjc上线时段", font=0, sender={"user_id": 123},
    )

    # Act through the real QQ and OneBot matchers.
    async with app.test_matcher(list(plugin.matcher)) as ctx:
        for event in (qq_message(False, set_command), group, stranger):
            ctx.receive_event(official, event)
        ctx.receive_event(onebot_wire.bot, read)
        ctx.receive_event(official, qq_message(False, "/pcrjjc上线时段 25:00-26:00"))
        ctx.receive_event(official, qq_message(False, "/pcrjjc上线时段 默认"))

    # Assert only friend superusers can write, validation reports the error, and reset works.
    messages = [(path, body["content"]) for path, body in requests if path.endswith("/messages")]
    assert [path for path, _ in messages] == ["/v2/users/000123/messages"] * 3
    assert "2026-12-01" in messages[0][1] and "10:00–11:00" in messages[0][1]
    assert "时段格式" in messages[1][1]
    assert "14:00–15:00" in messages[2][1]
    [(_, reply)] = onebot_wire.sent
    assert (reply["message_type"], reply["user_id"]) == ("private", 123)
    assert "10:00–11:00" in str(reply["message"])


async def test_should_bind_and_query_from_an_official_only_group_and_read_settings_while_offline(
    app, arena_storage, seeded_song_db, qq_transport, monkeypatch,
):
    plugin = load_nonebot_plugin("src.plugins.nonebot_plugin_pcrjjc", "nonebot_plugin_pcrjjc")
    from src.plugins.nonebot_plugin_pcrjjc import query, text2img
    from src.plugins.nonebot_plugin_pcrjjc.config import AccountInfo

    calls = []
    class Game:
        shouldLogin = False
        async def callapi(self, endpoint, payload):
            calls.append((endpoint, payload["target_viewer_id"]))
            return {"user_info": dict(user_name="测试", arena_rank=10, arena_group=1, grand_arena_rank=11,
                                      grand_arena_group=2, last_login_time=1700000000)}
    service = query.QueryService([AccountInfo(account="fixture", password="unused")], client_factory=lambda a, v: Game())
    monkeypatch.setattr(query, "service", service)
    monkeypatch.setattr(text2img, "font_path", "DejaVuSans.ttf")
    bot, replies = qq_transport
    async def say(text):
        async with app.test_matcher(list(plugin.matcher)) as ctx:
            ctx.receive_event(bot, qq_message(True, "/" + text))
    await service.start()
    try:
        await say(f"竞技场绑定 {UID} 我的小号")
        await say("竞技场查询 #1")
    finally:
        await service.stop()
    await say("竞技场订阅状态")
    await say(f"竞技场绑定 {UID+1}")

    assert calls == [("/profile/get_profile", UID)] * 2
    messages = [body for path, body in replies if path.endswith("/messages")]
    assert "添加成功" in messages[0]["content"] and "群聊推送" in messages[0]["content"]
    assert [body["msg_type"] for body in messages[1:3]] == [7, 7]
    assert "查询服务" in messages[-1]["content"]
    assert all(path.startswith("/v2/groups/group-007/") for path, _ in replies)


@pytest.mark.parametrize(("delivery", "command"), [
    ("qq", "竞技场查询"),
    ("onebot", "/竞技场查询 "),
    (None, "竞技场查询 "),
])
async def test_should_link_a_mentioned_member_and_query_their_old_subscription_on_first_use(
    app, arena_storage, seeded_song_db, binding_bots, monkeypatch, delivery, command,
):
    from nonebot.message import handle_event

    from src import qq_identity as proof
    from src.plugins.platform_adapter import identity

    plugin = load_nonebot_plugin("src.plugins.nonebot_plugin_pcrjjc", "nonebot_plugin_pcrjjc")
    from src.plugins.nonebot_plugin_pcrjjc import query, subscriptions as store, text2img
    from src.plugins.nonebot_plugin_pcrjjc.config import AccountInfo

    # Arrange. Only the numeric identity of the mentioned member has a subscription.
    b = binding_bots
    member = proof.OfficialIdentity(b.qq.self_id, "D" * 32, "room-A")
    speaker = proof.OfficialIdentity(b.qq.self_id, "member-A", "room-A")
    if delivery:
        await proof.GroupBinding.create(app_id=b.qq.self_id, group_openid=member.group,
                                        legacy_group="456", legacy_bot=b.old.self_id, delivery=delivery)
        await proof.confirm_account(await proof.issue_account("123", speaker), speaker)
    async with arena_storage.begin() as db:
        owner = await identity.verified_user(db, number="444")
        room = await identity.verified_group(db, number="456")
    await store.add(owner, room, UID, "旧库角色", limit=1)
    calls = []

    class Game:
        shouldLogin = False

        async def callapi(self, endpoint, payload):
            calls.append((endpoint, payload["target_viewer_id"], await proof.legacy_user(member)))
            return {"user_info": dict(user_name="旧库角色", arena_rank=10, arena_group=1, grand_arena_rank=11,
                                      grand_arena_group=2, last_login_time=1700000000)}

    service = query.QueryService([AccountInfo(account="fixture", password="unused")], client_factory=lambda a, v: Game())
    monkeypatch.setattr(query, "service", service)
    monkeypatch.setattr(text2img, "font_path", "DejaVuSans.ttf")
    now = int(time.time())
    qq = qq_post(b.qq, command, now, target=member.member, target_in_content=delivery is not None)
    old = old_post(command, now, target=444)

    # Act. Only the speaker's query arrives on each gateway. The target never sent an event.
    await service.start()
    try:
        with app.provider.context({1: list(plugin.matcher)}):
            await asyncio.gather(handle_event(b.qq, qq), handle_event(b.old, old))
    finally:
        await service.stop()

    # Assert. The first and only lookup sees the committed target and the original UID.
    assert calls == [("/profile/get_profile", UID, "444")]
    assert await proof.legacy_user(member) == "444"
    qq_messages = [(path, body["msg_type"]) for path, body in b.qq_sent if path.endswith("/messages")]
    if delivery == "onebot":
        assert qq_messages == []
        (api, body), = b.old_sent
        assert (api, body["group_id"], [part.type for part in body["message"]]) == ("send_msg", 456, ["image"])
    else:
        assert qq_messages == [("/v2/groups/room-A/messages", 7)]
        assert b.old_sent == []


async def test_should_keep_a_failed_uid_out_of_the_binding_list_and_distinguish_read_failures(
    app, arena_storage, seeded_song_db, qq_transport, monkeypatch,
):
    from requests.exceptions import ReadTimeout
    plugin = load_nonebot_plugin("src.plugins.nonebot_plugin_pcrjjc", "nonebot_plugin_pcrjjc")
    from src.plugins.nonebot_plugin_pcrjjc import query
    from src.plugins.nonebot_plugin_pcrjjc.config import AccountInfo
    class Game:
        shouldLogin = False
        async def callapi(self, endpoint, payload):
            if payload["target_viewer_id"] == UID:
                return {}
            raise ReadTimeout()
    service = query.QueryService([AccountInfo(account="test", password="unused")], client_factory=lambda a, v: Game())
    monkeypatch.setattr(query, "service", service)
    await service.start()
    bot, replies = qq_transport
    try:
        async with app.test_matcher(list(plugin.matcher)) as ctx:
            ctx.receive_event(bot, qq_message(True, f"/竞技场绑定 {UID}"))
            ctx.receive_event(bot, qq_message(True, f"/竞技场绑定 {UID+1}"))
            ctx.receive_event(bot, qq_message(True, "/竞技场订阅状态"))
    finally:
        await service.stop()
    assert [r["content"] for _, r in replies] == ["找不到这个uid，大概率是你输错了！", "竞技场查询超时，请稍后重试。", "您还没有绑定竞技场！"]


async def test_should_restrict_pending_verifications_to_authorized_management_sessions(
    app, arena_storage, seeded_song_db, qq_transport, monkeypatch,
):
    plugin = load_nonebot_plugin("src.plugins.nonebot_plugin_pcrjjc", "nonebot_plugin_pcrjjc")
    from src.plugins.nonebot_plugin_pcrjjc import jobs
    bot, replies = qq_transport
    dm = qq_message(False, "/validatex")
    monkeypatch.setattr(bot.config, "superusers", {f"qq:{bot.self_id}:{dm.author.user_openid}"})
    await jobs.submit(UID, 3)
    ticket = await jobs.claim("account", "worker")
    code = await jobs.challenge(ticket, {"gt": "fixture", "challenge": "challenge-id", "userid": "demo"})

    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(bot, qq_message(True, "/validatex"))
        ctx.receive_event(bot, dm)
        ctx.receive_event(bot, qq_message(False, f"/validatex {code} human-proof"))

    assert [(path, code in data.get("content", "")) for path, data in replies if code in data.get("content", "")] == [
        ("/v2/users/000123/messages", True)]
    assert await jobs.take_answer(ticket) == "human-proof"


@pytest.mark.parametrize(("status", "reason", "expected"), [
    (503, "服务器维护", "竞技场查询服务暂不可用，请稍后重试。"),
    (200000, "需要验证码", "竞技场查询账号需要超管验证。请联系超管在管理入口发送 /validatex。"),
])
async def test_should_distinguish_game_service_failure_from_required_verification(
    app, arena_storage, seeded_song_db, qq_transport, monkeypatch, status, reason, expected,
):
    plugin = load_nonebot_plugin("src.plugins.nonebot_plugin_pcrjjc", "nonebot_plugin_pcrjjc")
    from src.plugins.nonebot_plugin_pcrjjc import query
    from src.plugins.nonebot_plugin_pcrjjc.config import AccountInfo

    # Arrange a game response using the external API's error fields.
    class Game:
        shouldLogin = False
        async def callapi(self, endpoint, payload):
            return {"server_error": {"status": status, "message": reason}}
    service = query.QueryService([AccountInfo(account="fixture", password="unused")], client_factory=lambda a, v: Game())
    monkeypatch.setattr(query, "service", service)
    bot, replies = qq_transport
    await service.start()
    try:
        # Act.
        async with app.test_matcher(list(plugin.matcher)) as ctx:
            ctx.receive_event(bot, qq_message(False, f"/竞技场查询 {UID}"))
    finally:
        await service.stop()

    # Assert.
    assert [(path, body["content"]) for path, body in replies] == [
        ("/v2/users/000123/messages", expected)]


async def test_should_choose_official_private_delivery_only_from_the_linked_friend_session(
    app, arena_storage, seeded_song_db, qq_transport, monkeypatch,
):
    from src import qq_identity as proof
    from src.plugins.platform_adapter import identity
    plugin = load_nonebot_plugin("src.plugins.nonebot_plugin_pcrjjc", "nonebot_plugin_pcrjjc")
    from src.plugins.nonebot_plugin_pcrjjc import subscriptions as store
    from src.plugins.nonebot_plugin_pcrjjc.config import config
    bot, replies = qq_transport
    dm = qq_message(False, "/换私聊推送")
    who = proof.OfficialIdentity.from_event(bot, dm)
    await proof.UserBinding.create(app_id=who.app, room="", openid=who.member, qq="42", source="manual")
    async with arena_storage.begin() as db:
        owner = await identity.verified_user(db, number="42")
        group = await identity.verified_group(db, number="111")
    await store.add(owner, group, UID, "我的角色", limit=1)
    monkeypatch.setattr(config, "max_pri", 1)

    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(bot, qq_message(True, "/换私聊推送"))
        ctx.receive_event(bot, dm)

    assert [p for p, _ in replies] == ["/v2/users/000123/messages"]
    settings = await store.view(owner)
    assert (settings.enabled, settings.private, settings.private_app) == (True, True, bot.self_id)



async def _arena_command(app, plugin, bot, event):
    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(bot, event)


@pytest.mark.parametrize("command", ["pcrjjc关闭私聊推送", "pcrjjc关闭排名上升"])
async def test_bulk_arena_requires_same_official_superuser_to_confirm(
    app, arena_storage, seeded_song_db, qq_transport, monkeypatch, command,
):
    from src.platform_identity import ProviderKey, resolve
    from src.plugins.nonebot_plugin_pcrjjc import subscriptions as store

    # Arrange a private subscription and a group subscription with rises enabled.
    plugin = load_nonebot_plugin("src.plugins.nonebot_plugin_pcrjjc", "nonebot_plugin_pcrjjc")
    bot, requests = qq_transport
    monkeypatch.setattr(bot.config, "superusers", {"qq:test-app:000123", "qq:test-app:second", "qq:other-app:stranger"})
    async with arena_storage.begin() as db:
        room = await resolve(db, ProviderKey.onebot("group", "457"))
        people = [await resolve(db, ProviderKey.onebot("user", str(number))) for number in (321, 322)]
    await store.add(people[0], room, UID, "私聊", limit=2)
    await store.add(people[1], room, UID, "群聊", limit=2)
    await store.set_private(people[0], friend=True, limit=2, app=bot.self_id)
    for person in people:
        await store.set_options(person, 1, notice=11110)

    async def say(text, *, user="000123", group=False):
        event = qq_message(group, "/" + text)
        if group:
            event.author.member_role = "owner"
        else:
            event.author.user_openid = user
        start = len(requests)
        await _arena_command(app, plugin, bot, event)
        return [(path, body["content"]) for path, body in requests[start:]]

    # Act through preview, wrong identities, confirmation and replay.
    wrong_app = await say(command, user="stranger")
    in_group = await say(command, group=True)
    preview = await say(command)
    assert preview and "确认" in preview[0][1]
    code = re.search(r"确认 ([A-Za-z0-9_-]+)", preview[0][1])[1]
    before = [await store.view(person) for person in people]
    wrong_person = await say(f"{command} 确认 {code}", user="second")
    result = await say(f"{command} 确认 {code}")
    replay = await say(f"{command} 确认 {code}")

    # Assert the preview did not write and only the specified fields changed.
    assert wrong_app == in_group == []
    assert preview[0][0] == result[0][0] == "/v2/users/000123/messages"
    people_count = 1 if command.endswith("私聊推送") else 2
    assert f"{people_count} 位订阅人" in preview[0][1]
    assert "确认码无效或已过期" in wrong_person[0][1] and "确认码无效或已过期" in replay[0][1]
    assert result[0][1].startswith("已应用")
    assert all(state.enabled and state.entries[0].notice == 11110 for state in before)
    private, group = [await store.view(person) for person in people]
    assert (private.private, private.private_app, private.group_uuid, group.group_uuid, group.enabled) == (
        True, bot.self_id, room, room, True)
    if command.endswith("私聊推送"):
        assert private.enabled is False and [private.entries[0].notice, group.entries[0].notice] == [11110, 11110]
    else:
        assert private.enabled is True and [private.entries[0].notice, group.entries[0].notice] == [11010, 11010]


@pytest.mark.parametrize("reason", ["elapsed", "scope-changed"])
async def test_bulk_arena_rejects_expired_or_stale_preview(
    app, arena_storage, seeded_song_db, qq_transport, monkeypatch, reason,
):
    from types import SimpleNamespace
    from src.platform_identity import ProviderKey, resolve
    from src.plugins.nonebot_plugin_pcrjjc import main, subscriptions as store

    # Arrange two private subscribers and an operator with an expiring preview.
    plugin = load_nonebot_plugin("src.plugins.nonebot_plugin_pcrjjc", "nonebot_plugin_pcrjjc")
    bot, requests = qq_transport
    monkeypatch.setattr(bot.config, "superusers", {"qq:test-app:000123"})
    clock = [0.0]
    monkeypatch.setattr(main, "time", SimpleNamespace(time=main.time.time, monotonic=lambda: clock[0]))
    async with arena_storage.begin() as db:
        room = await resolve(db, ProviderKey.onebot("group", "457"))
        owners = [await resolve(db, ProviderKey.onebot("user", str(number))) for number in (321, 322)]
    for owner in owners:
        await store.add(owner, room, UID, "订阅", limit=1)
        await store.set_private(owner, friend=True, limit=2, app=bot.self_id)
    await store.toggle(owners[1], False)
    command = "pcrjjc关闭私聊推送"
    await _arena_command(app, plugin, bot, qq_message(False, command))
    assert requests and "确认" in requests[-1][1]["content"]
    code = re.search(r"确认 ([A-Za-z0-9_-]+)", requests[-1][1]["content"])[1]

    # Act with the same count belonging to a different account, or an expired code.
    if reason == "scope-changed":
        await store.toggle(owners[0], False)
        await store.toggle(owners[1], True, friend=True, limit=2)
    else:
        clock[0] += 121.0
    await _arena_command(app, plugin, bot, qq_message(False, f"{command} 确认 {code}"))

    # Assert stale confirmation does not change the current recipients.
    message = requests[-1][1]["content"]
    expected = "已变化，请重新预览" if reason == "scope-changed" else "确认码无效或已过期"
    assert expected in message
    assert [state.enabled for state in [await store.view(owner) for owner in owners]] == (
        [False, True] if reason == "scope-changed" else [True, False])


async def test_bulk_arena_requires_onebot_superuser_in_friend_chat(
    app, arena_storage, seeded_song_db, onebot_wire, monkeypatch,
):
    from nonebot.adapters.onebot.v11 import PrivateMessageEvent
    from src.platform_identity import ProviderKey, resolve
    from src.plugins.nonebot_plugin_pcrjjc import subscriptions as store
    from tests.nonebot.test_arcade_queries import _group_event

    # Arrange a private subscriber and a OneBot superuser in its serving group.
    plugin = load_nonebot_plugin("src.plugins.nonebot_plugin_pcrjjc", "nonebot_plugin_pcrjjc")
    bot = onebot_wire.bot
    monkeypatch.setattr(bot.config, "superusers", {"123"})
    async with arena_storage.begin() as db:
        room = await resolve(db, ProviderKey.onebot("group", "457"))
        owner = await resolve(db, ProviderKey.onebot("user", "123"))
    await store.add(owner, room, UID, "私聊", limit=1)
    await store.set_private(owner, friend=True, limit=1)
    group = _group_event("pcrjjc关闭私聊推送", 71)
    group.group_id = 457
    group.sender.role = "owner"
    data = group.model_dump(exclude={"group_id", "anonymous"})
    friend = PrivateMessageEvent.model_validate({**data, "sub_type": "friend", "message_type": "private"})
    temporary = friend.model_copy(update={"sub_type": "group"})

    # Act in a group, a temporary session and a friend conversation.
    for event in (group, temporary, friend):
        await _arena_command(app, plugin, bot, event)

    # Assert only the friend conversation was offered a preview.
    assert (await store.view(owner)).enabled is True
    [(api, data)] = onebot_wire.sent
    assert api == "send_msg" and data["user_id"] == 123
    assert "1 位订阅人" in str(data["message"]) and "确认" in str(data["message"])


@pytest.mark.parametrize("route", [None, "qq", "onebot"])
async def test_arena_group_rise_policy_accepts_only_local_admins_on_the_selected_bot(
    app, arena_storage, seeded_song_db, qq_transport, onebot_wire, route,
):
    from nonebot.adapters.qq.models.payload import Dispatch
    from src.qq_identity import GroupBinding
    from tests.nonebot.test_arcade_queries import _group_event

    # Arrange either a pure OpenID group or the same group on two adapters.
    plugin = load_nonebot_plugin("src.plugins.nonebot_plugin_pcrjjc", "nonebot_plugin_pcrjjc")
    qq, replies = qq_transport
    old = onebot_wire.bot
    if route:
        await GroupBinding.create(app_id=qq.self_id, group_openid="group-007", legacy_group="457",
                                  delivery=route, legacy_bot=old.self_id)

    def events(text, role):
        event = qq_message(True, text)
        event.author.member_role = role
        wire = event.model_dump(exclude={"group_id", "to_me"})
        official = qq.adapter.payload_to_event(Dispatch.model_validate({"op": 0, "t": "GROUP_MESSAGE_CREATE", "d": wire}))
        yield qq, official
        if route:
            other = _group_event(text, 44)
            other.group_id = 457
            other.sender.role = role
            yield old, other

    # Act with an ordinary member, an admin and an owner in the same group.
    for text, role in (("关闭", "member"), ("关闭", "admin"), ("恢复", "owner")):
        for bot, event in events(f"竞技场群设置 {text}排名上升", role):
            await _arena_command(app, plugin, bot, event)

    # Assert only the selected Bot acknowledged the two authorized actions.
    official = [body["content"] for path, body in replies if path.endswith("/messages")]
    legacy = [str(body["message"]) for _, body in onebot_wire.sent]
    expected = ["本群排名上升提醒已关闭。", "本群排名上升提醒已恢复。"]
    assert (official, legacy) == (([], expected) if route == "onebot" else (expected, []))


async def test_onebot_silently_cleans_member_subscriptions_when_official_is_selected(
    app, arena_storage, seeded_song_db, qq_transport, onebot_wire,
):
    from nonebot.adapters.onebot.v11 import GroupDecreaseNoticeEvent
    from nonebot.adapters.qq.models.payload import Dispatch

    from src.platform_identity import ProviderKey, resolve
    from src.plugins.platform_adapter import identity
    from src.qq_identity import GroupBinding, UserBinding

    # Arrange a shared group, with one linked member and a different subscriber.
    plugin = load_nonebot_plugin("src.plugins.nonebot_plugin_pcrjjc", "nonebot_plugin_pcrjjc")
    from src.plugins.nonebot_plugin_pcrjjc import subscriptions as store

    qq, replies = qq_transport
    old = onebot_wire.bot
    group = await GroupBinding.create(app_id=qq.self_id, group_openid="group-007",
                                     legacy_group="456", legacy_bot=old.self_id, delivery="qq")
    await UserBinding.create(app_id=qq.self_id, room=group.group_openid, openid="member-B",
                             qq="123", source="manual")
    async with arena_storage.begin() as db:
        room = await identity.verified_group(db, number="456")
        member = await identity.verified_user(db, number="123")
        other = await resolve(db, ProviderKey.onebot("user", "999"))
    await store.add(member, room, UID, "退群成员", limit=1)
    await store.add(other, room, UID + 1, "仍在群内", limit=1)

    legacy_notice = GroupDecreaseNoticeEvent(
        time=1, self_id=10000, post_type="notice", notice_type="group_decrease",
        sub_type="leave", group_id=456, user_id=123, operator_id=123,
    )
    official_notice = qq.adapter.payload_to_event(Dispatch.model_validate({
        "op": 0, "t": "GROUP_MEMBER_REMOVE", "d": {
            "timestamp": "2026-11-28T16:00:00+08:00", "group_openid": group.group_openid,
            "member_openid": "member-B",
        },
    }))

    # Act. OneBot receives the only notice initially. Both gateways then replay it.
    await _arena_command(app, plugin, old, legacy_notice)
    after_onebot = await store.view(member)
    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(qq, official_notice)
        ctx.receive_event(old, legacy_notice)

    # Assert the first delivery did the cleanup and the duplicates stayed silent.
    assert after_onebot is None and await store.view(member) is None
    assert [item.uid for item in (await store.view(other)).entries] == [UID + 1]
    assert replies == onebot_wire.sent == []
