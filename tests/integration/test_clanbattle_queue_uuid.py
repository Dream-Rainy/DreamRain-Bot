"""Migration and public DAO behavior for active clan battle registrations."""
import asyncio
from importlib import import_module
from uuid import uuid4

import pytest
import pytest_asyncio
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

PREVIOUS = ("e828532300c4_init_priconne_orm", "c5e8b2d4a901_add_priconne_settlement",
            "d7b3e26c2410_bot_subjects", "f2a7c840bd13_permission_rules")
REVISION = "a64c9f20e7d1_battle_queue_subjects"
NAMES = ("sl", "subscribe", "tree", "apply")


def migrate(db, revisions, method="upgrade"):
    with Operations.context(MigrationContext.configure(db)):
        for revision in revisions:
            module = import_module(f"src.plugins.priconne.migrations.{revision}")
            getattr(module, method)()


def test_should_backfill_existing_and_new_numbers_without_changing_queue_payloads(app):
    engine = sa.create_engine("sqlite://")
    old, group = str(uuid4()), str(uuid4())
    try:
        with engine.begin() as db:
            migrate(db, PREVIOUS)
            db.execute(sa.text("INSERT INTO bot_subject(id,kind,redirect) VALUES (:g,'group',NULL),(:old,'group',:g)"),
                       {"g": group, "old": old})
            db.execute(sa.text("INSERT INTO bot_provider_alias VALUES ('group','onebot','','123',:old)"), {"old": old})
            for name in NAMES:
                tail = "last_sl" if name == "sl" else ("boss,lap,text" if name == "subscribe" else "boss,time,text")
                values = "100" if name == "sl" else "3,30,'原留言'"
                db.execute(sa.text(f"INSERT INTO priconne_{name}(id,group_id,uid,{tail}) VALUES (41,123,123,{values})"))
            db.execute(sa.text("INSERT INTO priconne_sl VALUES(42,123,123,200)"))
            db.execute(sa.text("INSERT INTO priconne_subscribe VALUES(42,123,123,3,31,'原留言'),(43,123,123,3,30,'原留言')"))

            migrate(db, (REVISION,))

            user = db.scalar(sa.text("SELECT subject FROM bot_provider_alias WHERE kind='user' AND external='123'"))
            assert user and user != group
            for name in NAMES:
                table = f"priconne_{name}"
                cols = {c["name"] for c in sa.inspect(db).get_columns(table)}
                assert {"group_uuid", "user_uuid"} <= cols and not {"group_id", "uid"} & cols
                assert {tuple(fk["constrained_columns"]) for fk in sa.inspect(db).get_foreign_keys(table)
                        if fk["referred_table"] == "bot_subject"} == {("group_uuid",), ("user_uuid",)}
                assert db.execute(sa.text(f"SELECT group_uuid,user_uuid FROM {table} WHERE id=41")).one() == (group, user)
            assert db.execute(sa.text("SELECT id,last_sl FROM priconne_sl")).all() == [(41, 200)]
            assert db.execute(sa.text("SELECT id,lap,text FROM priconne_subscribe ORDER BY id")).all() == [
                (41, 30, "原留言"), (42, 31, "原留言")]
            for name in ("tree", "apply"):
                assert db.execute(sa.text(f"SELECT id,boss,time,text FROM priconne_{name}")).one() == (41,3,30,"原留言")
            db.execute(sa.text("INSERT INTO priconne_tree(group_uuid,user_uuid,boss,time,text) VALUES (:g,:u,2,90,'新')"),
                       {"g": group, "u": user})
            assert db.scalar(sa.text("SELECT MAX(id) FROM priconne_tree")) > 41
            migrate(db, (REVISION,), "downgrade")
            assert db.execute(sa.text("SELECT group_id,uid,lap FROM priconne_subscribe ORDER BY id")).all() == [
                (123,123,30), (123,123,31)]
    finally:
        engine.dispose()


