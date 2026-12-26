import json
from uuid import UUID

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


@pytest_asyncio.fixture
async def subject_storage(uuid_storage, tmp_path, monkeypatch):
    from src import platform_identity as identity
    from src.plugins.platform_adapter import identity as event_identity
    from src.plugins.priconne.clanbattle import ownership, sql

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/bot.sqlite")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(sql, "get_session", sessions)
    monkeypatch.setattr(event_identity, "get_session", sessions)
    async with engine.begin() as conn:
        for table in identity.TABLES:
            await conn.run_sync(table.create)
    try:
        yield identity, ownership, sql, sessions, tmp_path
    finally:
        await engine.dispose()


async def install_battle_tables(session, ownership):
    from src.plugins.priconne.orm.models import Record

    connection = await session.connection()
    for table in (*ownership.TABLES, Record.__table__):
        await connection.run_sync(table.create)


@pytest_asyncio.fixture
async def storage(subject_storage):
    _, ownership, _, sessions, _ = subject_storage
    async with sessions.begin() as db:
        await install_battle_tables(db, ownership)
    return subject_storage


async def test_should_share_verified_aliases_and_retire_old_uuid_without_crossing_scopes(storage):
    identity, owner, _, sessions, _ = storage
    old = identity.ProviderKey.onebot("user", "123")
    private = identity.ProviderKey("user", "qq", '["app","c2c"]', "abc")
    other = identity.ProviderKey("user", "qq", '["another","c2c"]', "abc")
    async with sessions.begin() as session:
        a, b, unrelated = [await identity.resolve(session, key) for key in (old, private, other)]
        assert len({UUID(a), UUID(b), UUID(unrelated)}) == 3

    async with sessions.begin() as session:
        await owner.merge_verified(session, old, private)

    async with sessions.begin() as session:
        assert await identity.active(session, a, "user") == b
        assert await identity.resolve(session, old) == await identity.resolve(session, private) == b
        assert await identity.resolve(session, other) == unrelated
        assert await owner.merge_verified(session, old, private) == b


def attack(log, damage=1000):
    return (
        42,
        "队员",
        1800000000 + log,
        1,
        "1",
        damage,
        0,
        log,
        90,
        90,
        *([0] * 30),
        {"history_id": log, "history_damage": damage, "killed": False, "event_id": 7},
    )


async def test_should_merge_overlapping_attacks_and_game_registration_in_normal_report(storage):
    identity, owner, sql, sessions, root = storage
    from src.plugins.priconne.clanbattle.base import clanbattle_report
    from src.plugins.priconne.clanbattle.period import BattlePeriod

    period = BattlePeriod(7, 1800000000, 1800100000)
    old, new = (
        identity.ProviderKey.onebot("group", "101"),
        identity.ProviderKey("group", "qq", '["app","room"]', "abc"),
    )
    folder = root / "101"
    folder.mkdir()
    (folder / "clanbattle.json").write_text(json.dumps({"clan_battle_id": 7, "member_by_id": {"42": "队员"}}))
    (folder / "member_links.json").write_text('{"123":"42"}')
    async with sessions.begin() as session:
        before = await owner.import_group(session, "101", root)
        after = await identity.resolve(session, new)
        player = await identity.resolve(session, identity.ProviderKey.onebot("user", "123"))
    await sql.RecordDao(before, period).add_record([attack(1), attack(2)])
    await sql.RecordDao(after, period).add_record([attack(2), attack(3)])

    async with sessions.begin() as session:
        await owner.merge_verified(session, old, new)

    async with sessions.begin() as session:
        assert await owner.member_links(session, after) == {player: "42"}
        assert (await owner.group_config(session, after))["member_by_id"] == {"42": "队员"}
    for key in (101, before, after):
        rows = await sql.RecordDao(key, period).get_all_records()
        assert [r["battle_log_id"] for r in rows] == [1, 2, 3]
        assert clanbattle_report(rows, 3)[1] == 3000


