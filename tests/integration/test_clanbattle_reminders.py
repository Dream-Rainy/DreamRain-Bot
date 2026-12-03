"""Exercise the monitor-to-provider notification path with real registrations and fake QQ transports."""
import asyncio
import json
import time
from types import SimpleNamespace

import nonebot
import pytest
import pytest_asyncio
from nonebot.adapters.onebot.v11 import Adapter, Bot
from nonebot.drivers import Response


@pytest_asyncio.fixture
async def notices(uuid_storage, seeded_song_db, qq_transport, monkeypatch):
    from src import platform_identity as ids, qq_identity as proof
    from src.plugins.permission_admin import store
    from src.plugins.priconne import clanbattle
    from src.plugins.priconne.clanbattle import reminders, sql
    from src.plugins.priconne.clanbattle.period import BattlePeriod

    users = {}
    qq, _ = qq_transport
    legacy = Bot(Adapter(nonebot.get_driver()), "10000")
    env = SimpleNamespace(now=int(time.time()), official=[], destinations=[], onebot=[], allowed=True, outcome=200)
    period = BattlePeriod(42, env.now-3600, env.now+3600)
    route = await proof.GroupBinding.create(app_id=qq.self_id, group_openid="room", legacy_group="123",
                                            legacy_bot=legacy.self_id, delivery="qq")
    async with uuid_storage.begin() as db:
        conn = await db.connection()
        for table in store.TABLES:
            await conn.run_sync(lambda sync, table=table: table.create(sync, checkfirst=True))
        who = proof.OfficialIdentity(qq.self_id, "local-member", "room")
        room = await ids.merge_verified(db, ids.ProviderKey.onebot("group", 123), ids.ProviderKey.official(who, "group"))
        users["local"] = await ids.merge_verified(db, ids.ProviderKey.onebot("user", 456), ids.ProviderKey.official(who, "user"))
        for label, app, group in (("other_group", qq.self_id, "other"), ("other_app", "app-B", "room")):
            users[label] = await ids.resolve(db, ids.ProviderKey.official(proof.OfficialIdentity(app, label, group), "user"))
    await sql.bind_registration_period(room, period)
    monkeypatch.setattr(time, "time", lambda: env.now)
    monkeypatch.setattr(time, "time_ns", lambda: env.now * 10**9)
    monkeypatch.setattr(clanbattle, "_push_settings", {})
    for bot in (qq, legacy):
        monkeypatch.setitem(nonebot.get_bots(), bot.self_id, bot)
    async def old_send(self, *, group_id, message):
        env.onebot.append((str(group_id), str(message)))
        return {"message_id": 17}
    async def transport(req):
        if req.url.path.endswith("getAppAccessToken"):
            return Response(200, content=b'{"access_token":"test","expires_in":7200}')
        if req.url.path.endswith("/bot_state"):
            if hook := getattr(env, "on_state", None):
                await hook()
            state = dict(member_openid="bot", joined_at="2026-01-01T00:00:00Z", allow_proactive_msg=env.allowed,
                         recv_msg_setting="all", member_role="member")
            return Response(200, content=json.dumps(state).encode())
        assert req.url.path.endswith("/messages")
        env.destinations.append(req.url.path)
        body = req.json
        env.official.append(body["markdown"]["content"] if body["msg_type"] == 2 else body["content"])
        if env.outcome == "interrupted":
            raise asyncio.CancelledError
        if env.outcome == "timeout":
            raise TimeoutError("response lost")
        return Response(env.outcome, content=b'{"id":"sent"}' if env.outcome == 200 else b'{"code":1,"message":"limited"}')
    monkeypatch.setattr(Bot, "send_group_msg", old_send, raising=False)
    monkeypatch.setattr(qq.adapter, "request", transport)
    def observe(*, lap=30, clan_lap=30, hp=100, kills=(), observed=None, event=period):
        top = dict(clan_battle_id=event.id, lap_num=clan_lap,
                   boss_info=[dict(order_num=2, lap_num=lap, current_hp=hp)], damage_history=list(kills))
        return reminders.observe(room, event, top, (env.now if observed is None else observed)*10**6)
    env.room, env.users, env.period, env.route = room, users, period, route
    env.observe, env.deliver, env.sql, env.sessions = observe, reminders.deliver_pending, sql, uuid_storage
    return env