def test_should_keep_uuid_schema_and_rows_if_downgrade_cannot_restore_a_number(app):
    engine = sa.create_engine("sqlite://")
    try:
        with engine.begin() as db:
            migrate(db, (*PREVIOUS, REVISION))
            room, member = str(uuid4()), str(uuid4())
            db.execute(sa.text("INSERT INTO bot_subject(id,kind) VALUES (:g,'group'),(:u,'user')"),
                       {"g": room, "u": member})
            db.execute(sa.text("INSERT INTO priconne_tree(group_uuid,user_uuid,boss,time,text) "
                               "VALUES (:g,:u,1,30,'挂树')"), {"g": room, "u": member})

        with pytest.raises(RuntimeError, match="降级|备份"), engine.begin() as db:
            migrate(db, (REVISION,), "downgrade")

        with engine.connect() as db:
            assert db.execute(sa.text("SELECT group_uuid,user_uuid,text FROM priconne_tree")).one() == (room, member, "挂树")
            for name in NAMES:
                assert "group_id" not in {c["name"] for c in sa.inspect(db).get_columns(f"priconne_{name}")}
    finally:
        engine.dispose()


@pytest_asyncio.fixture
async def queues(app, tmp_path, monkeypatch):
    from src import platform_identity as identity
    from src.plugins.permission_admin import store
    from src.plugins.priconne import storage
    from src.plugins.priconne.clanbattle import ownership, sql

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/queues.sqlite")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(sql, "get_session", sessions)
    monkeypatch.setattr(storage, "CLANBATTLE_DATA_DIR", tmp_path)
    try:
        async with engine.begin() as db:
            tables = (*identity.TABLES, *ownership.TABLES, sql.Record.__table__, *store.TABLES,
                      *(model.__table__ for model in (sql.SL, sql.Subscribe, sql.Tree, sql.Apply)))
            for table in dict.fromkeys(tables):
                await db.run_sync(table.create)
        yield identity, sql, sessions
    finally:
        await engine.dispose()


async def owners(identity, sessions):
    pairs = {}
    async with sessions.begin() as db:
        for kind in ("group", "user"):
            old = identity.ProviderKey.onebot(kind, 123)
            new = identity.ProviderKey(kind, "example", "bot-A", "opaque")
            pairs[kind] = (old, new, await identity.resolve(db, old), await identity.resolve(db, new))
    return pairs


@pytest.mark.parametrize("first", ["group", "user"])
async def test_should_keep_distinct_registrations_and_update_only_one_lap_after_linking(queues, first):
    ids, sql, sessions = queues
    pairs = await owners(ids, sessions)
    _, _, old_group, group = pairs["group"]
    _, _, old_user, user = pairs["user"]
    await sql.SubscribeDao(old_group).add_subscribe(old_user, 3, 30, "旧")
    await sql.SubscribeDao(group).add_subscribe(user, 3, 31, "新")
    await sql.TreeDao(old_group).add_tree(old_user, 3, "旧树")
    await sql.TreeDao(group).add_tree(user, 3, "新树")
    await sql.ApplyDao(old_group).add_apply(old_user, 3, "完整")
    await sql.ApplyDao(group).add_apply(user, 3, "补偿")
    await sql.SLDao(old_group).add_sl(old_user)
    await sql.SLDao(group).add_sl(user)

    for kind in (first, "user" if first == "group" else "group", first):
        async with sessions.begin() as db:
            await ids.merge_verified(db, *pairs[kind][:2])

    assert sorted(await sql.SubscribeDao(old_group).get_subscriber(3)) == [(user,30,"旧"),(user,31,"新")]
    assert await sql.SLDao(group).add_sl(old_user) == 1
    with pytest.raises(ValueError, match="取消|清理"):
        await sql.SubscribeDao(group).add_subscribe(user, 3, 32, "歧义")
    await sql.SubscribeDao(group).add_subscribe(old_user, 3, 31, "改留言")
    assert sorted(await sql.SubscribeDao(123).get_subscriber(3)) == [(123,30,"旧"),(123,31,"改留言")]
    with pytest.raises(ValueError, match="下树|清理"):
        await sql.TreeDao(group).add_tree(old_user, 3, "禁止覆盖")
    with pytest.raises(ValueError, match="取消|清理"):
        await sql.ApplyDao(group).add_apply(old_user, 3, "禁止覆盖")
    assert sorted((who, msg) for who, _, msg in await sql.TreeDao(group).get_tree(3)) == [(user,"新树"),(user,"旧树")]
    assert sorted((who, msg) for who, _, msg in await sql.ApplyDao(group).get_apply(3)) == [(user,"完整"),(user,"补偿")]
    await sql.ApplyDao(old_group).delete_apply(old_user)
    assert await sql.ApplyDao(group).get_apply(3) == []