@pytest.mark.parametrize("late_restore", [False, True], ids=["fully-imported", "legacy-restored-later"])
async def test_should_keep_restored_history_visible_without_rewriting_current_history(storage, late_restore):
    from sqlalchemy import event as database_event, update
    from src.plugins.priconne.clanbattle.period import BattlePeriod
    from src.plugins.priconne.orm.models import Record

    # Arrange an imported group, and optionally one battle record restored under the old group number.
    _, ownership, sql, sessions, root = storage
    period = BattlePeriod(7, 1800000000, 1800100000)
    async with sessions.begin() as db:
        room = await ownership.import_group(db, "101", root)
    await sql.RecordDao(room, period).add_record([attack(1)])
    if late_restore:
        async with sessions.begin() as db:
            await db.execute(update(Record).where(Record.battle_log_id == 1).values(group_id="101"))

    writes = []

    def record_write(_conn, _cursor, statement, _parameters, _context, _executemany):
        if statement.lstrip().lower().startswith("update priconne_record"):
            writes.append(statement)

    engine = sessions.kw["bind"].sync_engine
    database_event.listen(engine, "before_cursor_execute", record_write)
    try:
        # Act
        async with sessions.begin() as db:
            await ownership.import_subject_history(db, room)
    finally:
        database_event.remove(engine, "before_cursor_execute", record_write)

    # Assert restored data is visible to the canonical group. Routine reads skip legacy writes.
    async with sessions.begin() as db:
        actual = (await db.execute(select(Record.group_id, Record.battle_log_id, Record.damage))).all()
    assert actual == [(room, 1, 1000)]
    if not late_restore:
        assert writes == []


async def test_should_roll_back_binding_and_keep_both_histories_on_conflicting_attack(storage):
    identity, owner, sql, sessions, _ = storage
    from src.plugins.priconne.orm.models import Record

    old, new = (
        identity.ProviderKey.onebot("group", "101"),
        identity.ProviderKey("group", "qq", '["app","room"]', "abc"),
    )
    async with sessions.begin() as session:
        before, after = [await identity.resolve(session, k) for k in (old, new)]
    await sql.RecordDao(before).add_record([attack(1, 1000)])
    await sql.RecordDao(after).add_record([attack(1, 2000)])

    with pytest.raises(identity.IdentityConflict, match="战绩"):
        async with sessions.begin() as session:
            await owner.merge_verified(session, old, new)

    async with sessions.begin() as session:
        assert await identity.resolve(session, old) == before
        assert await identity.resolve(session, new) == after
        assert set((await session.execute(select(Record.group_id, Record.damage))).all()) == {
            (before, 1000),
            (after, 2000),
        }


async def test_should_connect_uuid_from_actual_provider_events_after_manual_confirmation(
    storage, seeded_song_db, qq_transport, loaded_openid
):
    from src.plugins.platform_adapter.identity import subjects_for_event
    from src.plugins.openid import _execute
    from src.qq_identity import OfficialIdentity, issue_account
    from tests.fixtures.qq import qq_message

    identity, _, _, sessions, _ = storage
    bot, _ = qq_transport
    event = qq_message(False, "/openid uuid")
    target = await subjects_for_event(bot, event)
    async with sessions.begin() as session:
        old = await identity.resolve(session, identity.ProviderKey.onebot("user", "123"))
    code = await issue_account("123", OfficialIdentity.from_event(bot, event))

    response = await _execute(bot, event, "confirm", code)

    assert response == "身份绑定成功。"
    assert (await subjects_for_event(bot, event)).user == target.user
    async with sessions.begin() as session:
        assert await identity.active(session, old, "user") == target.user


async def test_should_answer_a_native_group_report_before_any_number_is_verified(
    storage, seeded_song_db, qq_transport, app, monkeypatch
):
    from src.plugins.priconne import clanbattle
    from src.plugins.priconne.clanbattle.period import BattlePeriod
    from src.plugin_routing import RoutedPermission
    from nonebot.matcher import matchers
    from tests.fixtures.qq import qq_message

    bot, sent = qq_transport

    async def event_period(*args, **kwargs):
        return BattlePeriod(7, 1800000000, 1800100000)

    monkeypatch.setattr(clanbattle, "get_period", event_period)
    handlers = [
        m
        for group in matchers.values()
        for m in group
        if isinstance(m.permission, RoutedPermission)
        and m.permission.feature == "clanbattle"
        and getattr(m.permission, "native", False)
    ]

    async with app.test_matcher(handlers) as ctx:
        ctx.receive_event(bot, qq_message(True, "/当前战报"))

    assert [msg["content"] for _, msg in sent] == ["数据库为空，请确保开启出刀监控"]


