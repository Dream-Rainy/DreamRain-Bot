import asyncio
import json

import pytest


async def legacy_subjects(db, number, group):
    from src.platform_identity import ProviderKey, resolve
    return await resolve(db, ProviderKey.onebot("user", number)), await resolve(db, ProviderKey.onebot("group", group))


async def test_should_keep_both_accounts_and_require_the_owner_to_choose_after_linking(uuid_storage, tmp_path, monkeypatch):
    from src.platform_identity import ProviderKey, merge_verified, resolve
    from src.plugins.priconne import monitor_accounts as accounts

    monkeypatch.setenv("PRICONNE_CREDENTIAL_KEY", "test-only")
    old = ProviderKey.onebot("user", "11111")
    fresh = ProviderKey("user", "test-app", "friend", "member")
    (tmp_path / "11111.json").write_text(json.dumps([{"account": "legacy-login", "password": "old-pass", "uid": "101", "access_key": "old-token"}]))
    async with uuid_storage.begin() as db:
        owner = await resolve(db, fresh)
    new = await accounts.bind(owner, {"account": "new-login", "password": "new-pass"}, "202", "token-2")
    await accounts.import_legacy(tmp_path, {}, 42)
    async with uuid_storage.begin() as db:
        owner = await merge_verified(db, old, fresh)

    menu = await accounts.choices(owner)
    assert {item.uid for item in menu} == {"101", "202"}
    assert [item.uid for item in menu if item.preferred] == []
    await accounts.select_default(owner, new)
    await accounts.refresh(new, "202", "new-token", "我的角色")
    await accounts.import_legacy(tmp_path, {}, 42)
    assert [(item.uid, item.name) for item in await accounts.choices(owner) if item.preferred] == [("202", "我的角色")]
    assert (await accounts.login_data(new))["access_key"] == "new-token"
    other = next(item.ref for item in menu if item.uid == "101")
    assert (await accounts.login_data(other))["access_key"] == "old-token"


async def test_should_fence_cancelled_and_expired_monitor_workers_across_restarts(uuid_storage, tmp_path, monkeypatch):
    from src.plugins.priconne import monitor_accounts as accounts

    monkeypatch.setenv("PRICONNE_CREDENTIAL_KEY", "test-only")
    async with uuid_storage.begin() as db:
        owner, room = await legacy_subjects(db, "11111", "33333")
        other, _ = await legacy_subjects(db, "22222", "33333")
    (tmp_path / "11111.json").write_text(json.dumps([{"uid": "101", "access_key": "valid-token"}]))
    snapshot = {"time": 150, "rank": 20, "boss": "一王", "clan_battle_id": 42}
    registry = {"33333": {"qq_id": 11111, "self_id": 44, "snapshot": snapshot}}
    await accounts.import_legacy(tmp_path, registry, 42)

    leases = await asyncio.gather(*(accounts.claim(room, 42, now=200) for _ in range(2)))
    assert sum(lease is not None for lease in leases) == 1
    first = next(lease for lease in leases if lease)
    assert await accounts.claim(room, 43, now=500) is None
    second = await accounts.claim(room, 42, now=500)
    assert second.token != first.token
    assert await accounts.checkpoint(first, {"rank": 99}, now=501) is False
    with pytest.raises(ValueError, match="监控人|管理员"):
        await accounts.cancel(room, other, admin=False)
    await accounts.cancel(room, owner, admin=False)
    await accounts.import_legacy(tmp_path, registry, 42)
    assert await accounts.checkpoint(second, {"rank": 98}, now=502) is False
    assert await accounts.claim(room, 42, now=503) is None
    assert (await accounts.monitor_for(room)).snapshot == snapshot


async def test_should_stop_only_unrecovered_monitors_when_an_operator_sends_an_offline_reminder(uuid_storage, monkeypatch):
    from src.plugins.priconne import monitor_accounts as accounts

    monkeypatch.setenv("PRICONNE_CREDENTIAL_KEY", "test-key")
    async with uuid_storage.begin() as db:
        owner, offline = await legacy_subjects(db, "11111", "33333")
        _, live = await legacy_subjects(db, "11111", "44444")
    await accounts.bind(owner, {}, "101", "fixture-token")
    for room in (offline, live):
        await accounts.configure(room, owner, 42, "11")
    await accounts.claim(offline, 42, now=1)
    current = await accounts.claim(live, 42, now=100)

    notified = await accounts.stop_unrestored(120)

    assert [(room, sender) for room, sender in notified] == [(offline, "11")]
    assert await accounts.stop_unrestored(121) == []
    assert await accounts.claim(offline, 42, now=190) is None
    assert await accounts.checkpoint(current, {"rank": 7}, now=122)


