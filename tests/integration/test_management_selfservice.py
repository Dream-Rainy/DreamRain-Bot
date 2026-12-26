from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from types import SimpleNamespace

import nonebot
import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from nonebot.adapters.qq import Adapter as QQAdapter, Bot as QQBot
from nonebot.adapters.qq.config import BotInfo
from nonebot.adapters.qq.event import InteractionCreateEvent
from nonebot.adapters.qq.models import User


def _make_interaction_event(
    *,
    interaction_id: str,
    app_id: str,
    group_openid: str,
    member_openid: str,
    button_data: str,
) -> InteractionCreateEvent:
    return InteractionCreateEvent.model_validate(
        {
            "id": interaction_id,
            "application_id": app_id,
            "type": 11,
            "data": {
                "resolved": {
                    "button_data": button_data,
                    "button_id": "btn-1",
                },
                "type": 11,
            },
            "chat_type": 1,
            "scene": "group",
            "version": 1,
            "group_openid": group_openid,
            "group_member_openid": member_openid,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
    )


@pytest_asyncio.fixture
async def selfservice_env(app, seeded_song_db, uuid_storage, monkeypatch):
    nonebot.require("src.plugins.management")
    from src.plugins import management
    from src.plugins.management import selfservice_adapter
    from src.plugins.permission_admin.core import get_permission_manager
    from src.plugins.platform_adapter import identity
    from src.plugins.priconne import credentials

    management.portal.sessions.clear()
    await selfservice_adapter.close()
    monkeypatch.setattr(nonebot.get_driver().config, "superusers", {"999"})
    monkeypatch.setenv("PRICONNE_CREDENTIAL_KEY", "test-selfservice-secret-key-32bytes!")
    credentials._cached_key = None

    permission = get_permission_manager()
    monkeypatch.setattr(permission, "_global_blacklist", set())
    monkeypatch.setattr(permission, "_by_plugin", {})

    api = FastAPI()
    api.include_router(management.portal.router)
    async with AsyncClient(
        transport=ASGITransport(app=api),
        base_url="http://console.internal",
    ) as client:
        async def login_onebot(qq: str):
            async with identity.get_session() as db, db.begin():
                subject = await identity.verified_user(db, number=qq)
            member = management.portal.sessions.issue(
                platform_id=qq,
                adapter="onebot",
                label=f"QQ {qq}",
                bot_id="10000",
                legacy_qq=qq,
                subject=subject,
            )
            client.headers["Authorization"] = "Bearer " + member.key
            return member

        async def login_qq(app_id: str, openid: str, *, legacy_qq: str | None = None):
            from src.qq_identity import OfficialIdentity

            async with identity.get_session() as db, db.begin():
                subject = await identity.verified_user(
                    db, who=OfficialIdentity(app_id, openid, None)
                )
            member = management.portal.sessions.issue(
                platform_id=openid,
                adapter="qq",
                label=f"OpenID {openid[:8]}",
                bot_id=app_id,
                legacy_qq=legacy_qq,
                subject=subject,
            )
            client.headers["Authorization"] = "Bearer " + member.key
            return member

        yield SimpleNamespace(
            client=client,
            portal=management.portal,
            adapter=selfservice_adapter,
            login_onebot=login_onebot,
            login_qq=login_qq,
            sessions=uuid_storage,
        )

    await selfservice_adapter.close()
    management.portal.sessions.clear()


@pytest.mark.asyncio
async def test_selfservice_access_and_lxns_account_lifecycle(selfservice_env, monkeypatch):
    # Arrange
    env = selfservice_env
    from src.plugins.chiffon_bot.integrations.lxns.client import lxns_client

    monkeypatch.setattr(lxns_client.oauth, "redirect_uri", "https://bot.test/oauth/callback")
    monkeypatch.setattr(lxns_client.sse, "relay_url", "")

    async def fake_get_token(code: str):
        assert code == "oauth-secret-code-123"
        return lxns_client.oauth._build_token_result(
            {
                "access_token": "tok-access-1",
                "refresh_token": "tok-refresh-1",
                "expires_in": 3600,
            }
        )

    async def fake_maimai_player(access_token: str):
        return {"data": {"friend_code": 888877776666, "name": "AliceMai"}}

    async def fake_chuni_player(access_token: str):
        return {"data": {"friend_code": 555544443333, "name": "AliceChuni"}}

    monkeypatch.setattr(lxns_client.oauth, "get_token", fake_get_token)
    monkeypatch.setattr(lxns_client.lxns.maimai, "user_player", fake_maimai_player)
    monkeypatch.setattr(lxns_client.lxns.chunithm, "user_player", fake_chuni_player)

    alice = await env.login_onebot("1110001")

    # Assert: plain bound user automatically gets selfservice module without extra grants.
    perms = await env.portal.resolve_member_permissions(alice)
    assert "selfservice" in perms["modules"]

    # Act: bind by friend code.
    bind_res = await env.client.post(
        "/manage/api/selfservice/lxns/bind-friend-code",
        json={"friend_code": "123456789012"},
    )
    assert bind_res.status_code == 200, bind_res.text
    assert bind_res.json()["status"] == "bound"

    # Act: two-step OAuth start + manual callback URL completion.
    oauth_start = await env.client.post("/manage/api/selfservice/lxns/oauth/start", json={})
    assert oauth_start.status_code == 200, oauth_start.text
    start_data = oauth_start.json()
    assert start_data["state"]
    assert "https://" in start_data["bind_uri"]

    oauth_complete = await env.client.post(
        "/manage/api/selfservice/lxns/oauth/complete",
        json={
            "state": start_data["state"],
            "code_or_url": f"https://bot.test/oauth/callback?code=oauth-secret-code-123&state={start_data['state']}",
        },
    )
    assert oauth_complete.status_code == 200, oauth_complete.text
    completed_key = oauth_complete.json()["account_key"]
    assert oauth_complete.json()["status"] == "bound"
    assert completed_key

    # Assert: overview lists both accounts; switch default to the OAuth account.
    overview = await env.client.get("/manage/api/selfservice/lxns/overview")
    assert overview.status_code == 200, overview.text
    accounts = overview.json()["accounts"]
    assert len(accounts) == 2

    set_default = await env.client.post(
        "/manage/api/selfservice/lxns/default",
        json={"account_key": completed_key},
    )
    assert set_default.status_code == 200, set_default.text

    after_default = await env.client.get("/manage/api/selfservice/lxns/overview")
    defaults = [a["account_key"] for a in after_default.json()["accounts"] if a["is_default"]]
    assert defaults == [completed_key]

    # Assert: Bob cannot see Alice's LXNS accounts.
    await env.login_onebot("2220002")
    bob_overview = await env.client.get("/manage/api/selfservice/lxns/overview")
    assert bob_overview.status_code == 200
    assert bob_overview.json()["accounts"] == []

    # Act: Alice unbinds all LXNS accounts.
    await env.login_onebot("1110001")
    unbind_res = await env.client.post("/manage/api/selfservice/lxns/unbind", json={})
    assert unbind_res.status_code == 200, unbind_res.text
    assert unbind_res.json()["status"] == "unbound"
    final_overview = await env.client.get("/manage/api/selfservice/lxns/overview")
    assert final_overview.json()["accounts"] == []


@pytest.mark.asyncio
async def test_selfservice_priconne_async_bind_default_and_cross_scope_captcha(
    selfservice_env, monkeypatch
):
    # Arrange
    env = selfservice_env
    from src.plugins.priconne import captcha, login, monitor_accounts

    alice = await env.login_onebot("3330003")
    bob = await env.login_onebot("4440004")

    # Pre-bind one account for Alice so we can verify default switching later.
    first_ref = await monitor_accounts.bind(
        alice.subject,
        {"platform": 2, "channel": 1, "account": "old_acc", "user_name": "旧骑士"},
        "10001",
        "secret-access-1",
    )

    # Open a group-monitor challenge for Alice (different scope) and one for Bob.
    group_token = await monitor_accounts.open_challenge(
        alice.subject,
        "qq:app-1:private",
        "attempt-group",
        "https://captcha.test/group",
        ttl=120,
    )
    bob_token = await monitor_accounts.open_challenge(
        bob.subject,
        "qq:app-1:private",
        "attempt-bob",
        "https://captcha.test/bob",
        ttl=120,
    )

    async def fake_captch():
        return {"gt": "gt-1", "challenge": "ch-1", "gt_user_id": "uid-1"}

    async def fake_query(account_info, is_force=False, captcha_context=None):
        verifier = captcha.create_captcha_verifier(captcha_context)
        result = await verifier()
        assert result["validate"] == "web-validate-ok"
        return SimpleNamespace(uid="20002", access_key="secret-access-2")

    monkeypatch.setattr(captcha, "captch", fake_captch)
    monkeypatch.setattr(login, "query", fake_query)

    # Act: Alice starts async bind from Web.
    await env.login_onebot("3330003")
    bind_res = await env.client.post(
        "/manage/api/selfservice/priconne/bind",
        json={"account": "alice_new", "password": "super-secret-password"},
    )
    assert bind_res.status_code == 200, bind_res.text
    bind_body = bind_res.json()
    assert bind_body["status"] == "running"
    assert "super-secret-password" not in bind_res.text

    # Wait until the background task opens the web LoginChallenge.
    web_challenge = None
    for _ in range(40):
        ov = await env.client.get("/manage/api/selfservice/priconne/overview")
        assert ov.status_code == 200
        challenges = ov.json()["challenges"]
        web_challenge = next((c for c in challenges if c["token"] != group_token), None)
        if web_challenge is not None:
            break
        await asyncio.sleep(0.05)

    assert web_challenge is not None
    # Assert: Alice sees BOTH her web-bind challenge AND her group-monitor challenge, NEVER Bob's.
    tokens = {c["token"] for c in ov.json()["challenges"]}
    assert tokens == {group_token, web_challenge["token"]}
    assert bob_token not in tokens

    # Assert: Alice cannot submit Bob's captcha token.
    cross_submit = await env.client.post(
        "/manage/api/selfservice/priconne/captcha/submit",
        json={"token": bob_token, "validate": "hijack"},
    )
    assert cross_submit.status_code == 400

    # Act: Alice submits validate for her group-monitor challenge AND her web-bind challenge.
    grp_submit = await env.client.post(
        "/manage/api/selfservice/priconne/captcha/submit",
        json={"token": group_token, "validate": "group-validate-ok"},
    )
    assert grp_submit.status_code == 200, grp_submit.text
    assert await monitor_accounts.challenge_answer(group_token, "attempt-group") == "group-validate-ok"

    web_submit = await env.client.post(
        "/manage/api/selfservice/priconne/captcha/submit",
        json={"token": web_challenge["token"], "validate": "web-validate-ok"},
    )
    assert web_submit.status_code == 200, web_submit.text

    # Wait for background bind job to finish.
    final_ov = None
    for _ in range(40):
        resp = await env.client.get("/manage/api/selfservice/priconne/overview")
        data = resp.json()
        if data["bind_job"] and data["bind_job"]["status"] != "running":
            final_ov = data
            break
        await asyncio.sleep(0.05)

    assert final_ov is not None
    assert final_ov["bind_job"]["status"] == "succeeded"
    assert "secret-access-2" not in str(final_ov)
    uids = {item["uid"]: item for item in final_ov["accounts"]}
    assert set(uids.keys()) == {"10001", "20002"}
    assert uids["10001"]["preferred"] is True

    # Act: switch default to the newly bound account.
    second_ref = uids["20002"]["ref"]
    assert second_ref != first_ref
    switch_res = await env.client.post(
        "/manage/api/selfservice/priconne/default",
        json={"ref": second_ref},
    )
    assert switch_res.status_code == 200, switch_res.text
    after_switch = (await env.client.get("/manage/api/selfservice/priconne/overview")).json()
    preferred_refs = [a["ref"] for a in after_switch["accounts"] if a["preferred"]]
    assert preferred_refs == [second_ref]


@pytest.mark.asyncio
async def test_selfservice_openid_email_claim_and_legacy_qq_sync(
    selfservice_env, qq_mailbox, monkeypatch
):
    # Arrange
    env = selfservice_env
    from src.plugins import management

    invalidated: list[str | None] = []

    async def fake_invalidate(subject_uuid: str | None = None):
        invalidated.append(subject_uuid)

    monkeypatch.setattr(management, "notify_permissions_invalidated", fake_invalidate)

    alice = await env.login_qq("app-1", "openid-alice")
    status_before = await env.client.get("/manage/api/selfservice/openid/status")
    assert status_before.status_code == 200, status_before.text
    assert status_before.json()["is_official"] is True
    assert status_before.json()["email_enabled"] is True
    assert status_before.json()["legacy_qq"] is None

    # Act: request email code.
    req_res = await env.client.post(
        "/manage/api/selfservice/openid/email/request",
        json={"old_qq": "24681357"},
    )
    assert req_res.status_code == 200, req_res.text
    assert len(qq_mailbox) == 1
    assert qq_mailbox[0]["To"] == "24681357@qq.com"
    match = re.search(r"/openid confirm (\d{6})", qq_mailbox[0].get_content())
    assert match is not None
    code = match.group(1)

    # Act: confirm email code.
    confirm_res = await env.client.post(
        "/manage/api/selfservice/openid/email/confirm",
        json={"code": code},
    )
    assert confirm_res.status_code == 200, confirm_res.text
    assert confirm_res.json()["legacy_qq"] == "24681357"
    assert alice.subject in invalidated

    # Assert: status & portal permission resolution now immediately report legacy_qq.
    status_after = await env.client.get("/manage/api/selfservice/openid/status")
    assert status_after.json()["legacy_qq"] == "24681357"
    perms = await env.portal.resolve_member_permissions(alice)
    assert perms["legacy_qq"] == "24681357"


@pytest.mark.asyncio
async def test_selfservice_group_button_bind_confirm_and_auto_recall(
    selfservice_env, monkeypatch
):
    # Arrange
    env = selfservice_env
    from src.qq_group_members import record_observed_member
    from src.qq_identity import OfficialIdentity, legacy_user

    adapter = QQAdapter(nonebot.get_driver())
    bot = QQBot(adapter, "app-1", BotInfo(id="app-1", secret="sec-1", use_websocket=False))
    bot.self_info = User(id="bot-1")
    sent_posts: list[dict] = []
    recalled: list[tuple[str, str]] = []
    interactions: list[tuple[str, int]] = []

    async def fake_post_group_messages(**kwargs):
        sent_posts.append(kwargs)
        return SimpleNamespace(id="msg-confirm-101")

    async def fake_delete_group_message(*, group_openid: str, message_id: str):
        recalled.append((group_openid, message_id))

    async def fake_put_interaction(*, interaction_id: str, code: int):
        interactions.append((interaction_id, code))

    monkeypatch.setattr(bot, "post_group_messages", fake_post_group_messages)
    monkeypatch.setattr(bot, "delete_group_message", fake_delete_group_message)
    monkeypatch.setattr(bot, "put_interaction", fake_put_interaction)
    monkeypatch.setattr(nonebot, "get_bots", lambda: {"app-1": bot})

    # Seed an observed group membership for Alice and link her legacy QQ on C2C.
    await record_observed_member("app-1", "group-alpha", "openid-alice", present=True, nickname="爱丽丝")
    from tortoise.transactions import in_transaction
    from src.qq_identity import associate_verified_number

    async with in_transaction() as db:
        await associate_verified_number(
            "77788899", OfficialIdentity("app-1", "openid-alice", None), db, source="qq-email"
        )

    await env.login_qq("app-1", "openid-alice", legacy_qq="77788899")

    # Assert: candidate group appears automatically in openid/status.
    status_res = await env.client.get("/manage/api/selfservice/openid/status")
    assert status_res.status_code == 200, status_res.text
    candidate_ids = [g["group_openid"] for g in status_res.json()["candidate_groups"]]
    assert "group-alpha" in candidate_ids

    # Act: start proactive group button bind.
    start_res = await env.client.post(
        "/manage/api/selfservice/openid/group-bind/start",
        json={"group_openid": "group-alpha"},
    )
    assert start_res.status_code == 200, start_res.text
    token = start_res.json()["token"]
    assert start_res.json()["status"] == "pending"
    assert len(sent_posts) == 1
    post = sent_posts[0]
    assert post["group_openid"] == "group-alpha"
    assert post["msg_type"] == 2
    buttons = post["keyboard"].content.rows[0].buttons
    assert all(b.action.permission.type == 0 for b in buttons)
    assert all(b.action.permission.specify_user_ids == ["openid-alice"] for b in buttons)
    confirm_data = buttons[0].action.data

    # Act: wrong user clicks confirm -> must be rejected and NOT recall the message.
    bob_event = _make_interaction_event(
        interaction_id="int-bob",
        app_id="app-1",
        group_openid="group-alpha",
        member_openid="openid-bob",
        button_data=confirm_data,
    )
    await env.adapter.handle_group_bind_interaction(bot, bob_event)
    assert ("int-bob", 0) not in interactions
    assert any(iid == "int-bob" and code != 0 for iid, code in interactions)
    assert recalled == []
    pending_check = await env.client.get(
        f"/manage/api/selfservice/openid/group-bind/status?token={token}"
    )
    assert pending_check.json()["status"] == "pending"

    # Act: target user Alice clicks confirm -> bound + message auto-recalled.
    alice_event = _make_interaction_event(
        interaction_id="int-alice",
        app_id="app-1",
        group_openid="group-alpha",
        member_openid="openid-alice",
        button_data=confirm_data,
    )
    await env.adapter.handle_group_bind_interaction(bot, alice_event)
    assert ("int-alice", 0) in interactions
    assert recalled == [("group-alpha", "msg-confirm-101")]

    confirmed_check = await env.client.get(
        f"/manage/api/selfservice/openid/group-bind/status?token={token}"
    )
    assert confirmed_check.json()["status"] == "confirmed"
    assert await legacy_user(OfficialIdentity("app-1", "openid-alice", "group-alpha")) == "77788899"


@pytest.mark.asyncio
async def test_selfservice_group_button_bind_timeout_auto_recall_and_reject(
    selfservice_env, monkeypatch
):
    # Arrange
    env = selfservice_env
    from src.qq_group_members import record_observed_member
    from src.qq_identity import OfficialIdentity, legacy_user

    adapter = QQAdapter(nonebot.get_driver())
    bot = QQBot(adapter, "app-1", BotInfo(id="app-1", secret="sec-1", use_websocket=False))
    bot.self_info = User(id="bot-1")
    counter = {"n": 0}
    recalled: list[tuple[str, str]] = []
    interactions: list[tuple[str, int]] = []
    last_buttons: list = []

    async def fake_post_group_messages(**kwargs):
        counter["n"] += 1
        last_buttons[:] = kwargs["keyboard"].content.rows[0].buttons
        return SimpleNamespace(id=f"msg-exp-{counter['n']}")

    async def fake_delete_group_message(*, group_openid: str, message_id: str):
        recalled.append((group_openid, message_id))

    async def fake_put_interaction(*, interaction_id: str, code: int):
        interactions.append((interaction_id, code))

    monkeypatch.setattr(bot, "post_group_messages", fake_post_group_messages)
    monkeypatch.setattr(bot, "delete_group_message", fake_delete_group_message)
    monkeypatch.setattr(bot, "put_interaction", fake_put_interaction)
    monkeypatch.setattr(nonebot, "get_bots", lambda: {"app-1": bot})
    monkeypatch.setattr(env.adapter, "GROUP_BIND_TTL_SECONDS", 0.05)
    monkeypatch.setattr(env.adapter, "GROUP_BIND_COOLDOWN_SECONDS", 0)

    await record_observed_member("app-1", "group-beta", "openid-alice", present=True)
    await env.login_qq("app-1", "openid-alice")

    # Act 1: start and let timeout expire -> auto-recalled and late click rejected.
    start_1 = await env.client.post(
        "/manage/api/selfservice/openid/group-bind/start",
        json={"group_openid": "group-beta"},
    )
    assert start_1.status_code == 200, start_1.text
    token_1 = start_1.json()["token"]
    confirm_data_1 = last_buttons[0].action.data

    await asyncio.sleep(0.15)
    assert ("group-beta", "msg-exp-1") in recalled
    st_1 = await env.client.get(
        f"/manage/api/selfservice/openid/group-bind/status?token={token_1}"
    )
    assert st_1.json()["status"] == "expired"

    late_event = _make_interaction_event(
        interaction_id="int-late",
        app_id="app-1",
        group_openid="group-beta",
        member_openid="openid-alice",
        button_data=confirm_data_1,
    )
    await env.adapter.handle_group_bind_interaction(bot, late_event)
    assert any(iid == "int-late" and code != 0 for iid, code in interactions)

    # Act 2: start with longer TTL, target clicks reject -> auto-recalled without binding.
    monkeypatch.setattr(env.adapter, "GROUP_BIND_TTL_SECONDS", 30)
    start_2 = await env.client.post(
        "/manage/api/selfservice/openid/group-bind/start",
        json={"group_openid": "group-beta"},
    )
    assert start_2.status_code == 200, start_2.text
    token_2 = start_2.json()["token"]
    reject_data_2 = last_buttons[1].action.data

    reject_event = _make_interaction_event(
        interaction_id="int-reject",
        app_id="app-1",
        group_openid="group-beta",
        member_openid="openid-alice",
        button_data=reject_data_2,
    )
    await env.adapter.handle_group_bind_interaction(bot, reject_event)
    assert ("int-reject", 0) in interactions
    assert ("group-beta", "msg-exp-2") in recalled
    st_2 = await env.client.get(
        f"/manage/api/selfservice/openid/group-bind/status?token={token_2}"
    )
    assert st_2.json()["status"] == "rejected"
    assert await legacy_user(OfficialIdentity("app-1", "openid-alice", "group-beta")) is None


@pytest.mark.asyncio
async def test_clanbattle_monitor_captcha_notifies_group_and_completes_via_web(
    selfservice_env, monkeypatch
):
    # Arrange: Alice binds Web on Official QQ C2C, while monitor runs under her same-app group subject.
    env = selfservice_env
    from src.game_account_models import GameMonitor
    from src.platform_identity import ProviderKey, resolve
    from src.plugins import management
    from src.plugins.platform_adapter import identity
    from src.plugins.priconne import captcha, clanbattle, monitor_accounts
    from src.qq_identity import OfficialIdentity

    adapter = QQAdapter(nonebot.get_driver())
    bot = QQBot(adapter, "app-1", BotInfo(id="app-1", secret="sec-1", use_websocket=False))
    bot.self_info = User(id="bot-1")

    monkeypatch.setattr(management.config, "management_web_enabled", True)
    monkeypatch.setattr(management.config, "management_web_relay_url", "https://manage.test")

    async with identity.get_session() as db, db.begin():
        group_subject = await resolve(
            db, ProviderKey.official(OfficialIdentity("app-1", "openid-alice", "group-cb"), "user")
        )
        room = await identity.verified_group(db, number="789012")
        db.add(
            GameMonitor(
                room=room,
                wanted=True,
                owner=group_subject,
                credential="cred-1",
                token="lease-tok-1",
                period=42,
                sender="app-1",
                reason="",
                deadline=9999999999,
                snapshot={},
            )
        )

    lease = monitor_accounts.Lease(
        room=room,
        owner=group_subject,
        ref="cred-1",
        token="lease-tok-1",
        period=42,
        sender="app-1",
    )

    group_messages: list[tuple] = []

    async def fake_send_bound_group(target, message, **kwargs):
        group_messages.append((target, message, kwargs))

    async def fake_captch():
        return {"gt": "gt-mon", "challenge": "ch-mon-secret", "gt_user_id": "uid-mon"}

    monkeypatch.setattr(clanbattle, "send_bound_group", fake_send_bound_group)
    monkeypatch.setattr(captcha, "captch", fake_captch)

    # Act: start monitor captcha verifier using _monitor_login_context(lease, bot).
    ctx = clanbattle._monitor_login_context(lease, bot)
    verifier_task = asyncio.create_task(captcha.create_captcha_verifier(ctx)())

    # Wait for group notice to be sent.
    for _ in range(40):
        if group_messages:
            break
        await asyncio.sleep(0.05)

    try:
        # Assert 1: explicit group notification with step-by-step Web instructions & zero secret leak.
        assert len(group_messages) == 1
        _, text, kwargs = group_messages[0]
        assert kwargs.get("feature") == "clanbattle"
        assert "极验验证" in text
        assert "https://manage.test/manage/selfservice/?tab=priconne" in text
        assert "个人工具" in text
        assert "validate" in text
        assert "ch-mon-secret" not in text
        assert "geetest_" not in text

        row = await monitor_accounts.monitor_for(room)
        assert row is not None and "个人工具" in row.reason

        # Assert 2: Alice logs into Web with her C2C subject and sees & solves the group-subject challenge.
        await env.login_qq("app-1", "openid-alice")
        ov = await env.client.get("/manage/api/selfservice/priconne/overview")
        assert ov.status_code == 200, ov.text
        challenges = ov.json()["challenges"]
        assert len(challenges) == 1
        token = challenges[0]["token"]
        assert challenges[0]["source"] == "qq"

        submit = await env.client.post(
            "/manage/api/selfservice/priconne/captcha/submit",
            json={"token": token, "validate": "monitor-web-solved"},
        )
        assert submit.status_code == 200, submit.text

        result = await asyncio.wait_for(verifier_task, timeout=5.0)
        assert result == {
            "challenge": "ch-mon-secret",
            "gt_user_id": "uid-mon",
            "validate": "monitor-web-solved",
        }
    finally:
        if not verifier_task.done():
            verifier_task.cancel()
            try:
                await verifier_task
            except asyncio.CancelledError:
                pass


@pytest.mark.asyncio
async def test_selfservice_lxns_returns_503_when_client_not_started(
    selfservice_env, monkeypatch
):
    from src.plugins.management import selfservice_adapter

    # Arrange: LXNS client still in "created" state before lifecycle.start() completes
    env = selfservice_env
    await env.login_onebot("1110099")
    real_client = selfservice_adapter._lxns_client()
    monkeypatch.setattr(real_client.data, "_state", "created")

    # Act
    res = await env.client.get("/manage/api/selfservice/lxns/overview")

    # Assert: returns controlled 503 with startup hint instead of unhandled ClientNotStartedError
    assert res.status_code == 503
    assert "正在启动初始化" in res.json()["detail"]


def test_management_register_startup_appends_idempotently_after_other_hooks():
    from src.plugins import management

    # Arrange: minimal fake driver recording startup hook registration order
    registered: list[object] = []

    class FakeDriver:
        def on_startup(self, func):
            registered.append(func)
            return func

    driver = FakeDriver()
    other_hook = object()
    driver.on_startup(other_hook)

    # Act: register twice to verify idempotency and placement after existing hooks
    management.register_startup(driver)
    management.register_startup(driver)

    # Assert
    assert registered == [other_hook, management.ready]

