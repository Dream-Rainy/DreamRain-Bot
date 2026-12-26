from __future__ import annotations

import asyncio
import json
from contextlib import AsyncExitStack

import pytest
from httpx import ASGITransport, AsyncClient

from src.management_web.app import create_management_app
from src.management_web.uplink_hub import UplinkHub


TOKEN = "s" * 32
PUBLIC_URL = "https://manage.test"
WRITE_HEADERS = {
    "Origin": PUBLIC_URL,
    "X-Requested-With": "fetch",
}


class _SilentPongWebSocket:
    """Fake WS that sends hello_ack once and never replies to ping frames."""

    def __init__(self, received: list[dict]):
        self.received = received
        self._sent_hello = False
        self._closed = asyncio.Event()

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        await self.close()

    async def recv(self) -> str:
        if not self._sent_hello:
            self._sent_hello = True
            return json.dumps({"type": "hello_ack", "status": "ok"})
        await self._closed.wait()
        raise RuntimeError("closed")

    async def send(self, raw: str) -> None:
        self.received.append(json.loads(raw))

    async def close(self) -> None:
        self._closed.set()


@pytest.mark.asyncio
async def test_uplink_closes_and_reconnects_on_pong_timeout(app):
    # Arrange
    import nonebot

    nonebot.require("src.plugins.management")
    from src.plugins.management.uplink import ManagementUplink

    attempts = 0
    received: list[dict] = []

    def connector(url, **kwargs):
        nonlocal attempts
        attempts += 1
        return _SilentPongWebSocket(received)

    uplink = ManagementUplink(
        portal=None,
        relay_url=PUBLIC_URL,
        token=TOKEN,
        reconnect_min=0.02,
        reconnect_max=0.05,
        heartbeat_interval=0.03,
        pong_timeout=0.05,
        connector=connector,
    )

    # Act
    uplink.start()
    try:
        for _ in range(100):
            if attempts >= 2:
                break
            await asyncio.sleep(0.02)
    finally:
        await uplink.close()

    # Assert
    assert attempts >= 2
    assert any(frame.get("type") == "ping" for frame in received)


class _ScriptedBotHub:
    """In-memory Web + UplinkHub harness with scripted Bot RPC handlers."""

    def __init__(self, tmp_path):
        self.hub = UplinkHub(TOKEN, rpc_timeout=1.0)
        self.app = create_management_app(
            token=TOKEN,
            public_url=PUBLIC_URL,
            db_url=f"sqlite+aiosqlite:///{tmp_path / 'snapshots-web.db'}",
            permission_cache_ttl=0,
            uplink_hub=self.hub,
        )
        self.permissions_by_subject: dict[str, dict] = {}
        self.dispatch_calls: list[dict] = []
        self.dispatch_handler = None
        self.server_ws = None
        self.client_inbox: asyncio.Queue = asyncio.Queue()
        self.server_inbox: asyncio.Queue = asyncio.Queue()
        self._server_task: asyncio.Task | None = None
        self._bot_task: asyncio.Task | None = None

    async def start(self):
        hub = self.hub
        client_inbox = self.client_inbox
        server_inbox = self.server_inbox

        class _WS:
            headers = {"x-management-token": TOKEN}

            async def accept(self):
                return None

            async def receive(self):
                return await server_inbox.get()

            async def send_json(self, frame):
                await client_inbox.put({"type": "websocket.receive", "text": json.dumps(frame)})

            async def close(self, code: int = 1000):
                await client_inbox.put({"type": "websocket.disconnect", "code": code})

        self.server_ws = _WS()
        self._server_task = asyncio.create_task(hub.handle_websocket(self.server_ws))
        self._bot_task = asyncio.create_task(self._bot_loop())
        for _ in range(100):
            if hub.connected:
                break
            await asyncio.sleep(0.01)
        assert hub.connected

    async def _bot_loop(self):
        while True:
            msg = await self.client_inbox.get()
            if msg["type"] == "websocket.disconnect":
                return
            frame = json.loads(msg["text"])
            if frame.get("type") == "rpc":
                req_id = frame["id"]
                action = frame["action"]
                payload = frame["payload"]
                if action == "auth.resolve_permissions":
                    subj = payload["subject_uuid"]
                    data = self.permissions_by_subject.get(
                        subj,
                        {
                            "is_superuser": False,
                            "blocked": False,
                            "capabilities": [],
                            "modules": [],
                            "clanbattle_groups": [],
                        },
                    )
                    await self.server_inbox.put(
                        {
                            "type": "websocket.receive",
                            "text": json.dumps(
                                {"type": "rpc_result", "id": req_id, "status": 200, "data": data}
                            ),
                        }
                    )
                elif action == "module.dispatch":
                    self.dispatch_calls.append(payload)
                    if self.dispatch_handler is not None:
                        status, data = await self.dispatch_handler(payload)
                    else:
                        status, data = 200, {"live": True, "path": payload["path"]}
                    await self.server_inbox.put(
                        {
                            "type": "websocket.receive",
                            "text": json.dumps(
                                {"type": "rpc_result", "id": req_id, "status": status, "data": data}
                            ),
                        }
                    )

    async def send_event(self, event_name: str, payload: dict) -> dict:
        handler = self.hub._event_handlers[event_name]
        return await handler(payload)

    async def disconnect_bot(self):
        await self.server_inbox.put({"type": "websocket.disconnect", "code": 1000})
        if self._server_task is not None:
            await asyncio.gather(self._server_task, return_exceptions=True)
        if self._bot_task is not None:
            self._bot_task.cancel()
            await asyncio.gather(self._bot_task, return_exceptions=True)

    async def close(self):
        await self.disconnect_bot()


