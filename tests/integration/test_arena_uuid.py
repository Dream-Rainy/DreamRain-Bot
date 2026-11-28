import asyncio
import json

import pytest

from tests.conftest import load_nonebot_plugin


UID = 1000000000001


def legacy(uids, names, notices, *, room=111, private=False, enabled=True):
    return dict(pcrid=uids, pcrName=names, noticeType=notices, gid=room, private=private, notice_on=enabled, bot_id=1234)


@pytest.fixture
def modules(arena_storage):
    load_nonebot_plugin("src.plugins.nonebot_plugin_pcrjjc", "nonebot_plugin_pcrjjc")
    from src.plugins.nonebot_plugin_pcrjjc import subscriptions, jobs
    return subscriptions, jobs


async def test_should_import_order_and_settings_report_misalignment_and_keep_deletions(modules, arena_storage, tmp_path):
    from src.platform_identity import ProviderKey, resolve
    store, _ = modules
    path = tmp_path / "binds.json"
    raw = json.dumps({"arena_bind": {"42": legacy([UID+1, UID], ["甲", "乙"], [11010, 10002]),
                                      "43": legacy([UID], [], [11010])}})
    path.write_text(raw)
    async with arena_storage.begin() as db:
        user = await resolve(db, ProviderKey.onebot("user", 42))
        group = await resolve(db, ProviderKey.onebot("group", 111))

    rejected = await store.import_legacy(path)
    saved = await store.view(user)
    await store.remove(user, 1)
    await store.import_legacy(path)

    assert rejected == ["43"] and path.read_text() == raw
    assert (saved.enabled, saved.private, saved.group_uuid) == (True, False, group)
    assert [(e.uid, e.name, e.notice) for e in saved.entries] == [(UID+1, "甲", 11010), (UID, "乙", 10002)]
    assert [e.uid for e in (await store.view(user)).entries] == [UID]


async def test_should_preserve_both_sets_of_options_pause_conflicts_and_append_new_uids(modules, arena_storage, tmp_path):
    from src.platform_identity import ProviderKey, merge_verified, resolve
    store, _ = modules
    path = tmp_path / "binds.json"
    path.write_text(json.dumps({"arena_bind": {"42": legacy([UID, UID+2], ["旧", "第三"], [10000, 11010],
                                                           room=0, private=True, enabled=False)}}))
    await store.import_legacy(path)
    target = ProviderKey("user", "qq", '["app","group","group"]', "member")
    async with arena_storage.begin() as db:
        user = await resolve(db, target)
        room = await resolve(db, ProviderKey.onebot("group", 111))
    await store.add(user, room, UID+1, "第一", limit=2)
    await store.add(user, room, UID, "新", limit=2)

    async with arena_storage.begin() as db:
        await merge_verified(db, ProviderKey.onebot("user", 42), target)
    result = await store.view(user)

    assert [e.uid for e in result.entries] == [UID+1, UID, UID+2]
    assert not result.enabled and result.choices
    duplicate = result.entries[1]
    assert (duplicate.name, duplicate.notice) == ("新", 11010)
    assert {"name": "旧", "notice": 10000} in duplicate.choices
    with pytest.raises(ValueError, match="太多|上限"):
        await store.add(user, room, UID+3, "第四", limit=2)
    await store.move_group(user, room)
    await store.set_options(user, 2, notice=11010)
    assert (await store.view(user)).enabled
    assert not (await store.view(user)).entries[1].paused


async def test_should_enforce_one_private_slot_across_competing_subscribers(modules, arena_storage):
    from src.platform_identity import ProviderKey, resolve
    store, _ = modules
    async with arena_storage.begin() as db:
        users = [await resolve(db, ProviderKey.onebot("user", n)) for n in (42, 43)]
        room = await resolve(db, ProviderKey.onebot("group", 111))
    for user in users:
        await store.add(user, room, UID, "一", limit=1)
    results = await asyncio.gather(*(store.set_private(u, friend=True, limit=1) for u in users), return_exceptions=True)

    assert sum(isinstance(r, ValueError) and "上限" in str(r) for r in results) == 1
    views = await asyncio.gather(*(store.view(u) for u in users))
    assert sum(v.private and v.enabled for v in views) == 1


def profile(rank):
    return dict(user_name="测试角色", arena_rank=rank, arena_group=2, grand_arena_rank=3, grand_arena_group=4,
                last_login_time=1700000000)