def test_should_backfill_a_legacy_battle_group_in_the_schema_upgrade(app):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from importlib import import_module
    from sqlalchemy import create_engine, text

    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            import_module("src.plugins.priconne.migrations.e828532300c4_init_priconne_orm").upgrade()
            import_module("src.plugins.priconne.migrations.c5e8b2d4a901_add_priconne_settlement").upgrade()
            from sqlalchemy import MetaData, Table

            legacy = Table("priconne_record", MetaData(), autoload_with=conn)
            values = {col.name: 0 for col in legacy.columns if col.name not in {"id", "settlement"}}
            values.update(group_id=101, pcrid=42, name="甲", boss="2", damage=777)
            conn.execute(legacy.insert(), values)

            import_module("src.plugins.priconne.migrations.d7b3e26c2410_bot_subjects").upgrade()

            owner = conn.execute(
                text(
                    "SELECT subject FROM bot_provider_alias WHERE kind='group' AND provider='onebot' AND external='101'"
                )
            ).scalar_one()
            assert str(UUID(owner)) == owner
            assert conn.execute(text("SELECT group_id,pcrid,damage FROM priconne_record")).one() == (
                owner,
                42,
                777,
            )
    finally:
        engine.dispose()


@pytest.mark.parametrize("linked_before_battle", [False, True], ids=["native", "linked-before-battle"])
async def test_should_register_a_native_group_member_by_uuid_without_a_qq_number(
    subject_storage, seeded_song_db, qq_transport, app, monkeypatch, linked_before_battle
):
    from src.plugins.platform_adapter.identity import subjects_for_event
    from src.plugins.priconne import clanbattle, storage as paths
    from src.plugins.priconne.clanbattle.period import BattlePeriod
    from tests.fixtures.qq import qq_message
    from nonebot.matcher import matchers
    from src.plugin_routing import RoutedPermission

    from src.qq_identity import OfficialIdentity

    identity, owner, _, sessions, root = subject_storage
    bot, sent = qq_transport
    event = qq_message(True, "/登记会战成员 42")
    subjects = await subjects_for_event(bot, event)

    async def schedule(*args, **kwargs):
        return BattlePeriod(7, 1800000000, 1800100000)

    monkeypatch.setattr(clanbattle, "get_period", schedule)
    config = {"clan_battle_id": 7, "member_by_id": {"42": "队员"}}
    monkeypatch.setattr(paths, "CLANBATTLE_DATA_DIR", root)
    if linked_before_battle:
        directory = root / "12345"
        directory.mkdir()
        (directory / "clanbattle.json").write_text(json.dumps(config), encoding="utf-8")
        async with sessions.begin() as db:
            await identity.merge_verified(db, identity.ProviderKey.onebot("group", "12345"),
                                          identity.ProviderKey.official(OfficialIdentity.from_event(bot, event), "group"))
    async with sessions.begin() as db:
        await install_battle_tables(db, owner)
        if not linked_before_battle:
            await owner.write_file(db, root / subjects.group / "clanbattle.json", config)
    handlers = [
        m
        for group in matchers.values()
        for m in group
        if isinstance(m.permission, RoutedPermission) and m.permission.feature == "clanbattle"
    ]

    async with app.test_matcher(handlers) as ctx:
        ctx.receive_event(bot, event)

    async with sessions.begin() as db:
        assert await owner.member_links(db, subjects.group) == {subjects.user: "42"}
    assert "已登记" in sent[0][1]["content"]


