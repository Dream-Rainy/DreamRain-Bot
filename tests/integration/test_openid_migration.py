import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from arcade_helper.storage.tortoise import TortoiseAccountStore
from arcade_helper.storage.tortoise.models import UserAccount


@pytest.mark.asyncio
async def test_confirmed_identity_reads_the_original_default_account(seeded_song_db):
    from src.qq_identity import OfficialIdentity, confirm_account, issue_account, legacy_user

    store = TortoiseAccountStore()
    old = await store.upsert_provider_account(identity_platform="qq", identity_account_key="23456",
        provider="lxns", account_key="old-default", account_json={}, account_name="原玩家")
    who = OfficialIdentity("app", "0001", "group-a")
    code = await issue_account("23456", who)

    await asyncio.gather(confirm_account(code, who), confirm_account(code, who))

    accounts = await store.list_provider_accounts(identity_platform="qq_official", identity_account_key=who.key, provider="lxns")
    assert [(row.user_id, row.account_key, row.is_default) for row in accounts] == [(old.user_id, "old-default", True)]
    assert await legacy_user(who) == "23456"


@pytest.mark.asyncio
async def test_token_is_bound_to_app_scope_owner_and_expiry(seeded_song_db):
    from src.qq_identity import BindingError, OfficialIdentity, confirm_account, issue_account

    who = OfficialIdentity("app", "001", "room")
    code = await issue_account("12345", who)
    expired = await issue_account("12345", who, now=datetime.now(timezone.utc) - timedelta(hours=1))

    for other in (OfficialIdentity("other", "001", "room"), OfficialIdentity("app", "001"), OfficialIdentity("app", "001", "elsewhere"), OfficialIdentity("app", "002", "room")):
        with pytest.raises(BindingError):
            await confirm_account(code, other)
    with pytest.raises(BindingError):
        await confirm_account(expired, who)

    assert await UserAccount.filter(platform="qq_official").count() == 0
    await confirm_account(code, who)
    conflicting = await issue_account("99999", who)
    with pytest.raises(BindingError):
        await confirm_account(conflicting, who)
    assert await UserAccount.filter(platform="qq_official").count() == 1


@pytest.mark.asyncio
async def test_group_proof_needs_the_pinned_bot_in_the_enrolled_group(seeded_song_db):
    from src.qq_identity import BindingError, OfficialIdentity, start_group, prepare_group, observe_group, group_by_number

    admin = OfficialIdentity("app", "admin", "group-A")
    request = await start_group("12345", "56789", "onebot-id", "app", "group-A")
    proof = await prepare_group(request, admin, "legacy-member", "official-uin")

    for group, sender in (("99999", "official-uin"), ("12345", "bystander")):
        assert not await observe_group(proof, group, sender)
    assert await group_by_number("12345") is None
    assert await observe_group(proof, "12345", "official-uin")

    route = await group_by_number("12345")
    assert (route.app_id, route.group_openid, route.legacy_member, route.delivery) == ("app", "group-A", "legacy-member", "qq")
    other = await start_group("67890", "56789", "onebot-id", "app", "group-A")
    collision = await prepare_group(other, admin, "legacy-member", "official-uin")
    with pytest.raises(BindingError):
        await observe_group(collision, "67890", "official-uin")


@pytest.mark.asyncio
async def test_live_mention_requires_the_registered_sender_and_the_requesting_member(seeded_song_db):
    from src.qq_identity import (OfficialIdentity, start_group, prepare_group, observe_group,
        begin_mention, confirm_mention, legacy_user)

    member = OfficialIdentity("app", "human", "room")
    g = await start_group("12345", "56789", "onebot", "app", "room")
    challenge = await prepare_group(g, OfficialIdentity("app", "admin", "room"), "old-bot-member", "official-uin")
    await observe_group(challenge, "12345", "official-uin")
    route, code = await begin_mention(member, "56789")

    assert route.legacy_group == "12345"
    for sender, targets in (("stranger", ["human"]), ("old-bot-member", []), ("old-bot-member", ["other"]), ("old-bot-member", ["human", "another"])):
        assert not await confirm_mention(code, OfficialIdentity("app", sender, "room"), targets)
    assert await legacy_user(member) is None
    assert await confirm_mention(code, OfficialIdentity("app", "old-bot-member", "room"), ["human"])
    assert await legacy_user(member) == "56789"