async def _register_and_bind(harness: _ScriptedBotHub, client: AsyncClient, username: str, subject_uuid: str):
    reg = await client.post(
        "/manage/api/auth/register",
        headers=WRITE_HEADERS,
        json={"username": username, "password": "Password1234", "display_name": username},
    )
    assert reg.status_code == 201, reg.text
    challenge = await client.post("/manage/api/account/bind/start", headers=WRITE_HEADERS, json={})
    code = challenge.json()["code"]
    ack = await harness.send_event(
        "bind.submit",
        {
            "code": code,
            "subject_uuid": subject_uuid,
            "adapter": "qq",
            "bot_id": "app-1",
            "platform_id": f"openid-{username}",
            "legacy_qq": None,
            "display_name": username,
            "external_label": f"qq:{username}",
        },
    )
    assert ack["ok"] is True, ack
    confirm = await client.post(
        "/manage/api/account/bind/confirm",
        headers=WRITE_HEADERS,
        json={"code": code},
    )
    assert confirm.status_code == 200, confirm.text


@pytest.mark.asyncio
async def test_snapshot_push_serves_reads_locally_and_supports_force_refresh(tmp_path):
    # Arrange
    harness = _ScriptedBotHub(tmp_path)
    harness.permissions_by_subject["subj-admin"] = {
        "is_superuser": True,
        "blocked": False,
        "capabilities": [],
        "modules": ["ops", "permissions", "clanbattle", "tournament"],
        "clanbattle_groups": [],
    }

    async with AsyncExitStack() as stack:
        await stack.enter_async_context(harness.app.router.lifespan_context(harness.app))
        await harness.start()
        try:
            client = await stack.enter_async_context(
                AsyncClient(transport=ASGITransport(app=harness.app), base_url=PUBLIC_URL)
            )
            await _register_and_bind(harness, client, "admin_user", "subj-admin")

            upsert = await harness.send_event(
                "snapshot.upsert",
                {
                    "items": [
                        {
                            "module": "ops",
                            "resource_key": "maintenance/status",
                            "payload": {"catalog": {"status": "idle"}, "roster": {"status": "ok"}},
                        },
                        {
                            "module": "permissions",
                            "resource_key": "groups",
                            "payload": {"groups": [{"group_id": "456", "label": "测试群"}]},
                        },
                    ]
                },
            )
            assert upsert["ok"] is True

            # Act 1: normal GET reads locally without calling module.dispatch
            ops_res = await client.get("/manage/api/ops/maintenance/status")
            groups_res = await client.get("/manage/api/permissions/groups")

            # Assert 1
            assert ops_res.status_code == 200
            assert ops_res.json() == {"catalog": {"status": "idle"}, "roster": {"status": "ok"}}
            assert ops_res.headers.get("x-data-source") == "snapshot"
            assert ops_res.headers.get("x-snapshot-updated-at")
            assert groups_res.status_code == 200
            assert groups_res.json() == {"groups": [{"group_id": "456", "label": "测试群"}]}
            assert groups_res.headers.get("x-data-source") == "snapshot"
            assert harness.dispatch_calls == []

            # Act 2: ?refresh=1 forces live RPC (stripping refresh from query) and writes through
            async def live_dispatch(payload):
                assert "refresh" not in payload["query"]
                return 200, {"catalog": {"status": "running"}, "roster": {"status": "ok"}}

            harness.dispatch_handler = live_dispatch
            refreshed = await client.get("/manage/api/ops/maintenance/status?refresh=1")
            cached_again = await client.get("/manage/api/ops/maintenance/status")

            # Assert 2
            assert refreshed.status_code == 200
            assert refreshed.json()["catalog"]["status"] == "running"
            assert refreshed.headers.get("x-data-source") == "live"
            assert len(harness.dispatch_calls) == 1
            assert cached_again.status_code == 200
            assert cached_again.json()["catalog"]["status"] == "running"
            assert cached_again.headers.get("x-data-source") == "snapshot"
            assert len(harness.dispatch_calls) == 1
        finally:
            await harness.close()


@pytest.mark.asyncio
async def test_stale_snapshot_fallback_on_timeout_and_invalidation_read_through(tmp_path):
    # Arrange
    harness = _ScriptedBotHub(tmp_path)
    harness.permissions_by_subject["subj-admin"] = {
        "is_superuser": True,
        "blocked": False,
        "capabilities": [],
        "modules": ["ops"],
        "clanbattle_groups": [],
    }

    async with AsyncExitStack() as stack:
        await stack.enter_async_context(harness.app.router.lifespan_context(harness.app))
        await harness.start()
        try:
            client = await stack.enter_async_context(
                AsyncClient(transport=ASGITransport(app=harness.app), base_url=PUBLIC_URL)
            )
            await _register_and_bind(harness, client, "admin_stale", "subj-admin")

            await harness.send_event(
                "snapshot.upsert",
                {
                    "items": [
                        {
                            "module": "ops",
                            "resource_key": "arena/status",
                            "payload": {"window": "14:00-15:00"},
                        }
                    ]
                },
            )

            # Act 1: force refresh when Bot RPC times out -> falls back to stale snapshot instead of 504
            async def slow_dispatch(payload):
                await asyncio.sleep(2.0)
                return 200, {"window": "never"}

            harness.dispatch_handler = slow_dispatch
            fallback = await client.get("/manage/api/ops/arena/status?refresh=1")

            # Assert 1
            assert fallback.status_code == 200
            assert fallback.json() == {"window": "14:00-15:00"}
            assert fallback.headers.get("x-data-source") == "stale-snapshot"
            assert fallback.headers.get("x-data-stale") == "1"

            # Act 2: invalidate snapshot -> next GET reads through to Bot
            inv = await harness.send_event(
                "snapshot.invalidate",
                {"module": "ops", "resource_keys": ["arena/status"]},
            )
            assert inv["ok"] is True

            async def fresh_dispatch(payload):
                return 200, {"window": "15:00-16:00"}

            harness.dispatch_handler = fresh_dispatch
            after_inv = await client.get("/manage/api/ops/arena/status")

            # Assert 2
            assert after_inv.status_code == 200
            assert after_inv.json() == {"window": "15:00-16:00"}
            assert after_inv.headers.get("x-data-source") == "live"
        finally:
            await harness.close()


