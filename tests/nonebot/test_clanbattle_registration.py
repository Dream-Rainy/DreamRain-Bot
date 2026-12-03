"""会战现场登记经实际 matcher 进入，数据库、赛历和账号均为本地测试数据。"""
import asyncio
import re
import sqlite3
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from nonebot import get_driver, logger
from nonebot.adapters.onebot.v11 import Adapter, Bot, Message, MessageSegment, PrivateMessageEvent
from nonebot.adapters.qq.models.payload import Dispatch
from nonebot.drivers import Response
from nonebot.matcher import matchers
from nonebot.message import handle_event

from tests.fixtures.qq import qq_message
from tests.nonebot.test_arcade_queries import _group_event
from tests.nonebot.test_binding_only_groups import onebot_wire
from tests.nonebot.test_first_command_link import binding_bots, old_post, qq_post


@pytest.fixture
def registration(seeded_song_db, uuid_storage, qq_transport, app, monkeypatch, tmp_path):
    from src.plugin_routing import RoutedPermission
    from src.plugins.priconne import clanbattle, storage
    from src.plugins.priconne.clanbattle import model, period

    first = datetime.now(period.GAME_TZ).replace(hour=5, minute=0, second=0, microsecond=0) - timedelta(days=1)
    schedule = tmp_path / "calendar.sqlite"
    with sqlite3.connect(schedule) as db:
        db.execute("CREATE TABLE clan_battle_schedule (clan_battle_id INTEGER, start_time TEXT)")
        db.execute("INSERT INTO clan_battle_schedule VALUES (42, ?)", (first.strftime("%Y/%m/%d %H:%M:%S"),))
    monkeypatch.setattr(period, "SCHEDULE_DB", schedule)
    monkeypatch.setattr(storage, "CLANBATTLE_DATA_DIR", tmp_path)
    monkeypatch.setattr(model, "clan_path", str(tmp_path))
    monkeypatch.setattr(clanbattle, "clan_path", str(tmp_path))
    monkeypatch.setattr(clanbattle, "run_path", str(tmp_path / "monitors.json"))
    monkeypatch.setattr(clanbattle, "run_group", {})
    monkeypatch.setattr(clanbattle, "clanbattle_info", {})

    official, requests = qq_transport
    onebot = Bot(Adapter(get_driver()), self_id="10000")
    outgoing = []
    async def onebot_send(self, event, message, **kwargs):
        outgoing.append(str(message))
    monkeypatch.setattr(Bot, "send", onebot_send)
    handlers = [m for group in matchers.values() for m in group if isinstance(m.permission, RoutedPermission)
                and m.permission.feature == "clanbattle"]

    async def send(command, *, provider="qq", role="member", who=None, mentions=(), private=False, room=None,
                   full_group=False, direct=False, extra_matchers=()):
        if provider == "qq":
            event = qq_message(not private, command if full_group else "/" + command)
            if not private:
                from nonebot.adapters.qq.models.qq import GroupMentionUser, GroupMentionEveryone
                event.author.member_role = role
                if room:
                    event.group_openid = room
                if who:
                    event.author.member_openid = who
                event.mentions = [
                    GroupMentionEveryone(scope="all", is_you=True, username="全体") if m == "all"
                    else GroupMentionUser(scope="single", bot=False, is_you=False, id=m, member_openid=m, username="成员")
                    for m in mentions
                ]
            if full_group:
                data = event.model_dump(exclude={"group_id", "to_me"})
                event = official.adapter.payload_to_event(Dispatch.model_validate({
                    "op": 0, "t": "GROUP_MESSAGE_CREATE", "d": data,
                }))
            start = len(requests)
            matcher_context = app.test_matcher([*handlers, *extra_matchers])
            if direct:
                # Observe the framework's handling of transport errors without NoneBug re-raising them.
                with app.provider.context(matcher_context.matchers):
                    await official.handle_event(event)
            else:
                async with matcher_context as ctx:
                    ctx.receive_event(official, event)
            return [body["markdown"]["content"] if body.get("msg_type") == 2 else
                    ("图片" if body.get("msg_type") == 7 else body.get("content", ""))
                    for path, body in requests[start:] if path.endswith("/messages")]
        event = _group_event(command, 401)
        if private:
            data = event.model_dump(exclude={"group_id", "anonymous"})
            event = PrivateMessageEvent.model_validate({**data, "message_type": "private", "sub_type": "friend"})
        else:
            event.sender.role = role
        if room:
            event.group_id = room
        if who:
            event.user_id = who
        for member in mentions:
            event.message.append(MessageSegment.at(member))
        start = len(outgoing)
        async with app.test_matcher(handlers) as ctx:
            ctx.receive_event(onebot, event)
        return outgoing[start:]

    return send, uuid_storage, official, schedule


@pytest.mark.parametrize(("provider", "role"), [("qq", "admin"), ("qq", "owner"), ("onebot", "admin")])
async def test_kpi_clear_requires_confirmation_and_preserves_other_group_data(registration, provider, role):
    from src.platform_identity import ProviderKey, resolve
    from src.plugins.priconne.clanbattle.ownership import BattleProfile
    from src.qq_identity import OfficialIdentity

    # Arrange two groups with separate KPI corrections and registration settings.
    send, sessions, bot, _ = registration
    async with sessions.begin() as db:
        key = (ProviderKey.official(OfficialIdentity(bot.self_id, "", "group-007"), "group")
               if provider == "qq" else ProviderKey.onebot("group", "456"))
        room = await resolve(db, key)
        other = await resolve(db, ProviderKey.onebot("group", "457"))
        db.add(BattleProfile(owner=room, config={"kpi": {"13": 1, "15": -1}, "clan_battle_id": 42},
                             imported_number="456" if provider == "onebot" else None))
        db.add(BattleProfile(owner=other, config={"kpi": {"13": 2}, "clan_battle_id": 43}))

    # Act with a preview, a confirmation and a replay by the original member.
    [preview] = await send("清空KPI", provider=provider, role=role, full_group=provider == "qq")
    confirm = re.search(r"清空KPI 确认 [A-Za-z0-9_-]+", preview).group()
    async with sessions() as db:
        assert (await db.get(BattleProfile, room)).config["kpi"] == {"13": 1, "15": -1}
    [reply] = await send(confirm, provider=provider, role=role)
    [repeated] = await send(confirm, provider=provider, role=role)

    # Assert one successful change to the intended field and group.
    assert "2 条 KPI 修正" in preview and "2 条 KPI 修正" in reply
    assert "确认码无效或已过期" in repeated
    async with sessions() as db:
        assert (await db.get(BattleProfile, room)).config == {"clan_battle_id": 42}
        assert (await db.get(BattleProfile, other)).config == {"kpi": {"13": 2}, "clan_battle_id": 43}


