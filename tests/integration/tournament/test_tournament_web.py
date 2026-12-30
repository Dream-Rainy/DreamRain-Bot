from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import nonebot
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.plugins.tournament.providers.contracts import (
    IncomingScoreCandidate,
    SyncContext,
)
from src.plugins.tournament.providers.registry import (
    clear_score_providers,
    register_score_provider,
)
from tests.integration.tournament.test_tournament_permissions_and_lifecycle import (
    build_rule,
)


class MockProvider:
    provider_id = "mock"
    display_name = "Mock 拉分"
    supported_game_codes = frozenset({"mock"})

    def __init__(self) -> None:
        self.calls = 0

    async def fetch_candidates(
        self, context: SyncContext
    ) -> list[IncomingScoreCandidate]:
        self.calls += 1
        return [
            IncomingScoreCandidate(
                participant_id=context.participants[0].participant_id,
                game_id="g3",
                task_id="t1",
                raw_payload={"difficulty": "2", "score": 100},
                achieved_at=context.now,
                external_record_id="mock-record-1",
            )
        ]


def _rule_payload():
    rule = build_rule(
        game_count=8,
        tasks_per_game=1,
        min_games=3,
        max_games=3,
        quota_mode="updates_only",
        max_count=3,
    )
    payload = rule.model_dump(mode="json")
    payload["stages"][0]["sync_policies"] = {
        "g3": {"provider_id": "mock", "auto_sync_enabled": False}
    }
    return payload


def _patch_aiosqlite_inline() -> list[tuple[str, Any]] | None:
    from aiosqlite.core import Connection

    if getattr(Connection, "_tournament_inline", False):
        return None
    originals = [
        (name, getattr(Connection, name))
        for name in ("_connect", "_execute", "start", "_stop_running")
    ]

    async def _connect(self):
        if self._connection is None:
            self._connection = self._connector()
        return self

    async def _execute(self, function, *args, **kwargs):
        if not self._running or not self._connection:
            raise ValueError("Connection closed")
        return function(*args, **kwargs)

    def _start(self):
        return None

    def _stop_running(self):
        self._running = False

    Connection._connect = _connect
    Connection._execute = _execute
    Connection.start = _start
    Connection._stop_running = _stop_running
    Connection._tournament_inline = True
    return originals


def _restore_aiosqlite_inline(originals: list[tuple[str, Any]] | None) -> None:
    if originals is None:
        return
    from aiosqlite.core import Connection

    for name, value in originals:
        setattr(Connection, name, value)
    Connection._tournament_inline = False