@pytest.mark.asyncio
async def test_shared_snapshots_enforce_realtime_per_user_authorization(tmp_path):
    # Arrange
    harness = _ScriptedBotHub(tmp_path)
    harness.permissions_by_subject["subj-admin"] = {
        "is_superuser": False,
        "blocked": False,
        "capabilities": ["clanbattle.manage", "tournament.view"],
        "modules": ["clanbattle", "tournament"],
        "clanbattle_groups": [
            {
                "group_id": "group-uuid-456",
                "label": "测试会战群",
                "admin": True,
                "legacy_group": "456",
                "group_openid": "qq-room-456",
            }
        ],
        "tournament_access": {
            "can_create": True,
            "events": {"1": ["manage_event", "submit_score"]},
        },
    }
    harness.permissions_by_subject["subj-viewer"] = {
        "is_superuser": False,
        "blocked": False,
        "capabilities": ["clanbattle.view", "tournament.view"],
        "modules": ["clanbattle", "tournament"],
        "clanbattle_groups": [
            {
                "group_id": "group-uuid-456",
                "label": "测试会战群",
                "admin": False,
                "legacy_group": "456",
                "group_openid": "qq-room-456",
            }
        ],
        "tournament_access": {
            "can_create": False,
            "events": {"1": []},
        },
    }
    harness.permissions_by_subject["subj-outsider"] = {
        "is_superuser": False,
        "blocked": False,
        "capabilities": ["tournament.view"],
        "modules": ["tournament"],
        "clanbattle_groups": [],
        "tournament_access": {
            "can_create": False,
            "events": {},
        },
    }

    async with AsyncExitStack() as stack:
        await stack.enter_async_context(harness.app.router.lifespan_context(harness.app))
        await harness.start()
        try:
            admin_client = await stack.enter_async_context(
                AsyncClient(transport=ASGITransport(app=harness.app), base_url=PUBLIC_URL)
            )
            viewer_client = await stack.enter_async_context(
                AsyncClient(transport=ASGITransport(app=harness.app), base_url=PUBLIC_URL)
            )
            outsider_client = await stack.enter_async_context(
                AsyncClient(transport=ASGITransport(app=harness.app), base_url=PUBLIC_URL)
            )
            await _register_and_bind(harness, admin_client, "cb_admin", "subj-admin")
            await _register_and_bind(harness, viewer_client, "cb_viewer", "subj-viewer")
            await _register_and_bind(harness, outsider_client, "tour_outsider", "subj-outsider")

            await harness.send_event(
                "snapshot.upsert",
                {
                    "items": [
                        {
                            "module": "clanbattle",
                            "resource_key": "status:group-uuid-456",
                            "payload": {
                                "report": {
                                    "title": "会战状态",
                                    "sections": [
                                        ["成员", ["名称"], [["A"], ["B"], ["C"]], [100]],
                                        ["提示", ["说明"], [["保持显示"]], [100]],
                                    ],
                                },
                                "freshness": {"synced": True},
                            },
                        },
                        {
                            "module": "clanbattle",
                            "resource_key": "settings:group-uuid-456",
                            "payload": {"settings": {"broadcast": True, "rankline": False}},
                        },
                        {
                            "module": "tournament",
                            "resource_key": "list",
                            "payload": {
                                "providers": [{"id": "lxns", "name": "LXNS"}],
                                "items": [
                                    {"id": 1, "slug": "spring", "name": "春季赛", "status": "active", "permissions": []},
                                ],
                                "groups": [{"group_id": "456", "label": "测试会战群"}],
                            },
                        },
                        {
                            "module": "tournament",
                            "resource_key": "detail:1",
                            "payload": {
                                "id": 1,
                                "slug": "spring",
                                "name": "春季赛",
                                "status": "active",
                                "permissions": [],
                                "rule_spec": {"version": 1},
                                "role_presets": [],
                                "providers": [{"id": "lxns", "name": "LXNS"}],
                            },
                        },
                        {
                            "module": "tournament",
                            "resource_key": "leaderboard:1:overall",
                            "payload": {
                                "leaderboard": {"id": "overall", "title": "总榜"},
                                "rows": [{"rank": 1, "display_name": "P1", "total_points": 100}],
                            },
                        },
                    ]
                },
            )

            # Act & Assert: clanbattle groups served locally, status paginated + editable injected per user
            g_res = await viewer_client.get("/manage/api/clanbattle/groups")
            assert g_res.status_code == 200
            assert g_res.json()["groups"][0]["group_id"] == "group-uuid-456"

            admin_status = await admin_client.get(
                "/manage/api/clanbattle/status?group=456&offset=1&limit=1"
            )
            viewer_status = await viewer_client.get(
                "/manage/api/clanbattle/status?group=qq-room-456&offset=0&limit=2"
            )
            assert admin_status.status_code == 200
            assert admin_status.json()["editable"] is True
            assert admin_status.json()["report"]["sections"][0][2] == [["B"]]
            assert admin_status.json()["report"]["sections"][1][2] == [["保持显示"]]
            assert admin_status.json()["has_more"] is True
            assert viewer_status.status_code == 200
            assert viewer_status.json()["editable"] is False
            assert viewer_status.json()["report"]["sections"][0][2] == [["A"], ["B"]]

            admin_settings = await admin_client.get("/manage/api/clanbattle/settings?group=456")
            viewer_settings = await viewer_client.get("/manage/api/clanbattle/settings?group=456")
            assert admin_settings.json() == {"settings": {"broadcast": True, "rankline": False}, "editable": True}
            assert viewer_settings.json() == {"settings": {"broadcast": True, "rankline": False}, "editable": False}

            # Unauthorized group must be rejected (403) without leaking snapshot
            unauth_group = await viewer_client.get("/manage/api/clanbattle/status?group=other-group")
            assert unauth_group.status_code == 403

            # Tournament snapshots respect per-user visibility & permissions
            admin_list = await admin_client.get("/manage/api/tournament/list")
            viewer_list = await viewer_client.get("/manage/api/tournament/list")
            outsider_list = await outsider_client.get("/manage/api/tournament/list")
            assert admin_list.json()["can_create"] is True
            assert admin_list.json()["items"][0]["permissions"] == ["manage_event", "submit_score"]
            assert admin_list.json()["groups"] == [{"group_id": "456", "label": "测试会战群"}]
            assert viewer_list.json()["can_create"] is False
            assert viewer_list.json()["items"][0]["permissions"] == []
            assert viewer_list.json()["groups"] == []
            assert outsider_list.json()["items"] == []

            admin_detail = await admin_client.get("/manage/api/tournament/detail?id=1")
            viewer_detail = await viewer_client.get("/manage/api/tournament/detail?id=1")
            outsider_detail = await outsider_client.get("/manage/api/tournament/detail?id=1")
            outsider_lb = await outsider_client.get(
                "/manage/api/tournament/leaderboard?id=1&leaderboard=overall"
            )
            assert admin_detail.status_code == 200
            assert admin_detail.json()["permissions"] == ["manage_event", "submit_score"]
            assert viewer_detail.status_code == 200
            assert viewer_detail.json()["permissions"] == []
            assert outsider_detail.status_code == 403
            assert outsider_lb.status_code == 403
            assert harness.dispatch_calls == []
        finally:
            await harness.close()


