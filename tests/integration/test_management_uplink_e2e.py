from __future__ import annotations

import asyncio
import json
from contextlib import AsyncExitStack
from types import SimpleNamespace

import nonebot
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.management_web.app import create_management_app
from src.management_web.uplink_hub import UplinkHub


TOKEN = "t" * 32
PUBLIC_URL = "https://manage.test"
WRITE_HEADERS = {
    "Origin": PUBLIC_URL,
    "X-Requested-With": "fetch",
}


class _ServerWebSocket:
    def __init__(self, pipe):
        self._pipe = pipe
        self.headers = {"x-management-token": pipe.token}

    async def accept(self) -> None:
        return None

    async def receive(self):
        return await self._pipe.server_inbox.get()

    async def send_json(self, frame) -> None:
        await self._pipe.client_inbox.put(
            {"type": "websocket.receive", "text": json.dumps(frame)}
        )

    async def close(self, code: int = 1000) -> None:
        await self._pipe.client_inbox.put(
            {"type": "websocket.disconnect", "code": code}
        )


class _MemoryPipe:
    def __init__(self, hub, token):
        self.hub = hub
        self.token = token
        self.server_inbox: asyncio.Queue = asyncio.Queue()
        self.client_inbox: asyncio.Queue = asyncio.Queue()
        self.server = _ServerWebSocket(self)


class _MemoryClientConnection:
    def __init__(self, pipe):
        self._pipe = pipe
        self._server_task = None
        self._closed = False

    async def __aenter__(self):
        self._server_task = asyncio.create_task(
            self._pipe.hub.handle_websocket(self._pipe.server)
        )
        return self

    async def __aexit__(self, exc_type, exc, traceback) -> None:
        await self.close()
        if self._server_task is not None:
            try:
                await asyncio.wait_for(self._server_task, timeout=1)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._server_task.cancel()
                await asyncio.gather(self._server_task, return_exceptions=True)

    async def recv(self) -> str:
        message = await self._pipe.client_inbox.get()
        if message["type"] == "websocket.disconnect":
            raise RuntimeError("management websocket disconnected")
        return message["text"]

    async def send(self, raw: str) -> None:
        await self._pipe.server_inbox.put(
            {"type": "websocket.receive", "text": raw}
        )

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self._pipe.server_inbox.put(
            {"type": "websocket.disconnect", "code": 1000}
        )