@pytest.mark.parametrize("delivery", ["qq", "onebot"])
async def test_should_deliver_one_scoped_arrival_when_both_bots_and_workers_share_a_group(notices, delivery):
    n = notices
    n.route.delivery = delivery
    await n.route.save()
    for user in n.users.values():
        await n.sql.SubscribeDao(n.room).add_subscribe(user, 2, 30, "本轮")
    await n.sql.SubscribeDao(n.room).add_subscribe(777, 2, 31, "下一轮")
    n.now += 1

    await asyncio.gather(n.observe(), n.observe())
    await asyncio.gather(n.deliver(), n.deliver())
    await n.observe()
    await n.deliver()

    assert await n.sql.SubscribeDao(123).get_subscriber(2) == [(777, 31, "下一轮")]
    if delivery == "qq":
        assert n.destinations == ["/v2/groups/room/messages"] and n.onebot == []
        assert len(n.official) == 1
        message = n.official[0]
        assert message.count('<qqbot-at-user id="local-member" />') == 1
    else:
        assert n.official == [] and len(n.onebot) == 1
        group, message = n.onebot[0]
        assert group == "123" and message.count("[CQ:at,qq=456]") == 1
    assert "2王" in message and "成员" in message
    assert all(value not in message for value in (*n.users.values(), "other_app", "other_group"))


async def test_should_clear_only_registrations_older_than_the_kill_on_replay(notices):
    n = notices
    tree, apply = n.sql.TreeDao(n.room), n.sql.ApplyDao(n.room)
    await tree.add_tree(456, 2, "可下树")
    await apply.add_apply(456, 2, "可清理")
    await tree.add_tree(789, 2, "原留言")
    n.now += 3
    killed = n.now
    n.now += 2
    await tree.add_tree(789, 2, "击破后改过")
    await apply.add_apply(789, 2, "击破后申请")
    await n.sql.TreeDao(321).add_tree(456, 2, "其他群")
    facts = [dict(kill=True, order_num=2, lap_num=30, create_time=killed)]

    await n.observe(hp=0, kills=facts)
    await n.deliver()
    await tree.add_tree(456, 2, "新挂树")
    await n.observe(hp=0, kills=facts)
    await n.deliver()

    assert len(n.official) == 1 and '<qqbot-at-user id="local-member" />' in n.official[0] and "下树" in n.official[0]
    assert {r[2] for r in await tree.get_tree(2)} == {"击破后改过", "新挂树"}
    assert [r[2] for r in await apply.get_apply(2)] == ["击破后申请"]
    assert [r[2] for r in await n.sql.TreeDao(321).get_tree(2)] == ["其他群"]


async def test_should_keep_a_later_reservation_on_old_or_unavailable_snapshots(notices):
    n = notices
    observed = n.now
    n.now += 2
    await n.sql.SubscribeDao(123).add_subscribe(456, 2, 0, "新预约")

    await n.observe(observed=observed)
    await n.observe(lap=32)
    await n.observe(lap=23, clan_lap=22)
    await n.observe(hp=0)
    await n.deliver()

    assert await n.sql.SubscribeDao(123).get_subscriber(2) == [(456, 0, "新预约")]
    assert n.onebot == n.official == []


@pytest.mark.parametrize(("outcome", "attempts"), [(429, 2), ("timeout", 1)])
async def test_should_retry_only_an_explicit_temporary_rejection(notices, outcome, attempts):
    from sqlalchemy import select
    from src.plugins.priconne.orm.models import BattleReminder
    n = notices
    await n.sql.SubscribeDao(123).add_subscribe(456, 2, 30, "到王")
    n.now += 1
    await n.observe()
    n.outcome = outcome

    await n.deliver()
    n.now += 35
    n.outcome = 200
    await n.deliver()

    assert len(n.official) == attempts and n.onebot == []
    async with n.sessions() as db:
        assert (await db.execute(select(BattleReminder.state, BattleReminder.attempts))).one() == (
            "sent" if outcome == 429 else "uncertain", attempts)


@pytest.mark.parametrize("blocked", ["proactive", "group_permission", "period"])
async def test_should_stop_pending_delivery_when_permission_or_period_changes(notices, blocked):
    from src.plugins.permission_admin import store
    from src.plugins.priconne.clanbattle.period import BattlePeriod
    n = notices
    await n.sql.SubscribeDao(123).add_subscribe(456, 2, 30, "到王")
    n.now += 1
    await n.observe()
    if blocked == "group_permission":
        async with n.sessions.begin() as db:
            await store.set_rule(db, "blocked_groups", n.room, plugin="priconne", enabled=True)
    elif blocked == "period":
        await n.sql.bind_registration_period(n.room, BattlePeriod(43, n.now, n.now+7200))
    else:
        n.allowed = False

    await n.deliver()
    n.allowed = True
    n.now += 35
    await n.deliver()

    assert n.onebot == n.official == []