@pytest.mark.asyncio
async def test_aliases_snapshots_enforce_subpage_capabilities_and_invalidate_on_write(tmp_path):
    # Arrange
    harness = _ScriptedBotHub(tmp_path)
    harness.permissions_by_subject["subj-submit"] = {
        "is_superuser": False,
        "blocked": False,
        "capabilities": ["aliases.submit"],
        "modules": ["aliases"],
        "clanbattle_groups": [],
    }
    harness.permissions_by_subject["subj-review"] = {
        "is_superuser": False,
        "blocked": False,
        "capabilities": ["aliases.review"],
        "modules": ["aliases"],
        "clanbattle_groups": [],
    }
    harness.permissions_by_subject["subj-manage"] = {
        "is_superuser": False,
        "blocked": False,
        "capabilities": ["aliases.manage"],
        "modules": ["aliases"],
        "clanbattle_groups": [],
    }

    async with AsyncExitStack() as stack:
        await stack.enter_async_context(harness.app.router.lifespan_context(harness.app))
        await harness.start()
        try:
            sub_client = await stack.enter_async_context(
                AsyncClient(transport=ASGITransport(app=harness.app), base_url=PUBLIC_URL)
            )
            rev_client = await stack.enter_async_context(
                AsyncClient(transport=ASGITransport(app=harness.app), base_url=PUBLIC_URL)
            )
            mgr_client = await stack.enter_async_context(
                AsyncClient(transport=ASGITransport(app=harness.app), base_url=PUBLIC_URL)
            )
            await _register_and_bind(harness, sub_client, "alias_sub", "subj-submit")
            await _register_and_bind(harness, rev_client, "alias_rev", "subj-review")
            await _register_and_bind(harness, mgr_client, "alias_mgr", "subj-manage")

            upsert = await harness.send_event(
                "snapshot.upsert",
                {
                    "items": [
                        {"module": "aliases", "resource_key": "games", "payload": ["maimai", "sdvx"]},
                        {
                            "module": "aliases",
                            "resource_key": "requests:review:pending",
                            "payload": {
                                "items": [{"id": 10, "status": "pending", "operation": "ADD_ALIAS", "can_withdraw": False}],
                                "next_cursor": 10,
                                "has_more": False,
                            },
                        },
                        {
                            "module": "aliases",
                            "resource_key": "candidates:0",
                            "payload": {"items": [{"id": 7, "song_ids": [1, 2]}], "next_cursor": 7, "has_more": False},
                        },
                        {
                            "module": "aliases",
                            "resource_key": "imports",
                            "payload": [{"id": 3, "game_code": "sdvx", "pending": 2}],
                        },
                    ]
                },
            )
            assert upsert["ok"] is True
            assert upsert["count"] == 4

            # Act & Assert: submitter can read games, forbidden on review/manage snapshots
            games_res = await sub_client.get("/manage/api/aliases/games")
            assert games_res.status_code == 200
            assert games_res.json() == ["maimai", "sdvx"]
            assert games_res.headers.get("x-data-source") == "snapshot"
            assert (await sub_client.get("/manage/api/aliases/requests?mine=false&status=pending&after=0")).status_code == 403
            assert (await sub_client.get("/manage/api/aliases/candidates?after=0")).status_code == 403
            assert (await sub_client.get("/manage/api/aliases/imports")).status_code == 403

            # Reviewer can read review queue snapshot, forbidden on manage-only snapshots
            rev_req = await rev_client.get("/manage/api/aliases/requests?mine=false&status=pending&after=0")
            assert rev_req.status_code == 200
            assert rev_req.json()["items"][0]["id"] == 10
            assert rev_req.headers.get("x-data-source") == "snapshot"
            assert (await rev_client.get("/manage/api/aliases/candidates?after=0")).status_code == 403
            assert (await rev_client.get("/manage/api/aliases/imports")).status_code == 403

            # Manager can read all snapshots with 0 Bot RPC calls so far
            cand_res = await mgr_client.get("/manage/api/aliases/candidates?after=0")
            imp_res = await mgr_client.get("/manage/api/aliases/imports")
            assert cand_res.status_code == 200 and cand_res.json()["items"][0]["id"] == 7
            assert imp_res.status_code == 200 and imp_res.json()[0]["game_code"] == "sdvx"
            assert harness.dispatch_calls == []

            # POST write invalidates aliases snapshots immediately
            async def live_alias_dispatch(payload):
                if payload["method"] == "POST":
                    return 200, {"id": 11}
                return 200, ["maimai", "sdvx", "chunithm"]

            harness.dispatch_handler = live_alias_dispatch
            post_res = await mgr_client.post(
                "/manage/api/aliases/requests",
                headers=WRITE_HEADERS,
                json={"operation": "ADD_ALIAS", "payload": {}, "idempotency_key": "k1"},
            )
            assert post_res.status_code == 200
            refreshed_games = await mgr_client.get("/manage/api/aliases/games")
            assert refreshed_games.status_code == 200
            assert refreshed_games.json() == ["maimai", "sdvx", "chunithm"]
            assert refreshed_games.headers.get("x-data-source") == "live"
        finally:
            await harness.close()