@pytest_asyncio.fixture
async def console(app, tmp_path, monkeypatch):
    aiosqlite_patch = _patch_aiosqlite_inline()
    nonebot.require("src.plugins.management")
    nonebot.require("nonebot_plugin_orm")
    from src.plugins import management
    from src.plugins.permission_admin.core import PermissionManager
    from src.plugins.tournament.commands.handlers import (
        TourRuntime,
        configure_runtime,
        reset_runtime,
    )
    from src.plugins.tournament.service import ActorContext
    from src.plugins.tournament.storage import TOURNAMENT_TABLES
    from src.plugins.tournament.web import register

    management.portal.sessions.clear()
    monkeypatch.setattr(nonebot.get_driver().config, "superusers", {"999"})
    monkeypatch.setattr("src.qq_identity.store_ready", lambda: False)
    Model = nonebot.require("nonebot_plugin_orm").Model
    engine = None
    provider = MockProvider()
    try:
        engine = create_async_engine(
            f"sqlite+aiosqlite:///{tmp_path / 'tournament-web.db'}"
        )
        async with engine.begin() as connection:
            await connection.run_sync(
                Model.metadata.create_all, tables=TOURNAMENT_TABLES
            )
        sessions = async_sessionmaker(engine, expire_on_commit=False)

        manager = PermissionManager()
        monkeypatch.setattr(
            PermissionManager, "_persist_to_disk", lambda self: None
        )
        manager.grant_capability("tournament.admin", 1001)
        manager.grant_capability("tournament.admin", 9001)
        runtime = TourRuntime.create(
            session_factory=sessions,
            permission_manager_getter=lambda: manager,
        )
        configure_runtime(runtime)
        register()
        register_score_provider(provider, replace=True)

        seeded = await runtime.tournaments.create_tournament(
            ActorContext(user_id="1001"),
            slug="seed-cup",
            name="种子赛事",
            rule_spec=_rule_payload(),
        )
        await runtime.tournaments.upsert_member(
            ActorContext(user_id="1001"),
            seeded.id,
            target_user_id="3003",
            role_preset="scorer",
        )

        api = FastAPI()
        api.include_router(management.portal.router)
        async with AsyncClient(
            transport=ASGITransport(app=api),
            base_url="http://console.internal",
        ) as client:

            def login(uid: int, group: int | None = 789):
                member = management.portal.sessions.issue(
                    platform_id=str(uid),
                    adapter="onebot",
                    label=f"成员{uid}",
                    bot_id="10000",
                    group_id=group,
                )
                client.headers["Authorization"] = "Bearer " + member.key
                return member

            yield SimpleNamespace(
                client=client,
                login=login,
                runtime=runtime,
                manager=manager,
                seeded=seeded,
                provider=provider,
                portal=management.portal,
                engine=engine,
                sessions=sessions,
            )
    finally:
        clear_score_providers()
        reset_runtime()
        management.portal.sessions.clear()
        if engine is not None:
            await engine.dispose()
        _restore_aiosqlite_inline(aiosqlite_patch)


async def test_web_authorization_requires_capability_or_tournament_membership(
    console,
):
    # Arrange
    outsider = console.client
    console.login(2002)

    # Act
    profile = await outsider.get("/manage/api/me")
    denied = await outsider.get("/manage/api/tournament/list")

    # Assert
    assert denied.status_code == 403
    assert "tournament" not in [item["id"] for item in profile.json()["modules"]]

    # Arrange
    console.login(9001)
    capability_profile = await console.client.get("/manage/api/me")
    capability_list = await console.client.get("/manage/api/tournament/list")

    # Assert
    assert "tournament" in [
        item["id"] for item in capability_profile.json()["modules"]
    ]
    assert capability_list.status_code == 200
    assert capability_list.json()["can_create"] is True

    # Arrange
    console.login(3003)
    member_list = await console.client.get("/manage/api/tournament/list")

    # Assert
    assert member_list.status_code == 200
    item = next(
        row
        for row in member_list.json()["items"]
        if row["id"] == console.seeded.id
    )
    assert item["permissions"] == ["submit_score"]