async def test_should_deduplicate_identical_entries_and_serialize_late_writes(queues):
    ids, sql, sessions = queues
    pairs = await owners(ids, sessions)
    _, _, old_group, group = pairs["group"]
    _, _, old_user, user = pairs["user"]
    await sql.SubscribeDao(old_group).add_subscribe(old_user, 2, 0, "同一预约")
    await sql.SubscribeDao(group).add_subscribe(user, 2, 0, "同一预约")
    async with sessions.begin() as db:
        await ids.merge_verified(db, *pairs["group"][:2])

    async def link():
        async with sessions.begin() as db:
            await ids.merge_verified(db, *pairs["user"][:2])
    await asyncio.gather(link(), sql.SubscribeDao(old_group).add_subscribe(old_user, 4, 2, "迟到"))
    assert sorted(await asyncio.gather(sql.SLDao(old_group).add_sl(old_user), sql.SLDao(group).add_sl(user))) == [0,1]
    assert await sql.SubscribeDao(group).get_subscriber(2) == [(user,0,"同一预约")]
    assert await sql.SubscribeDao(group).get_subscriber(4) == [(user,2,"迟到")]
    async with sessions.begin() as db:
        assert await db.scalar(sa.select(sa.func.count()).select_from(sql.Subscribe)) == 2


async def test_should_keep_an_unbound_legacy_queue_when_a_monitor_first_assigns_a_period(queues, monkeypatch, tmp_path):
    from src.plugins.priconne.clanbattle import model
    from src.plugins.priconne.clanbattle.period import BattlePeriod

    _, sql, _ = queues
    period = BattlePeriod(42, 1000, 2000)
    async def schedule(**kwargs):
        return period
    monkeypatch.setattr(model, "get_period", schedule)
    monkeypatch.setattr(model, "clan_path", str(tmp_path))
    await sql.SubscribeDao(123).add_subscribe(456, 1, 0, "期次待核对")

    with pytest.raises(ValueError, match="期次|核对"):
        await model.ClanBattle(123).bind_period(period.id)

    assert await sql.SubscribeDao(123).get_subscriber(1) == [(456,0,"期次待核对")]


async def test_should_preserve_current_entries_across_monitor_restart_and_reject_late_period_writes(queues, monkeypatch):
    from src.plugins.priconne.clanbattle import model, ownership
    from src.plugins.priconne.clanbattle.period import BattlePeriod
    import time

    _, sql, sessions = queues
    now = int(time.time())
    older = BattlePeriod(41, now - 4000, now - 2000)
    current = BattlePeriod(42, now - 1000, now + 2000)
    async def schedule(*, event_id):
        return {41: older, 42: current}[event_id]
    monkeypatch.setattr(model, "get_period", schedule)
    await model.ClanBattle(123).bind_period(older.id)
    await sql.SubscribeDao(123).add_subscribe(456, 2, 1, "上期")
    await sql.SLDao(123).add_sl(456)

    await asyncio.gather(*(sql.bind_registration_period(123, current, manual=True) for _ in range(2)))
    await sql.SubscribeDao(123).add_subscribe(456, 2, 9, "本期", period=current)
    await model.ClanBattle(123).bind_period(current.id)
    with pytest.raises(ValueError, match="期次|旧期"):
        await model.ClanBattle(123).bind_period(older.id)
    with pytest.raises(ValueError, match="期次|活动"):
        await sql.TreeDao(123).add_tree(456, 1, "迟到", period=older)

    assert await sql.SubscribeDao(123).get_subscriber(2) == [(456, 9, "本期")]
    assert await sql.TreeDao(123).get_tree(1) == []
    assert await sql.SLDao(123).check_sl(456) == 1
    async with sessions.begin() as db:
        group = await ownership.queue_owner(db, "group", 123)
        assert await ownership.group_config(db, group) == {
            "clan_battle_id": 42, "battle_start": current.start, "battle_end": current.end - 1}