async def test_should_send_a_pending_native_reminder_after_identity_merge_and_reconnect(notices):
    from src import platform_identity as ids, qq_identity as proof
    n = notices
    who = proof.OfficialIdentity(n.route.app_id, "local-member", "room")
    legacy = ids.ProviderKey.onebot("user", 999)
    async with n.sessions.begin() as db:
        old = await ids.resolve(db, legacy)
        user = await ids.resolve(db, ids.ProviderKey.official(proof.OfficialIdentity(n.route.app_id, "other", "room"), "user"))
    await n.sql.SubscribeDao(n.room).add_subscribe(old, 2, 30, "旧登记")
    await n.sql.SubscribeDao(n.room).add_subscribe(user, 2, 30, "新登记")
    n.now += 1
    await n.observe()
    await n.sessions.kw["bind"].dispose()
    async with n.sessions.begin() as db:
        await ids.merge_verified(db, legacy, ids.ProviderKey.official(proof.OfficialIdentity(who.app, "other", who.group), "user"))

    await n.deliver()

    assert len(n.official) == 1 and n.official[0].count('<qqbot-at-user id="other" />') == 1
    assert n.onebot == []


async def test_should_silence_automatic_descent_but_keep_reserved_arrivals_when_broadcast_is_off(notices, monkeypatch):
    from src.plugins.priconne import clanbattle
    n = notices
    monkeypatch.setattr(clanbattle, "_push_settings", {"123": {"broadcast": False}})
    await n.sql.TreeDao(123).add_tree(456, 2, "下树")
    await n.sql.SubscribeDao(123).add_subscribe(456, 2, 0, "到王")
    n.now += 2
    kill = dict(kill=True, order_num=2, lap_num=29, create_time=n.now-1)

    await n.observe(kills=[kill])
    await n.deliver()

    assert len(n.official) == 1 and "预约" in n.official[0] and "下树" not in n.official[0]
    assert await n.sql.TreeDao(123).get_tree(2) == []


async def test_should_use_the_new_route_when_it_changes_during_the_official_proactive_check(notices):
    n = notices
    await n.sql.SubscribeDao(123).add_subscribe(456, 2, 30, "到王")
    n.now += 1
    await n.observe()
    async def switch():
        n.route.delivery = "onebot"
        await n.route.save()
    n.on_state = switch

    await n.deliver()
    await n.deliver()

    assert n.official == [] and len(n.onebot) == 1
    assert "[CQ:at,qq=456]" in n.onebot[0][1]


async def test_should_preserve_an_unknown_receipt_across_worker_interruption_and_group_merge(notices):
    from src import platform_identity as ids, qq_identity as proof
    from src.plugins.priconne.clanbattle import reminders
    n = notices
    native_key = ids.ProviderKey.official(proof.OfficialIdentity("app-B", "", "new-room"), "group")
    async with n.sessions.begin() as db:
        native = await ids.resolve(db, native_key)
    await n.sql.bind_registration_period(native, n.period)
    await n.sql.SubscribeDao(native).add_subscribe(456, 2, 30, "另一端的预约")
    await n.sql.SubscribeDao(123).add_subscribe(456, 2, 30, "同一个人")
    n.now += 1
    await n.observe()
    n.outcome = "interrupted"
    with pytest.raises(asyncio.CancelledError):
        await n.deliver(group=n.room)
    top = dict(clan_battle_id=n.period.id, lap_num=30, damage_history=[],
               boss_info=[dict(order_num=2, lap_num=30, current_hp=100)])
    await reminders.observe(native, n.period, top, n.now*10**6)

    async with n.sessions.begin() as db:
        await ids.merge_verified(db, native_key, ids.ProviderKey.onebot("group", 123))
    await n.sessions.kw["bind"].dispose()
    n.outcome = 200
    await n.deliver()

    assert len(n.official) == 1 and n.onebot == []