async def test_tournament_web_rpc_workflow(console):
    # Arrange
    console.login(1001)
    client = console.client
    rule = _rule_payload()
    created_response = await client.post(
        "/manage/api/tournament/create",
        json={
            "slug": "web-cup",
            "name": "Web 杯",
            "description": "接口验收",
            "visibility_mode": "public",
            "allowed_group_ids": ["789"],
            "timezone": "Asia/Shanghai",
            "rule_spec": rule,
        },
    )

    # Assert
    assert created_response.status_code == 200, created_response.text
    created = created_response.json()
    tournament_id = created["id"]
    assert created["status"] == "draft"
    assert created["permissions"] == [
        "manage_event",
        "manage_participants",
        "override_score",
        "submit_score",
        "sync_score",
    ]
    assert [provider["provider_id"] for provider in created["providers"]] == [
        "mock"
    ]

    # Arrange
    detail_response = await client.get(
        f"/manage/api/tournament/detail?id={tournament_id}"
    )
    detail = detail_response.json()
    rule["stages"][0]["track_pools"]["default"]["g1"][0]["title"] = "新课题"
    updated_response = await client.post(
        "/manage/api/tournament/update-rule",
        json={
            "id": tournament_id,
            "expected_version": detail["rule_version"],
            "rule_spec": rule,
        },
    )
    updated = updated_response.json()
    stale_response = await client.post(
        "/manage/api/tournament/update-rule",
        json={
            "id": tournament_id,
            "expected_version": detail["rule_version"],
            "rule_spec": rule,
        },
    )
    active_response = await client.post(
        "/manage/api/tournament/update-meta",
        json={
            "id": tournament_id,
            "expected_version": updated["rule_version"],
            "status": "active",
        },
    )
    sandbox_response = await client.post(
        "/manage/api/tournament/test-rule",
        json={
            "id": tournament_id,
            "rule_spec": active_response.json()["rule_spec"],
            "stage_id": "qual",
            "track_id": "default",
            "game_id": "g1",
            "task_id": "t1",
            "raw_payload": {"difficulty": "1", "score": 100},
        },
    )

    # Assert
    assert detail_response.status_code == 200
    assert detail["role_presets"]["owner"] == [
        "manage_event",
        "manage_participants",
        "override_score",
        "submit_score",
        "sync_score",
    ]
    assert updated_response.status_code == 200
    assert (
        updated["rule_spec"]["stages"][0]["track_pools"]["default"]["g1"][0][
            "title"
        ]
        == "新课题"
    )
    assert stale_response.status_code == 409
    assert active_response.status_code == 200
    assert sandbox_response.status_code == 200, sandbox_response.text
    sandbox = sandbox_response.json()
    assert sandbox["components"] == {"diff_pt": 1.0, "score_pt": 1.0}
    assert sandbox["total_points"] == 2.0

    # Arrange
    member_response = await client.post(
        "/manage/api/tournament/member-upsert",
        json={
            "id": tournament_id,
            "user_id": "3003",
            "role_preset": "scorer",
        },
    )
    console.login(3003)
    scorer_denied = await client.post(
        "/manage/api/tournament/participant-upsert",
        json={"id": tournament_id, "display_name": "越权选手"},
    )

    # Assert
    assert member_response.status_code == 200
    assert member_response.json()["permissions"] == ["submit_score"]
    assert scorer_denied.status_code == 403

    # Arrange
    console.login(1001)
    participant_response = await client.post(
        "/manage/api/tournament/participant-upsert",
        json={
            "id": tournament_id,
            "display_name": "线下选手",
            "external_code": "OFFLINE-1",
        },
    )
    participant = participant_response.json()
    bound_response = await client.post(
        "/manage/api/tournament/participant-bind",
        json={
            "id": tournament_id,
            "participant_id": participant["id"],
            "user_id": "8888",
        },
    )
    selection_response = await client.post(
        "/manage/api/tournament/stage-entry-update",
        json={
            "id": tournament_id,
            "stage_id": "qual",
            "participant_id": participant["id"],
            "selected_games": ["g1", "g2", "g3"],
            "track_id": "default",
            "lock": False,
        },
    )

    # Assert
    assert participant_response.status_code == 200, participant_response.text
    assert bound_response.json()["user_id"] == "8888"
    assert selection_response.json()["selected_games"] == ["g1", "g2", "g3"]

    # Arrange
    console.login(3003)
    score = {
        "id": tournament_id,
        "stage_id": "qual",
        "participant_id": participant["id"],
        "game_id": "g1",
        "task_id": "t1",
        "raw_payload": {"difficulty": "1", "score": 100},
    }
    preview_response = await client.post(
        "/manage/api/tournament/score-preview", json=score
    )
    submit_response = await client.post(
        "/manage/api/tournament/score-submit", json=score
    )

    # Assert
    assert preview_response.status_code == 200, preview_response.text
    assert preview_response.json()["total_points"] == 2.0
    assert preview_response.json()["would_consume_quota"] is False
    assert submit_response.status_code == 200, submit_response.text
    assert submit_response.json()["action"] == "create"

    # Arrange
    console.login(1001)
    override_response = await client.post(
        "/manage/api/tournament/score-override",
        json={
            **score,
            "game_id": "g2",
            "raw_payload": {"difficulty": "2", "score": 100},
            "reason": "仲裁改分",
            "lock_record": True,
        },
    )
    override = override_response.json()
    void_response = await client.post(
        "/manage/api/tournament/score-void",
        json={
            "id": tournament_id,
            "score_record_id": override["record_id"],
            "reason": "误录作废",
        },
    )
    scores_response = await client.get(
        f"/manage/api/tournament/scores?id={tournament_id}&stage=qual"
    )
    logs_response = await client.get(
        f"/manage/api/tournament/score-logs?id={tournament_id}&stage=qual"
    )
    leaderboard_response = await client.get(
        f"/manage/api/tournament/leaderboard?id={tournament_id}&leaderboard=individual"
    )

    # Assert
    assert override_response.status_code == 200, override_response.text
    assert override["action"] == "override" and override["record_id"] > 0
    assert void_response.status_code == 200
    scores = scores_response.json()["items"]
    assert {item["status"] for item in scores} == {"active", "voided"}
    assert next(item for item in scores if item["status"] == "voided")[
        "locked_by_override"
    ] is True
    assert {item["action"] for item in logs_response.json()["items"]} >= {
        "create",
        "override",
        "void",
    }
    board = leaderboard_response.json()
    assert board["leaderboard"]["leaderboard_id"] == "individual"
    assert board["rows"] == [
        {
            "participant_id": str(participant["id"]),
            "display_name": "线下选手",
            "rank": 1,
            "total_points": 2.0,
            "raw_sum": {"score": 100.0},
            "tie_sum": {"score": 100.0},
            "task_count": 1,
            "last_achieved_at": board["rows"][0]["last_achieved_at"],
            "team_id": None,
            "member_ids": [],
            "above_cutoff": False,
            "selected_games": ["g1", "g2", "g3"],
            "game_points": {"g1": 2.0},
            "is_complete": True,
            "completed_games": 1,
            "required_games": 3,
            "required_tasks": 3,
        }
    ]

    # Arrange
    sync_body = {"id": tournament_id, "stage_id": "qual", "game_ids": ["g3"]}
    sync_preview_response = await client.post(
        "/manage/api/tournament/sync-preview", json=sync_body
    )
    sync_apply_response = await client.post(
        "/manage/api/tournament/sync-apply", json=sync_body
    )

    # Assert
    preview = sync_preview_response.json()
    applied = sync_apply_response.json()
    assert preview["dry_run"] is True
    assert preview["games"][0]["decisions"][0]["outcome"] == "would_apply"
    assert applied["dry_run"] is False
    assert applied["games"][0]["decisions"][0]["outcome"] == "applied"
    assert console.provider.calls == 2