@pytest.mark.asyncio
async def test_offline_bot_serves_cached_snapshots_readonly_and_blocks_writes_and_expired_cache(tmp_path):
    # Arrange
    from datetime import timedelta
    from src.management_web.db import WebPermissionCache, utcnow

    harness = _ScriptedBotHub(tmp_path)
    harness.permissions_by_subject["subj-admin"] = {
        "is_superuser": True,
        "blocked": False,
        "capabilities": ["aliases.manage"],
        "modules": ["ops", "aliases"],
        "clanbattle_groups": [],
    }

    async with AsyncExitStack() as stack:
        await stack.enter_async_context(harness.app.router.lifespan_context(harness.app))
        await harness.start()
        try:
            client = await stack.enter_async_context(
                AsyncClient(transport=ASGITransport(app=harness.app), base_url=PUBLIC_URL)
            )
            await _register_and_bind(harness, client, "offline_admin", "subj-admin")

            await harness.send_event(
                "snapshot.upsert",
                {
                    "items": [
                        {"module": "ops", "resource_key": "maintenance/status", "payload": {"catalog": "ready"}},
                        {"module": "aliases", "resource_key": "games", "payload": ["maimai"]},
                    ]
                },
            )
            # Warm WebPermissionCache while Bot is online
            warm = await client.get("/manage/api/ops/maintenance/status")
            assert warm.status_code == 200
            assert warm.headers.get("x-data-source") == "snapshot"

            # Disconnect Bot completely
            await harness.disconnect_bot()

            # Act 1: GET with local snapshot succeeds in readonly stale-snapshot mode
            offline_ops = await client.get("/manage/api/ops/maintenance/status")
            offline_games = await client.get("/manage/api/aliases/games")
            offline_me = await client.get("/manage/api/aliases/me")
            # GET without local snapshot fails closed with 503
            offline_missing = await client.get("/manage/api/ops/priconne/status")
            # POST write fails closed with 503
            offline_post = await client.post(
                "/manage/api/ops/maintenance/cache-clean",
                headers=WRITE_HEADERS,
                json={},
            )

            # Assert 1
            assert offline_ops.status_code == 200
            assert offline_ops.json() == {"catalog": "ready"}
            assert offline_ops.headers.get("x-data-source") == "stale-snapshot"
            assert offline_ops.headers.get("x-data-stale") == "1"
            assert offline_ops.headers.get("x-permissions-stale") == "1"

            assert offline_games.status_code == 200
            assert offline_games.json() == ["maimai"]
            assert offline_games.headers.get("x-permissions-stale") == "1"

            assert offline_me.status_code == 200
            assert offline_me.json()["can_manage"] is True
            assert offline_me.json()["can_review"] is True
            assert offline_me.headers.get("x-data-source") == "stale-snapshot"

            assert offline_missing.status_code == 503
            assert offline_post.status_code == 503

            # Act 2: Expired offline permission cache (> 24h) must NOT allow offline reads
            async with harness.app.state.db.session() as session:
                row = await session.get(WebPermissionCache, "subj-admin")
                row.refreshed_at = utcnow() - timedelta(hours=25)
                await session.commit()
            expired_res = await client.get("/manage/api/ops/maintenance/status")
            assert expired_res.status_code == 503
        finally:
            await harness.close()


@pytest.mark.asyncio
async def test_single_flight_coalesces_concurrent_permission_resolves(tmp_path):
    # Arrange
    harness = _ScriptedBotHub(tmp_path)
    harness.permissions_by_subject["subj-sf"] = {
        "is_superuser": True,
        "blocked": False,
        "capabilities": [],
        "modules": ["ops", "permissions"],
        "clanbattle_groups": [],
    }
    perm_calls = 0
    original_bot_loop = harness._bot_loop

    async def slow_perm_bot_loop():
        nonlocal perm_calls
        while True:
            msg = await harness.client_inbox.get()
            if msg["type"] == "websocket.disconnect":
                return
            frame = json.loads(msg["text"])
            if frame.get("type") != "rpc":
                continue
            if frame.get("action") == "auth.resolve_permissions":
                perm_calls += 1
                req_id = frame["id"]
                subj = frame["payload"]["subject_uuid"]

                async def _reply(rid=req_id, s=subj):
                    await asyncio.sleep(0.08)
                    await harness.server_inbox.put(
                        {
                            "type": "websocket.receive",
                            "text": json.dumps(
                                {
                                    "type": "rpc_result",
                                    "id": rid,
                                    "status": 200,
                                    "data": harness.permissions_by_subject[s],
                                }
                            ),
                        }
                    )

                asyncio.create_task(_reply())

    harness._bot_loop = slow_perm_bot_loop

    async with AsyncExitStack() as stack:
        await stack.enter_async_context(harness.app.router.lifespan_context(harness.app))
        await harness.start()
        try:
            client = await stack.enter_async_context(
                AsyncClient(transport=ASGITransport(app=harness.app), base_url=PUBLIC_URL)
            )
            await _register_and_bind(harness, client, "sf_admin", "subj-sf")
            await harness.send_event(
                "snapshot.upsert",
                {
                    "items": [
                        {"module": "ops", "resource_key": "maintenance/status", "payload": {"ok": 1}},
                        {"module": "ops", "resource_key": "arena/status", "payload": {"ok": 2}},
                        {"module": "permissions", "resource_key": "groups", "payload": {"groups": []}},
                        {"module": "permissions", "resource_key": "overview", "payload": {"capabilities": []}},
                    ]
                },
            )
            perm_calls = 0

            # Act: fire 4 concurrent GET requests for the same user
            responses = await asyncio.gather(
                client.get("/manage/api/ops/maintenance/status"),
                client.get("/manage/api/ops/arena/status"),
                client.get("/manage/api/permissions/groups"),
                client.get("/manage/api/permissions/overview"),
            )

            # Assert: all 4 succeed while sharing 1 single-flight permission RPC
            assert [r.status_code for r in responses] == [200, 200, 200, 200]
            assert perm_calls == 1
        finally:
            await harness.close()