async def test_should_share_requests_honor_priority_and_fence_results_from_an_expired_owner(modules):
    _, jobs = modules
    low = await jobs.submit(UID+1, 10, now=100)
    high, shared = await asyncio.gather(jobs.submit(UID, 4, now=100), jobs.submit(UID, 3, now=100))
    assert high == shared
    first = await jobs.claim("account-a", "process-a", now=100)
    assert first.uid == UID and await jobs.claim("account-a", "process-b", now=101) is None
    later = 100 + jobs.LEASE_SECONDS + 1
    replacement = await jobs.claim("account-a", "process-b", now=later)

    assert replacement.request_id == high
    assert await jobs.finish(first, profile(8), now=later) is None
    assert await jobs.finish(replacement, profile(10), now=later) == []
    assert await jobs.result(high) == ("ok", profile(10))
    assert (await jobs.claim("account-a", "process-b", now=later+1)).request_id == low


async def test_should_record_each_real_rank_change_once_and_restore_history_after_restart(modules, arena_storage):
    store, jobs = modules
    for offset, rank in enumerate((10, 9, 10, 9)):
        now = 100 + offset
        await jobs.submit(UID, 3, now=now)
        ticket = await jobs.claim("account", "worker", now=now)
        await jobs.finish(ticket, profile(rank), now=now)
        await jobs.finish(ticket, profile(rank), now=now)
    await arena_storage.kw["bind"].dispose()

    assert [(entry.old, entry.new) for entry in await store.history([UID], limit=10)] == [(10, 9), (9, 10), (10, 9)]


async def test_should_share_a_fresh_manual_observation_with_the_same_poll_round(modules, arena_storage):
    from src.platform_identity import ProviderKey, resolve
    store, jobs = modules
    async with arena_storage.begin() as db:
        user = await resolve(db, ProviderKey.onebot("user", 42))
        room = await resolve(db, ProviderKey.onebot("group", 111))
    await store.add(user, room, UID, "角色", limit=1)
    await jobs.submit(UID, 3)
    ticket = await jobs.claim("account", "worker")
    await jobs.finish(ticket, profile(10))

    await asyncio.gather(jobs.schedule(60, 10, 1), jobs.schedule(60, 10, 1))

    assert await jobs.claim("account", "worker") is None


async def test_should_downgrade_level_three_once_per_game_day_across_schedulers(modules, arena_storage):
    from src.platform_identity import ProviderKey, resolve
    store, _ = modules
    async with arena_storage.begin() as db:
        user = await resolve(db, ProviderKey.onebot("user", 42))
        room = await resolve(db, ProviderKey.onebot("group", 111))
    await store.add(user, room, UID, "角色", limit=1)
    await store.set_options(user, 1, notice=11013)
    await store.reset_options()
    assert (await store.view(user)).entries[0].notice == 11012

    await store.set_options(user, 1, notice=11013)
    await store.reset_options()

    assert (await store.view(user)).entries[0].notice == 11013


async def test_should_keep_other_accounts_working_and_report_a_suspended_login(modules):
    _, jobs = modules
    await jobs.submit(UID, 3)
    ticket = await jobs.claim("first", "worker")
    await jobs.finish(ticket, state="auth", pause=True)
    assert await jobs.availability() == "auth"

    await jobs.submit(UID+1, 4)
    assert await jobs.claim("first", "worker") is None
    next_job = await jobs.claim("second", "another")
    assert next_job.uid == UID+1 and await jobs.availability() == "ready"


async def test_should_allow_a_new_lookup_after_a_timed_out_challenge_is_resumed(modules):
    _, jobs = modules
    first = await jobs.submit(UID, 3, now=100)
    ticket = await jobs.claim("account", "worker", now=100)
    code = await jobs.challenge(ticket, {"gt": "fixture", "challenge": "old", "userid": "p"}, now=100)
    await jobs.finish(ticket, state="verification", pause=True, now=101)
    await jobs.resume("account")

    next_request = await jobs.submit(UID, 3, now=102)
    new = await jobs.claim("account", "worker", now=102)

    assert first != next_request and new.request_id == next_request
    assert not await jobs.answer(code, "obsolete", now=103)


