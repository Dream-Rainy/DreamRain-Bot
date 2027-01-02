"""Public contract for UUID-owned permissions and the one-time v3 handover."""

import asyncio
from importlib import import_module

import pytest
import pytest_asyncio
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


def upgrade_permissions(conn):
    from src.platform_identity import TABLES

    for table in TABLES:
        table.create(conn)
    with Operations.context(MigrationContext.configure(conn)):
        import_module("src.plugins.priconne.migrations.f2a7c840bd13_permission_rules").upgrade()


@pytest_asyncio.fixture
async def permissions(app, tmp_path):
    from src.plugins.permission_admin import store

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/permissions.sqlite")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(upgrade_permissions)
        yield store, sessions
    finally:
        await engine.dispose()


async def test_should_import_numeric_rules_once_and_keep_a_later_revocation(permissions):
    from src.platform_identity import ProviderKey, resolve

    store, sessions = permissions
    legacy = {"version": 3, "global": {"blacklist": ["123"], "whitelist": [456]},
              "plugins": {"music": {"blocked_groups": [123], "blocked_users": [456],
                                     "matcher_levels": {"edit": 21}, "group_whitelist": [888]}}}

    async def start():
        async with sessions.begin() as db:
            return await store.import_v3(db, legacy)

    assert sorted(await asyncio.gather(start(), start())) == [False, True]
    async with sessions.begin() as db:
        user = await resolve(db, ProviderKey.onebot("user", 123))
        other = await resolve(db, ProviderKey.onebot("user", 456))
        group = await resolve(db, ProviderKey.onebot("group", 123))
        snap = await store.snapshot(db)
    assert snap == {"version": 4, "revision": 1,
                    "global": {"blacklist": [user], "whitelist": [other]},
                    "plugins": {"music": {"blocked_groups": [group], "blocked_users": [other],
                                          "matcher_levels": {"edit": 21}}}}
    async with sessions.begin() as db:
        await store.set_rule(db, "blacklist", user, enabled=False)

    assert await start() is False
    with pytest.raises(ValueError, match="来源"):
        async with sessions.begin() as db:
            await store.import_v3(db, {"version": 3, "plugins": {}})
    async with sessions.begin() as db:
        assert (await store.snapshot(db))["global"]["blacklist"] == []


async def test_should_apply_current_snapshot_and_reject_wrong_kinds_and_stale_edits(permissions):
    from src.platform_identity import ProviderKey, resolve

    store, sessions = permissions
    async with sessions.begin() as db:
        user = await resolve(db, ProviderKey("user", "example", "bot", "member"))
        await store.import_v3(db, {"version": 3, "plugins": {}})
        first = await store.snapshot(db)
    edited = {**first, "plugins": {"music": {"blocked_users": [user]}}}
    async with sessions.begin() as db:
        await store.reload_v4(db, edited)
    async with sessions.begin() as db:
        saved = await store.snapshot(db)
    assert saved["plugins"] == {"music": {"blocked_users": [user]}}
    assert saved["revision"] > first["revision"]

    for payload in (first, {**saved, "plugins": {"music": {"blocked_groups": [user]}}},
                    {**saved, "global": {"whitelist": "broken"}}, {**saved, "global": {"whitelist": []}}):
        with pytest.raises(ValueError):
            async with sessions.begin() as db:
                await store.reload_v4(db, payload)
        async with sessions.begin() as db:
            assert await store.snapshot(db) == saved


@pytest.mark.parametrize(("subject_kind", "rule"), [("user", "blocked_users"), ("group", "blocked_groups")])
async def test_should_union_rules_and_write_through_a_retired_uuid(permissions, subject_kind, rule):
    from src.platform_identity import ProviderKey, active, merge_verified, resolve

    store, sessions = permissions
    old = ProviderKey.onebot(subject_kind, 123)
    new = ProviderKey(subject_kind, "example", "bot", "opaque")
    async with sessions.begin() as db:
        source, target = await resolve(db, old), await resolve(db, new)
        await store.import_v3(db, {"version": 3, "plugins": {"music": {rule: [123]}}})
        await store.set_rule(db, rule, target, plugin="music", enabled=True)
        await store.set_rule(db, rule, source, plugin="arena", enabled=True)
        if subject_kind == "user":
            await store.set_rule(db, "blacklist", source, enabled=True)
            await store.set_rule(db, "whitelist", target, enabled=True)
        before = await store.snapshot(db)

    async with sessions.begin() as db:
        assert await merge_verified(db, old, new) == target
    async with sessions.begin() as db:
        assert await active(db, source, subject_kind) == target
        saved = await store.snapshot(db)
        assert saved["plugins"] == {"arena": {rule: [target]}, "music": {rule: [target]}}
        assert saved["revision"] > before["revision"]
        if subject_kind == "user":
            assert saved["global"] == {"blacklist": [target], "whitelist": [target]}
            assert not await store.is_allowed(db, "other", user=source)
            await store.set_rule(db, "blacklist", source, enabled=False)
            assert await store.is_allowed(db, "other", user=target)
        await store.set_rule(db, rule, source, plugin="music", enabled=False)
    async with sessions.begin() as db:
        assert (await store.snapshot(db))["plugins"] == {"arena": {rule: [target]}}


