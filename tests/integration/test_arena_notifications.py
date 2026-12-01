import asyncio
import json
import time
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import nonebot
import pytest
import pytest_asyncio
from nonebot.adapters.onebot.v11 import Adapter, Bot
from nonebot.drivers import Response
from sqlalchemy import select

from tests.conftest import load_nonebot_plugin
from tests.integration.test_arena_uuid import UID, profile


@pytest_asyncio.fixture
async def arena(arena_storage, seeded_song_db, qq_transport, monkeypatch):
    from src import qq_identity as proof
    from src.plugins.platform_adapter import delivery, identity
    load_nonebot_plugin("src.plugins.nonebot_plugin_pcrjjc", "nonebot_plugin_pcrjjc")
    from src.plugins.nonebot_plugin_pcrjjc import jobs, notifications, subscriptions
    qq, _ = qq_transport
    ob = Bot(Adapter(nonebot.get_driver()), "10000")
    for bot in (ob, qq):
        monkeypatch.setitem(nonebot.get_bots(), bot.self_id, bot)
    env = SimpleNamespace(qq=qq, ob=ob, calls=[], legacy=[], outcome=200,
                          before=None, now=int(time.time()), routes=[], groups=[], users=[],
                          sessions=arena_storage, store=subscriptions, jobs=jobs, push=notifications)
    monkeypatch.setattr(time, "time", lambda: env.now)
    for i, slug in enumerate(("room-a", "room-b"), 1):
        route = await proof.GroupBinding.create(app_id=qq.self_id, group_openid=slug, legacy_group=str(i),
                                               delivery="qq", legacy_bot=ob.self_id)
        env.routes.append(route)
        async with arena_storage.begin() as db:
            env.groups.append(await identity.verified_group(db, number=str(i)))
    for i in range(3):
        n = str(i+40)
        room = "room-b" if i==2 else "room-a"
        who = proof.OfficialIdentity(qq.self_id, "member-"+n, room)
        await proof.UserBinding.create(app_id=who.app, room=room, openid=who.member, qq=n, source="manual")
        async with arena_storage.begin() as db:
            user = await identity.verified_user(db, who=who)
        env.users.append(user)
        await subscriptions.add(user, env.groups[int(i==2)], UID, "角色"+n, limit=1)
    await subscriptions.set_options(env.users[1], 1, option="at", enabled=False)

    async def transport(req):
        path = req.url.path
        if path.endswith("getAppAccessToken"):
            return Response(200, content=b'{"access_token":"test","expires_in":7200}')
        if path.endswith("bot_state"):
            if env.before is not None:
                action, env.before = env.before, None
                await action()
            data = dict(member_openid="bot", joined_at="2026-01-01T00:00:00Z", allow_proactive_msg=True,
                        recv_msg_setting="all", member_role="member")
            return Response(200, content=json.dumps(data).encode())
        body = req.json
        text = body["markdown"]["content"] if body["msg_type"] == 2 else body["content"]
        env.calls.append((path, text))
        if env.outcome == "lost":
            raise TimeoutError("POST receipt lost")
        return Response(env.outcome, content=b'{"id":"ack-qq"}' if env.outcome == 200 else b'{"code":1,"message":"failed"}')

    async def legacy(self, *, group_id, message):
        env.legacy.append((int(group_id), str(message)))
        return {"message_id": 91}

    async def observe(rank, login=1700000000):
        await jobs.submit(UID, 3, now=env.now)
        ticket = await jobs.claim("account", "worker", now=env.now)
        return await jobs.finish(ticket, {**profile(rank), "last_login_time": login}, now=env.now)

    async def receipts():
        async with arena_storage() as db:
            rows = await db.execute(select(delivery.Delivery.target_uuid, delivery.DeliveryAttempt.state,
                delivery.DeliveryAttempt.sender, delivery.DeliveryAttempt.message_id).join(delivery.DeliveryAttempt)
                .order_by(delivery.DeliveryAttempt.id))
            return list(rows)
    env.observe, env.receipts = observe, receipts
    monkeypatch.setattr(qq.adapter, "request", transport)
    monkeypatch.setattr(Bot, "send_group_msg", legacy, raising=False)
    return env


