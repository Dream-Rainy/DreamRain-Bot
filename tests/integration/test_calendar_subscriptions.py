"""Exercise imported schedules, matcher settings and real delivery claims with stub QQ transports."""
import asyncio
from datetime import datetime
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Bot
from nonebot.drivers import Response
import pytest
import pytest_asyncio
from sqlalchemy import select

from tests.conftest import load_nonebot_plugin


@pytest_asyncio.fixture
async def calendars(calendar_storage, seeded_song_db, qq_transport, monkeypatch, tmp_path):
    from src import qq_identity as proof
    from src.plugins.platform_adapter.identity import verified_group
    load_nonebot_plugin("src.plugins.kanna_note", "kanna_note")
    import src.plugins.kanna_note as calendar
    from src.plugins.kanna_note import handle, subscriptions, util

    qq, _ = qq_transport
    old = Bot(Adapter(nonebot.get_driver()), "10000")
    route = await proof.GroupBinding.create(app_id=qq.self_id, group_openid="room", legacy_bot=old.self_id, delivery="qq")
    async with calendar_storage.begin() as db:
        room = await verified_group(db, who=proof.OfficialIdentity(qq.self_id, "", "room"))
    route.legacy_group = "123"
    await route.save()
    path = tmp_path / "schedule_push.json"
    monkeypatch.setattr(util, "DATA_PATH", path)
    cfg = dict(server_list=["cn"], hour=18, minute=42, expire_remind=True)
    path.write_text(json.dumps({"123": cfg}))
    env = SimpleNamespace(api=calendar, cfg=cfg, path=path, room=room, route=route, store=subscriptions,
                          sessions=calendar_storage, posted=[], uploaded=[], old=[], outcome=200,
                          on_check=None, allowed=True, handle=handle, qq=qq)
    env.now = int(datetime(2026, 11, 26, 18, 42, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp())
    monkeypatch.setattr(time, "time", lambda: env.now)
    for bot in (old, qq):
        monkeypatch.setitem(nonebot.get_bots(), bot.self_id, bot)

    async def transport(req):
        if req.url.path.endswith("getAppAccessToken"):
            return Response(200, content=b'{"access_token":"fixture","expires_in":7200}')
        if req.url.path.endswith("bot_state"):
            if env.on_check:
                await env.on_check()
            state = dict(member_openid="bot", joined_at="2026-01-01T00:00:00Z", allow_proactive_msg=env.allowed,
                         recv_msg_setting="all", member_role="member")
            return Response(200, content=json.dumps(state).encode())
        if req.url.path.endswith("/files"):
            env.uploaded.append(req.json["file_data"])
            return Response(200, content=b'{"file_info":"image-ref"}')
        assert req.url.path == "/v2/groups/room/messages"
        env.posted.append(req.json)
        if env.outcome == "lost":
            raise TimeoutError("reply lost")
        if env.outcome == "cancel":
            raise asyncio.CancelledError
        return Response(env.outcome, content=b'{"id":"ack"}' if env.outcome == 200 else b'{"code":1,"message":"limited"}')

    async def legacy_send(self, *, group_id, message):
        env.old.append((str(group_id), message))
        return {"message_id": 29}

    async def render(*, type_):
        return "[CQ:image,file=base64://cG5n]"

    monkeypatch.setattr(Bot, "send_group_msg", legacy_send, raising=False)
    monkeypatch.setattr(qq.adapter, "request", transport)
    monkeypatch.setattr(handle, "get_schedule", render)
    return env


@pytest.mark.parametrize("reverse", [False, True])
async def test_should_restore_native_winner_and_report_missing_keys_without_overwriting_admin_changes(calendars, reverse):
    c = calendars
    native = {**c.cfg, "server_list": ["tw", "jp"], "hour": 7}
    entries = [("123", c.cfg), (c.route.storage_key, native), ("g:99999", c.cfg)]
    raw = json.dumps(dict(reversed(entries) if reverse else entries))
    c.path.write_text(raw)

    report = await c.store.import_legacy()
    assert report.unresolved == ["g:99999"] and report.shadowed == ["123"]
    assert await c.store.settings(c.room) == native
    await c.store.configure(c.room, server="cn", hour=9, minute=3)
    await c.api.startup()

    assert await c.store.settings(c.room) == {**native, "server_list": ["tw", "jp", "cn"], "hour": 9, "minute": 3}
    assert c.path.read_text() == raw


async def test_should_retire_old_group_jobs_on_cutover(calendars):
    from nonebot_plugin_apscheduler import scheduler
    c = calendars
    old = ["pcr_wiki_schedule_123", f"pcr_wiki_schedule_{c.route.storage_key}"]
    keys = [*old, "wiki_database_maintenance"]
    for key in keys:
        scheduler.add_job(time.time, "interval", days=1, id=key, replace_existing=True)

    try:
        await c.api.startup()
        remaining = [key for key in keys if scheduler.get_job(key)]
    finally:
        for key in keys:
            if scheduler.get_job(key):
                scheduler.remove_job(key)

    assert remaining == ["wiki_database_maintenance"]


async def test_should_finish_import_after_the_proof_store_becomes_available(calendars, monkeypatch):
    from src import qq_identity as proof
    c = calendars
    c.path.write_text(json.dumps({"123": c.cfg, c.route.storage_key: {**c.cfg, "hour": 7}}))
    with monkeypatch.context() as patch:
        patch.setattr(proof, "store_ready", lambda: False)
        await c.api.startup()

    await c.api.resume_legacy_import(c.qq)

    assert await c.store.settings(c.room) == {**c.cfg, "hour": 7}


async def test_should_accept_legacy_and_slash_commands_and_restrict_edits_to_group_admins(calendars, app, monkeypatch):
    from tests.nonebot.test_arcade_queries import _group_event
    c = calendars
    await c.api.startup()
    c.route.delivery = "onebot"
    await c.route.save()
    bot = Bot(Adapter(nonebot.get_driver()), "10000")
    replies = []
    async def reply(self, event, message, **kwargs):
        replies.append(str(message))
    monkeypatch.setattr(Bot, "send", reply)
    plugin = nonebot.get_plugin("kanna_note")
    commands = [("日程提醒设置 关闭", "member"), ("/台日程提醒设置 9:03", "admin"), ("日程提醒到期提醒 关闭", "owner")]
    for text, role in commands:
        event = _group_event(text, 401)
        event.self_id, event.group_id, event.sender.role = 10000, 123, role
        async with app.test_matcher(list(plugin.matcher)) as ctx:
            ctx.receive_event(bot, event)

    assert replies == ["权限不足", "日程推送时间已设置为: 9:03", "活动结束提醒已关闭"]
    assert await c.store.settings(c.room) == dict(server_list=["cn", "tw"], hour=9, minute=3, expire_remind=False)


@pytest.mark.parametrize("protocol", ["qq", "onebot"])
async def test_should_post_one_daily_image_per_server_on_the_selected_bot(calendars, protocol):
    c = calendars
    await c.api.startup()
    c.route.delivery = protocol
    await c.route.save()

    await asyncio.gather(c.api.daily_tick(), c.api.daily_tick())
    c.route.delivery = "onebot" if protocol == "qq" else "qq"
    await c.route.save()
    await c.api.daily_tick()

    if protocol == "qq":
        assert c.uploaded == ["cG5n"] and len(c.posted) == 1 and c.old == []
        assert c.posted[0]["media"]["file_info"] == "image-ref"
    else:
        assert len(c.old) == 1 and c.posted == []
        assert (c.old[0][0], c.old[0][1]["image"][0].data["file"]) == ("123", "base64://cG5n")


@pytest.mark.parametrize("cause", ["permission", "disabled", "proactive", "offline", "switch"])
async def test_should_check_current_settings_and_destination_before_posting(calendars, cause, monkeypatch):
    from src.plugins.permission_admin import store
    c = calendars
    await c.api.startup()

    async def change():
        if cause == "permission":
            async with c.sessions.begin() as db:
                await store.set_rule(db, "blocked_groups", c.room, plugin="kanna_note", enabled=True)
        elif cause == "disabled":
            await c.store.configure(c.room, enabled=False)
        elif cause == "switch":
            c.route.delivery = "onebot"
            await c.route.save()
    c.on_check = change
    c.allowed = cause != "proactive"
    if cause == "offline":
        monkeypatch.delitem(nonebot.get_bots(), c.qq.self_id)

    await c.api.daily_tick()
    assert c.old == c.posted == []
    if cause == "switch":
        await c.api.deliver_pending()
        assert len(c.old) == 1 and c.old[0][0] == "123"


@pytest.mark.parametrize(("outcome", "states"), [(429, ["retry", "sent"]), ("lost", ["uncertain"]), ("cancel", ["uncertain"])])
async def test_should_recover_only_known_rejections_and_record_actual_receipts(calendars, outcome, states):
    from src.plugins.platform_adapter.delivery import DeliveryAttempt
    c = calendars
    await c.api.startup()
    c.outcome = outcome
    if outcome == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await c.api.daily_tick()
    else:
        await c.api.daily_tick()
    c.outcome = 200
    c.now += 35
    await c.api.deliver_pending()
    async with c.sessions() as db:
        receipts = (await db.scalars(select(DeliveryAttempt).order_by(DeliveryAttempt.id))).all()

    assert len(c.posted) == len(states) and c.old == []
    assert [(r.state, r.sender, r.message_id) for r in receipts] == [
        (s, "qq:test-app", "ack" if s == "sent" else None) for s in states]


@pytest.fixture
def wiki_feed(calendars, monkeypatch):
    wiki = AsyncMock()
    for method in ("get_all_events", "get_abyss_event", "get_free_gacha_event", "get_gacha_history", "get_drop_event",
                   "get_mission_event", "get_login_event", "get_fortune_event", "get_tower_event", "get_sp_dungeon_event",
                   "get_fault_event", "get_all_clan_battle_data", "get_dome_event"):
        getattr(wiki, method).return_value = []
    monkeypatch.setattr(calendars.handle, "get_db_by_type", lambda server: wiki)
    return wiki


async def test_should_distinguish_the_same_event_number_in_different_wiki_sources(calendars, wiki_feed, tmp_path):
    import sqlite3
    from src.plugins.kanna_note.database import PCRDatabase
    c = calendars
    await c.api.startup()
    path = tmp_path / "wiki.sqlite"
    with sqlite3.connect(path) as wiki:
        wiki.executescript("""
            CREATE TABLE hatsune_schedule(event_id INT, original_event_id INT, start_time TEXT, end_time TEXT);
            CREATE TABLE shiori_event_list(event_id INT, original_event_id INT, start_time TEXT, end_time TEXT);
            CREATE TABLE seven_schedule(event_id INT, start_time TEXT, end_time TEXT);
            CREATE TABLE event_story_detail(story_group_id INT, reward_id_2 INT);
            CREATE TABLE event_story_data(story_group_id INT, title TEXT);
            CREATE TABLE seven_event_setting(event_id INT, title TEXT);
            INSERT INTO hatsune_schedule VALUES (11, 11,'2026/11/26 08:00','2026/11/26 19:00');
            INSERT INTO seven_schedule VALUES (11,'2026/11/26 08:00','2026/11/26 19:00');
            INSERT INTO seven_event_setting VALUES (11,'同名');
        """)
    database = PCRDatabase(path)
    wiki_feed.get_all_events.side_effect = database.get_all_events
    try:
        await c.api.check_expiring_events()
        await c.api.check_expiring_events()
    finally:
        await database.engine.dispose()

    assert [post["content"].count("同名") for post in c.posted] == [2]


async def test_should_bundle_distinct_expiries_across_servers_and_only_post_new_source_ids(calendars, wiki_feed):
    from src.plugins.kanna_note.model import EventData
    c = calendars
    await c.api.startup()
    await c.store.configure(c.room, server="tw", hour=18, minute=42)
    rows = [EventData(i, 0, 0, "2026/11/26 08:00:00", "2026/11/26 19:00:00", "同名", None) for i in (11, 12)]
    wiki_feed.get_all_events.side_effect = lambda: rows.copy()

    await asyncio.gather(c.api.check_expiring_events(), c.api.check_expiring_events())
    rows.append(EventData(13, 0, 0, rows[0].start_time, rows[0].end_time, "新增", None))
    await c.api.check_expiring_events()
    c.now += 3600
    await c.api.check_expiring_events()

    assert [message["content"].count("同名") for message in c.posted] == [4, 0]
    assert [message["content"].count("新增") for message in c.posted] == [0, 2]
    assert c.old == []


async def test_should_send_due_expiry_to_the_surviving_group_when_verified_during_wiki_read(calendars, monkeypatch):
    from src.plugins.platform_adapter.identity import verified_group
    c = calendars
    c.path.write_text(json.dumps({"456": c.cfg}))
    await c.api.startup()

    async def wiki(*, type_):
        c.route.legacy_group = "456"
        await c.route.save()
        async with c.sessions.begin() as db:
            await verified_group(db, number="456")
        return [c.handle.ExpiringEvent("tower/19", "露娜塔", "19:00", c.now + 1080)]
    monkeypatch.setattr(c.handle, "get_expiring_events", wiki)

    await c.api.check_expiring_events()

    assert [post["content"].count("露娜塔") for post in c.posted] == [1]
    assert c.old == []


async def test_should_drop_a_missed_daily_push_but_honor_an_admin_reschedule(calendars):
    c = calendars
    await c.api.startup()
    c.outcome = 429
    await c.api.daily_tick()
    c.now += 61
    c.outcome = 200

    await c.api.deliver_pending()
    assert len(c.posted) == 1
    await c.store.configure(c.room, server="cn", hour=18, minute=43)
    await c.api.daily_tick()
    assert len(c.posted) == 2


async def test_should_keep_ambiguous_receipt_after_late_group_merge(calendars):
    from src import platform_identity as ids, qq_identity as proof
    c = calendars
    c.route.legacy_group = None
    await c.route.save()
    # Two still-unlinked groups independently enable today's daily post.
    c.path.write_text(json.dumps({"456": c.cfg, c.route.storage_key: c.cfg}))
    await c.api.startup()
    c.outcome = "lost"
    await c.api.daily_tick()
    async with c.sessions.begin() as db:
        await ids.merge_verified(db, ids.ProviderKey.onebot("group", 456),
                                 ids.ProviderKey.official(proof.OfficialIdentity(c.qq.self_id, "", "room"), "group"))
    c.outcome = 200
    await c.api.daily_tick()

    assert len(c.posted) == 1
    assert [target for target, _ in c.old] == ["456"]