async def test_should_authorize_and_create_tournament_for_plain_openid_user_with_db_capability(
    console, monkeypatch
):
    from src import platform_identity
    from src.plugins.permission_admin import store
    from src.plugins.platform_adapter import identity
    from src.qq_identity import OfficialIdentity

    # Arrange a pure-OpenID user with no legacy QQ, granted tournament.admin in the identity DB.
    async with console.engine.begin() as connection:
        for table in (*platform_identity.TABLES, *store.TABLES):
            await connection.run_sync(table.create, checkfirst=True)
    monkeypatch.setattr(identity, "get_session", console.sessions)

    openid = "0123456789ABCDEF0123456789ABCDEF"
    unprivileged_openid = "FEDCBA9876543210FEDCBA9876543210"
    async with identity.get_session() as db, db.begin():
        admin_subject = await identity.verified_user(
            db, who=OfficialIdentity("test-app", openid)
        )
        guest_subject = await identity.verified_user(
            db, who=OfficialIdentity("test-app", unprivileged_openid)
        )
        await store.set_capability(db, "tournament.admin", admin_subject, enabled=True)

    admin_member = console.portal.sessions.issue(
        platform_id=openid,
        adapter="qq",
        label="openid-admin",
        bot_id="test-app",
        subject=admin_subject,
        legacy_qq=None,
    )
    guest_member = console.portal.sessions.issue(
        platform_id=unprivileged_openid,
        adapter="qq",
        label="openid-guest",
        bot_id="test-app",
        subject=guest_subject,
        legacy_qq=None,
    )

    # Act: verify unprivileged OpenID is denied, while granted OpenID enters portal and creates a tournament.
    console.client.headers["Authorization"] = f"Bearer {guest_member.key}"
    guest_me = await console.client.get("/manage/api/me")
    guest_list = await console.client.get("/manage/api/tournament/list")

    console.client.headers["Authorization"] = f"Bearer {admin_member.key}"
    admin_me = await console.client.get("/manage/api/me")
    admin_list = await console.client.get("/manage/api/tournament/list")
    created = await console.client.post(
        "/manage/api/tournament/create",
        json={
            "slug": "openid-cup",
            "name": "OpenID 公开赛",
            "rule_spec": _rule_payload(),
        },
    )

    # Assert
    assert guest_me.status_code == 200
    assert "tournament" not in [m["id"] for m in guest_me.json()["modules"]]
    assert guest_list.status_code == 403

    assert admin_me.status_code == 200
    assert "tournament" in [m["id"] for m in admin_me.json()["modules"]]
    assert admin_list.status_code == 200 and admin_list.json()["can_create"] is True
    assert created.status_code == 200, created.text
    assert created.json()["slug"] == "openid-cup"
    assert created.json()["created_by"] == openid