class _MemoryConnector:
    def __init__(self, hub):
        self.hub = hub
        self.calls = []

    def __call__(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return _MemoryClientConnection(_MemoryPipe(self.hub, TOKEN))


async def _wait_connected(uplink):
    for _ in range(100):
        if uplink.connected:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("management uplink did not connect")


@pytest_asyncio.fixture
async def uplink_env(app, tmp_path, monkeypatch):
    nonebot.require("src.plugins.management")
    from src.plugins import management
    from src.plugins.management import permissions_adapter
    from src.plugins.management.portal import Module, member_has_capability
    from src.plugins.management.session import Sessions
    from src.plugins.management.uplink import ManagementUplink
    from src.plugins.permission_admin import store
    from src.plugins.permission_admin.core import (
        PermissionManager,
        get_permission_manager,
    )
    from src.plugins.platform_adapter import identity
    from src import platform_identity

    monkeypatch.setattr(PermissionManager, "_persist_to_disk", lambda self: None)
    manager = get_permission_manager()
    monkeypatch.setattr(manager, "_by_plugin", {})
    monkeypatch.setattr(manager, "_global_blacklist", set())
    monkeypatch.setattr(manager, "_global_whitelist", set())
    monkeypatch.setattr(manager, "_capabilities", {})
    monkeypatch.setattr(permissions_adapter, "store_ready", lambda: True)

    identity_engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'identity-e2e.db'}"
    )
    identity_sessions = async_sessionmaker(identity_engine, expire_on_commit=False)
    async with identity_engine.begin() as connection:
        for table in (*platform_identity.TABLES, *store.TABLES):
            await connection.run_sync(table.create)
    monkeypatch.setattr(identity, "get_session", identity_sessions)

    portal = management.portal
    sessions = Sessions(superusers=lambda: {"999"})
    monkeypatch.setattr(portal, "sessions", sessions)
    modules = {}
    monkeypatch.setattr(portal, "modules", modules)

    async def alias_authorize(member):
        return portal.sessions.admin(member) or await member_has_capability(
            member,
            "aliases.review",
            "aliases.manage",
        )

    async def clanbattle_authorize(member):
        return portal.sessions.admin(member) or await member_has_capability(
            member,
            "clanbattle.manage",
            "clanbattle.view",
        )

    async def simple_dispatch(member, method, path, query, body):
        return {"ok": True, "method": method, "path": path}

    portal.register(
        Module("aliases", "别名审批", "chiffon_bot", simple_dispatch, alias_authorize)
    )
    portal.register(
        Module("clanbattle", "公会战", "priconne", simple_dispatch, clanbattle_authorize)
    )
    permissions_adapter.register()

    hub = UplinkHub(TOKEN)
    web_app = create_management_app(
        token=TOKEN,
        public_url=PUBLIC_URL,
        db_url=f"sqlite+aiosqlite:///{tmp_path / 'management-e2e.db'}",
        uplink_hub=hub,
    )
    connector = _MemoryConnector(hub)
    uplink = ManagementUplink(
        portal,
        PUBLIC_URL,
        TOKEN,
        reconnect_min=0.01,
        reconnect_max=0.05,
        heartbeat_interval=3600,
        event_timeout=2.0,
        connector=connector,
    )
    monkeypatch.setattr(management, "uplink", uplink)

    stack = AsyncExitStack()
    clients = []
    try:
        await stack.enter_async_context(web_app.router.lifespan_context(web_app))
        uplink.start()
        await _wait_connected(uplink)

        async def new_client():
            client = AsyncClient(
                transport=ASGITransport(app=web_app),
                base_url=PUBLIC_URL,
            )
            clients.append(client)
            return client

        yield SimpleNamespace(
            client=new_client,
            uplink=uplink,
            connector=connector,
            identity_sessions=identity_sessions,
            hub=hub,
        )
    finally:
        if uplink is not None:
            await uplink.close()
        for client in clients:
            await client.aclose()
        await stack.aclose()
        await identity_engine.dispose()


async def _api(client, method, path, *, json_body=None, write=False, headers=None):
    request_headers = dict(headers or {})
    if write:
        request_headers.update(WRITE_HEADERS)
    return await client.request(
        method,
        path,
        json=json_body,
        headers=request_headers,
    )