async def test_should_complete_a_legacy_period_without_erasing_its_queue(queues):
    import time
    from src.plugins.priconne.clanbattle import ownership
    from src.plugins.priconne.clanbattle.period import BattlePeriod

    _, sql, sessions = queues
    start = int(time.time()) - 100
    period = BattlePeriod(42, start, start + 1000)
    async with sessions.begin() as db:
        group = await ownership.queue_owner(db, "group", 123)
        db.add(ownership.BattleProfile(owner=group, config={"clan_battle_id": 42, "member_by_id": {"1": "甲"}},
                                       imported_number="123"))
    await sql.SubscribeDao(123).add_subscribe(456, 3, 7, "原登记")

    await sql.bind_registration_period(group, period, manual=True)

    async with sessions.begin() as db:
        assert await ownership.group_config(db, group) == {
            "clan_battle_id": 42, "member_by_id": {"1": "甲"}, "battle_start": start, "battle_end": period.end - 1}
    assert await sql.SubscribeDao(123).get_subscriber(3) == [(456, 7, "原登记")]


async def test_should_list_a_native_registration_without_a_qq_number(queues):
    from src.plugins.priconne.clanbattle import service
    from src.plugins.priconne.clanbattle.period import BattlePeriod

    ids, sql, sessions = queues
    pairs = await owners(ids, sessions)
    old_room = pairs["group"][2]
    native = pairs["user"][3]
    period = BattlePeriod(42, 1000, 2000)
    await sql.SubscribeDao(old_room).add_subscribe(native, 2, 30, "本期")

    rows = await service.queue_entries(123, period, {"clan_battle_id": 42}, now=1500)

    assert [(r["qq"], r["user_uuid"], r["kind"], r["value"], r["text"]) for r in rows] == [
        (None, native, "subscribe", 30, "本期")]


async def test_should_preserve_both_queues_permissions_and_aliases_on_a_battle_conflict(queues):
    from src.plugins.permission_admin import store
    from src.plugins.priconne.clanbattle.ownership import BattleProfile

    ids, sql, sessions = queues
    pairs = await owners(ids, sessions)
    old, new, old_group, group = pairs["group"]
    _, _, _, user = pairs["user"]
    async with sessions.begin() as db:
        db.add_all([BattleProfile(owner=old_group, config={"clan_battle_id":1}, imported_number="123"),
                    BattleProfile(owner=group, config={"clan_battle_id":2})])
        await store.set_rule(db, "blocked_groups", old_group, plugin="priconne", enabled=True)
        before = await store.snapshot(db)
    for owner, text in ((old_group,"旧"), (group,"新")):
        await sql.SubscribeDao(owner).add_subscribe(user, 2, 7, text)

    async with sessions.begin() as db:
        with pytest.raises(ids.IdentityConflict):
            await ids.merge_verified(db, old, new)

    assert await sql.SubscribeDao(group).get_subscriber(2) == [(user,7,"新")]
    assert await sql.SubscribeDao(old_group).get_subscriber(2) == [(user,7,"旧")]
    async with sessions.begin() as db:
        assert await ids.active(db, old_group, "group") == old_group
        assert await store.snapshot(db) == before