async def test_should_return_rule_spec_json_schema_for_authorized_user_and_reject_invalid_access(
    console,
):
    from src.plugins.tournament.domain.schema import RuleSpec

    # Arrange: unauthorized outsider cannot fetch rules-schema
    console.login(2002)
    denied = await console.client.get("/manage/api/tournament/rules-schema")

    # Act: authorized tournament admin fetches rules-schema and detail
    console.login(1001)
    schema_response = await console.client.get("/manage/api/tournament/rules-schema")
    unexpected_query = await console.client.get(
        "/manage/api/tournament/rules-schema", params={"extra": "1"}
    )
    detail_response = await console.client.get(
        "/manage/api/tournament/detail", params={"id": console.seeded.id}
    )

    # Assert
    assert denied.status_code == 403
    assert unexpected_query.status_code == 422
    assert schema_response.status_code == 200
    assert schema_response.json() == RuleSpec.model_json_schema()
    assert detail_response.status_code == 200
    assert detail_response.json()["id"] == console.seeded.id


async def test_should_allow_readonly_viewer_and_group_allowlist_on_web_and_provide_groups_to_event_manager(
    console, monkeypatch
):
    import nonebot
    from nonebot.adapters.qq import Bot as QQBot
    from nonebot.adapters.qq.exception import ActionFailed
    from src import platform_identity
    from src.plugins.permission_admin import store
    from src.plugins.platform_adapter import identity
    from src.plugins.tournament.service import ActorContext
    from src.qq_group_members import (
        ObservedGroupMember,
        clear_cache as clear_observed_cache,
        record_observed_member,
    )
    from src.qq_identity import OfficialIdentity

    clear_observed_cache()
    # Arrange: identity & observed-member tables on the test SQLite engine
    async with console.engine.begin() as connection:
        for table in (
            *platform_identity.TABLES,
            *store.TABLES,
            ObservedGroupMember.__table__,
        ):
            await connection.run_sync(table.create, checkfirst=True)
    monkeypatch.setattr(identity, "get_session", console.sessions)

    app_id = "app-tour"
    group_allowed = "GROUP_OPENID_ALLOW_0001"
    group_other = "GROUP_OPENID_OTHER_0002"
    viewer_openid = "VIEWER_OPENID_000000000000000001"

    class _RestrictedQQBot(QQBot):
        def __init__(self, self_id: str):
            self.self_id = self_id
            self.adapter = SimpleNamespace(
                get_name=lambda: "QQ",
                config=SimpleNamespace(qq_is_sandbox=False),
            )

        async def get_group_member(self, *, group_openid: str, member_openid: str):
            raise ActionFailed(SimpleNamespace(status_code=403, content=b'{"code":11253}'))

        async def get_group_info(self, *, group_id: str):
            raise ActionFailed(SimpleNamespace(status_code=403, content=b'{"code":11253}'))

    fake_qq_bot = _RestrictedQQBot(app_id)
    monkeypatch.setattr(nonebot, "get_bots", lambda: {app_id: fake_qq_bot})

    async with identity.get_session() as db, db.begin():
        viewer_subject = await identity.verified_user(
            db, who=OfficialIdentity(app_id, viewer_openid, group_allowed)
        )
        await store.set_capability(db, "tournament.view", viewer_subject, enabled=True)

    await record_observed_member(
        app_id, group_allowed, viewer_openid, nickname="观测观众"
    )

    # Create three events: active public, active group-restricted (allowed), active group-restricted (other)
    public_event = await console.runtime.tournaments.create_tournament(
        ActorContext(user_id="1001"),
        slug="public-cup",
        name="公开赛",
        visibility_mode="public",
        rule_spec=_rule_payload(),
    )
    public_event = await console.runtime.tournaments.update_meta(
        ActorContext(user_id="1001"),
        public_event.id,
        expected_version=public_event.rule_version,
        status="active",
    )

    allowed_group_event = await console.runtime.tournaments.create_tournament(
        ActorContext(user_id="1001"),
        slug="group-allowed-cup",
        name="群内赛",
        visibility_mode="groups",
        allowed_group_ids=[group_allowed],
        rule_spec=_rule_payload(),
    )
    allowed_group_event = await console.runtime.tournaments.update_meta(
        ActorContext(user_id="1001"),
        allowed_group_event.id,
        expected_version=allowed_group_event.rule_version,
        status="active",
    )

    other_group_event = await console.runtime.tournaments.create_tournament(
        ActorContext(user_id="1001"),
        slug="group-other-cup",
        name="他群赛",
        visibility_mode="groups",
        allowed_group_ids=[group_other],
        rule_spec=_rule_payload(),
    )
    other_group_event = await console.runtime.tournaments.update_meta(
        ActorContext(user_id="1001"),
        other_group_event.id,
        expected_version=other_group_event.rule_version,
        status="active",
    )

    # Give user 4004 only per-event manage_event (no superuser, no global tournament.admin)
    await console.runtime.tournaments.upsert_member(
        ActorContext(user_id="1001"),
        public_event.id,
        target_user_id="4004",
        role_preset="owner",
    )

    # Act 1: Web viewer with group_id=None (no tournament member role)
    viewer_member = console.portal.sessions.issue(
        platform_id=viewer_openid,
        adapter="qq",
        label="观测观众",
        bot_id=app_id,
        group_id=None,
        subject=viewer_subject,
        legacy_qq=None,
    )
    console.client.headers["Authorization"] = f"Bearer {viewer_member.key}"

    viewer_list = await console.client.get("/manage/api/tournament/list")
    public_detail = await console.client.get(
        "/manage/api/tournament/detail", params={"id": public_event.id}
    )
    allowed_detail = await console.client.get(
        "/manage/api/tournament/detail", params={"id": allowed_group_event.id}
    )
    allowed_board = await console.client.get(
        "/manage/api/tournament/leaderboard",
        params={"id": allowed_group_event.id, "leaderboard": "individual"},
    )
    other_detail = await console.client.get(
        "/manage/api/tournament/detail", params={"id": other_group_event.id}
    )
    draft_detail = await console.client.get(
        "/manage/api/tournament/detail", params={"id": console.seeded.id}
    )

    # Act 2: Per-event manager (4004) without global tournament.admin fetches list
    console.login(4004, group=None)
    manager_list = await console.client.get("/manage/api/tournament/list")

    # Assert
    assert viewer_list.status_code == 200, viewer_list.text
    visible_slugs = {item["slug"] for item in viewer_list.json()["items"]}
    assert visible_slugs == {"public-cup", "group-allowed-cup"}

    assert public_detail.status_code == 200, public_detail.text
    assert public_detail.json()["permissions"] == []
    assert public_detail.json()["slug"] == "public-cup"

    assert allowed_detail.status_code == 200, allowed_detail.text
    assert allowed_detail.json()["permissions"] == []
    assert allowed_detail.json()["slug"] == "group-allowed-cup"

    assert allowed_board.status_code == 200, allowed_board.text
    assert allowed_board.json()["leaderboard"]["leaderboard_id"] == "individual"

    assert other_detail.status_code == 403
    assert draft_detail.status_code == 403

    assert manager_list.status_code == 200, manager_list.text
    manager_groups = manager_list.json()["groups"]
    assert any(g.get("group_openid") == group_allowed for g in manager_groups)