async def test_kpi_clear_rechecks_sender_role_and_original_group(registration):
    from src.platform_identity import ProviderKey, resolve
    from src.plugins.priconne.clanbattle.ownership import BattleProfile
    from src.qq_identity import OfficialIdentity

    # Arrange two native QQ groups, with the same corrections in each.
    send, sessions, bot, _ = registration
    rooms = []
    async with sessions.begin() as db:
        for gid in ("group-007", "group-008"):
            room = await resolve(db, ProviderKey.official(OfficialIdentity(bot.self_id, "", gid), "group"))
            db.add(BattleProfile(owner=room, config={"kpi": {"20": 5}}))
            rooms.append(room)

    # Act with requests from a regular member, another group and a demoted admin.
    result = await send("清空KPI")
    [preview] = await send("清空KPI", role="admin")
    confirm = re.search(r"清空KPI 确认 [A-Za-z0-9_-]+", preview).group()
    wrong_group = await send(confirm, role="owner", room="group-008")
    demoted = await send(confirm, role="member")

    # Assert none of the requests changed either group.
    assert result == demoted == ["权限不足"]
    assert wrong_group == ["确认码无效或已过期，请重新发送 清空KPI。"]
    async with sessions() as db:
        for room in rooms:
            assert (await db.get(BattleProfile, room)).config == {"kpi": {"20": 5}}


async def test_kpi_clear_only_applies_one_of_two_concurrent_confirmations(registration, app, qq_transport):
    from src.platform_identity import ProviderKey, resolve
    from src.plugins.priconne.clanbattle.ownership import BattleProfile
    from src.qq_identity import OfficialIdentity

    # Arrange two administrators who reviewed the same corrections.
    send, sessions, bot, _ = registration
    _, requests = qq_transport
    async with sessions.begin() as db:
        room = await resolve(db, ProviderKey.official(OfficialIdentity(bot.self_id, "", "group-007"), "group"))
        db.add(BattleProfile(owner=room, config={"kpi": {"20": 5}, "clan_battle_id": 42}))
    events = []
    for member in ("member-A", "member-B"):
        [preview] = await send("清空KPI", role="admin", who=member)
        confirm = re.search(r"清空KPI 确认 [A-Za-z0-9_-]+", preview).group()
        event = qq_message(True, "/" + confirm)
        event.id = f"confirm-{member}"
        event.author.member_role = "admin"
        event.author.member_openid = member
        events.append(event)
    start = len(requests)

    # Act through the same dispatch context for both confirmations.
    handlers = app.test_matcher().matchers
    with app.provider.context(handlers):
        await asyncio.gather(*(bot.handle_event(event) for event in events))

    # Assert one confirmation clears the corrections and one finds a changed preview.
    replies = [body["content"] for path, body in requests[start:] if path.endswith("/messages")]
    assert sorted(replies) == sorted(["已清除本群 1 条 KPI 修正。", "本群的 KPI 修正已变化，请重新发送 清空KPI。"])
    async with sessions() as db:
        assert (await db.get(BattleProfile, room)).config == {"clan_battle_id": 42}


async def test_should_mention_the_group_member_when_recording_sl(registration, qq_transport):
    # Arrange
    send, _, _, _ = registration
    _, requests = qq_transport

    # Act
    await send("sl", who="sl-member", full_group=True)

    # Assert a passive reply to the original message, using the group member OpenID.
    [(path, reply)] = requests
    assert path == "/v2/groups/group-007/messages"
    assert (reply["msg_type"], reply["msg_id"], reply["msg_seq"]) == (2, "msg-0007", 1)
    assert reply["markdown"]["content"] == '<qqbot-at-user id="sl-member" /> SL已记录'


@pytest.mark.parametrize("provider", ["qq", "onebot"])
async def test_should_open_register_view_and_cancel_in_an_offline_group(registration, provider):
    from src.platform_identity import ProviderAlias
    from src.plugins.priconne.clanbattle import sql
    from sqlalchemy import select

    send, sessions, _, _ = registration
    async def command(text, **kwargs):
        replies = await send(text, provider=provider, **kwargs)
        assert len(replies) == 1, (text, replies)
        return replies[0]

    assert "42" in await command("开启本期登记", role="admin")
    assert "预约成功" in await command("预约 3 30 等我")
    assert "上树成功" in await command("挂树 2 树上")
    assert "申请成功" in await command("申请出刀 1 普通留言")
    assert "42" in await command("开启本期登记", role="owner")
    assert "图" in await command("预约表") if provider == "qq" else "[CQ:image" in await command("预约表")
    assert "SL已记录" in await command("sl")
    assert "已经SL" in await command("sl?")
    assert "最新会战状态" in await command("申请出刀 1 完整 100万")

    async with sessions.begin() as db:
        room = await db.scalar(select(ProviderAlias.subject).where(ProviderAlias.kind == "group"))
        user = await db.scalar(select(ProviderAlias.subject).where(ProviderAlias.kind == "user"))
        if provider == "qq":
            assert set((await db.scalars(select(ProviderAlias.provider))).all()) == {"qq"}
    assert await sql.SubscribeDao(room).get_subscriber(3) == [(user, 30, "等我")]
    assert [(u, t) for u, _, t in await sql.TreeDao(room).get_tree(2)] == [(user, "树上")]
    assert [(u, t) for u, _, t in await sql.ApplyDao(room).get_apply(1)] == [(user, "普通留言")]

    assert "取消成功" in await command("取消预约 3")
    assert "下树成功" in await command("下树")
    assert "取消成功" in await command("取消申请")
    assert await sql.SubscribeDao(room).get_subscriber(3) == []
    assert await sql.TreeDao(room).get_tree(2) == []
    assert await sql.ApplyDao(room).get_apply(1) == []


async def test_should_create_a_native_delivery_route_when_an_official_group_opens_registration(registration):
    from src.qq_identity import GroupBinding

    send, _, bot, _ = registration
    replies = await send("开启本期登记", role="admin", room="native-room")
    route = await GroupBinding.get_or_none(app_id=bot.self_id, group_openid="native-room")

    assert len(replies) == 1 and "已开启" in replies[0]
    assert route is not None and (route.delivery, route.legacy_group) == ("qq", None)


