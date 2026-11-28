import json
import re

import nonebot
import pytest
from nonebot.drivers import Response

from tests.conftest import load_nonebot_plugin
from tests.fixtures.qq import qq_message


async def test_should_preserve_v4_group_routes_and_manually_bound_users_on_repeated_upgrade(seeded_song_db):
    from tortoise import Tortoise
    from arcade_helper.storage.tortoise.models import User, UserAccount
    from src import qq_identity as links
    from src.plugins.chiffon_bot.infra.db.migrations.auto_migrate import migrate_v5

    db = Tortoise.get_connection("default")
    await db.execute_script("""
        CREATE TABLE IF NOT EXISTS qq_group_bindings (
            legacy_group VARCHAR(32) PRIMARY KEY, app_id VARCHAR(64), group_openid VARCHAR(128),
            legacy_bot VARCHAR(32), legacy_member VARCHAR(128), delivery VARCHAR(12));
        INSERT INTO qq_group_bindings VALUES ('34567', 'old-app', 'old-room', '111', 'member-bot', 'onebot');
    """)
    owner = await User.create()
    who = links.OfficialIdentity("old-app", "person", "old-room")
    await UserAccount.create(user=owner, platform="qq", account_key="45678")
    await UserAccount.create(user=owner, platform="qq_official", account_key=who.key,
                             account_json={"legacy_qq": "45678"})

    await migrate_v5(db)
    await migrate_v5(db)

    route = await links.group_for(who)
    assert (route.legacy_group, route.legacy_bot, route.legacy_member, route.delivery) == (
        "34567", "111", "member-bot", "onebot",
    )
    assert await links.legacy_user(who) == "45678"
    assert await links.member_for_qq("45678", route) == "person"


async def test_should_bind_and_list_lxns_in_a_new_official_dm(app, seeded_song_db, qq_transport, loaded_chiffon_bot):
    from arcade_helper.storage.tortoise.models import UserAccount

    bot, replies = qq_transport
    code = "100020003000400"

    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(bot, qq_message(False, f"/acc.bind {code}"))
        ctx.receive_event(bot, qq_message(False, "/acc.list"))

    assert [r["content"] for _, r in replies if r.get("content", "").startswith("已绑定账号")] == [
        f"已绑定账号：\n- maimai:{code} *  {code}"
    ]
    assert await UserAccount.filter(platform="qq").count() == 0


async def test_should_link_an_official_group_member_only_after_the_target_confirms(
    uuid_storage, app, seeded_song_db, qq_transport, loaded_chiffon_bot, loaded_openid,
):
    from src.qq_identity import OfficialIdentity
    from arcade_helper.storage.tortoise.models import UserAccount

    bot, replies = qq_transport
    target = OfficialIdentity(bot.self_id, "member-A", "group-007")
    async with app.test_matcher([*loaded_openid.matcher, *loaded_chiffon_bot.matcher]) as ctx:
        ctx.receive_event(bot, qq_message(False, "/acc.bind 100020003000400"))
        ctx.receive_event(bot, qq_message(False, "/openid link " + target.key))
    codes = re.findall(r"/openid link-confirm ([\w-]{24})", replies[-1][1]["content"])
    assert len(codes) == 1
    command = "/openid link-confirm " + codes[0]
    other = qq_message(True, command)
    other.author.member_openid = "another-member"

    async with app.test_matcher([*loaded_openid.matcher, *loaded_chiffon_bot.matcher]) as ctx:
        ctx.receive_event(bot, other)
        ctx.receive_event(bot, qq_message(True, command))
        ctx.receive_event(bot, qq_message(True, "/acc.list"))

    assert await UserAccount.filter(platform="qq").count() == 0
    assert not await UserAccount.filter(account_key=OfficialIdentity(bot.self_id, "another-member", "group-007").key).exists()
    assert replies[-1][1]["content"] == "已绑定账号：\n- maimai:100020003000400 *  100020003000400"