async def _register(client, username):
    response = await _api(
        client,
        "POST",
        "/manage/api/auth/register",
        json_body={
            "username": username,
            "password": "fixture-password-123",
            "display_name": username,
        },
        write=True,
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _subject(env, platform_id):
    from src.plugins.platform_adapter import identity

    async with env.identity_sessions.begin() as db:
        return await identity.verified_user(db, number=platform_id)


async def _bind(env, client, username, *, platform_id):
    start = await _api(
        client,
        "POST",
        "/manage/api/account/bind/start",
        json_body={},
        write=True,
    )
    assert start.status_code == 200, start.text
    code = start.json()["code"]
    subject_uuid = await _subject(env, platform_id)
    ack = await env.uplink.send_event(
        "bind.submit",
        {
            "code": code.replace("-", "").lower(),
            "subject_uuid": subject_uuid,
            "adapter": "onebot",
            "bot_id": "10000",
            "platform_id": platform_id,
            "legacy_qq": platform_id,
            "display_name": f"QQ {platform_id}",
            "external_label": f"QQ {platform_id}",
        },
    )
    assert ack["ok"] is True, ack
    confirm = await _api(
        client,
        "POST",
        "/manage/api/account/bind/confirm",
        json_body={"code": code},
        write=True,
    )
    assert confirm.status_code == 200, confirm.text
    return subject_uuid, confirm.json()


async def test_uplink_binding_and_capability_invalidation(uplink_env):
    # Arrange: a registered but unbound account cannot enter modules.
    env = uplink_env
    client = await env.client()
    registered = await _register(client, "Alice")
    assert registered["bound"] is False
    me = await _api(client, "GET", "/manage/api/me")
    assert me.status_code == 200
    assert me.json()["modules"] == []
    assert (await _api(client, "GET", "/manage/api/aliases/events")).status_code == 403

    # Act: bind the account through a real Bot event frame.
    subject_uuid, profile = await _bind(
        env,
        client,
        "Alice",
        platform_id="123456789",
    )

    # Assert: a plain bound user has no module access.
    assert profile["admin"] is False
    assert profile["modules"] == []
    assert (await _api(client, "GET", "/manage/api/aliases/events")).status_code == 403
    assert (await _api(client, "GET", "/manage/api/clanbattle/status")).status_code == 403
    assert (await _api(client, "GET", "/manage/api/permissions/overview")).status_code == 403
    assert env.connector.calls[0][0] == "wss://manage.test/manage/internal/uplink"
    assert env.connector.calls[0][1]["additional_headers"] == {
        "X-Management-Token": TOKEN
    }

    # Arrange: grant aliases.review in bot storage and push cache invalidation.
    from src.plugins.permission_admin import store

    async with env.identity_sessions.begin() as db:
        await store.set_capability(db, "aliases.review", subject_uuid, enabled=True)
    await env.uplink.notify_permissions_invalidated(subject_uuid)

    # Act / Assert: the next web request refreshes permissions through the uplink.
    refreshed = await _api(client, "GET", "/manage/api/me")
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["capabilities"] == ["aliases.review"]
    assert refreshed.json()["modules"] == ["aliases"]
    allowed = await _api(client, "GET", "/manage/api/aliases/events")
    assert allowed.status_code == 200, allowed.text
    assert allowed.json() == {"ok": True, "method": "GET", "path": "events"}
    assert (await _api(client, "GET", "/manage/api/permissions/overview")).status_code == 403


async def test_uplink_superuser_permissions_crud(uplink_env):
    # Arrange: bind the configured superuser identity.
    env = uplink_env
    client = await env.client()
    await _register(client, "Superuser")
    _, profile = await _bind(env, client, "Superuser", platform_id="999")

    # Assert: only superusers receive the permissions module.
    assert profile["admin"] is True
    assert "permissions" in profile["modules"]
    overview = await _api(client, "GET", "/manage/api/permissions/overview")
    assert overview.status_code == 200, overview.text
    assert "aliases.review" in overview.json()["known_capabilities"]

    # Act: grant a capability and read it back.
    grant = await _api(
        client,
        "POST",
        "/manage/api/permissions/capabilities/grant",
        json_body={"capability": "aliases.manage", "target": "123456789"},
        write=True,
    )
    assert grant.status_code == 200, grant.text
    assert grant.json() == {"ok": True}
    overview = (await _api(client, "GET", "/manage/api/permissions/overview")).json()
    capability = next(
        item
        for item in overview["capabilities"]
        if item["capability"] == "aliases.manage"
    )
    assert capability["targets"][0]["id"] == "123456789"
    assert capability["targets"][0]["legacy_qq"] == "123456789"

    # Act: add and remove a blacklist entry.
    blocked = await _api(
        client,
        "POST",
        "/manage/api/permissions/global/blacklist",
        json_body={"target": "123456789", "enabled": True},
        write=True,
    )
    assert blocked.status_code == 200, blocked.text
    overview = (await _api(client, "GET", "/manage/api/permissions/overview")).json()
    assert overview["global"]["blacklist"][0]["id"] == "123456789"
    unblocked = await _api(
        client,
        "POST",
        "/manage/api/permissions/global/blacklist",
        json_body={"target": "123456789", "enabled": False},
        write=True,
    )
    assert unblocked.status_code == 200, unblocked.text

    # Act: block and unblock a plugin in a group.
    group_block = await _api(
        client,
        "POST",
        "/manage/api/permissions/plugins/group",
        json_body={"plugin": "priconne", "group": "789", "blocked": True},
        write=True,
    )
    assert group_block.status_code == 200, group_block.text
    overview = (await _api(client, "GET", "/manage/api/permissions/overview")).json()
    plugin = next(item for item in overview["plugins"] if item["id"] == "priconne")
    assert plugin["blocked_groups"] == ["789"]
    group_unblock = await _api(
        client,
        "POST",
        "/manage/api/permissions/plugins/group",
        json_body={"plugin": "priconne", "group": "789", "blocked": False},
        write=True,
    )
    assert group_unblock.status_code == 200, group_unblock.text
    overview = (await _api(client, "GET", "/manage/api/permissions/overview")).json()
    assert all("789" not in item["blocked_groups"] for item in overview["plugins"])


async def test_uplink_password_reset_invalidates_existing_cookie(uplink_env):
    # Arrange: register and bind an account, then keep its original cookie.
    env = uplink_env
    client = await env.client()
    await _register(client, "Carol")
    subject_uuid, _ = await _bind(env, client, "Carol", platform_id="123456789")
    old_cookie = client.cookies.get("dr_manage_session")
    assert old_cookie

    # Act: verify the reset code through the Bot uplink and complete the reset.
    start = await _api(
        client,
        "POST",
        "/manage/api/auth/reset/start",
        json_body={"username": "Carol"},
        write=True,
    )
    assert start.status_code == 200, start.text
    code = start.json()["code"]
    ack = await env.uplink.send_event(
        "reset.submit",
        {"code": code, "subject_uuid": subject_uuid},
    )
    assert ack["ok"] is True, ack
    assert ack["data"]["username"] == "Carol"

    complete = await _api(
        client,
        "POST",
        "/manage/api/auth/reset/complete",
        json_body={
            "code": code,
            "new_password": "new-fixture-password-456",
        },
        write=True,
    )
    assert complete.status_code == 200, complete.text

    # Assert: the old cookie is no longer accepted.
    client.cookies.clear()
    rejected = await _api(
        client,
        "GET",
        "/manage/api/me",
        headers={"Cookie": f"dr_manage_session={old_cookie}"},
    )
    assert rejected.status_code == 401


async def test_uplink_module_dispatch_preserves_json_list_responses(uplink_env):
    # Arrange: alias endpoint returns a JSON array (like GET /api/games and /api/imports).
    env = uplink_env
    original_dispatch = env.uplink.portal.modules["aliases"].dispatch

    async def list_dispatch(member, method, path, query, body):
        if path == "games":
            return ["chunithm", "maimai"]
        return await original_dispatch(member, method, path, query, body)

    env.uplink.portal.modules["aliases"].dispatch = list_dispatch

    client = await env.client()
    await _register(client, "AdminList")
    await _bind(env, client, "AdminList", platform_id="999")

    # Act: request /manage/api/aliases/games over the separated UplinkHub.
    response = await _api(client, "GET", "/manage/api/aliases/games")

    # Assert: JSON array is preserved instead of coerced to {}.
    assert response.status_code == 200, response.text
    assert response.json() == ["chunithm", "maimai"]


async def test_member_capabilities_resolves_same_openid_across_qq_group_and_c2c(
    uplink_env,
):
    from src.platform_identity import ProviderKey, resolve
    from src.plugins.management.portal import member_capabilities
    from src.plugins.management.session import Identity
    from src.plugins.permission_admin import store
    from src.qq_identity import OfficialIdentity

    # Arrange: capability granted on group-scoped subject while member bound on C2C subject.
    openid = "AABBCCDDEEFF00112233445566778899"
    async with uplink_env.identity_sessions() as db, db.begin():
        c2c_subject = await resolve(
            db, ProviderKey.official(OfficialIdentity("test-app", openid), "user")
        )
        group_subject = await resolve(
            db,
            ProviderKey.official(
                OfficialIdentity("test-app", openid, "group-777"), "user"
            ),
        )
        await store.set_capability(db, "aliases.review", group_subject, enabled=True)

    member = Identity(
        key="test-key",
        platform_id=openid,
        adapter="qq",
        label="openid-user",
        expires=9999999999,
        bot_id="test-app",
        subject=c2c_subject,
    )

    # Act
    caps = await member_capabilities(member)

    # Assert
    assert "aliases.review" in caps


async def test_group_capability_grants_members_and_lists_joined_bot_groups(
    uplink_env, monkeypatch
):
    import nonebot
    from nonebot.adapters.onebot.v11 import Adapter as OneBotAdapter
    from nonebot.adapters.onebot.v11 import Bot as OneBot
    from src.platform_identity import ProviderKey, resolve
    from src.qq_identity import OfficialIdentity

    env = uplink_env

    # Arrange: an online OneBot with 1 joined group (777888) containing member 555001, plus 1 recorded official group.
    onebot = OneBot(OneBotAdapter(nonebot.get_driver()), self_id="10000")

    async def fake_group_list():
        return [
            {
                "group_id": 777888,
                "group_name": "音游交流主群",
                "member_count": 42,
            }
        ]

    async def fake_member_info(*, group_id, user_id, no_cache=True):
        if int(group_id) == 777888 and int(user_id) in {555001, 555003}:
            return {"group_id": 777888, "user_id": int(user_id), "role": "member"}
        raise RuntimeError("not in group")

    monkeypatch.setattr(onebot, "get_group_list", fake_group_list, raising=False)
    monkeypatch.setattr(
        onebot, "get_group_member_info", fake_member_info, raising=False
    )
    monkeypatch.setattr(nonebot, "get_bots", lambda: {"10000": onebot})

    async with env.identity_sessions() as db, db.begin():
        await resolve(
            db,
            ProviderKey.official(
                OfficialIdentity("official-app", "", "GROUP_OPENID_ABC123"), "group"
            ),
        )

    admin_client = await env.client()
    await _register(admin_client, "SuperGrp")
    await _bind(env, admin_client, "SuperGrp", platform_id="999")

    # Act: fetch joined groups dropdown list and grant aliases.submit to group 777888.
    groups_resp = await _api(admin_client, "GET", "/manage/api/permissions/groups")
    assert groups_resp.status_code == 200, groups_resp.text
    groups = groups_resp.json()["groups"]
    assert any(
        g["id"] == "777888" and g["name"] == "音游交流主群" and g["adapter"] == "onebot"
        for g in groups
    )
    assert any(
        g["id"] == "GROUP_OPENID_ABC123" and g["adapter"] == "qq" for g in groups
    )

    grant_resp = await _api(
        admin_client,
        "POST",
        "/manage/api/permissions/capabilities/group/grant",
        json_body={"capability": "aliases.submit", "group": "777888"},
        write=True,
    )
    assert grant_resp.status_code == 200, grant_resp.text

    # Assert: member 555001 (in group 777888) inherits aliases.submit, outsider 555002 does not.
    member_client = await env.client()
    await _register(member_client, "InGroupUser")
    await _bind(env, member_client, "InGroupUser", platform_id="555001")
    member_me = (await _api(member_client, "GET", "/manage/api/me?refresh=1")).json()
    assert "aliases.submit" in member_me["capabilities"]

    outsider_client = await env.client()
    await _register(outsider_client, "OutsideUser")
    await _bind(env, outsider_client, "OutsideUser", platform_id="555002")
    outsider_me = (
        await _api(outsider_client, "GET", "/manage/api/me?refresh=1")
    ).json()
    assert "aliases.submit" not in outsider_me["capabilities"]

    # Blacklisted member 555003 in group 777888 is blocked from portal and inherits no group capabilities.
    black_client = await env.client()
    await _register(black_client, "BlackUser")
    black_subject, _ = await _bind(env, black_client, "BlackUser", platform_id="555003")
    await _api(
        admin_client,
        "POST",
        "/manage/api/permissions/global/blacklist",
        json_body={"target": "555003", "enabled": True},
        write=True,
    )
    black_resp = await _api(black_client, "GET", "/manage/api/me?refresh=1")
    assert black_resp.status_code == 403
    from src.plugins.management.portal import member_capabilities
    from src.plugins.management.session import Identity

    black_caps = await member_capabilities(
        Identity(
            key="black-check",
            platform_id="555003",
            adapter="onebot",
            label="BlackUser",
            expires=9999999999,
            bot_id="10000",
            subject=black_subject,
            legacy_qq="555003",
        )
    )
    assert "aliases.submit" not in black_caps

    # Revoking group capability removes inherited capability from member 555001.
    revoke_resp = await _api(
        admin_client,
        "POST",
        "/manage/api/permissions/capabilities/group/revoke",
        json_body={"capability": "aliases.submit", "group": "777888"},
        write=True,
    )
    assert revoke_resp.status_code == 200, revoke_resp.text
    after_revoke = (
        await _api(member_client, "GET", "/manage/api/me?refresh=1")
    ).json()
    assert "aliases.submit" not in after_revoke["capabilities"]