async def test_should_expose_catalog_games_and_search_for_authorized_tournament_users(
    console, monkeypatch
):
    # Arrange
    from src.plugins.tournament import catalog_bridge

    async def fake_games():
        return [
            {"game_code": "maimai", "label": "舞萌 DX (maimai)"},
            {"game_code": "sdvx", "label": "SOUND VOLTEX (sdvx)"},
        ]

    async def fake_search(query: str, *, game_code: str | None = None, limit: int = 20):
        return {
            "items": [
                {
                    "game_code": game_code or "maimai",
                    "song_id": "834",
                    "title": "テオ",
                    "artist": "Omoi",
                    "jacket_url": "https://assets2.lxns.net/maimai/jacket/834.png",
                    "lookup_command": "/mai.song 834",
                    "charts": [
                        {
                            "chart_type": "dx",
                            "level_index": 3,
                            "difficulty": "MASTER",
                            "level": "14+",
                            "internal_level": 14.7,
                            "label": "DX MASTER 14+ (14.7)",
                            "chart_ref": {
                                "game_code": "maimai",
                                "song_id": "834",
                                "chart_type": "dx",
                                "level_index": 3,
                            },
                        }
                    ],
                }
            ],
            "total": 1,
        }

    monkeypatch.setattr(catalog_bridge, "list_catalog_games", fake_games)
    monkeypatch.setattr(catalog_bridge, "search_catalog_songs", fake_search)

    # Act 1: Unauthorized user is denied
    console.login(2002)
    denied_games = await console.client.get("/manage/api/tournament/catalog-games")
    denied_search = await console.client.get(
        "/manage/api/tournament/catalog-search", params={"q": "テオ"}
    )

    # Act 2: Authorized tournament admin queries catalog games & songs
    console.login(1001)
    games_resp = await console.client.get("/manage/api/tournament/catalog-games")
    search_resp = await console.client.get(
        "/manage/api/tournament/catalog-search",
        params={"q": "テオ", "game": "maimai"},
    )
    empty_query = await console.client.get(
        "/manage/api/tournament/catalog-search", params={"q": "  "}
    )

    # Assert
    assert denied_games.status_code == 403
    assert denied_search.status_code == 403
    assert games_resp.status_code == 200
    assert games_resp.json()["games"][0]["game_code"] == "maimai"
    assert search_resp.status_code == 200
    assert search_resp.json()["items"][0]["song_id"] == "834"
    assert search_resp.json()["items"][0]["charts"][0]["chart_ref"]["level_index"] == 3
    assert empty_query.status_code == 422


