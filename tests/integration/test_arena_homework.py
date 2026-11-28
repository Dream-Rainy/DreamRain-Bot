import json

from sqlalchemy import text


async def test_should_deduplicate_group_uploads_and_keep_only_local_wins_in_query(
    arena_storage, tmp_path, monkeypatch,
):
    from src.platform_identity import ProviderKey, merge_verified, resolve
    from src.plugins.priconne.arena import arena
    from src.plugins.priconne.arena.screenshot import BattleLineup

    # Arrange two protocol identities and an unrelated group, with an empty external cache.
    cache = tmp_path / "buffer.json"
    cache.write_text(json.dumps({}))
    monkeypatch.setattr(arena, "bufferpath", str(cache))
    monkeypatch.setattr(arena, "_gs_data_dir", tmp_path)
    keys = (
        ProviderKey.onebot("group", 456),
        ProviderKey("group", "qq", ProviderKey.official_group_scope("app"), "group-openid"),
        ProviderKey.onebot("group", 457),
    )
    async with arena_storage.begin() as db:
        onebot_group, official_group, unrelated_group = [await resolve(db, key) for key in keys]
    attack = (1011, 1023, 1043, 1051, 1103)
    defense = (1005, 1112, 1186, 1320, 1371)
    win = BattleLineup(attack, defense, "win")
    loss = BattleLineup((1012, *attack[1:]), defense, "loss")
    undecided = BattleLineup((1013, *attack[1:]), defense, "unknown")
    assert await arena.save_homework(onebot_group, [win, win]) == 1
    assert await arena.save_homework(official_group, [win, loss, undecided]) == 3

    # Act through the verified group merge and public homework lookup.
    async with arena_storage.begin() as db:
        merged = await merge_verified(db, keys[0], keys[1])
    assert merged == official_group
    winners = await arena.do_query(list(defense), 2, -1, group_uuid=onebot_group)
    unrelated = await arena.do_query(list(defense), 2, -1, group_uuid=unrelated_group)
    taiwan = await arena.do_query(list(defense), 3, -1, group_uuid=official_group)

    # Assert one persisted row per distinct result and one recommendation for the merged group.
    async with arena_storage() as db:
        rows = (await db.execute(text(
            "SELECT group_uuid, result FROM pcr_arena_homework ORDER BY result"
        ))).all()
    assert rows == [(official_group, "loss"), (official_group, "unknown"), (official_group, "win")]
    [chosen] = winners
    assert tuple(unit.id for unit in chosen["atk"]) == attack
    assert chosen["team_type"] == "homework"
    assert unrelated == taiwan == []
