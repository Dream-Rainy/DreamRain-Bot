import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import nonebot
import pytest_asyncio
from sqlalchemy import select

from tests.fixtures.qq import qq_message


@pytest_asyncio.fixture
async def records(uuid_storage, monkeypatch):
    # These are external plugins' actual tables. Keep both stores on the temporary engine.
    import src.bootstrap  # Configure the plugin packages as in bot.py.
    nonebot.require("nonebot_plugin_wordcloud")
    nonebot.require("nonebot_plugin_memes")
    import nonebot_plugin_orm
    from nonebot_plugin_chatrecorder import MessageRecord
    from nonebot_plugin_memes.recorder import MemeGenerationRecord
    from nonebot_plugin_uninfo.orm import BotModel, SceneModel, UserModel, SessionModel
    from src.plugin_adapters import storage

    tables = (BotModel, SceneModel, UserModel, SessionModel, MessageRecord, MemeGenerationRecord)
    async with uuid_storage.kw["bind"].begin() as connection:
        for table in (*storage.TABLES, *(model.__table__ for model in tables)):
            await connection.run_sync(table.create)
    monkeypatch.setattr(nonebot_plugin_orm, "get_session", uuid_storage)
    return uuid_storage


async def add_session(db, bot, adapter, room, user):
    from nonebot_plugin_uninfo.orm import BotModel, SceneModel, UserModel, SessionModel
    bot_row = await db.scalar(select(BotModel).filter_by(self_id=bot, adapter=adapter))
    if bot_row is None:
        bot_row = BotModel(self_id=bot, adapter=adapter, scope="QQAPI" if adapter == "QQ" else "QQClient")
        db.add(bot_row)
        await db.flush()
    scene = await db.scalar(select(SceneModel).filter_by(bot_persist_id=bot_row.id, scene_type=1, scene_id=room))
    if scene is None:
        scene = SceneModel(bot_persist_id=bot_row.id, scene_type=1, scene_id=room, scene_data={})
        db.add(scene)
    member = await db.scalar(select(UserModel).filter_by(bot_persist_id=bot_row.id, user_id=user))
    if member is None:
        member = UserModel(bot_persist_id=bot_row.id, user_id=user, user_data={})
        db.add(member)
    await db.flush()
    session = SessionModel(bot_persist_id=bot_row.id, scene_persist_id=scene.id, user_persist_id=member.id)
    db.add(session)
    await db.flush()
    return session.id


async def test_history_counts_the_selected_copy_and_excludes_other_rooms_and_apps(records):
    from nonebot_plugin_chatrecorder import MessageRecord
    from src.plugin_adapters import wordcloud
    from src.platform_identity import ProviderKey, merge_verified
    from src.qq_identity import OfficialIdentity

    start = datetime(2026, 9, 1, 12, tzinfo=timezone.utc)
    switch = start + timedelta(minutes=1)
    async with records() as db, db.begin():
        who = OfficialIdentity("app", "openid", "room")
        group = await merge_verified(db, ProviderKey.onebot("group", "76543"), ProviderKey.official(who, "group"))
        owner = await merge_verified(db, ProviderKey.onebot("user", "12345"), ProviderKey.official(who, "user"))
        one = await add_session(db,"10001","OneBot V11","76543","12345")
        qq = await add_session(db,"app","QQ","room","openid")
        other_app = await add_session(db,"else","QQ","room","openid")
        other_room = await add_session(db,"app","QQ","other","openid")
        neighbor = await add_session(db,"app","QQ","room","neighbor")
        for sid, instant, mid, text in [(one,start,"o1","昨天"),(qq,start,"q1","昨天"),(qq,switch,"q2","今天"),
                (one,switch,"o2","今天"),(other_app,switch,"a","另一个应用"),(other_room,switch,"r","另一个群"),
                (neighbor,switch,"n","别人的话")]:
            db.add(MessageRecord(session_persist_id=sid,time=instant.replace(tzinfo=None),type="message",
                                 message_id=mid,message=[],plain_text=text))
        await wordcloud.observe_source(db,group,"onebot","10001","76543",start)
        await wordcloud.observe_source(db,group,"qq","app","room",switch)

    texts = await wordcloud.messages(group, owner, start, switch + timedelta(minutes=1))

    assert texts == ["昨天", "今天"]


async def test_meme_statistics_include_canonical_and_legacy_uses_only_in_the_verified_room(records, qq_transport):
    from nonebot.matcher import current_bot, current_event
    from nonebot_plugin_memes.recorder import MemeGenerationRecord, SessionIdType
    from src.platform_identity import ProviderKey, merge_verified
    from src.qq_identity import OfficialIdentity
    from src.plugin_adapters import memes

    bot, _ = qq_transport
    event = qq_message(True, "/我的表情调用统计")
    who = OfficialIdentity.from_event(bot,event)
    async with records() as db, db.begin():
        for kind, number in (("group","76543"),("user","12345")):
            await merge_verified(db, ProviderKey.onebot(kind,number), ProviderKey.official(who,kind))
        good = await add_session(db,"10001","OneBot V11","76543","12345")
        other = await add_session(db,"10001","OneBot V11","33333","12345")
        for session, key in [(good,"petpet"),(other,"elsewhere")]:
            db.add(MemeGenerationRecord(session_persist_id=session,time=datetime(2026,1,1),meme_key=key))

    bot_token, event_token = current_bot.set(bot), current_event.set(event)
    try:
        await memes.record("petpet")
        result = await memes.history(None, SessionIdType.GROUP_USER, None, None, None)
    finally:
        current_event.reset(event_token)
        current_bot.reset(bot_token)

    assert [r.meme_key for r in result] == ["petpet", "petpet"]


