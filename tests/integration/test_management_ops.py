from __future__ import annotations

import time
from types import SimpleNamespace

import nonebot
import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient


@pytest_asyncio.fixture
async def ops_env(app, seeded_song_db, arena_storage, monkeypatch, tmp_path):
    nonebot.require("src.plugins.management")
    from src.plugins import management
    from src.plugins.management import ops_adapter
    from src.plugins.permission_admin.core import get_permission_manager
    from src.plugins.platform_adapter import identity

    management.portal.sessions.clear()
    ops_adapter.clear_confirmations()
    monkeypatch.setattr(nonebot.get_driver().config, "superusers", {"999"})

    permission = get_permission_manager()
    monkeypatch.setattr(permission, "_global_blacklist", set())
    monkeypatch.setattr(permission, "_by_plugin", {})

    api = FastAPI()
    api.include_router(management.portal.router)
    async with AsyncClient(
        transport=ASGITransport(app=api),
        base_url="http://console.internal",
    ) as client:
        async def login(qq: str):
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

        yield SimpleNamespace(
            client=client,
            portal=management.portal,
            adapter=ops_adapter,
            login=login,
            sessions=arena_storage,
            tmp_path=tmp_path,
        )

    ops_adapter.clear_confirmations()
    management.portal.sessions.clear()


@pytest.mark.asyncio
async def test_ops_superuser_only_and_openid_admin_actions(ops_env):
    # Arrange
    env = ops_env
    from src.qq_identity import (
        GroupBinding,
        OfficialIdentity,
        confirm_account,
        legacy_user,
        offline_group_request,
        recovery_request,
    )

    user = await env.login("12345")
    assert "ops" not in (await env.portal.resolve_member_permissions(user))["modules"]
    forbidden = await env.client.get("/manage/api/ops/openid/overview")
    assert forbidden.status_code == 403

    admin = await env.login("999")
    assert "ops" in (await env.portal.resolve_member_permissions(admin))["modules"]

    await GroupBinding.create(
        legacy_group="600001",
        app_id="app-1",
        group_openid="g-existing",
        delivery="onebot",
        official_present=True,
    )
    offline_code = await offline_group_request(
        OfficialIdentity("app-1", "admin-openid", "g-pending"),
        "600002",
    )
    recover_code = await recovery_request(
        OfficialIdentity("app-1", "user-openid", None),
        "88881111",
    )

    # Act: inspect overview.
    ov = await env.client.get("/manage/api/ops/openid/overview")
    assert ov.status_code == 200, ov.text
    ov_data = ov.json()
    assert any(
        r["legacy_group"] == "600001" and r["delivery"] == "onebot"
        for r in ov_data["routes"]
    )
    kinds = {(item["kind"], item["legacy"]) for item in ov_data["pending_requests"]}
    assert ("offline-group", "600002") in kinds
    assert ("recover", "88881111") in kinds

    # Act: switch route delivery to qq.
    route_res = await env.client.post(
        "/manage/api/ops/openid/route",
        json={"app_id": "app-1", "legacy_group": "600001", "delivery": "qq"},
    )
    assert route_res.status_code == 200, route_res.text
    updated_route = await GroupBinding.get(app_id="app-1", legacy_group="600001")
    assert updated_route.delivery == "qq"

    # Act: approve offline group request.
    approve_res = await env.client.post(
        "/manage/api/ops/openid/group-approve",
        json={"code": offline_code, "app_id": "app-1", "legacy_group": "600002"},
    )
    assert approve_res.status_code == 200, approve_res.text
    approved_route = await GroupBinding.get(app_id="app-1", legacy_group="600002")
    assert approved_route.group_openid == "g-pending"

    # Act: issue recovery code and verify it redeems for the user.
    issue_res = await env.client.post(
        "/manage/api/ops/openid/issue-recovery",
        json={"code": recover_code, "app_id": "app-1", "legacy_qq": "88881111"},
    )
    assert issue_res.status_code == 200, issue_res.text
    issued_code = issue_res.json()["confirm_code"]
    assert issued_code
    await confirm_account(issued_code, OfficialIdentity("app-1", "user-openid", None))
    assert await legacy_user(OfficialIdentity("app-1", "user-openid", None)) == "88881111"


