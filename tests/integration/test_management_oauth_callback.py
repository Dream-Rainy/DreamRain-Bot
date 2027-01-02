from __future__ import annotations

import asyncio
from types import SimpleNamespace

import nonebot
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from src.management_web.app import create_management_app
from src.management_web.uplink_hub import UplinkHub
from tests.integration.test_management_uplink_e2e import (
    PUBLIC_URL,
    TOKEN,
    _MemoryConnector,
    _wait_connected,
)


@pytest_asyncio.fixture
async def callback_env(app, seeded_song_db, uuid_storage, tmp_path, monkeypatch):
    nonebot.require("src.plugins.management")
    from src.plugins import management
    from src.plugins.management import selfservice_adapter
    from src.plugins.management.uplink import ManagementUplink

    await selfservice_adapter.close()
    hub = UplinkHub(TOKEN)
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'oauth-callback-mgmt.db'}"
    mgmt_app = create_management_app(
        token=TOKEN,
        public_url=PUBLIC_URL,
        db_url=db_url,
        uplink_hub=hub,
    )
    connector = _MemoryConnector(hub)
    uplink = ManagementUplink(
        management.portal,
        PUBLIC_URL,
        TOKEN,
        connector=connector,
        reconnect_min=0.02,
        reconnect_max=0.05,
        heartbeat_interval=60.0,
    )

    async with mgmt_app.router.lifespan_context(mgmt_app):
        uplink.start()
        await _wait_connected(uplink)
        async with AsyncClient(
            transport=ASGITransport(app=mgmt_app),
            base_url=PUBLIC_URL,
        ) as client:
            yield SimpleNamespace(
                client=client,
                app=mgmt_app,
                hub=hub,
                uplink=uplink,
                portal=management.portal,
                selfservice=selfservice_adapter,
            )
        await uplink.close()
    await selfservice_adapter.close()


@pytest.mark.asyncio
async def test_should_complete_web_lxns_oauth_via_management_callback_and_uplink(
    callback_env, monkeypatch
):
    from arcade_helper.auth.service import OAuthBindResult, OAuthFlow
    from src.plugins.chiffon_bot.integrations.lxns.client import lxns_client
    from src.plugins.platform_adapter import identity

    # Arrange: issue a bound member and mock LXNS OAuth start/complete on Bot side
    async with identity.get_session() as db, db.begin():
        subject = await identity.verified_user(db, number="20001")
    member = callback_env.portal.sessions.issue(
        platform_id="20001",
        adapter="onebot",
        label="QQ 20001",
        bot_id="10000",
        legacy_qq="20001",
        subject=subject,
    )

    monkeypatch.setattr(lxns_client.oauth, "redirect_uri", f"{PUBLIC_URL}/callback")
    monkeypatch.setattr(lxns_client.sse, "relay_url", "")
    monkeypatch.setattr(
        lxns_client.data.auth,
        "start_lxns_oauth",
        lambda ident: OAuthFlow(
            provider="lxns",
            state="web-state-abc123",
            bind_uri="https://maimai.lxns.net/oauth/authorize?state=web-state-abc123",
            timeout_seconds=600,
        ),
    )

    completed_calls: list[tuple[str, str, str]] = []

    async def fake_complete(*, identity, code: str, state: str):
        completed_calls.append((identity.account_key, code, state))
        return OAuthBindResult(
            status="bound",
            message="OAuth 绑定成功",
            account_key="lxns-acct-42",
        )

    monkeypatch.setattr(lxns_client.data.auth, "complete_lxns_oauth", fake_complete)

    started = await callback_env.selfservice._lxns_oauth_start(member)
    assert started["state"] == "web-state-abc123"

    # Act: browser lands on management's public /callback?code=...&state=...
    secret_code = "secret_lxns_auth_code_999"
    response = await callback_env.client.get(
        "/callback",
        params={"code": secret_code, "state": "web-state-abc123"},
    )

    # Assert: binding completed over Uplink, safe HTML returned without echoing raw code
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers.get("cache-control") == "no-store"
    assert response.headers.get("referrer-policy") == "no-referrer"
    assert response.headers.get("x-frame-options") == "DENY"
    assert "绑定成功" in response.text
    assert "/manage/selfservice/?oauth=bound" in response.text
    assert secret_code not in response.text
    assert len(completed_calls) == 1
    assert completed_calls[0][1:] == (secret_code, "web-state-abc123")