async def test_should_notify_from_a_monitor_poll_and_keep_registrations_made_during_the_request(notices, monkeypatch):
    from src.plugins.priconne import clanbattle
    from src.plugins.priconne.clanbattle.model import ClanBattle
    from src.plugins.priconne.util.tools import lap2stage, stage_dict

    n = notices
    clan = ClanBattle(123)
    clan.event, clan.clan_id, clan.clan_battle_id, clan.period = n.period, 3, n.period.id, stage_dict[lap2stage(30)]
    clan.init_database()
    await n.sql.SubscribeDao(123).add_subscribe(456, 2, 30, "已预约")
    n.now += 1

    polled = False
    async def game(path, *args, **kwargs):
        nonlocal polled
        if path == "/load/index":
            return {"item_list": []}
        if path == "/clan_battle/top" and not polled:
            polled = True
            n.now += 1
            await n.sql.SubscribeDao(123).add_subscribe(789, 2, 30, "监控请求期间登记")
            return dict(clan_battle_id=n.period.id, lap_num=30, damage_history=[],
                        boss_info=[dict(order_num=i, lap_num=30, current_hp=100, max_hp=100) for i in range(1, 6)])
        raise asyncio.CancelledError  # Stop the monitor at its next game API call.

    clan.client = SimpleNamespace(callapi=game)
    monkeypatch.setattr(clanbattle, "clanbattle_info", {123: clan})
    monkeypatch.setattr(clanbattle, "run_group", {})
    with pytest.raises(asyncio.CancelledError):
        await clanbattle._monitor_loop(None, None, 123, 456, 10000, clan.loop_num)
    await n.deliver()

    assert len(n.official) == 1 and '<qqbot-at-user id="local-member" />' in n.official[0] and n.onebot == []
    assert await n.sql.SubscribeDao(123).get_subscriber(2) == [(789, 30, "监控请求期间登记")]


async def test_should_keep_the_queue_when_an_older_response_shows_a_defeated_boss_as_alive(notices):
    n = notices
    await n.sql.SubscribeDao(123).add_subscribe(456, 2, 30, "等下次可挑战")
    n.now += 1
    earlier = n.now
    n.now += 1
    await n.observe(hp=0)

    await n.observe(observed=earlier)
    await n.deliver()

    assert n.official == n.onebot == []
    assert await n.sql.SubscribeDao(123).get_subscriber(2) == [(456, 30, "等下次可挑战")]


@pytest.mark.parametrize(("provider", "result", "sender", "receipt", "state"), [
    ("qq", 200, "qq:test-app", "sent", "sent"),
    ("onebot", 200, "onebot.v11:10000", "17", "sent"),
    ("qq", "timeout", "qq:test-app", None, "uncertain"),
])
async def test_should_keep_the_sending_bot_and_receipt_for_reconciliation(notices, provider, result, sender, receipt, state):
    from sqlalchemy import select
    from src.plugins.priconne.orm.models import BattleReminder

    n = notices
    n.route.delivery = provider
    await n.route.save()
    await n.sql.SubscribeDao(123).add_subscribe(456, 2, 30, "核对")
    n.now += 1
    await n.observe()
    n.outcome = result

    await n.deliver()

    async with n.sessions() as db:
        row = (await db.scalars(select(BattleReminder))).one()
        assert (row.state, row.sender, row.attempted_at, row.message_id) == (state, sender, n.now, receipt)


async def test_should_send_to_an_official_only_group_without_a_numeric_group_or_user(notices):
    from src import platform_identity as ids, qq_identity as proof
    from src.plugins.priconne.clanbattle import reminders

    n = notices
    who = proof.OfficialIdentity(n.route.app_id, "native-member", "no-number")
    await proof.native_group(who)
    async with n.sessions.begin() as db:
        room = await ids.resolve(db, ids.ProviderKey.official(who, "group"))
        member = await ids.resolve(db, ids.ProviderKey.official(who, "user"))
    await n.sql.bind_registration_period(room, n.period)
    await n.sql.SubscribeDao(room).add_subscribe(member, 2, 30, "")
    n.now += 1
    top = dict(clan_battle_id=n.period.id, lap_num=30, damage_history=[],
               boss_info=[dict(order_num=2, lap_num=30, current_hp=100)])

    await reminders.observe(room, n.period, top, n.now*10**6)
    await n.deliver()

    assert n.destinations == ["/v2/groups/no-number/messages"] and n.onebot == []
    assert len(n.official) == 1 and n.official[0].count('<qqbot-at-user id="native-member" />') == 1


async def test_should_stop_after_three_explicit_rate_limit_rejections(notices):
    from sqlalchemy import select
    from src.plugins.priconne.orm.models import BattleReminder

    n = notices
    await n.sql.SubscribeDao(123).add_subscribe(456, 2, 30, "")
    n.now += 1
    await n.observe()
    n.outcome = 429

    for delay in (0, 30, 60, 10):
        n.now += delay
        await n.deliver()

    assert len(n.official) == 3 and n.onebot == []
    async with n.sessions() as db:
        assert (await db.execute(select(BattleReminder.state, BattleReminder.attempts))).one() == ("failed", 3)