async def test_should_explain_the_old_period_when_an_imported_monitor_cannot_resume(uuid_storage, tmp_path, monkeypatch):
    from src.plugins.priconne import monitor_accounts as accounts
    from src.plugins.priconne.clanbattle.period import BattlePeriod
    from src.plugins.priconne.clanbattle.service import monitor_context

    monkeypatch.setenv("PRICONNE_CREDENTIAL_KEY", "test-key")
    (tmp_path / "11111.json").write_text(json.dumps([{"uid": "101", "access_key": "test-token"}]))
    snapshot = {"clan_battle_id": 41, "time": 10, "rank": 9}
    await accounts.import_legacy(tmp_path, {"33333": {"qq_id": 11111, "snapshot": snapshot}}, 42)

    report, online = await monitor_context(33333, 120, BattlePeriod(42, 100, 200))

    assert online is False
    assert "41" in report["monitor_reason"] and "42" in report["monitor_reason"]
    assert "rank" not in report
    assert (await accounts.monitor_for(33333)).snapshot == snapshot


async def test_should_keep_the_previous_collectors_fresh_snapshot_offline_until_the_new_login_collects(uuid_storage, monkeypatch):
    from src.plugins.priconne import monitor_accounts as accounts
    from src.plugins.priconne.clanbattle.period import BattlePeriod
    from src.plugins.priconne.clanbattle.service import monitor_context

    monkeypatch.setenv("PRICONNE_CREDENTIAL_KEY", "test-key")
    async with uuid_storage.begin() as db:
        old, room = await legacy_subjects(db, "11111", "33333")
        new, _ = await legacy_subjects(db, "22222", "33333")
    period = BattlePeriod(42, 100, 400)
    for owner, uid in [(old, "101"), (new, "202")]:
        await accounts.bind(owner, {}, uid, "test-token")
    await accounts.configure(room, old, 42, "11")
    previous = await accounts.claim(room, 42, now=200)
    await accounts.checkpoint(previous, {"time": 201, "rank": 9, "clan_battle_id": 42, "monitor_owner_uuid": old}, now=201)
    await accounts.cancel(room, old, admin=False)
    await accounts.configure(room, new, 42, "12")
    current = await accounts.claim(room, 42, now=205)

    previous_report, was_online = await monitor_context(room, 206, period)
    await accounts.checkpoint(current, {"time": 207, "rank": 8, "clan_battle_id": 42, "monitor_owner_uuid": new}, now=207)
    latest_report, is_online = await monitor_context(room, 208, period)

    assert (was_online, previous_report["rank"], previous_report["monitor_owner_uuid"]) == (False, 9, old)
    assert (is_online, latest_report["rank"], latest_report["monitor_owner_uuid"]) == (True, 8, new)


async def test_should_show_history_and_the_missing_requirement_without_starting_a_session(uuid_storage, tmp_path):
    from src.plugins.priconne import monitor_accounts as accounts

    snapshot = {"time": 150, "rank": 20, "boss": "一王", "clan_battle_id": 42}
    async with uuid_storage.begin() as db:
        _, room = await legacy_subjects(db, "11111", "33333")
    await accounts.import_legacy(tmp_path, {"33333": {"qq_id": 11111, "snapshot": snapshot}}, 42)

    view = await accounts.monitor_for(room)
    assert view.snapshot == snapshot
    assert "凭据" in view.reason
    assert await accounts.claim(room, 42, now=151) is None


async def test_should_restore_other_groups_and_keep_history_if_one_legacy_account_is_damaged(uuid_storage, tmp_path, monkeypatch):
    from src.plugins.priconne import monitor_accounts as accounts

    monkeypatch.setenv("PRICONNE_CREDENTIAL_KEY", "fixture")
    (tmp_path / "11111.json").write_text("{")
    (tmp_path / "22222.json").write_text(json.dumps([{"uid": "202", "access_key": "test-token"}]))
    snapshot = {"time": 120, "rank": 8, "boss": "二王", "clan_battle_id": 42}
    registry = {str(group): {"qq_id": owner, "snapshot": snapshot} for group, owner in [(30001, 11111), (30002, 22222)]}
    async with uuid_storage.begin() as db:
        _, good = await legacy_subjects(db, "22222", "30002")
    await accounts.import_legacy(tmp_path, registry, 42)

    assert (await accounts.monitor_for(30001)).snapshot == snapshot
    assert "凭据" in (await accounts.monitor_for(30001)).reason
    assert (await accounts.claim(good, 42, now=150)).period == 42