async def test_should_revoke_creator_access_after_member_removal_and_reject_idor_before_lookup(
    console,
):
    from src.plugins.tournament.web.adapter import access_provider

    # Arrange: User 1001 creates a draft tournament; superuser 9999 removes 1001 from members.
    console.login(1001)
    created = await console.client.post(
        "/manage/api/tournament/create",
        json={
            "slug": "revoked-draft",
            "name": "已撤权草稿赛",
            "rule_spec": _rule_payload(),
        },
    )
    assert created.status_code == 200
    draft_id = created.json()["id"]

    console.login(999)
    removed = await console.client.post(
        "/manage/api/tournament/member-remove",
        json={"id": draft_id, "user_id": "1001"},
    )
    assert removed.status_code == 200

    # Act 1: Revoked creator checks list and snapshot access_provider
    console.login(1001)
    listed = await console.client.get("/manage/api/tournament/list")
    revoked_member = console.portal.sessions.issue(
        platform_id="1001", adapter="onebot", label="creator", bot_id="10000"
    )
    access = await access_provider(revoked_member)

    # Assert 1: Revoked creator can no longer see draft_id in list or access_provider
    assert listed.status_code == 200
    assert draft_id not in [item["id"] for item in listed.json()["items"]]
    assert str(draft_id) not in access["events"]

    # Act 2: User without override_score / manage_event probes nonexistent score_record_id and tournament_id
    console.manager.grant_capability("tournament.view", 2002)
    console.login(2002)
    void_probe = await console.client.post(
        "/manage/api/tournament/score-void",
        json={"id": console.seeded.id, "score_record_id": 999999, "reason": "probe"},
    )
    test_rule_probe = await console.client.post(
        "/manage/api/tournament/test-rule",
        json={
            "id": 999999,
            "rule_spec": _rule_payload(),
            "stage_id": "qual",
            "track_id": "default",
            "game_id": "g1",
            "task_id": "t1",
            "raw_payload": {"difficulty": "1", "score": 100},
        },
    )

    # Assert 2: Both return 403 before disclosing record/event existence (never 400)
    assert void_probe.status_code == 403
    assert test_rule_probe.status_code == 403