@pytest.mark.asyncio
async def test_health_uplink_diagnostics_and_sse_event_broadcasts(tmp_path):
    # Arrange
    harness = _ScriptedBotHub(tmp_path)
    harness.permissions_by_subject["subj-sse"] = {
        "is_superuser": True,
        "blocked": False,
        "capabilities": [],
        "modules": ["ops"],
        "clanbattle_groups": [],
    }

    async with AsyncExitStack() as stack:
        await stack.enter_async_context(harness.app.router.lifespan_context(harness.app))
        await harness.start()
        try:
            anon_client = await stack.enter_async_context(
                AsyncClient(transport=ASGITransport(app=harness.app), base_url=PUBLIC_URL)
            )
            # Unauthenticated SSE stream must return 401
            unauth = await anon_client.get("/manage/api/events/stream")
            assert unauth.status_code == 401

            # Bot sends hello metadata frame
            await harness.server_inbox.put(
                {
                    "type": "websocket.receive",
                    "text": json.dumps({"type": "hello", "modules": ["ops", "clanbattle"]}),
                }
            )
            await asyncio.sleep(0.05)

            health = await anon_client.get("/manage/api/health")
            assert health.status_code == 200
            hdata = health.json()
            assert hdata["bot_online"] is True
            assert hdata["uplink"]["connected"] is True
            assert hdata["uplink"]["connected_at"] is not None
            assert hdata["uplink"]["modules"] == ["ops", "clanbattle"]

            # Subscribe to event broker and verify snapshot / permissions / bot_status broadcasts
            broker = harness.app.state.event_broker
            with broker.subscribe() as queue:
                await harness.send_event(
                    "snapshot.upsert",
                    {
                        "items": [
                            {
                                "module": "ops",
                                "resource_key": "maintenance/status",
                                "payload": {"secret": "not-in-sse"},
                            }
                        ]
                    },
                )
                ev1 = await asyncio.wait_for(queue.get(), timeout=1.0)
                assert ev1["event"] == "snapshot"
                assert ev1["data"] == {"modules": ["ops"], "resource_keys": ["ops:maintenance/status"]}
                assert "secret" not in json.dumps(ev1)

                await harness.send_event("permissions.invalidated", {"subject_uuid": "subj-sse"})
                ev2 = await asyncio.wait_for(queue.get(), timeout=1.0)
                assert ev2["event"] == "permissions"

                await harness.disconnect_bot()
                ev3 = await asyncio.wait_for(queue.get(), timeout=1.0)
                assert ev3["event"] == "bot_status"
                assert ev3["data"]["bot_online"] is False
        finally:
            await harness.close()


@pytest.mark.asyncio
async def test_clanbattle_build_snapshots_handles_official_qq_group_and_discovers_db_groups(
    app, monkeypatch
):
    # Arrange
    import nonebot

    nonebot.require("src.plugins.management")
    from src.plugins.platform_adapter.legacy import OfficialGroupMembers
    from src.plugins.priconne.clanbattle import web as cb_web

    group_uuid = "d0264df8-785d-4d18-90a9-abc889da9a16"

    class _FakeQQBot:
        def __init__(self, self_id: str):
            self.self_id = self_id

    bot1 = _FakeQQBot("app-1")
    bot2 = _FakeQQBot("app-2")

    async def fake_transports(gid):
        assert str(gid) == group_uuid
        return 123456, "app-2", "qq-openid-1"

    async def fake_push_settings(gid):
        return {"broadcast": True, "rankline": False}

    async def fake_battle_group(gid):
        return group_uuid

    seen_bots: list[object] = []

    async def fake_query_report(bot, battle_gid, report_kind, *, group_number=None):
        seen_bots.append(bot)
        return {
            "title": f"report:{report_kind}",
            "metadata": "test",
            "cards": [],
            "sections": [],
            "freshness": {"period_id": 1},
        }

    async def fake_db_groups():
        return [(group_uuid, "qq-openid-1", "123456")]

    async def fake_cap_groups():
        return {}, []

    monkeypatch.setattr(cb_web, "_resolve_group_transports", fake_transports)
    monkeypatch.setattr(cb_web, "_all_bots", lambda: [bot1, bot2])
    monkeypatch.setattr(cb_web, "_is_qq_bot", lambda b: isinstance(b, _FakeQQBot))
    monkeypatch.setattr(cb_web, "_is_onebot_bot", lambda b: False)
    monkeypatch.setattr(cb_web, "push_settings", fake_push_settings)
    monkeypatch.setattr(cb_web, "battle_group", fake_battle_group)
    monkeypatch.setattr(cb_web, "query_report", fake_query_report)
    monkeypatch.setattr(cb_web, "discover_clanbattle_groups", lambda: [])
    monkeypatch.setattr(cb_web, "_discover_db_clanbattle_groups", fake_db_groups)
    monkeypatch.setattr(cb_web, "_clanbattle_capability_groups", fake_cap_groups)

    # Act
    discovered = await cb_web._snapshot_group_targets(None)
    items = await cb_web.build_snapshots(group_uuid)

    # Assert
    assert group_uuid in [str(t) for t in discovered]
    assert seen_bots
    assert all(isinstance(b, OfficialGroupMembers) for b in seen_bots)
    assert all(b.group_openid == "qq-openid-1" and b.self_id == "app-2" for b in seen_bots)
    keys = {item["resource_key"] for item in items}
    assert f"settings:{group_uuid}" in keys
    assert f"status:{group_uuid}" in keys
    assert "status:123456" in keys
    json.dumps(items, ensure_ascii=False)


@pytest.mark.asyncio
async def test_tournament_wire_and_push_snapshots_isolate_non_serializable_items(app):
    # Arrange
    import nonebot

    nonebot.require("src.plugins.management")
    from src.plugins.management.uplink import ManagementUplink
    from src.plugins.tournament.domain import LeaderboardSpec
    from src.plugins.tournament.web.adapter import _wire

    board = LeaderboardSpec(leaderboard_id="overall", title="总榜", stage_ids=["s1"])

    # Act 1: _wire must serialize Pydantic models cleanly
    wired_board = _wire(board)
    encoded_board = json.dumps(wired_board, ensure_ascii=False)

    # Assert 1
    assert isinstance(wired_board, dict)
    assert wired_board["leaderboard_id"] == "overall"
    assert '"overall"' in encoded_board

    # Act 2: push_snapshots must skip unserializable items instead of crashing on_connected
    sent_events: list[tuple[str, dict]] = []
    uplink = ManagementUplink(portal=None, relay_url=PUBLIC_URL, token=TOKEN)
    uplink._ws = object()
    uplink._ready = True

    async def fake_send_event(event_name: str, payload: dict, *, timeout=None):
        sent_events.append((event_name, payload))
        return {"ok": True, "data": {}, "detail": ""}

    uplink.send_event = fake_send_event  # type: ignore[method-assign]
    ok = await uplink.push_snapshots(
        [
            {"module": "tournament", "resource_key": "leaderboard:1:bad", "payload": {"x": object()}},
            {"module": "ops", "resource_key": "arena/status", "payload": {"ok": True}},
        ]
    )

    # Assert 2
    assert ok is True
    assert len(sent_events) == 1
    assert sent_events[0][0] == "snapshot.upsert"
    assert sent_events[0][1]["items"] == [
        {"module": "ops", "resource_key": "arena/status", "payload": {"ok": True}}
    ]