async def test_should_accept_verification_only_for_the_current_account_request(modules):
    _, jobs = modules
    await jobs.submit(UID, 3, now=100)
    await jobs.submit(UID+1, 4, now=100)
    ticket = await jobs.claim("first", "worker", now=100)
    code = await jobs.challenge(ticket, {"gt": "test", "challenge": "first", "userid": "person"}, now=101)
    other = await jobs.claim("second", "worker", now=101)

    assert other.uid == UID+1
    assert (await jobs.result(ticket.request_id))[0] == "verification"
    assert await jobs.answer(code, "human-proof", now=102)
    assert not await jobs.answer(code, "duplicate", now=102)
    assert await jobs.take_answer(ticket, now=102) == "human-proof"
    assert not await jobs.answer(code, "stale", now=103)


async def test_should_use_verified_group_mentions_and_respect_the_target_permission(
    modules, arena_storage, seeded_song_db, qq_transport, monkeypatch,
):
    from types import SimpleNamespace
    import nonebot
    from src import qq_identity as proof
    from src.platform_identity import ProviderKey, resolve
    from src.plugins.nonebot_plugin_pcrjjc.notifications import deliver_pending
    from src.plugins.permission_admin import store as permissions
    from src.plugins.platform_adapter.identity import verified_group
    store, jobs = modules
    bot, calls = qq_transport
    monkeypatch.setitem(nonebot.get_bots(), bot.self_id, bot)
    async def permitted(self, *, group_id):
        return SimpleNamespace(allow_proactive_msg=True)
    monkeypatch.setattr(type(bot), "get_group_bot_state", permitted, raising=False)
    who = proof.OfficialIdentity(bot.self_id, "verified-member", "arena-group")
    await proof.native_group(who)
    async with arena_storage.begin() as db:
        owner = await resolve(db, ProviderKey.onebot("user", 42))
        group = await verified_group(db, who=who)
    await store.add(owner, group, UID, "角色", limit=1)
    await proof.UserBinding.create(app_id=who.app, room=who.group, openid=who.member, qq="42", source="manual")
    async def observe(rank):
        await jobs.submit(UID, 3)
        ticket = await jobs.claim("account", "worker")
        await jobs.finish(ticket, profile(rank))
    await observe(9)
    await observe(10)

    await deliver_pending()
    async with arena_storage.begin() as db:
        await permissions.set_rule(db, "blocked_groups", group, plugin="nonebot_plugin_pcrjjc", enabled=True)
    await observe(11)
    await deliver_pending()

    posted = [body for path, body in calls if path.endswith("/messages")]
    assert len(posted) == 1 and posted[0]["msg_type"] == 2
    content = posted[0]["markdown"]["content"]
    assert "9-&gt;10" in content and '<qqbot-at-user id="verified-member" />' in content


async def test_should_pause_a_rejected_human_login_and_complete_the_next_authorized_read(modules):
    from src.plugins.nonebot_plugin_pcrjjc import query
    from src.plugins.nonebot_plugin_pcrjjc.config import AccountInfo
    from src.plugins.nonebot_plugin_pcrjjc.pcrclient import ApiException
    _, jobs = modules
    attempts = []

    class Game:
        shouldLogin = True

        def __init__(self, account, verifier):
            self.verifier = verifier

        async def login(self):
            _, _, proof = await self.verifier("gt", "challenge", "authorized-test")
            attempts.append(proof)
            if proof == "expired":
                raise ApiException("需要重新验证", 200000)
            self.shouldLogin = False

        async def callapi(self, endpoint, payload):
            return {"user_info": profile(10)}

    async def complete_challenge(proof):
        async with asyncio.timeout(8):
            while not (checks := await jobs.pending_checks()):
                await asyncio.sleep(.05)
            account, request, code, _ = checks[0]
            assert await jobs.answer(code, proof)
            while True:
                state, _ = await jobs.result(request)
                if state in ("ok", "unavailable") or (state == "verification" and
                        any(r is None for _, r, _, _ in await jobs.pending_checks())):
                    return account, state
                await asyncio.sleep(.05)

    service = query.QueryService([AccountInfo(account="fixture", password="unused")], client_factory=Game)
    await service.start()
    try:
        await jobs.submit(UID, 3)
        account, rejected = await complete_challenge("expired")
        assert rejected == "verification" and await jobs.resume(account)

        retry = await jobs.submit(UID, 3)
        _, accepted = await complete_challenge("confirmed")

        assert (accepted, await jobs.result(retry), attempts) == ("ok", ("ok", profile(10)), ["expired", "confirmed"])
    finally:
        await service.stop()