async def test_concurrent_daily_pushes_get_one_receipt_and_honor_a_group_block(monkeypatch, records, seeded_song_db, qq_transport):
    import asyncio
    import json
    from nonebot.drivers import Response
    from src.qq_identity import GroupBinding, OfficialIdentity
    from src.plugins.permission_admin.store import set_rule
    from src.plugins.platform_adapter import delivery, identity, sender
    from src.plugin_adapters.push import push_once

    bot, _ = qq_transport
    await GroupBinding.create(app_id=bot.self_id, group_openid="sample", legacy_group="76543", delivery="qq")
    async with records.kw["bind"].begin() as connection:
        for table in delivery.TABLES:
            await connection.run_sync(lambda c, t=table: t.create(c, checkfirst=True))
    async with records.begin() as db:
        room = await identity.verified_group(db, who=OfficialIdentity(bot.self_id, "", "sample"))
    sent = []
    original = bot.adapter.request

    async def request(req):
        if req.url.path.endswith("/settings") or req.method == "GET":
            return Response(200, content=json.dumps(dict(member_openid="bot", joined_at="2026-01-01T00:00:00Z",
                allow_proactive_msg=True, recv_msg_setting="all", member_role="member")).encode())
        if req.url.path.endswith("/messages"):
            sent.append((req.url.path, req.json["content"]))
        return await original(req)
    monkeypatch.setattr(bot.adapter,"request",request)
    monkeypatch.setattr(sender,"get_bots",lambda: {bot.self_id:bot})

    await asyncio.gather(*(push_once(room, "wordcloud", "2026-09-01", "词云") for _ in range(2)))
    async with records.begin() as db:
        await set_rule(db, "blocked_groups", room, plugin="nonebot_plugin_wordcloud", enabled=True)
    await push_once(room, "wordcloud", "2026-09-02", "禁用后")

    assert sent == [("/v2/groups/sample/messages","词云")]
    async with records() as db:
        assert (await db.execute(select(delivery.DeliveryAttempt.state,delivery.DeliveryAttempt.message_id))).all() == [("sent","reply-1")]


async def test_meme_policy_written_in_one_provider_applies_to_verified_uuid_in_another(records, tmp_path):
    from nonebot_plugin_memes.manager import MemeManager
    from src.platform_identity import ProviderKey, resolve, merge_verified
    from src.qq_identity import OfficialIdentity
    from src.plugin_adapters.memes import scene_policy

    first = MemeManager(tmp_path / "empty.yml")
    second = MemeManager(tmp_path / "empty.yml")
    old = ProviderKey.onebot("group", "76543")
    new = ProviderKey.official(OfficialIdentity("app", "", "qq-room"), "group")
    async with records.begin() as db:
        uid = await resolve(db, old)
        source = await scene_policy(db, uid, "group", first.configured_scenes())
    await first.set_access(source, "petpet", False)
    async with records.begin() as db:
        uid = await merge_verified(db, old, new)
        target = await scene_policy(db, uid, "group", second.configured_scenes())

    assert second.check(target, "petpet") is False
    await second.set_access(target, "petpet", True)
    async with records.begin() as db:
        fresh = await scene_policy(db, uid, "group", first.configured_scenes())
    assert first.check(fresh, "petpet") is True


async def test_global_meme_count_is_scoped_to_the_active_bot(records, qq_transport):
    from nonebot.matcher import current_bot, current_event
    from nonebot_plugin_memes.recorder import MemeGenerationRecord, SessionIdType
    from src.plugin_adapters import memes

    bot, _ = qq_transport
    event = qq_message(True, "/全局表情调用统计")
    async with records.begin() as db:
        for app in (bot.self_id, "unrelated"):
            sid = await add_session(db, app, "QQ", "same-looking-room", "user")
            db.add(MemeGenerationRecord(session_persist_id=sid,time=datetime(2026,1,1),meme_key=app))
    bot_token, event_token = current_bot.set(bot), current_event.set(event)
    try:
        result = await memes.history(None, SessionIdType.GLOBAL, None, None, None)
    finally:
        current_event.reset(event_token)
        current_bot.reset(bot_token)

    assert [r.meme_key for r in result] == [bot.self_id]


def test_upgrade_installs_the_wordcloud_subscription_table_on_a_fresh_database(tmp_path):
    # Arrange a new process so a previously imported Schedule cannot affect plugin discovery.
    project = Path(__file__).resolve().parents[2]
    db = tmp_path / "entertainment.sqlite"
    env = dict(os.environ, PYTHONPATH=os.pathsep.join((str(project), os.environ.get("PYTHONPATH", ""))))
    run_upgrade = """
import sys
import nonebot
nonebot.init(_env_file=None, driver="~fastapi+~httpx", log_level="ERROR",
             sqlalchemy_database_url="sqlite+aiosqlite:///" + sys.argv[1], sqlalchemy_binds={})
import src.bootstrap
nonebot.require("nonebot_plugin_wordcloud")
from nonebot_plugin_orm.__main__ import main
main(args=["upgrade"], prog_name="orm")
"""

    # Act
    subprocess.run([sys.executable, "-c", run_upgrade, str(db)], cwd=tmp_path, env=env,
                   capture_output=True, text=True, check=True, timeout=60)

    # Assert the schema consumed by the upstream scheduler and the startup importer.
    with sqlite3.connect(db) as connection:
        columns = connection.execute("PRAGMA table_info(nonebot_plugin_wordcloud_schedule)").fetchall()
    assert [column[1] for column in columns] == ["id", "target", "time"]