@pytest.mark.asyncio
async def test_ops_maintenance_catalog_cache_and_roster(ops_env, monkeypatch):
    # Arrange
    env = ops_env
    from src.plugins.chiffon_bot.integrations.lxns.client import lxns_client
    from src.plugins.priconne import pcr_data_updater

    await env.login("999")
    called = {"catalog": 0, "roster": 0, "cleared": []}

    monkeypatch.setattr(lxns_client.catalog, "refresh_status", lambda: "曲库状态正常")
    monkeypatch.setattr(
        lxns_client.catalog,
        "start_background_refresh",
        lambda: (called.__setitem__("catalog", called["catalog"] + 1) or True),
    )
    monkeypatch.setattr(pcr_data_updater, "_update_status", lambda: "花名册已是最新")
    monkeypatch.setattr(
        pcr_data_updater,
        "_request_update",
        lambda: (called.__setitem__("roster", called["roster"] + 1), True),
    )

    fake_adapter = SimpleNamespace(
        game_code="maimai",
        display_name="舞萌 DX",
        clear_image_cache=lambda: called["cleared"].append("maimai"),
    )
    monkeypatch.setattr(
        "src.plugins.chiffon_bot.shared.game.registry.iter_domain_adapters",
        lambda: [fake_adapter],
    )

    # Act & Assert
    st = await env.client.get("/manage/api/ops/maintenance/status")
    assert st.status_code == 200, st.text
    assert st.json()["catalog_status"] == "曲库状态正常"
    assert st.json()["roster_status"] == "花名册已是最新"
    assert "exists" in st.json()["embedding"]

    cat = await env.client.post("/manage/api/ops/maintenance/catalog-refresh", json={})
    assert cat.status_code == 200 and cat.json()["started"] is True
    assert called["catalog"] == 1

    clean = await env.client.post("/manage/api/ops/maintenance/cache-clean", json={})
    assert clean.status_code == 200
    assert clean.json()["domains"] == ["舞萌 DX"]
    assert called["cleared"] == ["maimai"]

    roster = await env.client.post("/manage/api/ops/maintenance/roster-refresh", json={})
    assert roster.status_code == 200 and roster.json()["started"] is True
    assert called["roster"] == 1