@pytest.mark.asyncio
async def test_clanbattle_snapshot_matches_real_accessible_group_id_and_editable_fields(tmp_path):
    # Arrange
    group_uuid = "d0264df8-785d-4d18-90a9-abc889da9a16"
    harness = _ScriptedBotHub(tmp_path)
    harness.permissions_by_subject["subj-cb-admin"] = {
        "is_superuser": False,
        "blocked": False,
        "capabilities": ["clanbattle.manage"],
        "modules": ["clanbattle"],
        "clanbattle_groups": [
            {
                "id": group_uuid,
                "label": "官方会战群",
                "editable": True,
                "group_openid": "qq-room-1",
                "legacy_group": "123456",
            }
        ],
    }
    harness.permissions_by_subject["subj-cb-viewer"] = {
        "is_superuser": False,
        "blocked": False,
        "capabilities": ["clanbattle.view"],
        "modules": ["clanbattle"],
        "clanbattle_groups": [
            {
                "id": group_uuid,
                "label": "官方会战群",
                "editable": False,
                "group_openid": "qq-room-1",
                "legacy_group": "123456",
            }
        ],
    }

    async with AsyncExitStack() as stack:
        await stack.enter_async_context(harness.app.router.lifespan_context(harness.app))
        await harness.start()
        try:
            admin_client = await stack.enter_async_context(
                AsyncClient(transport=ASGITransport(app=harness.app), base_url=PUBLIC_URL)
            )
            viewer_client = await stack.enter_async_context(
                AsyncClient(transport=ASGITransport(app=harness.app), base_url=PUBLIC_URL)
            )
            await _register_and_bind(harness, admin_client, "real_cb_admin", "subj-cb-admin")
            await _register_and_bind(harness, viewer_client, "real_cb_viewer", "subj-cb-viewer")

            await harness.send_event(
                "snapshot.upsert",
                {
                    "items": [
                        {
                            "module": "clanbattle",
                            "resource_key": f"status:{group_uuid}",
                            "payload": {"report": {"title": "实时状态", "sections": []}, "freshness": None},
                        },
                        {
                            "module": "clanbattle",
                            "resource_key": f"settings:{group_uuid}",
                            "payload": {"settings": {"broadcast": True, "rankline": True}},
                        },
                    ]
                },
            )

            # Act
            admin_status = await admin_client.get(f"/manage/api/clanbattle/status?group={group_uuid}")
            viewer_status = await viewer_client.get(f"/manage/api/clanbattle/status?group={group_uuid}")
            admin_settings = await admin_client.get("/manage/api/clanbattle/settings?group=123456")

            # Assert
            assert admin_status.status_code == 200, admin_status.text
            assert admin_status.headers["X-Data-Source"] == "snapshot"
            assert admin_status.json()["editable"] is True

            assert viewer_status.status_code == 200, viewer_status.text
            assert viewer_status.headers["X-Data-Source"] == "snapshot"
            assert viewer_status.json()["editable"] is False

            assert admin_settings.status_code == 200, admin_settings.text
            assert admin_settings.headers["X-Data-Source"] == "snapshot"
            assert admin_settings.json()["editable"] is True
            assert admin_settings.json()["settings"] == {"broadcast": True, "rankline": True}
            assert len(harness.dispatch_calls) == 0
        finally:
            await harness.close()


@pytest.mark.asyncio
async def test_me_keeps_bot_online_true_with_permissions_stale_on_504_timeout(tmp_path):
    # Arrange
    harness = _ScriptedBotHub(tmp_path)
    harness.permissions_by_subject["subj-timeout"] = {
        "is_superuser": True,
        "blocked": False,
        "capabilities": [],
        "modules": ["ops"],
        "clanbattle_groups": [],
    }
    slow_perms = False

    async def scripted_bot_loop():
        while True:
            msg = await harness.client_inbox.get()
            if msg["type"] == "websocket.disconnect":
                return
            frame = json.loads(msg["text"])
            if frame.get("type") == "rpc" and frame.get("action") == "auth.resolve_permissions":
                if slow_perms:
                    await asyncio.sleep(2.0)
                    continue
                subj = frame["payload"]["subject_uuid"]
                data = harness.permissions_by_subject[subj]
                await harness.server_inbox.put(
                    {
                        "type": "websocket.receive",
                        "text": json.dumps(
                            {"type": "rpc_result", "id": frame["id"], "status": 200, "data": data}
                        ),
                    }
                )

    harness._bot_loop = scripted_bot_loop  # type: ignore[method-assign]

    async with AsyncExitStack() as stack:
        await stack.enter_async_context(harness.app.router.lifespan_context(harness.app))
        await harness.start()
        try:
            client = await stack.enter_async_context(
                AsyncClient(transport=ASGITransport(app=harness.app), base_url=PUBLIC_URL)
            )
            await _register_and_bind(harness, client, "timeout_user", "subj-timeout")
            first = await client.get("/manage/api/me")
            assert first.status_code == 200
            assert first.json()["bot_online"] is True
            assert first.json()["permissions_stale"] is False

            # Act: permission RPC times out (> 1.0s rpc_timeout) while WebSocket stays connected
            slow_perms = True
            second = await client.get("/manage/api/me?refresh=1")

            # Assert
            assert second.status_code == 200, second.text
            body = second.json()
            assert body["bot_online"] is True
            assert body["permissions_stale"] is True
        finally:
            await harness.close()


