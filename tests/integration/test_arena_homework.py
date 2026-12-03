from sqlalchemy import text


async def test_should_deduplicate_group_uploads_and_keep_only_local_wins_in_query(
    arena_storage,
):
    from src.platform_identity import ProviderKey, merge_verified, resolve
    from src.plugins.priconne.arena import arena
    from src.plugins.priconne.arena.screenshot import BattleLineup

    # Arrange two protocol identities and an unrelated group.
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
    async with arena_storage.begin() as db:
        # A historical row from another region cannot be a B-server recommendation.
        await db.execute(text(
            "INSERT INTO pcr_arena_homework (group_uuid, region, defense, attack, result, recorded_at) "
            "VALUES (:room, 3, :defense, :attack, 'win', 1)"
        ), dict(room=official_group, defense="".join(map(str, sorted(defense))),
                attack="".join(map(str, sorted((1014, *attack[1:]))))))

    # Act through the verified group merge and public homework lookup.
    async with arena_storage.begin() as db:
        merged = await merge_verified(db, keys[0], keys[1])
    assert merged == official_group
    winners = await arena.find_homework(onebot_group, defense)
    unrelated = await arena.find_homework(unrelated_group, defense)

    # Assert one persisted row per distinct result and one recommendation for the merged group.
    async with arena_storage() as db:
        rows = (await db.execute(text(
            "SELECT group_uuid, result FROM pcr_arena_homework WHERE region = 2 ORDER BY result"
        ))).all()
    assert rows == [(official_group, "loss"), (official_group, "unknown"), (official_group, "win")]
    assert winners == [attack]
    assert unrelated == []