async def test_should_send_one_receipted_rank_change_per_group_after_the_query_worker_stops(arena):
    a = arena
    await a.observe(9)
    await a.observe(10)
    await a.sessions.kw["bind"].dispose()

    await asyncio.gather(a.push.deliver_pending(), a.push.deliver_pending())

    payloads = {path: body for path, body in a.calls}
    assert len(a.calls) == 2 and a.legacy == []
    first = payloads["/v2/groups/room-a/messages"]
    second = payloads["/v2/groups/room-b/messages"]
    assert "9-&gt;10" in first and "角色40" in first and "角色41" in first
    assert '<qqbot-at-user id="member-40" />' in first and "member-41" not in first and "member-42" not in first
    assert '<qqbot-at-user id="member-42" />' in second and "member-40" not in second
    assert sorted(await a.receipts()) == sorted((g, "sent", "qq:test-app", "ack-qq") for g in a.groups)


@pytest.mark.parametrize("official", [True, False], ids=["official-priority", "onebot-friend"])
async def test_should_notify_one_current_superuser_when_login_first_needs_verification(arena, monkeypatch, official):
    a = arena

    # Arrange two online protocols with one reachable superuser on each.
    superusers = {"qq:other-app:foreign-admin", "42", "43"}
    if official:
        superusers.add(f"qq:{a.qq.self_id}:admin-friend")
    monkeypatch.setattr(a.qq.config, "superusers", superusers)
    private = []

    async def friends(self):
        return [{"user_id": 42}, {"user_id": 999}]

    async def send_private(self, *, user_id, message):
        private.append((user_id, str(message)))
        return {"message_id": 92}

    monkeypatch.setattr(Bot, "get_friend_list", friends, raising=False)
    monkeypatch.setattr(Bot, "send_private_msg", send_private, raising=False)
    await a.jobs.submit(UID, 3, now=a.now)
    ticket = await a.jobs.claim("account", "worker", now=a.now)

    # Act. A challenge and the final verification pause belong to the same login.
    if official:
        await a.jobs.challenge(ticket, {"gt": "fixture", "challenge": "opaque", "userid": "test"}, now=a.now)
        await asyncio.gather(a.push.deliver_pending(), a.push.deliver_pending())
    await a.jobs.finish(ticket, state="verification", pause=True, now=a.now)
    await a.push.deliver_pending()

    # Assert one private message through the selected protocol and one receipt.
    text = "竞技场查询账号需要人工验证。请在此私聊发送 /validatex。"
    if official:
        assert a.calls == [("/v2/users/admin-friend/messages", text)] and private == []
        expected_receipt = ("sent", "qq:test-app", "ack-qq")
    else:
        assert private == [(42, text)] and a.calls == []
        expected_receipt = ("sent", "onebot.v11:10000", "92")
    assert [row[1:] for row in await a.receipts()] == [expected_receipt]


async def test_should_skip_an_answered_challenge_and_receipt_a_later_notice_rejection(arena, monkeypatch):
    a = arena
    monkeypatch.setattr(a.qq.config, "superusers", {f"qq:{a.qq.self_id}:admin-friend"})

    # Arrange an already answered challenge and a new task that still needs the administrator.
    await a.jobs.submit(UID, 3, now=a.now)
    first = await a.jobs.claim("account", "worker", now=a.now)
    fields = {"gt": "fixture", "challenge": "opaque", "userid": "test"}
    code = await a.jobs.challenge(first, fields, now=a.now)
    assert await a.jobs.answer(code, "fixture-answer", now=a.now)
    a.outcome = 403

    # Act. Drain the answered task before processing its completed login.
    await a.push.deliver_pending()
    await a.jobs.take_answer(first, now=a.now)
    await a.jobs.finish(first, profile(10), now=a.now)
    await a.jobs.submit(UID + 1, 3, now=a.now)
    second = await a.jobs.claim("account", "worker", now=a.now)
    await a.jobs.challenge(second, fields, now=a.now)
    await a.push.deliver_pending()
    await a.push.deliver_pending()

    # Assert that only the second task reaches the official C2C API.
    assert a.calls == [("/v2/users/admin-friend/messages", "竞技场查询账号需要人工验证。请在此私聊发送 /validatex。")]
    assert [row[1:] for row in await a.receipts()] == [("blocked", "qq:test-app", None)]
    assert await a.jobs.availability() == "verification"