@pytest.mark.asyncio
async def test_fetch_qq_group_info_falls_back_to_raw_v2_endpoint_on_validation_error():
    from pydantic import ValidationError
    from src import qq_group_members

    # Arrange: bot.get_group_info raises Pydantic ValidationError when QQ omits optional fields
    qq_group_members.clear_cache()

    class _FakeBase:
        def joinpath(self, *parts: str) -> str:
            return "https://api.sgroup.qq.com/" + "/".join(parts)

    class _FakeAdapter:
        def get_api_base(self):
            return _FakeBase()

    class _FakeQQBot:
        self_id = "app-qq-1"
        adapter = _FakeAdapter()

        def __init__(self):
            self.raw_requests: list[tuple[str, str]] = []

        async def get_group_info(self, *, group_id: str):
            from nonebot.adapters.qq.models.qq import GroupInfoReturn

            GroupInfoReturn.model_validate({"group_openid": group_id, "group_name": "星尘公会"})

        async def _request(self, request):
            self.raw_requests.append((request.method, str(request.url)))
            return {
                "group_openid": "OPENID_ABC",
                "group_name": "星尘公会",
                "group_member_num": 28,
            }

    bot = _FakeQQBot()

    # Act
    info = await qq_group_members.fetch_qq_group_info(bot, "OPENID_ABC")
    cached = await qq_group_members.fetch_qq_group_info(bot, "OPENID_ABC")

    # Assert
    assert info == {"group_name": "星尘公会", "member_count": 28}
    assert cached == info
    assert bot.raw_requests == [("GET", "https://api.sgroup.qq.com/v2/groups/OPENID_ABC/info")]


@pytest.mark.asyncio
async def test_directory_persists_names_without_placeholder_overwrite_and_merges_web_users(tmp_path):
    # Arrange
    group_uuid = "d0264df8-785d-4d18-90a9-abc889da9a16"
    harness = _ScriptedBotHub(tmp_path)
    harness.permissions_by_subject["subj-dir-admin"] = {
        "is_superuser": True,
        "blocked": False,
        "capabilities": [],
        "modules": ["permissions", "clanbattle", "tournament", "ops"],
        "clanbattle_groups": [
            {
                "id": group_uuid,
                "label": "星尘会战群",
                "name": "星尘会战群",
                "editable": True,
                "group_openid": "QQ_OPENID_1",
                "legacy_group": "123456",
            }
        ],
    }
    harness.permissions_by_subject["subj-dir-user"] = {
        "is_superuser": False,
        "blocked": False,
        "capabilities": ["clanbattle.view"],
        "modules": ["clanbattle"],
        "clanbattle_groups": [
            {
                "id": group_uuid,
                "label": "星尘会战群",
                "name": "星尘会战群",
                "editable": False,
                "group_openid": "QQ_OPENID_1",
                "legacy_group": "123456",
            }
        ],
    }

    async with AsyncExitStack() as stack:
        await stack.enter_async_context(harness.app.router.lifespan_context(harness.app))
        await harness.start()
        try:
            admin_client = await stack.enter_async_context(
                AsyncClient(transport=ASGITransport(app=harness.app), base_url=PUBLIC_URL)
            )
            user_client = await stack.enter_async_context(
                AsyncClient(transport=ASGITransport(app=harness.app), base_url=PUBLIC_URL)
            )
            await _register_and_bind(harness, admin_client, "dir_admin", "subj-dir-admin")
            await _register_and_bind(harness, user_client, "dir_member", "subj-dir-user")

            # Push real group & user directory via snapshots, then push a degraded placeholder name
            await harness.send_event(
                "snapshot.upsert",
                {
                    "items": [
                        {
                            "module": "permissions",
                            "resource_key": "groups",
                            "payload": {
                                "groups": [
                                    {
                                        "id": "123456",
                                        "name": "星尘会战群",
                                        "adapter": "qq",
                                        "group_openid": "QQ_OPENID_1",
                                        "legacy_group": "123456",
                                        "subject_uuid": group_uuid,
                                    },
                                    {
                                        "id": "999888",
                                        "name": "内部管理群",
                                        "adapter": "onebot",
                                        "legacy_group": "999888",
                                        "subject_uuid": "secret-group-uuid",
                                    },
                                ]
                            },
                        },
                        {
                            "module": "permissions",
                            "resource_key": "directory",
                            "payload": {
                                "groups": {},
                                "users": {"obs-user-uuid": "被动观测昵称"},
                            },
                        },
                    ]
                },
            )
            await harness.send_event(
                "snapshot.upsert",
                {
                    "items": [
                        {
                            "module": "permissions",
                            "resource_key": "groups",
                            "payload": {
                                "groups": [
                                    {
                                        "id": "123456",
                                        "name": "QQ 群 123456",
                                        "adapter": "qq",
                                        "group_openid": "QQ_OPENID_1",
                                        "legacy_group": "123456",
                                        "subject_uuid": group_uuid,
                                    }
                                ]
                            },
                        }
                    ]
                },
            )

            # Act
            admin_dir = await admin_client.get("/manage/api/directory")
            user_dir = await user_client.get("/manage/api/directory")

            # Assert: superuser sees persisted real group names (not overwritten by placeholder) + web users + observed users
            assert admin_dir.status_code == 200, admin_dir.text
            adata = admin_dir.json()
            assert adata["groups"][group_uuid] == "星尘会战群"
            assert adata["groups"]["123456"] == "星尘会战群"
            assert adata["groups"]["QQ_OPENID_1"] == "星尘会战群"
            assert adata["groups"]["secret-group-uuid"] == "内部管理群"
            assert adata["users"]["subj-dir-user"] == "dir_member"
            assert adata["users"]["obs-user-uuid"] == "被动观测昵称"

            # Assert: non-superuser only sees groups in their authorized scope, not unrelated internal groups
            assert user_dir.status_code == 200, user_dir.text
            udata = user_dir.json()
            assert udata["groups"][group_uuid] == "星尘会战群"
            assert "secret-group-uuid" not in udata["groups"]
            assert "999888" not in udata["groups"]
        finally:
            await harness.close()