@pytest.mark.parametrize("provider", ["qq", "onebot"])
async def test_should_notify_an_implicit_reservation_when_the_next_lap_arrives(registration, monkeypatch, provider):
    import time
    from types import SimpleNamespace

    from sqlalchemy import select

    from src.platform_identity import ProviderAlias
    from src.plugins.priconne import clanbattle
    from src.plugins.priconne.clanbattle import reminders, sql

    # Arrange a live 42nd lap with a challengeable boss at low HP.
    send, sessions, _, _ = registration
    await send("开启本期登记", role="admin", provider=provider)
    async with sessions() as db:
        room = await db.scalar(select(ProviderAlias.subject).where(ProviderAlias.kind == "group"))
    period = await clanbattle.get_period()
    monitor = await clanbattle.monitor_group(room)
    now = int(time.time())
    bosses = [dict(order=i, lap_num=42, stage="D", current_hp=1, max_hp=200,
                   available=True, fighter_num=0) for i in range(1, 6)]
    snapshot = dict(time=now, clan_battle_id=period.id, bosses=bosses)
    monkeypatch.setattr(clanbattle, "run_group", {monitor: {"snapshot": snapshot}})
    monkeypatch.setattr(clanbattle, "clanbattle_info", {monitor: SimpleNamespace(loop_check=True, event=period)})

    async def poll(lap, hp):
        top = dict(clan_battle_id=period.id, lap_num=lap, damage_history=[],
                   boss_info=[dict(order_num=3, lap_num=lap, current_hp=hp)])
        return await reminders.observe(room, period, top, time.time_ns() // 1_000)

    # Act through the command and through the actual arrival observer.
    [reply] = await send("预约 3", provider=provider)
    current = await poll(42, 1)
    saved = await sql.SubscribeDao(room).get_subscriber(3)
    next_lap = await poll(43, 200)
    repeated = await poll(43, 200)

    # Assert that only the next occurrence consumes the reservation.
    assert current is None, "当前残血王提前触发了下一轮预约"
    assert "43周目3王" in reply and [item[1] for item in saved] == [43]
    assert (next_lap, repeated) == (room, None)
    assert await sql.SubscribeDao(room).get_subscriber(3) == []


async def test_should_ask_for_an_explicit_lap_when_registration_has_no_live_progress(registration):
    from sqlalchemy import select

    from src.platform_identity import ProviderAlias
    from src.plugins.priconne.clanbattle import sql

    # Arrange an opened registration window without a monitor.
    send, sessions, _, _ = registration
    await send("开启本期登记", role="admin")
    async with sessions() as db:
        room = await db.scalar(select(ProviderAlias.subject).where(ProviderAlias.kind == "group"))

    # Act
    [reply] = await send("预约 3")
    unknown_target = await sql.SubscribeDao(room).get_subscriber(3)
    [explicit_reply] = await send("预约 3 43")

    # Assert
    assert "请指定周目" in reply and unknown_target == []
    assert "预约成功" in explicit_reply
    assert [item[1] for item in await sql.SubscribeDao(room).get_subscriber(3)] == [43]


@pytest.mark.parametrize("provider", ["qq", "onebot"])
async def test_should_refuse_private_or_unauthorized_open_and_keep_period_unset(registration, provider):
    from sqlalchemy import select
    from src.plugins.priconne.clanbattle.ownership import BattleProfile

    send, sessions, _, _ = registration
    private = await send("开启本期登记", private=True, provider=provider)
    member = await send("开启本期登记", provider=provider)
    unopened = await send("预约 1", provider=provider)

    assert len(private) == 1 and "群" in private[0]
    assert len(member) == 1 and "管理员" in member[0]
    assert len(unopened) == 1 and "开启本期登记" in unopened[0]
    async with sessions.begin() as db:
        assert [p for p in await db.scalars(select(BattleProfile.config)) if p.get("clan_battle_id")] == []


def test_should_use_the_qq_connection_profile_when_the_first_group_message_arrives():
    from tests.nonebot.test_plugin_smoke import _run_clean_nonebot_script

    # A fresh process isolates the status plugin's event hooks from other matcher tests.
    _run_clean_nonebot_script("""
import asyncio
from datetime import datetime

import nonebot
from nonebot.adapters.qq import Adapter, Bot
from nonebot.adapters.qq.config import BotInfo
from nonebot.adapters.qq.models import User
from nonebot.drivers import Response
from nonebot.message import handle_event

from tests.fixtures.qq import qq_message

nonebot.init(driver="~fastapi+~httpx", ps_use_env_nick=False)
driver = nonebot.get_driver()
driver.register_adapter(Adapter)
assert nonebot.load_plugin("src.plugins.nonebot_plugin_picstatus")

from src.plugins.nonebot_plugin_picstatus import misc_statistics
from src.plugins.nonebot_plugin_picstatus.collectors.bot import get_bot_status

async def main():
    # Arrange
    adapter = nonebot.get_adapter(Adapter)
    bot = Bot(adapter, "profile-test", BotInfo(id="profile-test", secret="fixture", use_websocket=False))
    bot.self_info = User(id="bot-openid", username="握手昵称")
    requests = []
    # No gateway is opened in this test. Seed the usual connection counter.
    misc_statistics.recv_num[bot.self_id] = 0

    async def request(req):
        path = req.url.path
        if path == "/app/getAppAccessToken":
            return Response(200, content=b'{"access_token":"fixture","expires_in":7200}')
        requests.append(path)
        return Response(200, content=b'{"id":"bot-openid","username":"HTTP profile"}')

    adapter.request = request

    # Act
    await handle_event(bot, qq_message(True, "普通群消息"))
    status = await get_bot_status(bot, datetime.now().astimezone())

    # Assert
    assert (status.nick, requests) == ("握手昵称", []), (status.nick, requests)

asyncio.run(main())
""")


@pytest.mark.parametrize(("delivery", "expected"), [
    ("qq", ([], ["图片"], [1])),
    ("onebot", ([1], [], [])),
])
async def test_should_reply_with_one_status_image_from_the_selected_bot_when_both_receive_bare_status(
    registration, qq_transport, delivery, expected,
):
    from src.qq_identity import GroupBinding

    # Arrange
    send, _, official, _ = registration
    _, requests = qq_transport
    route = await GroupBinding.create(legacy_group="456", app_id=official.self_id,
                                      group_openid="group-007", delivery=delivery)
    try:
        # Act
        old_replies = await send("状态", provider="onebot")
        official_replies = await send("状态", full_group=True)
    finally:
        await route.delete()

    # Assert
    old_images = [len(Message(reply)["image"]) for reply in old_replies]
    uploads = [body["file_type"] for path, body in requests if path.endswith("/files")]
    assert (old_images, official_replies, uploads) == expected


async def test_should_check_permissions_only_for_matching_group_commands(registration):
    from nonebot import on_command, on_fullmatch, on_regex, on_startswith
    from nonebot.adapters import Event
    from nonebot.config import Config, Env
    from nonebot.drivers.fastapi import Driver
    from nonebot.matcher import Matcher
    from nonebot.permission import Permission

    from src.plugin_routing import register_feature
    from src.request_timing import install_loop_monitor

    # Arrange commands that share a priority and have observable permission checks.
    send, _, _, _ = registration
    checked = []

    async def allowed(event: Event):
        checked.append(event.get_plaintext().strip())
        return True

    permission = Permission(allowed)
    candidates = (
        on_command(("回归探针", "命令"), permission=permission, priority=1),
        on_fullmatch("回归探针完整词", permission=permission, priority=1),
        on_startswith("回归探针前缀", permission=permission, priority=1),
        on_regex(r"^回归探针正则\s+\d+$", permission=permission, priority=1),
    )
    for candidate in candidates:
        register_feature(candidate, "arena", native=True)

        @candidate.handle()
        async def acknowledge(matcher: Matcher):
            await matcher.finish("命中探针")

    driver = Driver(Env(), Config())
    install_loop_monitor(driver)
    server = driver.server_app
    valid = ["回归探针 命令", "回归探针完整词", "回归探针前缀 参数", "回归探针正则 10"]
    try:
        # Act through the QQ group dispatch path for the report and each matching syntax.
        async with server.router.lifespan_context(server):
            status = await send("状态", full_group=True, extra_matchers=candidates)
            report_checks = checked.copy()
            checked.clear()
            replies = [await send(text, full_group=True, extra_matchers=candidates) for text in valid]
    finally:
        for candidate in candidates:
            candidate.destroy()

    # Assert that the report bypasses unrelated permissions and valid commands still enter theirs.
    assert status == ["图片"]
    assert report_checks == []
    assert replies == [["命中探针"]] * len(valid)
    assert checked == valid


@pytest.mark.parametrize("upload", ["slow", "fast", "failed"])
async def test_should_report_only_slow_or_failed_status_replies(registration, monkeypatch, upload):
    from datetime import datetime, timezone

    from nonebot import on_message, require
    from nonebot.config import Config, Env
    from nonebot.drivers.fastapi import Driver
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.sql import Select

    import src.bootstrap
    from src.platform_identity import ProviderKey, resolve
    from src.plugin_adapters.storage import CloudSource
    from src.plugin_adapters.wordcloud import source_needs_recording
    from src.plugin_routing import register_feature
    from src.qq_identity import OfficialIdentity
    from src.qq_markdown import MarkdownQQAdapter
    from src.request_timing import install_loop_monitor

    # Arrange an established source so the priority-1 matcher reads it without writing a new one.
    send, sessions, official, _ = registration
    who = OfficialIdentity(official.self_id, "timing-test-member", "group-007")
    async with sessions.begin() as db:
        connection = await db.connection()
        await connection.run_sync(CloudSource.__table__.create, checkfirst=True)
        room = await resolve(db, ProviderKey.official(who, "group"))
        db.add(CloudSource(room=room, since=datetime.now(timezone.utc).replace(tzinfo=None),
                           provider="qq", bot=who.app, address=who.group))

    watch = on_message(rule=source_needs_recording, priority=1, block=False)
    register_feature(watch, "wordcloud", native=True, passive=True)
    wordcloud = require("nonebot_plugin_wordcloud")
    settings = (wordcloud.set_mask_cmd, wordcloud.remove_mask_cmd, wordcloud.schedule_cmd)
    for command in settings:
        register_feature(command, "wordcloud", native=True)
    scalar = AsyncSession.scalar

    async def delayed_source(db, statement, *args, **kwargs):
        if isinstance(statement, Select) and CloudSource.__table__ in statement.get_final_froms():
            await asyncio.sleep(0.08)
        return await scalar(db, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "scalar", delayed_source)
    driver = Driver(Env(), Config())
    install_loop_monitor(driver)
    server = driver.server_app
    request = official.adapter.request
    adapter = MarkdownQQAdapter(get_driver())

    async def upload_response(req):
        if req.url.path.endswith("/files"):
            if upload == "slow":
                await asyncio.sleep(3.05)
            elif upload == "failed":
                return Response(503, content=b'{"message":"unavailable"}')
        if req.url.path.endswith("/messages") and upload == "slow":
            await asyncio.sleep(0.15)
        return await request(req)

    monkeypatch.setattr(adapter, "request", upload_response)
    monkeypatch.setattr(official, "adapter", adapter)
    logs = []
    sink = logger.add(logs.append, format="{message}",
                      filter=lambda record: record["message"].startswith("[clanbattle timing]"))
    try:
        # Act through the same dispatch and lifecycle as the running bot.
        async with server.router.lifespan_context(server):
            replies = await send("状态", full_group=True, who=who.member, direct=True, extra_matchers=(watch, *settings))
    finally:
        watch.destroy()
        logger.remove(sink)

    # Assert
    assert replies == ([] if upload == "failed" else ["图片"])
    if upload == "fast":
        assert logs == []
        return
    assert len(logs) == 1
    fields = dict(field.split("=", 1) for field in logs[0].split()[2:])
    assert re.fullmatch(r"[0-9a-f]{12}", fields["trace"])
    assert fields["command"] == "状态"
    assert fields["protocol"] == "qq"
    assert "timing-test-member" not in logs[0] and "group-007" not in logs[0]
    stages = ("dispatch", "pre_matchers", "matchers", "before_handler", "identity", "history", "render",
              "render_queue", "render_work", "render_canvas", "render_encode",
              "send", "qq_prepare", "qq_bot_send", "qq_group_send", "qq_upload_call")
    assert all(float(fields[f"{stage}_ms"]) >= 0 for stage in stages)
    assert float(fields["qq_upload_call_ms"]) >= float(fields["qq_upload_ms"])
    assert float(fields["send_ms"]) >= float(fields["qq_bot_send_ms"]) >= float(fields["qq_group_send_ms"])
    assert float(fields["render_work_ms"]) >= float(fields["render_canvas_ms"]) + float(fields["render_encode_ms"]) - 0.2
    dispatch_parts = sum(float(fields[f"{stage}_ms"]) for stage in ("pre_matchers", "matchers", "before_handler"))
    assert dispatch_parts == pytest.approx(float(fields["dispatch_ms"]), abs=0.3)
    priority_total = sum(float(fields[f"priority_{level}_ms"]) for level in (1, 5))
    assert priority_total == pytest.approx(float(fields["matchers_ms"]), abs=0.2)
    assert float(fields["priority_1_ms"]) >= float(fields["priority_1_checks_ms"]) >= float(fields["wordcloud_source_ms"]) >= 80
    assert (fields["priority_1_checked"], fields["priority_1_skipped"]) == ("1", "3")
    name, duration, outcome = fields["priority_1_slowest"].rsplit(":", 2)
    assert name == "src.plugin_adapters.wordcloud.source_needs_recording"
    assert float(duration) >= 80 and outcome == "miss"
    assert float(fields["priority_5_ms"]) >= float(fields["priority_5_checks_ms"]) >= 0
    assert float(fields["binding_group_ms"]) >= 0 and float(fields["binding_member_ms"]) >= 0
    if upload == "failed":
        assert fields["result"] == "ActionFailed"
        assert "qq_upload_ms" in fields and "qq_submit_call_ms" not in fields
        assert "qq_submit_ms" not in fields
    else:
        assert fields["result"] == "ok"
        assert float(fields["qq_upload_ms"]) >= 3050
        assert float(fields["qq_submit_call_ms"]) >= float(fields["qq_submit_ms"]) >= 150
        assert float(fields["total_ms"]) >= 3200


@pytest.mark.parametrize(("official_first", "command", "title"), [
    (True, "状态", "会战状态"), (False, "状态", "会战状态"), (True, "boss状态", "BOSS状态"),
], ids=["qq-first", "onebot-first", "another-bare-command"])
async def test_should_show_legacy_rank_in_the_first_status_image_after_silent_binding(
    registration, app, binding_bots, monkeypatch, tmp_path, official_first, command, title,
):
    import asyncio
    import json
    import time
    from PIL import ImageDraw
    from nonebot.message import handle_event
    from src.plugin_routing import RoutedPermission
    from src.plugins.platform_adapter.identity import subjects_for_event

    # Arrange separate group identities; only the numeric group's saved report has this rank.
    b = binding_bots
    now = int(time.time())
    old, official = old_post(command, now), qq_post(b.qq, command, now)
    legacy = await subjects_for_event(b.old, old)
    native = await subjects_for_event(b.qq, official)
    assert legacy.group != native.group
    snapshot = {"time": now, "clan_battle_id": 42, "rank": 306}
    (tmp_path / "monitors.json").write_text(json.dumps({"456": {"snapshot": snapshot}}))
    drawn = []
    draw_text = ImageDraw.ImageDraw.text

    def record_text(draw, xy, text, *args, **kwargs):
        drawn.append(text)
        return draw_text(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record_text)
    handlers = {level: [m for m in group if isinstance(m.permission, RoutedPermission)
                        and m.permission.feature == "clanbattle"] for level, group in matchers.items()}
    first, second = (b.qq, official), (b.old, old)
    if not official_first:
        first, second = second, first

    # Act through both gateways for one utterance, including a slightly later peer delivery.
    with app.provider.context(handlers):
        first_event = asyncio.create_task(handle_event(*first))
        await asyncio.sleep(0.1)
        await asyncio.gather(first_event, handle_event(*second))

    # Assert the first and only image actually renders the legacy rank.
    replies = [data["msg_type"] for path, data in b.qq_sent if path.endswith("/messages")]
    assert (drawn.count("306名"), drawn.count(title), replies, b.old_sent) == (1, 1, [7], [])


@pytest.mark.parametrize(("text", "mentions"), [("今天状态不错", ()), ("状态", ("OTHER",))])
async def test_should_stay_silent_when_status_occurs_in_conversation_or_addresses_another_member(
    registration, qq_transport, text, mentions,
):
    # Arrange
    send, _, _, _ = registration
    _, requests = qq_transport

    # Act
    replies = await send(text, full_group=True, mentions=mentions)

    # Assert
    assert (replies, requests) == ([], [])


@pytest.mark.parametrize(("starts", "command", "expected"), [
    ({"/", ""}, "预约表", ["图片"]),
    ({"!"}, "!预约表", ["图片"]),
    ({"/"}, "状态", []),
    ({"!"}, "/预约表", []),
])
async def test_group_registration_uses_the_configured_command_start(registration, monkeypatch, starts, command, expected):
    # Arrange
    send, _, bot, _ = registration
    monkeypatch.setattr(bot.config, "command_start", starts)

    # Act
    replies = await send(command, full_group=True)

    # Assert
    assert replies == expected


async def test_should_require_an_explicit_command_on_unmentioned_full_group_messages(registration, qq_transport, app, monkeypatch):
    from src.plugin_routing import RoutedPermission
    from src.qq_official import QQGroupMessageEvent

    _, _, bot, _ = registration
    _, requests = qq_transport
    handlers = [m for group in matchers.values() for m in group if isinstance(m.permission, RoutedPermission)
                and m.permission.feature == "clanbattle"]
    monkeypatch.setattr(bot.config, "command_start", {"/"})
    base = qq_message(True, "开启本期登记").model_dump()
    base["author"]["member_role"] = "admin"
    for text in ("开启本期登记", "/开启本期登记"):
        async with app.test_matcher(handlers) as ctx:
            ctx.receive_event(bot, QQGroupMessageEvent.model_validate({**base, "content": text}))

    replies = [body["content"] for path, body in requests if path.endswith("/messages")]
    assert len(replies) == 1 and "42" in replies[0] and "已开启" in replies[0]


@pytest.mark.parametrize("condition,hint", [("future", "未开始"), ("ended", "已结束"), ("missing", "缺失")])
async def test_should_explain_unavailable_calendar_when_admin_opens(registration, condition, hint):
    from src.plugins.priconne.clanbattle.period import GAME_TZ

    send, _, _, schedule = registration
    with sqlite3.connect(schedule) as db:
        if condition == "missing":
            db.execute("DELETE FROM clan_battle_schedule")
        else:
            moment = datetime.now(GAME_TZ) + timedelta(days=10 if condition == "future" else -10)
            db.execute("UPDATE clan_battle_schedule SET start_time=?", (moment.strftime("%Y/%m/%d 05:00:00"),))

    replies = await send("开启本期登记", role="owner")

    assert len(replies) == 1 and hint in replies[0]


@pytest.mark.parametrize("provider", ["qq", "onebot"])
async def test_should_keep_reservations_when_clear_is_unauthorized_or_mentions_everyone(registration, provider):
    from src.platform_identity import ProviderAlias
    from src.plugins.priconne.clanbattle import sql
    from sqlalchemy import select

    send, sessions, _, _ = registration
    await send("开启本期登记", role="admin", provider=provider)
    await send("预约 1 0", provider=provider)

    refused = await send("清空预约 1", provider=provider)
    everyone = await send("清空预约 1", provider=provider, role="owner", mentions=["all"])

    assert len(refused) == 1 and "权限" in refused[0]
    assert len(everyone) == 1 and "全体" in everyone[0]
    async with sessions.begin() as db:
        group = await db.scalar(select(ProviderAlias.subject).filter_by(kind="group"))
        user = await db.scalar(select(ProviderAlias.subject).filter_by(kind="user"))
    assert await sql.SubscribeDao(group).get_subscriber(1) == [(user, 0, " ")]
    assert "清除成功" in (await send("清空预约 1", role="owner", provider=provider))[0]
    assert await sql.SubscribeDao(group).get_subscriber(1) == []


async def test_should_share_registrations_after_linking_and_only_cancel_in_this_group(registration):
    from src import platform_identity as ids
    from src.qq_identity import OfficialIdentity
    from src.plugins.priconne.clanbattle import sql

    send, sessions, official, _ = registration
    await send("开启本期登记", provider="onebot", role="admin")
    await send("预约 3 30 原群", provider="onebot")
    await send("开启本期登记", provider="onebot", room=457, role="admin")
    await send("预约 3 31 另一群", provider="onebot", room=457)
    who = OfficialIdentity(official.self_id, "member-A", "group-007")
    async with sessions.begin() as db:
        room = await ids.merge_verified(db, ids.ProviderKey.onebot("group", 456), ids.ProviderKey.official(who, "group"))
        user = await ids.merge_verified(db, ids.ProviderKey.onebot("user", 123), ids.ProviderKey.official(who, "user"))

    assert await sql.SubscribeDao(room).get_subscriber(3) == [(user, 30, "原群")]
    replies = await send("取消预约 3")

    assert len(replies) == 1 and "取消成功" in replies[0]
    assert await sql.SubscribeDao(456).get_subscriber(3) == []
    assert await sql.SubscribeDao(457).get_subscriber(3) == [(123, 31, "另一群")]


async def test_should_display_only_member_names_from_the_official_events_app_and_group(registration, monkeypatch):
    from types import SimpleNamespace
    from sqlalchemy import select
    from src import platform_identity as ids
    from src.qq_identity import OfficialIdentity
    from src.plugins.priconne.clanbattle import reports, sql

    send, sessions, official, _ = registration
    await send("开启本期登记", role="admin")
    await send("预约 2 30 本群")
    async with sessions.begin() as db:
        room = await db.scalar(select(ids.ProviderAlias.subject).filter_by(kind="group"))
        foreign = await ids.resolve(db, ids.ProviderKey.official(OfficialIdentity(official.self_id, "member-A", "other-room"), "user"))
    await sql.SubscribeDao(room).add_subscribe(foreign, 2, 30, "其他身份")
    observed, rendered = [], []
    async def lookup(self, *, group_openid, member_openid):
        observed.append((group_openid, member_openid))
        return SimpleNamespace(member_openid=member_openid, username="成员甲", bot=False)
    def render(title, metadata, cards, sections, note):
        rendered.extend(sections[0][2])
        return "登记表"
    monkeypatch.setattr(type(official), "get_group_member", lookup, raising=False)
    monkeypatch.setattr(reports, "_report_image", render)

    await send("预约表")

    assert observed == [("group-007", "member-A")]
    assert {row[3]: row[1] for row in rendered} == {"本群": "成员甲", "其他身份": "群成员"}


async def test_boss_status_reuses_the_monitor_members_profile_for_the_queue(registration, monkeypatch):
    import time
    from types import SimpleNamespace
    from PIL import ImageDraw
    from src import platform_identity as ids
    from src.plugins.priconne import clanbattle
    from src.plugins.priconne.clanbattle import sql
    from src.qq_identity import OfficialIdentity

    # Arrange a verified monitor who is also listed in the current applicant queue.
    send, sessions, official, _ = registration
    await send("开启本期登记", role="admin")
    who = OfficialIdentity(official.self_id, "member-A", "group-007")
    async with sessions.begin() as db:
        room = await ids.resolve(db, ids.ProviderKey.official(who, "group"))
        owner = await ids.resolve(db, ids.ProviderKey.official(who, "user"))
    period = await clanbattle.get_period()
    await sql.ApplyDao(room).add_apply(owner, 1, "报表核对", period=period)
    now = int(time.time())
    bosses = [dict(order=i, lap_num=30, stage="D", current_hp=100, max_hp=200,
                   available=True, fighter_num=0) for i in range(1, 6)]
    snapshot = dict(time=now, clan_battle_id=period.id, bosses=bosses, monitor_owner_uuid=owner,
                    monitor_name="保存的名称", record_sync_ok=True, records_synced_at=now)
    monkeypatch.setattr(clanbattle, "run_group", {room: {"snapshot": snapshot}})
    monkeypatch.setattr(clanbattle, "clanbattle_info", {room: SimpleNamespace(loop_check=True, event=period)})
    profiles, drawn = [], []

    async def lookup(self, *, group_openid, member_openid):
        profiles.append((group_openid, member_openid))
        return SimpleNamespace(member_openid=member_openid, username="群内监控人", bot=False)

    draw_text = ImageDraw.ImageDraw.text

    def record_text(draw, xy, text, *args, **kwargs):
        drawn.append(text)
        return draw_text(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(type(official), "get_group_member", lookup, raising=False)
    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record_text)

    # Act as another member so both entries would need a platform profile lookup.
    replies = await send("boss状态", full_group=True, who="second-viewer")

    # Assert the same current nickname appears in both sections and only one QQ lookup was needed.
    assert replies == ["图片"] and drawn.count("群内监控人") == 2
    assert profiles == [("group-007", "member-A")]


async def test_should_show_current_game_day_carryover_holders_in_the_status_footer(registration, monkeypatch):
    import time
    from types import SimpleNamespace

    from PIL import ImageDraw
    from sqlalchemy import select

    from src.platform_identity import ProviderAlias
    from src.plugins.priconne import clanbattle
    from src.plugins.priconne.clanbattle.carryover import game_day_start
    from src.plugins.priconne.clanbattle.ownership import BattleProfile
    from src.plugins.priconne.clanbattle.service import query_report
    from src.plugins.priconne.orm.models import Record
    from tests.unit.plugins.priconne.clanbattle.test_settlement import row

    # Arrange a confirmed 60s carry, a possible 90s carry, and a carry from before 05:00.
    send, sessions, official, _ = registration
    await send("开启本期登记", role="admin")
    period = await clanbattle.get_period()
    day = game_day_start(int(time.time()))
    now = max(int(time.time()), day + 10)
    monkeypatch.setattr(time, "time", lambda: now)
    records = [
        row(1, uid=1, raw=100, actual=100, used=50, moment=day + 1),
        row(2, uid=2, raw=100, actual=100, used=20, moment=day + 2),
        row(3, uid=2, raw=40, actual=40, killed=False, moment=day + 3),
        row(4, uid=3, raw=100, actual=100, used=50, moment=day - 1),
    ]
    async with sessions.begin() as db:
        room = await db.scalar(select(ProviderAlias.subject).where(ProviderAlias.kind == "group"))
        profile = await db.get(BattleProfile, room)
        profile.config = {**profile.config, "member_by_id": {"1": "持有人甲", "2": "持有人乙", "3": "昨日成员"},
                          "record_coverage": dict(event_id=period.id, start=period.start, through=now, complete=True)}
        for record in records:
            fields = {column.name: record.get(column.name, 0) for column in Record.__table__.columns
                      if column.name not in {"id", "group_id"}}
            db.add(Record(group_id=room, **fields))
    bosses = [dict(order=i, lap_num=42, stage="D", current_hp=100, max_hp=200,
                   available=True, fighter_num=0) for i in range(1, 6)]
    snapshot = dict(time=now, clan_battle_id=period.id, bosses=bosses, records_synced_at=now, record_sync_ok=True)
    monkeypatch.setattr(clanbattle, "run_group", {room: {"snapshot": snapshot}})
    monkeypatch.setattr(clanbattle, "clanbattle_info", {room: SimpleNamespace(loop_check=True, event=period)})
    drawn = []
    draw_text = ImageDraw.ImageDraw.text

    def record_text(draw, xy, text, *args, **kwargs):
        drawn.append(text)
        return draw_text(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record_text)

    # Act through the group image and the web status response.
    replies = await send("状态", full_group=True)
    web = await query_report(official, room, "status", now=now)
    snapshot["record_sync_ok"] = False
    stale_web = await query_report(official, room, "status", now=now)

    # Assert both footers show today's holders, with ambiguity and stale coverage visible.
    assert replies == ["图片"]
    for footer in ("\n".join(drawn[drawn.index("提示"):]), str(web["sections"][-1])):
        assert "持有人甲" in footer and "60s×1" in footer
        assert "持有人乙" in footer and "90s×0～1" in footer and "待确认" in footer
        assert "昨日成员" not in footer
    assert "补偿库存待核验" in str(stale_web["sections"][-1])


async def test_should_accept_official_damage_only_against_the_linked_groups_fresh_snapshot(registration, monkeypatch):
    import time
    from types import SimpleNamespace
    from src import platform_identity as ids
    from src.qq_identity import OfficialIdentity
    from src.plugins.priconne import clanbattle
    from src.plugins.priconne.clanbattle import reports, sql

    send, sessions, official, _ = registration
    await send("开启本期登记", provider="onebot", role="admin")
    who = OfficialIdentity(official.self_id, "member-A", "group-007")
    async with sessions.begin() as db:
        room = await ids.merge_verified(db, ids.ProviderKey.onebot("group", 456), ids.ProviderKey.official(who, "group"))
    bosses = [dict(order=i, lap_num=30, stage="D", current_hp=9000000, max_hp=10000000, available=True,
                   fighter_num=0) for i in range(1, 6)]
    now = int(time.time())
    snapshot = dict(time=now, clan_battle_id=42, bosses=bosses)
    monkeypatch.setattr(clanbattle, "run_group", {456: {"snapshot": snapshot}})
    monkeypatch.setattr(clanbattle, "clanbattle_info", {456: SimpleNamespace(loop_check=True)})

    fresh = await send("申请出刀 3 完整 100万")
    snapshot["time"] = now - 121
    stale = await send("申请出刀 3 完整 900万")

    assert len(fresh) == len(stale) == 1 and "申请成功" in fresh[0] and "最新会战状态" in stale[0]
    [(user, _, raw)] = await sql.ApplyDao(room).get_apply(3)
    assert reports.decode_declaration(raw) == {
        "event": 42, "lap": 30, "hp": 9000000, "kind": "full", "seconds": 90, "damage": 1000000, "note": ""}


@pytest_asyncio.fixture
async def delivery_route(seeded_song_db, qq_transport):
    from src.qq_identity import GroupBinding

    official, _ = qq_transport
    route = await GroupBinding.create(legacy_group="456", app_id=official.self_id, group_openid="group-007", delivery="qq")
    try:
        yield route
    finally:
        await route.delete()


@pytest.mark.parametrize("origin", ["command", "admin-mention", "recovery", "terminal"])
async def test_should_collect_from_the_official_group_and_cancel_from_onebot_after_switching(
    registration, delivery_route, monkeypatch, tmp_path, qq_transport, origin,
):
    import asyncio
    from src import platform_identity as ids
    from src.qq_identity import OfficialIdentity
    from src.plugins.priconne import clanbattle, login, monitor_accounts as accounts, storage

    send, sessions, official, _ = registration
    who = OfficialIdentity(official.self_id, "member-A", "group-007")
    async with sessions.begin() as db:
        room = await ids.merge_verified(db, ids.ProviderKey.onebot("group", 456), ids.ProviderKey.official(who, "group"))
        owner = await ids.merge_verified(db, ids.ProviderKey.onebot("user", 123), ids.ProviderKey.official(who, "user"))
    monkeypatch.setenv("PRICONNE_CREDENTIAL_KEY", "test-key")
    monkeypatch.setattr(storage, "ACCOUNT_DIR", tmp_path)
    await accounts.bind(owner, {"platform": 2, "channel": 1, "account": "fixture"}, "701", "fixture-token")
    bosses = [{"order_num": order, "lap_num": 1, "current_hp": 800, "max_hp": 1000} for order in range(1, 6)]
    logins = []
    from nonebot.drivers import Response
    from src.plugins.priconne.pcrclient import ApiException

    recorded = qq_transport[1]
    request = official.adapter.request
    async def qq_api(req):
        if req.url.path.endswith("/bot_state"):
            return Response(200, content=b'{"member_openid":"bot","joined_at":"2024-01-01T00:00:00Z","allow_proactive_msg":true,"recv_msg_setting":"all","member_role":"member"}')
        if "/members/" in req.url.path:
            return Response(400, content=b'{"code":11253}')
        return await request(req)
    monkeypatch.setattr(official.adapter, "request", qq_api)
    kicked = False

    class Game:
        uid, access_key = "701", "refreshed-token"

        async def login(self):
            logins.append(self.uid)

        async def callapi(self, path, params, **kwargs):
            if kicked and path == "/clan_battle/top":
                raise ApiException("会话已失效", 3)
            return {
                "/load/index": {"item_list": [], "user_info": {"user_name": "测试骑士"}},
                "/home/index": {"user_clan": {"clan_id": 17}},
                "/clan/info": {"clan": {"members": [{"name": "测试骑士", "viewer_id": 701}]}},
                "/clan_battle/top": {"clan_battle_id": 42, "lap_num": 1, "period_rank": 7,
                                     "boss_info": bosses, "damage_history": []},
                "/clan_battle/reload_detail_info": {"fighter_num": 0},
                "/clan_battle/battle_log_list": {"battle_list": [], "max_page": 1},
            }[path]

    monkeypatch.setattr(login, "pcrclient", lambda sdk: Game())

    try:
        if origin == "recovery":
            await accounts.configure(room, owner, 42, official.self_id)
            await clanbattle.resume_monitors(official)
        else:
            sender = {"role": "admin", "who": "moderator", "mentions": ["member-A"], "full_group": True} if origin == "admin-mention" else {}
            started = await send("出刀监控", **sender)
            assert started == ["正在登录本期监控账号。"]
        async with asyncio.timeout(12):
            while True:
                row = await accounts.monitor_for(room)
                if row and (row.snapshot.get("record_sync_ok") or not row.wanted):
                    break
                await asyncio.sleep(.05)
        if origin == "terminal":
            kicked = True
            async with asyncio.timeout(10):
                while (await accounts.monitor_for(room)).wanted:
                    await asyncio.sleep(.05)
            ended = await accounts.monitor_for(room)
        else:
            delivery_route.delivery = "onebot"
            await delivery_route.save(update_fields=["delivery"])
            stopped = await send("取消出刀监控", provider="onebot")
    finally:
        await clanbattle.stop_monitor_workers()

    notices = [body["content"] for path, body in recorded if path.endswith("/messages")
               and (body.get("content") or "").startswith("出刀监控已启动")]
    assert notices == ([] if origin == "recovery" else ["出刀监控已启动（监控账号：测试骑士）"])
    assert logins == ["701"]
    assert (row.snapshot["clan_battle_id"], row.snapshot["rank"], row.snapshot["monitor_name"]) == (42, 7, "测试骑士")
    assert [boss["order"] for boss in row.snapshot["bosses"]] == [1, 2, 3, 4, 5]
    if origin == "terminal":
        assert "会话已失效" in ended.reason
    else:
        assert stopped == ["本群出刀监控已取消。"]
    assert (await accounts.monitor_for(room)).wanted is False
    assert await accounts.claim(room, 42) is None


async def test_should_answer_only_on_the_selected_bot_for_a_linked_group(registration, delivery_route):
    send, _, _, _ = registration
    route = delivery_route

    assert await send("开启本期登记", role="admin", provider="onebot") == []
    assert "42" in (await send("开启本期登记", role="admin"))[0]
    route.delivery = "onebot"
    await route.save(update_fields=["delivery"])
    assert await send("开启本期登记", role="admin") == []
    assert "42" in (await send("开启本期登记", role="admin", provider="onebot"))[0]


@pytest.mark.parametrize("provider", ["qq", "onebot"])
async def test_should_enforce_roles_for_native_mentions_and_reject_ambiguous_targets(registration, monkeypatch, provider):
    from types import SimpleNamespace
    from src.platform_identity import ProviderAlias
    from src.plugins.priconne.clanbattle import sql
    from sqlalchemy import select

    send, sessions, official, _ = registration
    target = "other" if provider == "qq" else 222
    async def lookup(self, **kw):
        if provider == "qq":
            assert kw["group_openid"] == "group-007"
            return SimpleNamespace(member_openid=kw["member_openid"], bot=False)
        assert kw["group_id"] == 456
        return {"user_id": kw["user_id"], "group_id": 456}
    if provider == "qq":
        monkeypatch.setattr(type(official), "get_group_member", lookup, raising=False)
    else:
        monkeypatch.setattr(Bot, "get_group_member_info", lookup, raising=False)
    async def command(text, **kw):
        responses = await send(text, provider=provider, **kw)
        assert len(responses) == 1
        return responses[0]

    await command("开启本期登记", role="admin")
    assert "申请成功" in await command("申请出刀 2 帮忙登记", mentions=[target])
    assert "权限" in await command("取消申请", mentions=[target])
    assert "权限" in await command("申请出刀 2 完整 100万", mentions=[target])
    assert "一名" in await command("取消申请", role="admin", mentions=[target, target])
    assert "全体" in await command("取消申请", role="admin", mentions=["all"])
    async with sessions.begin() as db:
        room = await db.scalar(select(ProviderAlias.subject).where(ProviderAlias.kind == "group"))
        user = await db.scalar(select(ProviderAlias.subject).filter_by(kind="user", external=str(target)))
    assert [(u, t) for u, _, t in await sql.ApplyDao(room).get_apply(2)] == [(user, "帮忙登记")]
    assert "取消成功" in await command("取消申请", role="owner", mentions=[target])
    assert await sql.ApplyDao(room).get_apply(2) == []


async def test_should_deliver_the_battle_review_title_and_chart_in_one_official_reply(registration, qq_transport):
    # Arrange a current period in a group with no history yet.
    send, _, _, _ = registration
    _, requests = qq_transport

    # Act through the official group matcher and the report renderer.
    await send("刀伤分布")

    # Assert that the chart is delivered as an image alongside its title.
    replies = [body for path, body in requests if path.endswith("/messages")]
    assert [reply["msg_type"] for reply in replies] == [2]
    content = replies[0]["markdown"]["content"]
    assert "第42期会战复盘" in content and "qqbot-media://image/v1/" in content
    assert "[CQ:image" not in content


@pytest.mark.parametrize("change", ["current", "stop", "period"])
async def test_should_send_official_command_center_pages_for_the_current_monitor(registration, monkeypatch, change):
    import time
    from types import SimpleNamespace
    from src import platform_identity as ids
    from src.qq_identity import OfficialIdentity
    from src.plugins.priconne import clanbattle
    from src.plugins.priconne.clanbattle import ownership, sql

    send, sessions, bot, _ = registration
    await send("开启本期登记", provider="onebot", role="admin")
    who = OfficialIdentity(bot.self_id, "member-A", "group-007")
    async with sessions.begin() as db:
        group = await ids.merge_verified(db, ids.ProviderKey.onebot("group", 456), ids.ProviderKey.official(who, "group"))
        user = await ids.resolve(db, ids.ProviderKey.official(who, "user"))
        profile = await db.get(ownership.BattleProfile, group)
        profile.config = {**profile.config, "member_by_id": {"101": "剑士"}}
        await ownership.register_game_member(db, group, user, "101", 42)
    await sql.SubscribeDao(group).add_subscribe(user, 1, 0, "集合 [CQ:at,qq=all]")
    now = int(time.time())
    bosses = [dict(order=i, lap_num=30, stage="D", current_hp=900, max_hp=900, available=True,
                   fighter_num=0) for i in range(1, 6)]
    snapshot = dict(time=now, clan_battle_id=42, bosses=bosses, record_sync_ok=True, records_synced_at=now)
    monitor = SimpleNamespace(loop_check=True, event=SimpleNamespace(id=42))
    monkeypatch.setattr(clanbattle, "run_group", {456: {"snapshot": snapshot}})
    monkeypatch.setattr(clanbattle, "clanbattle_info", {456: monitor})
    async def lookup(self, *, group_openid, member_openid):
        assert (group_openid, member_openid) == ("group-007", "member-A")
        if change == "stop":
            monitor.loop_check = False
        elif change == "period":
            snapshot["clan_battle_id"] = 43
        return SimpleNamespace(member_openid=member_openid, bot=False, username=None)
    monkeypatch.setattr(type(bot), "get_group_member", lookup, raising=False)

    replies = await send("会战指挥台")

    (report,) = replies
    assert "qqbot-media://image/v1/" in report and "[CQ:image" not in report
    if change == "current":
        assert report.count("qqbot-media://image/v1/") == 3
        assert "剑士" in report and r"集合 \[CQ:at,qq=all\]" in report and user not in report
    else:
        assert "集合" not in report and "离线" in report