@pytest.mark.asyncio
async def test_should_deliver_command_oauth_callback_to_acc_bind_waiter(callback_env):
    from src.plugins.management.oauth_callback import (
        register_command_waiter,
        unregister_waiter,
    )

    # Arrange: /acc.bind registers a pending waiter for this state
    state = "cmd-state-xyz789"
    future = register_command_waiter(state)
    secret_code = "cmd_secret_code_456"
    try:
        # Act: browser redirects to management /callback
        response = await callback_env.client.get(
            "/callback",
            params={"code": secret_code, "state": state},
        )

        # Assert: waiter receives the code and browser sees safe delivered page
        assert response.status_code == 200
        assert await asyncio.wait_for(future, timeout=1.0) == secret_code
        assert "已收到授权回调" in response.text
        assert secret_code not in response.text
    finally:
        unregister_waiter(state)


@pytest.mark.asyncio
async def test_should_render_safe_error_pages_for_invalid_params_upstream_error_unknown_state_and_offline_bot(
    callback_env,
):
    # Act 1: missing params
    missing = await callback_env.client.get("/callback")
    assert missing.status_code == 400
    assert "缺少" in missing.text

    # Act 2: upstream OAuth error with HTML/script injection attempt
    upstream_err = await callback_env.client.get(
        "/callback",
        params={
            "error": "access_denied",
            "error_description": "<script>alert(1)</script>",
        },
    )
    assert upstream_err.status_code == 400
    assert "<script>" not in upstream_err.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in upstream_err.text

    # Act 3: unknown/expired state while Bot is online
    unknown = await callback_env.client.get(
        "/callback",
        params={"code": "leaked_code_unknown", "state": "nonexistent-state"},
    )
    assert unknown.status_code == 400
    assert "leaked_code_unknown" not in unknown.text
    assert "过期" in unknown.text or "未找到" in unknown.text

    # Act 4: Bot offline
    await callback_env.uplink.close()
    offline = await callback_env.client.get(
        "/callback",
        params={"code": "leaked_code_offline", "state": "any-state"},
    )
    assert offline.status_code == 503
    assert "leaked_code_offline" not in offline.text
    assert "离线" in offline.text


def test_should_derive_default_lxns_redirect_uri_from_management_origin_when_unset():
    from src.plugins.chiffon_bot.integrations.lxns.client import (
        resolve_default_oauth_redirect_uri,
    )

    # Explicit redirect_uri always wins
    assert (
        resolve_default_oauth_redirect_uri(
            explicit_redirect_uri="https://custom.example/cb",
            oauth_relay_url="",
            management_enabled=True,
            management_relay_url="https://bot.dreamrain.net/manage/",
        )
        == "https://custom.example/cb"
    )

    # Legacy oauth_relay_url keeps its own fallback (returns "")
    assert (
        resolve_default_oauth_redirect_uri(
            explicit_redirect_uri="",
            oauth_relay_url="https://relay.example",
            management_enabled=True,
            management_relay_url="https://bot.dreamrain.net",
        )
        == ""
    )

    # When both are empty and management_web is enabled, auto-derive <origin>/callback
    assert (
        resolve_default_oauth_redirect_uri(
            explicit_redirect_uri="",
            oauth_relay_url="",
            management_enabled=True,
            management_relay_url="https://bot.dreamrain.net/manage/",
        )
        == "https://bot.dreamrain.net/callback"
    )

    # Disabled management_web does not derive
    assert (
        resolve_default_oauth_redirect_uri(
            explicit_redirect_uri="",
            oauth_relay_url="",
            management_enabled=False,
            management_relay_url="https://bot.dreamrain.net",
        )
        == ""
    )
