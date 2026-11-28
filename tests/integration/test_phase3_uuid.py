import json
from types import SimpleNamespace

import nonebot
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from nonebot.drivers import Response

from tests.fixtures.qq import qq_message
from tests.fixtures.song_seed import MAI_SONG_ID


async def test_should_keep_alias_requests_and_receipts_when_official_identities_are_linked(
    app, seeded_song_db, qq_transport, loaded_chiffon_bot,
):
    from arcade_helper.storage.tortoise.alias_models import AliasRequest
    from src import qq_identity as links

    bot, replies = qq_transport
    dm = qq_message(False, f"/arcade.alias add maimai {MAI_SONG_ID} 私聊别名")
    group = qq_message(True, f"/arcade.alias add maimai {MAI_SONG_ID} 群内别名")
    private, member = [links.OfficialIdentity.from_event(bot, e) for e in (dm, group)]
    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(bot, dm)
        ctx.receive_event(bot, group)
    pending = await AliasRequest.all().order_by("id")
    assert [r.payload["text"] for r in pending] == ["私聊别名", "群内别名"]

    await links.confirm_link(await links.issue_link(private, member), member)
    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(bot, group)
        ctx.receive_event(bot, qq_message(False, f"/arcade.alias withdraw {pending[1].id} 1"))

    assert await AliasRequest.all().order_by("id").values_list("status", flat=True) == ["pending", "withdrawn"]
    assert replies[-1][1]["content"] == "已撤回请求"


async def test_should_refuse_a_claim_with_duplicate_historical_friend_codes(seeded_song_db, qq_transport):
    from arcade_helper.storage.tortoise.models import ProviderAccount, User, UserAccount
    from src import qq_identity as links

    bot, _ = qq_transport
    who = links.OfficialIdentity.from_event(bot, qq_message(False, ""))
    owners = []
    for platform, key in [("qq", "13456"), ("qq_official", who.key)]:
        owner = await User.create()
        owners.append(owner.id)
        await UserAccount.create(platform=platform, account_key=key, user=owner)
        await ProviderAccount.create(provider="lxns", account_key="historical-" + platform,
            account_json={"maimai_friend_code": "10000000342"}, user=owner)
    code = await links.issue_account("13456", who)

    with pytest.raises(links.BindingError, match="好友码"):
        await links.confirm_account(code, who)

    assert await links.legacy_user(who) is None
    assert await ProviderAccount.all().order_by("id").values_list("user_id", flat=True) == owners


async def test_should_recheck_the_native_group_role_and_uuid_permission_on_each_web_request(
    app, seeded_song_db, qq_transport, uuid_storage, monkeypatch,
):
    from src import qq_identity as links
    from src.plugins import management
    from src.plugins.permission_admin import store
    from src.plugins.platform_adapter.identity import subjects_for_event
    from src.plugins.priconne.clanbattle import web

    bot, _ = qq_transport
    group_event, dm = qq_message(True, ""), qq_message(False, "")
    who = links.OfficialIdentity.from_event(bot, group_event)
    private = links.OfficialIdentity.from_event(bot, dm)
    await links.confirm_link(await links.issue_link(private, who), who)
    subjects = await subjects_for_event(bot, group_event)
    async with uuid_storage.begin() as db:
        connection = await db.connection()
        for table in store.TABLES:
            await connection.run_sync(lambda c: table.create(c, checkfirst=True))
    role = "admin"
    async def qq_api(req):
        path = req.url.path
        if path.endswith("getAppAccessToken"):
            data = {"access_token": "fixture", "expires_in": 7200}
        elif path == "/v2/groups/group-007/bot_state":
            data = dict(member_openid="bot", joined_at="2026-01-01T00:00:00Z",
                        allow_proactive_msg=False, recv_msg_setting="all", member_role="member")
        elif path == "/v2/groups/group-007/members/member-A":
            data = dict(member_openid="member-A", username="测试成员", member_role=role, bot=False)
        elif path.endswith("/messages"):
            data = {"id": "reply"}
        else:
            return Response(404)
        return Response(200, content=json.dumps(data).encode())
    monkeypatch.setattr(bot.adapter, "request", qq_api)
    monkeypatch.setattr(web, "get_bot", lambda _: bot)
    for name, value in {"management_web_enabled": True, "management_web_relay_url": "https://fixture.invalid",
                        "management_web_relay_token": "x" * 32}.items():
        monkeypatch.setattr(management.config, name, value)
    sessions = management.portal.sessions
    issued = []
    async def open_link(page_path, **identity):
        issued.append(sessions.issue(**identity))
        return "https://fixture.invalid/"
    monkeypatch.setattr(management, "bridge", SimpleNamespace(open=open_link))
    api = FastAPI()
    api.include_router(management.portal.router)
    try:
        async with app.test_matcher(management.command) as ctx:
            ctx.receive_event(bot, qq_message(False, f"/管理后台 公会战 {subjects.group}"))
        assert len(issued) == 1
        headers = {"Authorization": "Bearer " + issued[0].key}
        path = "/manage/api/clanbattle/settings"
        async with AsyncClient(transport=ASGITransport(app=api), base_url="http://internal", headers=headers) as http:
            response = await http.get(path)
            assert (response.status_code, response.json()["editable"]) == (200, True)
            role = "member"
            assert (await http.post(path, json={"expected": response.json()["settings"], "changes": {"broadcast": False}})).status_code == 403
            assert (await http.get(path, params={"group": subjects.user})).status_code == 403
            async with uuid_storage.begin() as db:
                await store.set_rule(db, "blocked_groups", subjects.group, plugin="priconne", enabled=True)
            assert (await http.get(path)).status_code == 403
            async with uuid_storage.begin() as db:
                await store.set_rule(db, "blocked_groups", subjects.group, plugin="priconne", enabled=False)
                await store.set_rule(db, "blocked_groups", subjects.group, plugin="management", enabled=True)
            assert (await http.get(path)).status_code == 403
    finally:
        for member in issued:
            sessions.revoke(member.key)