async def test_should_deliver_restored_calendar_to_a_new_official_room(
    app, calendar_storage, seeded_song_db, qq_transport, monkeypatch, tmp_path,
):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import time
    from src.qq_identity import GroupBinding

    plugin = load_nonebot_plugin("src.plugins.kanna_note", "kanna_note")
    import src.plugins.kanna_note as calendar
    from src.plugins.kanna_note import handle, util

    bot, replies = qq_transport
    monkeypatch.setattr(util, "DATA_PATH", tmp_path / "schedules.json")
    now = datetime(2026, 11, 26, 18, 42, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp()
    monkeypatch.setattr(time, "time", lambda: now)
    event = qq_message(True, "/日程提醒设置 18:42")
    event.author.member_role = "admin"

    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(bot, event)

    assert [reply["content"] for _, reply in replies] == ["日程推送时间已设置为: 18:42"]
    room = await GroupBinding.get(app_id=bot.self_id, group_openid="group-007")
    assert room.legacy_group is None
    await calendar_storage.kw["bind"].dispose()
    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(bot, qq_message(True, "/日程提醒状态"))
    assert "18:42" in replies[-1][1]["content"]
    posted = []

    async def qq_api(req):
        if req.url.path.endswith("bot_state"):
            result = {"allow_proactive_msg": True, "member_openid": "bot", "member_role": "member",
                      "joined_at": "2026-01-01T00:00:00Z", "recv_msg_setting": "all"}
        elif req.url.path.endswith("getAppAccessToken"):
            result = {"access_token": "fixture", "expires_in": 7200}
        else:
            posted.append((req.url.path, req.json["content"]))
            result = {"id": "delivery"}
        return Response(200, content=json.dumps(result).encode())

    async def rendered_schedule(*, type_):
        return f"日程 {type_}"

    monkeypatch.setattr(bot.adapter, "request", qq_api)
    monkeypatch.setitem(nonebot.get_bots(), bot.self_id, bot)
    monkeypatch.setattr(handle, "get_schedule", rendered_schedule)
    await calendar.startup()
    await calendar.daily_tick()
    await calendar.startup()
    await calendar.daily_tick()

    assert posted == [("/v2/groups/group-007/messages", "日程 cn")]


async def test_should_keep_manual_recovery_available_after_native_accounts_first_use(
    app, seeded_song_db, qq_transport, loaded_chiffon_bot,
):
    from arcade_helper.storage.tortoise import TortoiseAccountStore
    from src import qq_identity as links

    store = TortoiseAccountStore()
    old = await store.upsert_provider_account(identity_platform="qq", identity_account_key="34567",
        provider="lxns", account_key="old-lxns", account_json={}, account_name="已有玩家")
    bot, replies = qq_transport
    who = links.OfficialIdentity(bot.self_id, "000123")
    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(bot, qq_message(False, "/acc.list"))
    assert [reply["content"] for _, reply in replies] == ["尚未绑定 LXNS 账号"]
    request = await links.recovery_request(who, "34567")
    code = await links.issue_recovery(request, bot.self_id, "34567")

    await links.confirm_account(code, who)

    accounts = await store.list_provider_accounts(identity_platform="qq_official", identity_account_key=who.key, provider="lxns")
    assert [(acc.account_key, acc.user_id) for acc in accounts] == [("old-lxns", old.user_id)]
    assert await links.legacy_user(who) == "34567"


async def test_should_attach_a_manual_old_group_to_the_existing_native_subscription(seeded_song_db):
    from src import qq_identity as links

    admin = links.OfficialIdentity("app", "owner", "group")
    original = await links.native_group(admin)
    request = await links.offline_group_request(admin, "12345")

    await links.approve_offline_group(request, "app", "12345")

    restored = await links.group_by_number("12345")
    assert (restored.id, restored.group_openid, restored.delivery) == (original.id, "group", "qq")


async def test_should_refuse_a_second_number_on_linked_official_scopes(seeded_song_db, qq_transport):
    from src import qq_identity as links

    bot, _ = qq_transport
    private = links.OfficialIdentity.from_event(bot, qq_message(False, ""))
    member = links.OfficialIdentity.from_event(bot, qq_message(True, ""))
    await links.confirm_link(await links.issue_link(private, member), member)
    await links.confirm_account(await links.issue_account("12345", private), private)
    conflict = await links.issue_account("98765", member)

    with pytest.raises(links.BindingError):
        await links.confirm_account(conflict, member)

    assert await links.legacy_user(private) == "12345"
    assert await links.legacy_user(member) != "98765"


async def test_should_reject_pending_oauth_if_the_official_identity_changes_owner(seeded_song_db, qq_transport):
    from arcade_helper.core.errors import AccountConflictError
    from arcade_helper.storage.tortoise.models import ProviderAccount
    from src import qq_identity as links
    from src.plugins.chiffon_bot.integrations.lxns.client import lxns_client

    bot, _ = qq_transport
    event = qq_message(False, "")
    identity = await links.account_identity(bot, event)
    who = links.OfficialIdentity.from_event(bot, event)
    await lxns_client.accounts.ensure_user_for_platform(platform="qq", account_key="34567")
    async with lxns_client.accounts.oauth_owner(identity):
        await links.confirm_account(await links.issue_account("34567", who), who)

        with pytest.raises(AccountConflictError, match="归属"):
            await lxns_client.accounts.upsert_provider_account(
                identity_platform=identity.platform, identity_account_key=identity.account_key,
                provider="lxns", account_key="pending-account", account_json={}, account_name="player",
            )

    assert not await ProviderAccount.filter(provider="lxns", account_key="pending-account").exists()


async def test_should_share_the_original_group_members_account_with_a_new_official_dm(seeded_song_db, qq_transport):
    from src import qq_identity as links
    from arcade_helper.storage.tortoise.models import UserAccount

    bot, _ = qq_transport
    private = links.OfficialIdentity.from_event(bot, qq_message(False, ""))
    member = links.OfficialIdentity.from_event(bot, qq_message(True, ""))
    await links.confirm_account(await links.issue_account("23456", member), member)
    owner = await UserAccount.get(platform="qq", account_key="23456")
    code = await links.issue_link(private, member)

    await links.confirm_link(code, member)

    assert await links.legacy_user(private) == "23456"
    assert (await UserAccount.get(platform="qq_official", account_key=private.key)).user_id == owner.user_id


async def test_should_keep_previously_confirmed_official_scopes_together_on_late_manual_claim(seeded_song_db, qq_transport):
    from arcade_helper.storage.tortoise.models import UserAccount
    from src import qq_identity as links
    from src.plugins.chiffon_bot.integrations.lxns.client import lxns_client

    bot, _ = qq_transport
    private = links.OfficialIdentity.from_event(bot, qq_message(False, ""))
    member = links.OfficialIdentity.from_event(bot, qq_message(True, ""))
    old = await lxns_client.accounts.ensure_user_for_platform(platform="qq", account_key="34567")
    await links.confirm_link(await links.issue_link(private, member), member)
    claim = await links.issue_account("34567", private)

    await links.confirm_account(claim, private)

    owners = await UserAccount.filter(platform="qq_official", account_key__in=[private.key, member.key]).values_list("user_id", flat=True)
    assert owners == [old, old]


async def test_should_preserve_distinct_game_accounts_and_require_default_selection_after_a_claim(seeded_song_db, qq_transport):
    from arcade_helper.storage.tortoise.models import ProviderAccount
    from src import qq_identity as links
    from src.plugins.chiffon_bot.integrations.lxns.client import lxns_client

    bot, _ = qq_transport
    event = qq_message(False, "")
    identity = await links.account_identity(bot, event)
    who = links.OfficialIdentity.from_event(bot, event)
    store = lxns_client.accounts
    async def bind(platform, key, account):
        return await store.upsert_provider_account(identity_platform=platform, identity_account_key=key,
            provider="lxns", account_key=account, account_name=account, account_json={})
    native = await bind(identity.platform, identity.account_key, "new-lxns")
    old = await bind("qq", "34567", "legacy-lxns")
    native_id = (await ProviderAccount.get(account_key=native.account_key)).id
    old_id = (await ProviderAccount.get(account_key=old.account_key)).id
    code = await links.issue_account("34567", who)

    await links.confirm_account(code, who)
    await links.confirm_account(code, who)

    from arcade_helper.core.errors import AccountConflictError
    from src.plugins.platform_adapter.identity import subjects_for_event
    identity = await links.account_identity(bot, event)
    subject = (await subjects_for_event(bot, event)).user
    assert (identity.platform, identity.account_key) == ("uuid", subject)
    assert await links.legacy_user(who) == "34567"
    rows = await ProviderAccount.all().order_by("id").values_list("id", "user_id", "is_default")
    assert rows == [(native_id, old.user_id, False), (old_id, old.user_id, False)]
    keys = dict(identity_platform=identity.platform, identity_account_key=subject, provider="lxns")
    with pytest.raises(AccountConflictError, match="/acc.default set"):
        await store.get_default_game_profile_for_identity(**keys)
    await store.set_default_provider_account(**keys, account_key="new-lxns")
    assert (await ProviderAccount.get(is_default=True)).id == native_id


async def test_should_show_completed_official_links_before_a_legacy_number_is_claimed(
    app, seeded_song_db, qq_transport, loaded_openid,
):
    from src import qq_identity as links

    bot, replies = qq_transport
    private = links.OfficialIdentity.from_event(bot, qq_message(False, ""))
    member = links.OfficialIdentity.from_event(bot, qq_message(True, ""))
    await links.confirm_link(await links.issue_link(private, member), member)

    async with app.test_matcher(list(loaded_openid.matcher)) as ctx:
        ctx.receive_event(bot, qq_message(False, "/openid status"))
        ctx.receive_event(bot, qq_message(True, "/openid status"))

    dm, group = [r["content"] for _, r in replies]
    assert "已关联 1 个群成员身份" in dm
    assert "已关联官方私聊" in group


async def test_should_record_the_manual_recovery_source_after_the_operator_verifies_an_account(seeded_song_db):
    from src import qq_identity as links

    who = links.OfficialIdentity("app", "operator-verified")
    request = await links.recovery_request(who, "34567")
    challenge = await links.issue_recovery(request, who.app, "34567")

    await links.confirm_account(challenge, who)

    row = await links.UserBinding.get(app_id="app", room="", openid=who.member)
    assert (row.qq, row.source) == ("34567", "recovery")
    assert row.recorded_at.utcoffset().total_seconds() == 0


async def test_should_apply_the_verified_qq_to_scopes_manually_linked_before_a_late_claim(seeded_song_db, qq_transport):
    from src import qq_identity as links

    bot, _ = qq_transport
    private = links.OfficialIdentity.from_event(bot, qq_message(False, ""))
    member = links.OfficialIdentity.from_event(bot, qq_message(True, ""))
    unrelated = links.OfficialIdentity(member.app, member.member, "another-group")
    await links.confirm_link(await links.issue_link(private, member), member)
    challenge = await links.issue_account("34567", private)

    await links.confirm_account(challenge, private)

    assert [await links.legacy_user(who) for who in (private, member, unrelated)] == ["34567", "34567", None]