async def test_should_keep_opaque_provider_keys_distinct(storage):
    from types import SimpleNamespace
    from src.plugins.platform_adapter.identity import subjects_for_event

    bot = SimpleNamespace(self_id="app", adapter=SimpleNamespace(get_name=lambda: "example"))

    def event(user):
        return SimpleNamespace(get_user_id=lambda: user, group_id="group-A", get_plaintext=lambda: "hello")

    users = [await subjects_for_event(bot, event(user)) for user in ("001", "1", "user-A")]

    assert len({u.user for u in users}) == 3
    assert len({UUID(u.group) for u in users}) == 1


async def test_should_preserve_newer_confirmed_coverage_when_both_groups_collected_the_same_period(storage):
    identity, owner, _, sessions, root = storage
    a = identity.ProviderKey.onebot("group", "123")
    b = identity.ProviderKey("group", "qq", '["app","room"]', "native")
    async with sessions.begin() as db:
        old, new = [await identity.resolve(db, k) for k in (a, b)]
        for group, through in ((old, 160), (new, 200)):
            await owner.write_file(
                db,
                root / group / "clanbattle.json",
                {
                    "clan_battle_id": 7,
                    "record_coverage": {"event_id": 7, "start": 100, "through": through, "complete": True},
                },
            )

    async with sessions.begin() as db:
        await owner.merge_verified(db, a, b)

    async with sessions.begin() as db:
        assert (await owner.group_config(db, new))["record_coverage"] == {
            "event_id": 7,
            "start": 100,
            "through": 200,
            "complete": True,
        }


async def test_should_record_one_attack_when_two_providers_retry_after_binding(storage):
    import asyncio
    from src.plugins.priconne.clanbattle.period import BattlePeriod

    identity, owner, sql, sessions, _ = storage
    period = BattlePeriod(7, 1800000000, 1800100000)
    old, new = (
        identity.ProviderKey.onebot("group", "101"),
        identity.ProviderKey("group", "qq", '["app","room"]', "native"),
    )
    async with sessions.begin() as db:
        target = await owner.merge_verified(db, old, new)

    await asyncio.gather(
        sql.RecordDao(101, period).add_record([attack(11)]),
        sql.RecordDao(target, period).add_record([attack(11)]),
    )
    with pytest.raises(identity.IdentityConflict, match="战绩"):
        await sql.RecordDao(101, period).add_record([attack(12), attack(11, 9000)])

    rows = await sql.RecordDao(target, period).get_settlement_records(period.start, period.end)
    assert [(r["battle_log_id"], r["damage"]) for r in rows] == [(11, 1000)]


async def test_should_keep_combined_roster_if_a_collector_saves_a_premerge_read(storage):
    identity, owner, _, sessions, root = storage
    a, b = (
        identity.ProviderKey.onebot("group", "101"),
        identity.ProviderKey("group", "qq", '["app","room"]', "native"),
    )
    async with sessions.begin() as db:
        old, new = [await identity.resolve(db, k) for k in (a, b)]
        old_file = root / old / "clanbattle.json"
        await owner.write_file(db, old_file, {"member_by_id": {"41": "甲"}})
        await owner.write_file(db, root / new / "clanbattle.json", {"member_by_id": {"42": "乙"}})
        stale = await owner.read_file(db, old_file)
    async with sessions.begin() as db:
        await owner.merge_verified(db, a, b)
    stale["member_updated_at"] = 123

    with pytest.raises(identity.IdentityConflict, match="已变化"):
        async with sessions.begin() as db:
            await owner.write_file(db, old_file, stale)

    async with sessions.begin() as db:
        assert (await owner.group_config(db, new))["member_by_id"] == {"41": "甲", "42": "乙"}