@pytest.mark.asyncio
async def test_ops_priconne_captcha_mode_unrestored_cleanup_and_device_id(
    ops_env, monkeypatch
):
    # Arrange
    env = ops_env
    from src.game_account_models import GameMonitor
    from src.plugins.platform_adapter import identity
    from src.plugins.priconne import captcha, clanbattle, pcrclient
    from src.plugins.priconne.orm.models import Record

    await env.login("999")
    monkeypatch.setattr(captcha, "_captcha_auto", False)

    # 1. Captcha mode toggle
    st = await env.client.get("/manage/api/ops/priconne/status")
    assert st.status_code == 200
    assert st.json()["captcha_auto"] is False
    set_auto = await env.client.post(
        "/manage/api/ops/priconne/captcha-mode",
        json={"mode": "auto"},
    )
    assert set_auto.status_code == 200 and set_auto.json()["captcha_auto"] is True
    assert captcha.is_captcha_auto_enabled() is True

    # 2. Unrestored monitor preview & stop
    async with identity.get_session() as db, db.begin():
        room = await identity.verified_group(db, number="700123")
        db.add(
            GameMonitor(
                room=room,
                wanted=True,
                period=42,
                sender="10000",
                reason="掉线待恢复",
                deadline=int(time.time()) - 120,
                snapshot={},
            )
        )
        # Seed a battle record for cleanup test
        fields = {col.name: 0 for col in Record.__table__.columns if col.name != "id"}
        fields.update(group_id=700123, pcrid=111, name="测试", lap=1, boss="1")
        db.add(Record(**fields))

    sent_notices: list[tuple] = []

    async def fake_send_bound_group(target, message, **kwargs):
        sent_notices.append((target, message))

    monkeypatch.setattr(clanbattle, "send_bound_group", fake_send_bound_group)

    prev_un = await env.client.post("/manage/api/ops/priconne/unrestored/preview", json={})
    assert prev_un.status_code == 200, prev_un.text
    un_data = prev_un.json()
    assert un_data["count"] == 1
    assert un_data["confirm_token"]

    stop_un = await env.client.post(
        "/manage/api/ops/priconne/unrestored/stop",
        json={"confirm_token": un_data["confirm_token"]},
    )
    assert stop_un.status_code == 200, stop_un.text
    assert stop_un.json()["stopped"] == 1
    assert stop_un.json()["notified"] == 1
    assert len(sent_notices) == 1

    # Reusing consumed token must fail
    replay = await env.client.post(
        "/manage/api/ops/priconne/unrestored/stop",
        json={"confirm_token": un_data["confirm_token"]},
    )
    assert replay.status_code == 400

    # 3. Group data cleanup preview & confirm
    prev_cl = await env.client.post(
        "/manage/api/ops/priconne/cleanup/preview",
        json={"room": room},
    )
    assert prev_cl.status_code == 200, prev_cl.text
    assert prev_cl.json()["records"] == 1
    cl_token = prev_cl.json()["confirm_token"]

    exec_cl = await env.client.post(
        "/manage/api/ops/priconne/cleanup/confirm",
        json={"confirm_token": cl_token},
    )
    assert exec_cl.status_code == 200, exec_cl.text
    assert exec_cl.json()["records"] == 1

    # 4. Device ID rotation preview & confirm
    dev_file = env.tmp_path / "device.json"
    dev_file.write_text('{"device_id":"old"}', encoding="utf-8")
    rotated = {"called": False}
    monkeypatch.setattr(pcrclient, "DEVICE_FILE", dev_file)
    monkeypatch.setattr(
        pcrclient,
        "init_device_id",
        lambda *, clear_id=False: rotated.__setitem__("called", bool(clear_id)),
    )
    prev_dev = await env.client.post("/manage/api/ops/priconne/device-id/preview", json={})
    assert prev_dev.status_code == 200
    conf_dev = await env.client.post(
        "/manage/api/ops/priconne/device-id/confirm",
        json={"confirm_token": prev_dev.json()["confirm_token"]},
    )
    assert conf_dev.status_code == 200
    assert rotated["called"] is True


@pytest.mark.asyncio
async def test_ops_arena_window_load_bulk_and_remove(ops_env):
    # Arrange
    env = ops_env
    from src.plugins.platform_adapter import identity
    from src.plugins.priconne.orm.arena import Entry, Subscriber

    await env.login("999")
    async with identity.get_session() as db, db.begin():
        target_uuid = await identity.verified_user(db, number="5550001")
        db.add(
            Subscriber(
                user_uuid=target_uuid,
                group_uuid=None,
                private_app=None,
                private=True,
                enabled=True,
            )
        )
        db.add(
            Entry(
                owner=target_uuid,
                uid=123456789,
                position=1,
                name="测试骑士",
                notice=1,
            )
        )

    # Act: status & login window update
    st = await env.client.get("/manage/api/ops/arena/status")
    assert st.status_code == 200, st.text
    assert st.json()["load"]["private_users"] == 1
    assert st.json()["load"]["private_uids"] == 1

    win = await env.client.post(
        "/manage/api/ops/arena/login-window",
        json={"window": "09:00-22:00"},
    )
    assert win.status_code == 200, win.text
    assert "09:00" in win.json()["window"]

    # Act: bulk disable private push (preview -> confirm)
    bp = await env.client.post(
        "/manage/api/ops/arena/bulk/preview",
        json={"action": "private"},
    )
    assert bp.status_code == 200, bp.text
    assert bp.json()["subscribers"] == 1
    bc = await env.client.post(
        "/manage/api/ops/arena/bulk/confirm",
        json={"confirm_token": bp.json()["confirm_token"]},
    )
    assert bc.status_code == 200, bc.text
    assert bc.json()["subscribers"] == 1

    # Act: remove user bindings (preview -> confirm)
    rp = await env.client.post(
        "/manage/api/ops/arena/remove/preview",
        json={"target": "5550001"},
    )
    assert rp.status_code == 200, rp.text
    assert rp.json()["entries"] == 1
    rc = await env.client.post(
        "/manage/api/ops/arena/remove/confirm",
        json={"confirm_token": rp.json()["confirm_token"]},
    )
    assert rc.status_code == 200, rc.text
    assert rc.json()["entries"] == 1