async def test_should_list_both_credentials_and_select_a_default_from_the_merged_account(
    app, seeded_song_db, loaded_chiffon_bot, qq_transport,
):
    from arcade_helper.users import PlatformIdentity
    from src import qq_identity as links
    from src.plugins.chiffon_bot.integrations.lxns.client import lxns_client as client

    bot, replies = qq_transport
    dm = qq_message(False, "")
    native = await links.account_identity(bot, dm)
    who = links.OfficialIdentity.from_event(bot, dm)
    for identity, code in [(PlatformIdentity.qq("12345"), "123456"), (native, "234567")]:
        await client.data.users.bind_lxns_by_friend_code(identity=identity, friend_code=code)
        await client.accounts.upsert_provider_credential(provider="lxns", provider_account_key="maimai:" + code,
            credential_key="fixture", credential_method="oauth", credential_json={"fixture": code})
    await links.confirm_account(await links.issue_account("12345", who), who)

    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        for cmd in ["/acc.list", "/acc.default show", "/acc.default set maimai:234567", "/acc.default show"]:
            ctx.receive_event(bot, qq_message(False, cmd))

    outputs = [message["content"] for _, message in replies]
    assert {line.strip() for line in outputs[0].splitlines()[1:]} == {"- maimai:123456  123456", "- maimai:234567  234567"}
    assert "/acc.default set" in outputs[1]
    assert outputs[2] == "默认账号已更新"
    assert "maimai_friend_code: 234567" in outputs[3]
    from arcade_helper.storage.tortoise.models import ProviderCredential
    assert await ProviderCredential.filter(credential_key="fixture").order_by("id").values_list("credential_json", flat=True) == [
        {"fixture": "123456"}, {"fixture": "234567"}]


async def test_should_keep_legacy_default_fallback_when_no_merge_has_required_a_choice(seeded_song_db):
    from arcade_helper.storage.tortoise.models import ProviderAccount, User, UserAccount
    from src.plugins.chiffon_bot.integrations.lxns.client import lxns_client as client

    owner = await User.create()
    await UserAccount.create(user=owner, platform="qq", account_key="12345")
    for key in ("first", "second"):
        await ProviderAccount.create(user=owner, provider="lxns", account_key=key, is_default=False)

    default = await client.accounts.get_default_game_profile("12345")

    assert default.account_key == "second"


async def test_should_upgrade_existing_v6_storage_and_allow_a_second_startup(seeded_song_db):
    from tortoise import Tortoise
    from src.plugins.chiffon_bot.infra.db.migrations import auto_migrate
    from src.plugins.chiffon_bot.infra.db.migrations.version_manager import create_version_table, set_db_version, get_db_version

    db = Tortoise.get_connection("default")
    await db.execute_script("DROP TABLE IF EXISTS lxns_default_choices")
    await create_version_table(db, "sqlite")
    await set_db_version(db, 6, "fixture")

    changed = await auto_migrate(silent=True)
    repeated = await auto_migrate(silent=True)

    assert (changed, repeated, await get_db_version(db)) == (True, False, 8)
    rows = await db.execute_query_dict("SELECT COUNT(*) AS count FROM lxns_default_choices")
    assert rows[0]["count"] == 0