async def test_one_legacy_account_may_link_distinct_scopes_but_only_one_person_per_scope(seeded_song_db):
    from src import qq_identity as links

    first = links.OfficialIdentity("app", "first", "room")
    other = links.OfficialIdentity("app", "second", "room")
    private = links.OfficialIdentity("app", "c2c-person")
    for who in (first, private):
        await links.confirm_account(await links.issue_account("12345", who), who)
    code = await links.issue_account("12345", other)

    with pytest.raises(links.BindingError):
        await links.confirm_account(code, other)
    assert [await links.legacy_user(who) for who in (first, private, other)] == ["12345", "12345", None]


async def test_online_group_proof_can_add_the_old_bot_to_an_existing_manual_group(seeded_song_db):
    from src import qq_identity as links
    admin = links.OfficialIdentity("app", "admin", "room")
    code = await links.offline_group_request(admin, "12345")
    await links.approve_offline_group(code, "app", "12345")
    await links.GroupBinding.filter(legacy_group="12345").update(delivery="qq")
    request = await links.start_group("12345", "56789", "111", "app", "room")
    proof = await links.prepare_group(request, admin, "old-member", "222")

    await links.observe_group(proof, "12345", "222", "111")

    route = await links.group_for(admin)
    assert (route.legacy_bot, route.legacy_member, route.delivery) == ("111", "old-member", "qq")


async def test_equal_private_openid_uses_the_unambiguous_verified_number_in_the_same_app(seeded_song_db, uuid_storage):
    from src import qq_identity as links
    from src.plugins.platform_adapter.identity import verified_user
    from src.platform_identity import active

    member = links.OfficialIdentity("app-A", "equal-id", "group-A")
    private = links.OfficialIdentity(member.app, member.member)
    await links.confirm_account(await links.issue_account("12345", member), member)
    async with uuid_storage.begin() as db:
        member_uuid = await verified_user(db, who=member)

    number = await links.legacy_user(private)
    async with uuid_storage.begin() as db:
        private_uuid = await verified_user(db, who=private)
        assert await active(db, member_uuid, "user") == private_uuid

    assert number == "12345"
    assert await links.legacy_user(links.OfficialIdentity("app-B", member.member)) is None
    assert await links.legacy_user(links.OfficialIdentity(member.app, "another-id")) is None


async def test_equal_private_openid_preserves_historical_conflicts_and_explicit_private_ownership(seeded_song_db):
    from src import qq_identity as links

    private = links.OfficialIdentity("app-A", "equal-id")
    for group, number in [("A", "12345"), ("B", "67890")]:
        await links.UserBinding.create(app_id=private.app, room=group, openid=private.member, qq=number, source="manual")

    assert await links.legacy_user(private) is None
    await links.UserBinding.filter(room="B").delete()
    await links.confirm_account(await links.issue_account("12345", links.OfficialIdentity("app-A", "older-dm-id")),
                                links.OfficialIdentity("app-A", "older-dm-id"))
    assert await links.legacy_user(private) is None


async def test_a_private_claim_cannot_replace_the_owner_of_an_equal_verified_group_openid(seeded_song_db):
    from src import qq_identity as links

    group = links.OfficialIdentity("app", "same", "room")
    private = links.OfficialIdentity("app", "same")
    await links.confirm_account(await links.issue_account("12345", group), group)
    attempt = await links.issue_account("54321", private)

    with pytest.raises(links.BindingError):
        await links.confirm_account(attempt, private)

    assert await links.legacy_user(private) == await links.legacy_user(group) == "12345"
