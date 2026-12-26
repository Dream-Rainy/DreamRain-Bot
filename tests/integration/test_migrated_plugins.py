import pytest
from tests.fixtures.qq import qq_message


async def connected_group(bot, event):
    from src import qq_identity as links
    who = links.OfficialIdentity.from_event(bot, event)
    code = await links.start_group("12345", "56789", "11111", who.app, who.group)
    proof = await links.prepare_group(code, links.OfficialIdentity(who.app, "admin", who.group), "old-bot", "22222")
    await links.observe_group(proof, "12345", "22222")
    await links.GroupBinding.filter(legacy_group="12345").update(delivery="qq")
    await links.confirm_account(await links.issue_account("56789", who), who)


async def test_group_permission_applies_the_old_group_block(seeded_song_db, qq_transport, monkeypatch, tmp_path):
    from src.plugins.permission_admin.core import PermissionManager
    from src.qq_identity import resolve_event

    bot, _ = qq_transport
    event = qq_message(True, "/event.list")
    await connected_group(bot, event)
    manager = PermissionManager()
    monkeypatch.setattr(bot.config, "permission_admin_path", str(tmp_path / "permissions.json"))
    manager.block_in_group("chiffon_bot", 12345)
    await resolve_event(bot, event)

    assert not await manager.is_event_allowed("chiffon_bot", bot, event)


async def test_calendar_reads_the_legacy_group_configuration(app, calendar_storage, seeded_song_db, qq_transport, monkeypatch, tmp_path):
    import json
    from tests.conftest import load_nonebot_plugin
    plugin = load_nonebot_plugin("src.plugins.kanna_note", "kanna_note")
    import src.plugins.kanna_note as calendar
    bot, sent = qq_transport
    event = qq_message(True, "/日程提醒状态")
    await connected_group(bot, event)
    from src.plugins.kanna_note import util
    path = tmp_path / "schedule_push.json"
    path.write_text(json.dumps({"12345": {"server_list": ["cn"], "hour": 18, "minute": 42}}))
    monkeypatch.setattr(util, "DATA_PATH", path)
    await calendar.startup()

    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(bot, event)

    assert len(sent) == 1 and "18:42" in sent[0][1]["content"]


async def test_lxns_rebind_cannot_change_another_users_provider_owner(seeded_song_db):
    from src.plugins.chiffon_bot.integrations.lxns.client import lxns_client
    from arcade_helper.core.errors import AccountConflictError
    store = lxns_client.accounts
    values = dict(provider="lxns", account_key="existing", account_name="old", account_json={})
    await store.upsert_provider_account(identity_platform="qq", identity_account_key="56789", **values)

    with pytest.raises(AccountConflictError):
        await store.upsert_provider_account(identity_platform="qq", identity_account_key="99999", **values)

    rows = await store.list_provider_accounts(identity_platform="qq", identity_account_key="56789", provider="lxns")
    assert [(r.account_key, r.is_default) for r in rows] == [("existing", True)]


@pytest.mark.parametrize("allowed", [True, False])
async def test_a_claimed_groups_push_uses_the_official_target_only_when_permitted(seeded_song_db, qq_transport, monkeypatch, allowed):
    from nonebot.drivers import Response
    from src.plugins.platform_adapter.sender import send_bound_group

    bot, _ = qq_transport
    await connected_group(bot, qq_message(True, "/openid"))
    outgoing = []
    async def transport(req):
        if req.url.path.endswith("getAppAccessToken"):
            return Response(200, content=b'{"access_token":"temporary","expires_in":7200}')
        outgoing.append(req.url.path)
        if req.url.path.endswith("bot_state"):
            import json
            return Response(200, content=json.dumps({"member_openid":"this-bot","joined_at":"2026-01-01T00:00:00Z",
                "allow_proactive_msg":allowed,"recv_msg_setting":"all","member_role":"member"}).encode())
        return Response(200, content=b'{"id":"sent"}')
    monkeypatch.setattr(bot.adapter, "request", transport)
    if allowed:
        await send_bound_group("12345", "开战", preferred=bot)
    else:
        with pytest.raises(ValueError, match="主动"):
            await send_bound_group("12345", "开战", preferred=bot)
    base = "/v2/groups/group-007/"
    assert outgoing == [base + "bot_state"] + ([base + "messages"] if allowed else [])


async def test_arena_moves_an_existing_subscription_to_the_original_group(app, arena_storage, seeded_song_db, qq_transport, monkeypatch, tmp_path):
    import json
    import nonebot
    from tests.conftest import load_nonebot_plugin

    monkeypatch.setattr(nonebot.get_driver().config, "superusers", {"12345"})
    plugin = load_nonebot_plugin("src.plugins.nonebot_plugin_pcrjjc", "nonebot_plugin_pcrjjc")
    from src.plugins.nonebot_plugin_pcrjjc import subscriptions
    from src.plugins.platform_adapter.identity import subjects_for_event
    path = tmp_path / "binds.json"
    source = {"56789": {"gid": 99999, "private": True, "notice_on": False,
                        "pcrid": [1000000000001], "pcrName": ["原昵称"], "noticeType": [11010]}}
    path.write_text(json.dumps({"arena_bind": source}))
    await subscriptions.import_legacy(path)
    bot, sent = qq_transport
    event = qq_message(True, "/在本群推送")
    await connected_group(bot, event)

    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(bot, event)

    assert [data["content"] for _, data in sent] == ["设置成功！已为您开启推送。"]
    owner = await subjects_for_event(bot, event)
    saved = await subscriptions.view(owner.user)
    assert (saved.group_uuid, saved.private, saved.enabled) == (owner.group, False, True)
    assert json.loads(path.read_text())["arena_bind"] == source