async def test_should_keep_the_previous_snapshot_when_a_conflicting_import_is_caught(permissions):
    from src.platform_identity import ProviderAlias
    from sqlalchemy import select

    store, sessions = permissions
    async with sessions.begin() as db:
        first = await store.snapshot(db)
        await store.reload_v4(db, {**first, "plugins": {"music": {"matcher_levels": {"edit": 4}}}})
        before = await store.snapshot(db)
    legacy = {"version": 3, "plugins": {"music": {"blocked_groups": [123],
                                                   "matcher_levels": {"edit": 2}}}}

    async with sessions.begin() as db:
        with pytest.raises(ValueError, match="等级"):
            await store.import_v3(db, legacy)

    async with sessions.begin() as db:
        assert await store.snapshot(db) == before
        assert (await db.scalars(select(ProviderAlias.subject))).all() == []


async def test_should_start_an_empty_permission_store_after_orm_schema_sync(app, tmp_path):
    from src import platform_identity
    from src.plugins.permission_admin import store

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/synced.sqlite")
    sessions = async_sessionmaker(engine)
    try:
        async with engine.begin() as conn:
            for table in (*platform_identity.TABLES, *store.TABLES):
                await conn.run_sync(table.create)

        async with sessions.begin() as db:
            result = await store.snapshot(db)

        assert result == {"version": 4, "revision": 0, "plugins": {},
                          "global": {"blacklist": [], "whitelist": []}}
    finally:
        await engine.dispose()


async def test_should_keep_the_serving_v3_file_and_rejected_v4_edits_intact(permissions, tmp_path):
    import json
    from scripts.permissions import run_command

    _, sessions = permissions
    source = tmp_path / "permissions.json"
    legacy = '{"version":3,"plugins":{"music":{"blocked_users":[123]}}}'
    source.write_text(legacy)
    exported = tmp_path / "permissions.v4.json"
    await run_command("import-v3", source, sessions)
    first = json.loads(exported.read_text())
    edited = {**first, "plugins": {}}
    exported.write_text(json.dumps(edited))

    await run_command("reload-v4", exported, sessions)
    exported.write_text(json.dumps(first))
    with pytest.raises(ValueError, match="修订"):
        await run_command("reload-v4", exported, sessions)

    assert source.read_text() == legacy
    assert json.loads(exported.read_text()) == first
    assert json.loads((tmp_path / "permissions.v4.current.json").read_text())["plugins"] == {}


async def test_should_manage_and_merge_subject_capabilities_without_polluting_v4_snapshot(permissions):
    from src.platform_identity import ProviderKey, merge_verified, resolve

    store, sessions = permissions
    old_key = ProviderKey("user", "qq", '["app1","c2c"]', "0123456789ABCDEF0123456789ABCDEF")
    new_key = ProviderKey.onebot("user", 1001)

    # Arrange
    async with sessions.begin() as db:
        source = await resolve(db, old_key)
        target = await resolve(db, new_key)
        await store.set_capability(db, " Tournament.Admin ", source, enabled=True)
        snap = await store.snapshot(db)

    # Assert snapshot stays v4-compatible and capability persists across reload_v4.
    assert snap["plugins"] == {}
    async with sessions.begin() as db:
        await store.reload_v4(db, snap)
        assert await store.has_capability(db, "tournament.admin", source) is True
        assert await store.list_capabilities(db, "tournament.admin") == {"tournament.admin": [source]}

    # Act: merge source into target, then verify blacklist overrides and revoke clears.
    async with sessions.begin() as db:
        assert await merge_verified(db, old_key, new_key) == target
        assert await store.has_capability(db, "tournament.admin", target) is True
        await store.set_rule(db, "blacklist", target, enabled=True)
        assert await store.has_capability(db, "tournament.admin", target) is False
        await store.set_rule(db, "blacklist", target, enabled=False)
        await store.set_capability(db, "tournament.admin", target, enabled=False)
        assert await store.has_capability(db, "tournament.admin", target) is False
        assert await store.list_capabilities(db) == {}