async def test_should_allow_override_only_member_to_list_participants_and_bind_user_id_on_upsert(
    console,
):
    # Arrange: create an offline participant and grant user 2002 ONLY override_score permission
    console.login(1001)
    created = await console.client.post(
        "/manage/api/tournament/participant-upsert",
        json={"id": console.seeded.id, "display_name": "待编辑选手"},
    )
    assert created.status_code == 200
    pid = created.json()["id"]

    granted = await console.client.post(
        "/manage/api/tournament/member-upsert",
        json={
            "id": console.seeded.id,
            "user_id": "2002",
            "role_preset": "custom",
            "permissions": ["override_score"],
        },
    )
    assert granted.status_code == 200

    # Act 1: override_score-only user loads participants list for Scoring & Audit tab
    console.login(2002)
    parts_resp = await console.client.get(
        "/manage/api/tournament/participants",
        params={"id": console.seeded.id, "stage": "qual"},
    )

    # Act 2: staff edits existing participant and passes user_id to bind identity in one upsert
    console.login(1001)
    updated = await console.client.post(
        "/manage/api/tournament/participant-upsert",
        json={
            "id": console.seeded.id,
            "participant_id": pid,
            "display_name": "已绑定选手",
            "user_id": "88888",
        },
    )

    # Assert
    assert parts_resp.status_code == 200
    assert updated.status_code == 200
    assert updated.json()["display_name"] == "已绑定选手"
    assert updated.json()["user_id"] == "88888"


async def test_should_reject_whitespace_only_name_in_update_meta(console):
    # Arrange
    console.login(1001)

    # Act
    resp = await console.client.post(
        "/manage/api/tournament/update-meta",
        json={
            "id": console.seeded.id,
            "expected_version": console.seeded.rule_version,
            "name": "   ",
        },
    )

    # Assert
    assert resp.status_code == 422