async def test_autopcr_queries_the_verified_legacy_account(app, uuid_storage, seeded_song_db, qq_transport, monkeypatch):
    from tests.conftest import load_nonebot_plugin
    plugin = load_nonebot_plugin("src.plugins.autopcr", "autopcr")
    from src.plugins.autopcr import handlers as daily
    from src.plugins.autopcr.remote import RemoteResult, RemoteMessage

    async def records(*, qq):
        return RemoteResult([RemoteMessage(kind="text", text="日常记录 " + qq)])
    async def user_info(qq):
        return {"qq": qq}
    monkeypatch.setattr(daily.remote, "user_info", user_info)
    monkeypatch.setattr(daily.remote, "daily_records", records)
    bot, sent = qq_transport
    event = qq_message(True, "/#日常记录")
    await connected_group(bot, event)

    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(bot, event)

    assert [data["content"] for _, data in sent] == ["日常记录 56789"]


@pytest.mark.parametrize("qq", ["56789", "98765"])
async def test_game_profile_matches_the_existing_lxns_owner_across_provider_key_formats(seeded_song_db, qq):
    from arcade_helper.core.errors import AccountConflictError
    from arcade_helper.users import PlatformIdentity
    from src.plugins.chiffon_bot.integrations.lxns.client import lxns_client
    from src import qq_identity as links

    store = lxns_client.accounts
    code = "123400005678"
    await store.upsert_provider_account(identity_platform="qq", identity_account_key="56789",
        provider="lxns", account_key="oa:original", account_name="old", account_json={})
    await store.upsert_game_profile(provider="lxns", account_key="oa:original", maimai_friend_code=code)
    who = links.OfficialIdentity("test-app", "person")
    await links.confirm_account(await links.issue_account(qq, who), who)
    bind = lxns_client.data.users.bind_lxns_by_friend_code(identity=PlatformIdentity("qq_official", who.key), friend_code=code)

    if qq == "56789":
        assert (await bind).lxns_account_key == "oa:original"
    else:
        with pytest.raises(AccountConflictError):
            await bind
    rows = await store.list_provider_accounts(identity_platform="qq", identity_account_key="56789", provider="lxns")
    assert [(r.account_key, r.is_default) for r in rows] == [("oa:original", True)]


async def test_ended_event_preserves_historical_scores_and_members_when_registration_is_attempted(app, seeded_song_db, qq_transport, loaded_chiffon_bot):
    from datetime import datetime, timedelta, timezone
    from arcade_helper.storage.tortoise.models import User
    from src.plugins.chiffon_bot.infra.db.models import Event, Team

    bot, sent = qq_transport
    event = qq_message(True, "/event.team.join 蓝队")
    await connected_group(bot, event)
    now = datetime.now(timezone.utc)
    contest = await Event.create(name="原群赛事", group_id="12345", start_time=now, end_time=now + timedelta(days=1))
    team = await Team.create(name="蓝队", event=contest)
    historical = await User.create()
    await team.members.add(historical)
    team.scores = {"song": {"achievements": 100.5}}
    await team.save()
    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(bot, event)

    assert await team.members.all().values_list("id", flat=True) == [historical.id]
    assert (await Team.get(id=team.id)).scores == {"song": {"achievements": 100.5}}
    body = sent[-1][1]
    reply_text = body["markdown"]["content"] if body.get("msg_type") == 2 else body["content"]
    assert "赛事已暂停" in reply_text


async def test_scheduled_feature_disabled_on_the_selected_protocol_cannot_send(seeded_song_db, qq_transport, monkeypatch):
    from src.plugins.platform_adapter.sender import send_bound_group
    from src.qq_identity import BindingError

    bot, sent = qq_transport
    await connected_group(bot, qq_message(True, "/openid"))
    monkeypatch.setattr(bot.config, "plugin_adapters", {"calendar": ["onebot.v11"]}, raising=False)

    with pytest.raises(BindingError, match="calendar"):
        await send_bound_group("12345", "日程", preferred=bot, feature="calendar")
    assert sent == []


async def test_management_checks_the_current_role_of_the_mapped_member(app, seeded_song_db, qq_transport, monkeypatch):
    import json
    import nonebot
    from fastapi import HTTPException
    from nonebot.drivers import Response
    nonebot.require("src.plugins.management")
    from src.plugins.management import portal
    from src.plugins.priconne.clanbattle.web import group_access
    bot, _ = qq_transport
    await connected_group(bot, qq_message(True, "/openid"))
    monkeypatch.setitem(nonebot.get_bots(), bot.self_id, bot)
    role = "admin"
    async def transport(request):
        path = request.url.path
        if path.endswith("getAppAccessToken"):
            return Response(200, content=b'{"access_token":"fixture","expires_in":7200}')
        if path == "/v2/groups/group-007/bot_state":
            data = dict(member_openid="bot", joined_at="2026-01-01T00:00:00Z", allow_proactive_msg=False,
                        recv_msg_setting="all", member_role="member")
        elif path == "/v2/groups/group-007/members/member-A":
            data = dict(member_openid="member-A", username="测试", member_role=role, bot=False)
        else:
            return Response(404)
        return Response(200, content=json.dumps(data).encode())
    monkeypatch.setattr(bot.adapter, "request", transport)
    member = portal.sessions.issue(platform_id="private-person", legacy_qq="56789", adapter="qq",
                                  bot_id=bot.self_id, label="测试")
    try:
        assert (await group_access(member, 12345, write=True))[1] is True
        role = "member"
        with pytest.raises(HTTPException) as denied:
            await group_access(member, 12345, write=True)
        assert denied.value.status_code == 403
    finally:
        portal.sessions.revoke(member.key)
