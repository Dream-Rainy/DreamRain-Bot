"""Cross-provider contracts for entertainment storage and legacy lookups."""
from datetime import date, datetime, timedelta, timezone

import pytest_asyncio

from src.qq_identity import OfficialIdentity


@pytest_asyncio.fixture
async def entertainment(uuid_storage):
    from src.plugin_adapters import storage

    async with uuid_storage.kw["bind"].begin() as connection:
        for table in storage.TABLES:
            await connection.run_sync(table.create)
    return storage


async def identities(db, kind):
    from src.platform_identity import ProviderKey, resolve

    old = ProviderKey.onebot(kind, "70601")
    new = ProviderKey.official(OfficialIdentity("app", "person", "room"), kind)
    return old, new, await resolve(db, old), await resolve(db, new)


async def test_meals_share_the_allowance_after_binding_until_eight(entertainment, uuid_storage):
    from src.platform_identity import merge_verified

    at = datetime(2026, 8, 2, 7, 59)
    async with uuid_storage() as db, db.begin():
        legacy, qq, a, b = await identities(db, "user")
        assert await entertainment.take_meal(db, a, 2, at)
        assert await entertainment.take_meal(db, b, 2, at)
        await merge_verified(db, legacy, qq)

        consumed = await entertainment.take_meal(db, a, 2, at)
        next_window = await entertainment.take_meal(db, b, 2, at + timedelta(minutes=1))

    assert (consumed, next_window) == (False, True)


async def test_daily_guess_ranking_combines_bound_scores_and_expires_at_midnight(entertainment, uuid_storage):
    from src.platform_identity import ProviderKey, merge_verified, resolve

    today = date(2026, 8, 2)
    async with uuid_storage() as db, db.begin():
        groups = await identities(db, "group")
        users = await identities(db, "user")
        elsewhere = await resolve(db, ProviderKey.onebot("group", "92127"))
        for room, owner in [(groups[2], users[2]), (groups[3], users[3]), (elsewhere, users[2])]:
            await entertainment.score(db, room, owner, "cover", today, "玩家")
        await merge_verified(db, *groups[:2])
        await merge_verified(db, *users[:2])

        combined = await entertainment.ranking(db, groups[2], today)
        tomorrow = await entertainment.ranking(db, groups[3], today + timedelta(days=1))

    assert [(r.owner, r.mode, r.hits) for r in combined] == [(users[3], "cover", 2)]
    assert tomorrow == []


async def test_fortune_can_reuse_todays_slip_after_both_subjects_move(entertainment, uuid_storage, tmp_path):
    import json
    from src.platform_identity import merge_verified
    from src.plugin_adapters.fortune import existing_slip, room_theme

    today = date(2026, 8, 2)
    (tmp_path / "out").mkdir()
    (tmp_path / "out/70601_70601.png").write_bytes(b"existing slip")
    (tmp_path / "fortune_data.json").write_text(json.dumps({"70601": {"70601": {"last_sign_date": str(today)}}}))
    (tmp_path / "group_rules.json").write_text('{"70601":"genshin"}')
    async with uuid_storage() as db, db.begin():
        groups, users = await identities(db, "group"), await identities(db, "user")
        await merge_verified(db, *groups[:2])
        await merge_verified(db, *users[:2])

        image = await existing_slip(db, tmp_path, groups[3], users[3], today)
        theme = await room_theme(db, tmp_path, groups[3])

    assert image.read_bytes() == b"existing slip"
    assert theme == "genshin"


async def test_wordcloud_uses_one_source_on_each_side_of_route_switch(entertainment, uuid_storage):
    from src.platform_identity import merge_verified
    from src.plugin_adapters.wordcloud import observe_source, source_windows

    start = datetime(2026, 8, 2, 12, tzinfo=timezone.utc)
    change = start + timedelta(minutes=5)
    end = change + timedelta(minutes=30)
    async with uuid_storage() as db, db.begin():
        legacy, qq, a, b = await identities(db, "group")
        await observe_source(db, a, "onebot", "10001", "70601", start)
        await merge_verified(db, legacy, qq)
        await observe_source(db, b, "qq", "app", "room", change)

        windows = await source_windows(db, b, start, end)

    assert [(w.provider, w.bot, w.address, w.start, w.stop) for w in windows] == [
        ("onebot", "10001", "70601", start, change), ("qq", "app", "room", change, end)
    ]

async def test_meme_rules_keep_legacy_deny_in_the_verified_scene_only(entertainment, uuid_storage):
    from src.platform_identity import ProviderKey, merge_verified, resolve
    from src.plugin_adapters.memes import scene_keys

    async with uuid_storage() as db, db.begin():
        old, new, a, b = await identities(db, "group")
        other = await resolve(db, ProviderKey.onebot("group", "90002"))
        await merge_verified(db, old, new)

        here = await scene_keys(db, b, "group", {"QQClient_10001_70601", "QQClient_10001_90002"})
        there = await scene_keys(db, other, "group", {"QQClient_10001_70601"})

    assert {"QQClient_10001_70601", a, b} <= set(here)
    assert "QQClient_10001_90002" not in here
    assert "QQClient_10001_70601" not in there