async def test_should_refresh_both_editor_sessions_after_a_claim_and_keep_roles_on_the_login_provider(
    app, seeded_song_db, loaded_chiffon_bot, uuid_storage, qq_transport, monkeypatch,
):
    from arcade_helper.storage.tortoise.models import User, UserAccount
    from src import qq_identity as links
    from src.plugins import management
    from src.plugins.chiffon_bot import alias_portal
    from src.plugins.permission_admin import store
    from src.plugins.platform_adapter.identity import subjects_for_event

    bot, _ = qq_transport
    old = await User.create()
    await UserAccount.create(user=old, platform="qq", account_key="33445")
    dm = qq_message(False, "/arcade.editor")
    who = links.OfficialIdentity.from_event(bot, dm)
    sessions = []
    def relay(owner):
        async def open_link(**identity):
            identity.pop("page_path", None)
            sessions.append(owner.issue(**identity))
            return "https://fixture.invalid/"
        return SimpleNamespace(open=open_link)
    monkeypatch.setattr(nonebot.get_driver().config, "superusers", {"33445"})
    monkeypatch.setattr(alias_portal, "relay", relay(alias_portal.sessions))
    monkeypatch.setattr(management, "bridge", relay(management.portal.sessions))
    for key, val in {"management_web_enabled": True, "management_web_relay_url": "https://fixture.invalid",
                     "management_web_relay_token": "x" * 32}.items():
        monkeypatch.setattr(management.config, key, val)
    server = FastAPI()
    server.include_router(alias_portal.router)
    server.include_router(management.portal.router)
    try:
        async with app.test_matcher([*loaded_chiffon_bot.matcher, management.command]) as ctx:
            ctx.receive_event(bot, dm)
            ctx.receive_event(bot, qq_message(False, "/管理后台 别名"))
        assert len(sessions) == 2
        endpoints = [(path, {"Authorization": "Bearer " + session.key}) for path, session in zip(
            ("/arcade/aliases/api/me", "/manage/api/aliases/me"), sessions)]
        async with AsyncClient(transport=ASGITransport(app=server), base_url="http://internal") as http:
            for path, headers in endpoints:
                profile = (await http.get(path, headers=headers)).json()
                assert profile["admin"] is False and profile["user_id"] != old.id

            await links.confirm_account(await links.issue_account("33445", who), who)

            for path, headers in endpoints:
                profile = (await http.get(path, headers=headers)).json()
                assert (profile["user_id"], profile["admin"]) == (old.id, False)
            subject = (await subjects_for_event(bot, dm)).user
            async with uuid_storage.begin() as db:
                await store.set_rule(db, "blocked_users", subject, plugin="chiffon_bot", enabled=True)
            for path, headers in endpoints:
                assert (await http.get(path, headers=headers)).status_code == 403
    finally:
        for member in sessions:
            alias_portal.sessions.revoke(member.key)
            management.portal.sessions.revoke(member.key)


async def test_should_pause_onebot_team_commands_and_leave_unrelated_rank_messages_available(
    app, seeded_song_db, loaded_chiffon_bot, monkeypatch,
):
    from datetime import datetime, timedelta, timezone
    from nonebot.adapters.onebot.v11 import Adapter, Bot
    from src.plugins.chiffon_bot.app.commands import event as tournament
    from src.plugins.chiffon_bot.infra.db.models import Event, Team
    from tests.nonebot.test_arcade_queries import _group_event, _finish_capture

    now = datetime.now(timezone.utc)
    historical = await Event.create(name="历史赛", group_id="456", start_time=now-timedelta(days=2), end_time=now-timedelta(days=1))
    await Team.create(event=historical, name="蓝队", scores={"181": 100.5})
    replies = []
    _finish_capture(monkeypatch, tournament, replies)
    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        bot = ctx.create_bot(base=Bot, adapter=ctx.create_adapter(base=Adapter), self_id="10000")
        for index, text in enumerate(("/event.team.join 蓝队", "/event.rank", "历史赛排名")):
            ctx.receive_event(bot, _group_event(text, 300+index))

    assert [response.text for response in replies] == ["赛事已暂停，历届队伍和成绩已保留。"] * 2
    team = await Team.get(name="蓝队")
    assert await team.members.all().count() == 0
    assert team.scores == {"181": 100.5}


async def test_should_stop_alias_submission_when_the_group_uuid_is_blocked(
    app, seeded_song_db, uuid_storage, loaded_chiffon_bot, qq_transport,
):
    from arcade_helper.storage.tortoise.alias_models import AliasRequest
    from src.plugins.permission_admin import store
    from src.plugins.platform_adapter.identity import subjects_for_event

    bot, replies = qq_transport
    event = qq_message(True, f"/arcade.alias add maimai {MAI_SONG_ID} 群禁用")
    room = (await subjects_for_event(bot, event)).group
    async with uuid_storage.begin() as db:
        await store.set_rule(db, "blocked_groups", room, enabled=True, plugin="chiffon_bot")

    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(bot, event)

    assert await AliasRequest.all().count() == 0
    assert replies == []


async def test_should_isolate_equal_provider_ids_from_different_apps_until_verified(seeded_song_db, uuid_storage):
    from src import qq_identity as links
    from src.platform_identity import ProviderKey, merge_verified
    from src.plugins.chiffon_bot.integrations.lxns.client import lxns_client as client

    event = SimpleNamespace(get_user_id=lambda: "same-user")
    bots = [SimpleNamespace(self_id=app, adapter=SimpleNamespace(get_name=lambda: "fixture")) for app in ("A", "B")]
    first, second = [await links.account_identity(bot, event) for bot in bots]
    await client.data.users.bind_lxns_by_friend_code(identity=first, friend_code="123456")
    assert first.account_key != second.account_key
    assert await client.data.users.list_lxns_accounts(second) == []

    async with uuid_storage.begin() as db:
        await merge_verified(db, ProviderKey("user", "fixture", "A", "same-user"), ProviderKey("user", "fixture", "B", "same-user"))
    current = await links.account_identity(bots[1], event)

    assert [a.account_key for a in await client.data.users.list_lxns_accounts(current)] == ["maimai:123456"]