async def test_should_recheck_destination_and_exclude_an_explicitly_cancelled_subscription(arena):
    a = arena
    await a.store.toggle(a.users[2], False)
    await a.observe(9)
    await a.observe(10)
    async def change():
        await a.store.remove(a.users[0])
        await a.store.add(a.users[0], a.groups[0], UID, "重订", limit=1)
        route = a.routes[0]
        route.delivery = "onebot"
        await route.save()
    a.before = change

    await a.push.deliver_pending()
    await a.push.deliver_pending()

    assert a.calls == [] and len(a.legacy) == 1
    assert a.legacy[0][0] == 1 and "角色41" in a.legacy[0][1] and "重订" not in a.legacy[0][1]
    assert (await a.receipts()) == [(a.groups[0], "sent", "onebot.v11:10000", "91")]


@pytest.mark.parametrize("outcome,expected", [(429, "retry"), ("lost", "uncertain")])
async def test_should_retry_only_definite_throttling_and_keep_the_first_sender(arena, outcome, expected):
    a = arena
    await a.store.toggle(a.users[2], False)
    await a.observe(9)
    await a.observe(10)
    a.outcome = outcome
    await a.push.deliver_pending()
    before = await a.receipts()
    a.routes[0].delivery = "onebot"
    await a.routes[0].save()
    a.now += 20

    await a.push.deliver_pending()

    assert before == [(a.groups[0], expected, "qq:test-app", None)]
    assert len(a.calls) == 1
    assert len(a.legacy) == (1 if expected=="retry" else 0)
    assert (await a.receipts()) == before + ([(a.groups[0], "sent", "onebot.v11:10000", "91")] if expected=="retry" else [])


async def test_should_keep_an_official_private_opt_in_scoped_to_the_selected_app(arena):
    a = arena
    from src import qq_identity as proof
    from src.plugins.platform_adapter.identity import verified_user
    who = proof.OfficialIdentity(a.qq.self_id, "friend-40", None)
    await proof.UserBinding.create(app_id=who.app, room="", openid=who.member, qq="40", source="manual")
    async with a.sessions.begin() as db:
        owner = await verified_user(db, who=who)
    await a.store.set_private(owner, friend=True, limit=1, app=who.app)
    for user in a.users[1:]:
        await a.store.toggle(user, False)
    await a.observe(9)
    await a.observe(10)
    a.outcome = 403

    await a.push.deliver_pending()
    await a.push.deliver_pending()

    assert [p for p, _ in a.calls] == ["/v2/users/friend-40/messages"] and a.legacy == []
    assert (await a.receipts()) == [(owner, "blocked", "qq:test-app", None)]
    settings = await a.store.view(owner)
    assert settings.private and settings.private_app == who.app


async def test_should_preserve_both_audiences_after_a_pending_target_merge(arena):
    from src.platform_identity import ProviderKey, merge_verified
    from src import qq_identity as proof
    a = arena
    from src.platform_identity import resolve
    from src.plugins.platform_adapter import identity
    who = proof.OfficialIdentity(a.qq.self_id, "member-40", "new-room")
    await proof.native_group(who)
    await proof.UserBinding.create(app_id=who.app, room=who.group, openid=who.member, qq="40", source="manual")
    old = ProviderKey.onebot("group", 333)
    new = ProviderKey.official(who, "group")
    async with a.sessions.begin() as db:
        old_group, new_group = await resolve(db, old), await resolve(db, new)
        await identity.verified_user(db, who=who)
    for user, room in zip(a.users, (new_group, new_group, old_group)):
        await a.store.move_group(user, room)
    await a.observe(9)
    await a.observe(10)
    await a.push.prepare_pending()
    async with a.sessions.begin() as db:
        await merge_verified(db, old, new)

    await asyncio.gather(a.push.deliver_pending(), a.push.deliver_pending())

    assert len(a.calls) == 1
    path, body = a.calls[0]
    assert path == "/v2/groups/new-room/messages" and all("角色"+n in body for n in ("40", "41", "42"))
    assert '<qqbot-at-user id="member-40" />' in body and "member-42" not in body
    assert (await a.receipts()) == [(new_group, "sent", "qq:test-app", "ack-qq")]