def test_should_resolve_new_provider_identities_without_registering_game_commands(tmp_path):
    import os
    from pathlib import Path
    import subprocess
    import sys

    from tests.fixtures.qq import qq_message

    root = Path(__file__).resolve().parents[2]
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(root), os.environ.get("PYTHONPATH", "")]))
    script = """
import asyncio
import json
import sys
from types import SimpleNamespace

import nonebot
from sqlalchemy import create_engine

nonebot.init(sqlalchemy_database_url="sqlite+aiosqlite:///identity.db")
from nonebot.matcher import matchers
from src.platform_identity import TABLES, ProviderKey, active, merge_verified, resolve
from src.plugins.platform_adapter.identity import subjects_for_event
from nonebot_plugin_orm import get_session
from nonebot.adapters.onebot.v11 import PokeNotifyEvent
from nonebot.adapters.qq import GroupAtMessageCreateEvent

engine = create_engine("sqlite:///identity.db")
with engine.begin() as conn:
    for table in TABLES:
        table.create(conn)
engine.dispose()
before = sum(map(len, matchers.values()))
bot = SimpleNamespace(self_id="test-app", adapter=SimpleNamespace(get_name=lambda: "example"))
plain = SimpleNamespace(get_user_id=lambda: "member", group_id="room")

async def query():
    generic = await subjects_for_event(bot, plain)
    official = await subjects_for_event(bot, GroupAtMessageCreateEvent.model_validate_json(sys.argv[1]))
    poke = PokeNotifyEvent(time=1, self_id=22, post_type='notice', notice_type='notify',
                          sub_type='poke', user_id=123, target_id=22, group_id=456)
    notice = await subjects_for_event(bot, poke)
    old = ProviderKey.onebot('user', 123)
    target = ProviderKey('user', 'example', 'test-app', 'member')
    async with get_session() as session, session.begin():
        assert notice.user == await resolve(session, old)
        assert notice.group == await resolve(session, ProviderKey.onebot('group', 456))
        await merge_verified(session, old, target)
        assert await active(session, notice.user, 'user') == generic.user
    return [generic.user, generic.group, official.user, official.group]

ids = asyncio.run(query())
print(json.dumps([ids, sum(map(len, matchers.values())) - before]))
"""
    result = subprocess.run(
        [sys.executable, "-c", script, qq_message(True, "/openid uuid").model_dump_json()],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
    identities, extra_commands = json.loads(result.stdout.splitlines()[-1])
    assert len({UUID(value) for value in identities}) == 4
    assert extra_commands == 0


def test_should_have_no_pending_schema_changes_after_uuid_upgrade(app):
    from importlib import import_module
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import MetaData, create_engine
    from src import platform_identity
    from src.plugins.permission_admin import store
    from src.plugins.priconne.clanbattle import ownership

    from src.plugins.platform_adapter import delivery
    from src.plugins.priconne.orm import arena
    from src.plugins.priconne.orm.models import BattleReminder, CalendarSubscription

    expected = MetaData()
    for table in (*platform_identity.TABLES, *ownership.TABLES, *store.TABLES, BattleReminder.__table__,
                  CalendarSubscription.__table__, *delivery.TABLES, *arena.TABLES,
                  *(model.__table__ for model in ownership.QUEUE_MODELS)):
        table.to_metadata(expected)
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            opts = {
                "include_object": lambda obj, name, kind, reflected, other: (
                    kind != "table" or name in expected.tables
                )
            }
            context = MigrationContext.configure(conn, opts=opts)
            with Operations.context(context):
                for revision in (
                    "e828532300c4_init_priconne_orm",
                    "c5e8b2d4a901_add_priconne_settlement",
                    "d7b3e26c2410_bot_subjects",
                    "f2a7c840bd13_permission_rules",
                    "a64c9f20e7d1_battle_queue_subjects",
                    "b3d01ac9f842_battle_reminders",
                    "c7e24d9a610b_calendar_subscriptions",
                    "d84e19bd405a_arena_subscriptions",
                    "ed5b731ca602_arena_queries",
                    "f3c90d7124be_arena_notifications",
                    "430af795d612_arena_group_rise_mute",
                    "5ace984ba627_arena_homework",
                    "fa6be72a384f_arena_login_credentials",
                    "e3618cfda97b_arena_login_window",
                    "9c4f2a81e7b0_qq_observed_members",
                ):
                    import_module(f"src.plugins.priconne.migrations.{revision}").upgrade()

            assert compare_metadata(context, expected) == []
    finally:
        engine.dispose()