async def test_should_accumulate_short_logins_until_each_subscribers_cooldown(arena):
    a = arena
    base = 1700000000
    await a.store.toggle(a.users[2], False)
    await a.store.set_options(a.users[0], 1, notice=3)
    await a.store.set_options(a.users[1], 1, notice=2)
    for delta in (0, 40, 80):
        await a.observe(10, login=base+delta)
    await a.push.deliver_pending()

    assert len(a.calls) == 1 and "角色40" in a.calls[0][1] and "角色41" not in a.calls[0][1]


async def test_should_use_the_temporary_window_for_every_level_one_subscriber_until_midnight(arena):
    # Arrange two level-one subscribers and one all-day subscriber over two groups.
    a = arena
    a.now = int(datetime(2026, 12, 1, 10, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp())
    for user, notice in zip(a.users, (11011, 11012, 11011), strict=True):
        await a.store.set_options(user, 1, notice=notice)
    await a.store.configure_login_window("10:00-11:00")
    await a.observe(9, login=a.now - 1800)

    # Act at the opening boundary, the old window that same day, and the next day.
    payloads = []
    for delta in (0, 4 * 3600, 86400):
        a.now += delta
        await a.observe(10, login=a.now)
        await a.push.deliver_pending()
        payloads.append(a.calls[:])
        a.calls.clear()

    # Assert the temporary window covers both groups and only level one changes.
    logins = [{path: sent for path, sent in messages if "上线了" in sent} for messages in payloads]
    room_a, room_b = "/v2/groups/room-a/messages", "/v2/groups/room-b/messages"
    assert set(logins[0]) == {room_a, room_b}
    assert all(name in logins[0][room_a] for name in ("角色40", "角色41")) and "角色42" in logins[0][room_b]
    assert set(logins[1]) == {room_a} and "角色41" in logins[1][room_a] and "角色40" not in logins[1][room_a]
    assert set(logins[2]) == {room_a, room_b} and "角色40" in logins[2][room_a] and "角色42" in logins[2][room_b]
    assert sorted(path for path, sent in payloads[0] if "9-&gt;10" in sent) == sorted((room_a, room_b))


async def test_should_stop_a_queued_level_one_notification_at_the_end_of_the_window(arena):
    # Arrange a login and an unrelated rank change just before the window closes.
    a = arena
    a.now = int(datetime(2026, 12, 1, 10, 59, 30, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp())
    await a.store.toggle(a.users[1], False)
    await a.store.toggle(a.users[2], False)
    await a.store.set_options(a.users[0], 1, notice=11011)
    await a.store.configure_login_window("10:00-11:00")
    await a.observe(9, login=a.now - 1800)
    await a.observe(10, login=a.now)
    await a.push.prepare_pending()

    # Act at the closing boundary, while both observations are still fresh.
    a.now += 30
    await a.push.deliver_pending()

    # Assert only the ranked change was delivered.
    [(path, body)] = a.calls
    assert path == "/v2/groups/room-a/messages" and "9-&gt;10" in body
    assert "上线了" not in body and a.legacy == []


async def test_should_explain_lost_onebot_friendship_and_keep_private_notifications_out_of_groups(arena, monkeypatch):
    a = arena
    user = a.users[0]
    await a.store.set_private(user, friend=True, limit=1)
    for other in a.users[1:]:
        await a.store.toggle(other, False)
    async def friends(self):
        return []
    monkeypatch.setattr(Bot, "get_friend_list", friends, raising=False)
    await a.observe(9)
    await a.observe(10)

    await a.push.deliver_pending()
    reason = await a.push.private_status(user)

    assert reason == "所选 OneBot 与订阅人没有好友关系。"
    assert (await a.store.view(user)).private and a.calls == [] and a.legacy == []



async def test_group_rise_policy_checks_muted_observations_and_pending_delivery(arena, app):
    from src import qq_identity as proof
    from src.plugins.platform_adapter.identity import verified_user
    from tests.fixtures.qq import qq_message

    # Arrange one private subscription that still stores room-a and two group targets.
    a = arena
    plugin = load_nonebot_plugin("src.plugins.nonebot_plugin_pcrjjc", "nonebot_plugin_pcrjjc")
    handlers = {}
    for matcher in plugin.matcher:
        handlers.setdefault(matcher.priority, []).append(matcher)
    who = proof.OfficialIdentity(a.qq.self_id, "friend-40", None)
    await proof.UserBinding.create(app_id=who.app, room="", openid=who.member, qq="40", source="manual")
    async with a.sessions.begin() as db:
        private = await verified_user(db, who=who)
    await a.store.set_private(private, friend=True, limit=1, app=who.app)
    for owner in (private, *a.users[1:]):
        await a.store.set_options(owner, 1, option="排名上升", enabled=True)

    async def policy(action):
        event = qq_message(True, f"/竞技场群设置 {action}排名上升")
        event.group_openid = "room-a"
        event.author.member_role = "admin"
        start = len(a.calls)
        with app.provider.context(handlers):
            await a.qq.handle_event(event)
        return [body for _, body in a.calls[start:]]

    def destinations():
        return {path for path, _ in a.calls}

    # Act with an already queued rise, a rise observed during the mute, and a fall.
    await a.observe(10)
    await a.observe(9)
    await a.push.prepare_pending()
    disabled = await policy("关闭")
    a.calls.clear()
    await a.push.deliver_pending()
    queued = destinations()
    a.calls.clear()
    a.now += 1
    await a.observe(8)
    restored = await policy("恢复")
    a.calls.clear()
    await a.push.deliver_pending()
    while_muted = destinations()
    await policy("关闭")
    a.calls.clear()
    a.now += 1
    await a.observe(11)
    await a.push.deliver_pending()
    fall = destinations()

    # Assert only room-a's rises were suppressed and personal flags were preserved.
    assert disabled == ["本群排名上升提醒已关闭。"] and restored == ["本群排名上升提醒已恢复。"]
    other_targets = {"/v2/groups/room-b/messages", "/v2/users/friend-40/messages"}
    assert queued == while_muted == other_targets
    assert fall == other_targets | {"/v2/groups/room-a/messages"}
    assert (await a.store.view(a.users[1])).entries[0].notice == 11100


async def test_group_rise_policy_follows_a_group_uuid_merge(arena, app):
    from src import qq_identity as proof
    from src.platform_identity import ProviderKey, merge_verified
    from tests.fixtures.qq import qq_message

    # Arrange the old group as muted and the new group as initially allowed.
    a = arena
    plugin = load_nonebot_plugin("src.plugins.nonebot_plugin_pcrjjc", "nonebot_plugin_pcrjjc")
    handlers = {}
    for matcher in plugin.matcher:
        handlers.setdefault(matcher.priority, []).append(matcher)
    for owner in a.users:
        await a.store.set_options(owner, 1, option="排名上升", enabled=True)
    event = qq_message(True, "/竞技场群设置 关闭排名上升")
    event.group_openid = "room-a"
    event.author.member_role = "owner"
    with app.provider.context(handlers):
        await a.qq.handle_event(event)

    # Act by merging into the other group and observing a rise.
    a.calls.clear()
    source = ProviderKey.official(proof.OfficialIdentity(a.qq.self_id, "", "room-a"), "group")
    target = ProviderKey.official(proof.OfficialIdentity("test-app-2", "", "new-muted-room"), "group")
    # The former official address remains available to receive a push if the mute were lost.
    async with a.sessions.begin() as db:
        await merge_verified(db, source, target)
    await a.observe(10)
    await a.observe(9)
    await a.push.deliver_pending()

    # Assert only room-b receives the rise.
    assert [path for path, _ in a.calls] == ["/v2/groups/room-b/messages"]
