from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.plugins.tournament.domain import (
    GameSelectionSpec,
    GameSpec,
    InputFieldSpec,
    InvalidStateError,
    LeaderboardSpec,
    ParticipantError,
    ParticipationSpec,
    PermissionDeniedError,
    RangeRuleSpec,
    RuleSpec,
    RuleVersionConflictError,
    ScoreComponentSpec,
    ScoringSpec,
    SortKeySpec,
    StageSpec,
    SubmissionPolicySpec,
    TaskSpec,
    TeamAggregationSpec,
    TrackSpec,
)


def build_rule(
    *,
    game_count: int = 1,
    tasks_per_game: int = 1,
    min_games: int = 1,
    max_games: int = 1,
    quota_mode: str = "unlimited",
    max_count: int | None = None,
    require_higher_score: bool = False,
    allow_change_after_submit: bool = False,
    participation_mode: str = "individual",
    team_max_size: int = 4,
    include_team_board: bool = False,
    difficulty_points: dict[str, float] | None = None,
) -> RuleSpec:
    diff_points = difficulty_points or {"1": 1.0, "2": 2.0, "3": 3.0, "4": 4.0}
    input_fields = [
        InputFieldSpec(
            key="difficulty",
            label="难度",
            field_type="enum",
            options=["1", "2", "3", "4"],
        ),
        InputFieldSpec(key="score", label="分数", field_type="number", min_value=0, max_value=101),
    ]
    scoring = ScoringSpec(
        components=[
            ScoreComponentSpec(
                key="diff_pt",
                label="难度底分",
                kind="lookup",
                source_field="difficulty",
                mapping=diff_points,
            ),
            ScoreComponentSpec(
                key="score_pt",
                label="分数底分",
                kind="range_table",
                source_field="score",
                rules=[
                    RangeRuleSpec(min=100, value=1.0),
                    RangeRuleSpec(min=0, value=0.0),
                ],
            ),
        ],
        tie_metrics={"score": "score"},
    )
    games = [
        GameSpec(
            game_id=f"g{index}",
            name=f"Game {index}",
            input_fields=input_fields,
            scoring=scoring,
        )
        for index in range(1, game_count + 1)
    ]
    tasks = {
        game.game_id: [
            TaskSpec(task_id=f"t{index}", title=f"{game.name} 课题 {index}")
            for index in range(1, tasks_per_game + 1)
        ]
        for game in games
    }
    stage = StageSpec(
        stage_id="qual",
        name="预选",
        order=1,
        status="active",
        game_selection=GameSelectionSpec(
            min_games=min_games,
            max_games=max_games,
            allow_change_after_submit=allow_change_after_submit,
        ),
        submission_policy=SubmissionPolicySpec(
            quota_mode=quota_mode,
            quota_scope="participant_total",
            max_count=max_count,
            require_higher_score=require_higher_score,
        ),
        track_pools={"default": tasks},
    )
    leaderboards = [
        LeaderboardSpec(
            leaderboard_id="individual",
            title="个人榜",
            subject="participant",
            stage_ids=["qual"],
            sort_keys=[SortKeySpec(field="total_points", order="desc")],
        )
    ]
    if include_team_board:
        leaderboards.append(
            LeaderboardSpec(
                leaderboard_id="team",
                title="团队榜",
                subject="team",
                stage_ids=["qual"],
                team_aggregation=TeamAggregationSpec(mode="sum_member_totals"),
                sort_keys=[SortKeySpec(field="total_points", order="desc")],
            )
        )
    return RuleSpec(
        participation=ParticipationSpec(
            mode=participation_mode,
            team_max_size=team_max_size,
        ),
        games=games,
        tracks=[TrackSpec(track_id="default", name="默认赛道")],
        stages=[stage],
        leaderboards=leaderboards,
    )


def payload(difficulty: str = "1", score: int = 100) -> dict[str, Any]:
    return {"difficulty": difficulty, "score": score}


@dataclass
class Harness:
    sessions: async_sessionmaker[AsyncSession]
    manager: Any
    permissions: Any
    tournaments: Any
    participants: Any
    scoring: Any
    admin: Any
    outsider: Any
    scorer: Any
    referee: Any
    co_admin: Any
    other_admin: Any


@asynccontextmanager
async def open_harness(tmp_path, monkeypatch):
    aiosqlite_patch = _patch_aiosqlite_inline()
    import nonebot

    Model = nonebot.require("nonebot_plugin_orm").Model

    from src.plugins.permission_admin.core import PermissionManager
    from src.plugins.tournament.service import (
        ActorContext,
        ParticipantService,
        PermissionService,
        ScoringService,
        TournamentService,
    )
    from src.plugins.tournament.storage import TOURNAMENT_TABLES

    engine = None
    try:
        engine = create_async_engine(
            f"sqlite+aiosqlite:///{tmp_path / 'tournament.db'}"
        )
        async with engine.begin() as connection:
            await connection.run_sync(
                Model.metadata.create_all, tables=TOURNAMENT_TABLES
            )
        sessions = async_sessionmaker(engine, expire_on_commit=False)

        manager = PermissionManager()
        monkeypatch.setattr(PermissionManager, "_persist_to_disk", lambda self: None)
        manager.grant_capability("tournament.admin", 1001)
        manager.grant_capability("tournament.admin", 9001)
        permissions = PermissionService(lambda: manager)
        yield Harness(
            sessions=sessions,
            manager=manager,
            permissions=permissions,
            tournaments=TournamentService(sessions, permissions),
            participants=ParticipantService(sessions, permissions),
            scoring=ScoringService(sessions, permissions),
            admin=ActorContext(user_id="1001"),
            outsider=ActorContext(user_id="2002"),
            scorer=ActorContext(user_id="3003"),
            referee=ActorContext(user_id="4004"),
            co_admin=ActorContext(user_id="5005"),
            other_admin=ActorContext(user_id="9001"),
        )
    finally:
        if engine is not None:
            await engine.dispose()
        _restore_aiosqlite_inline(aiosqlite_patch)


def _patch_aiosqlite_inline() -> list[tuple[str, Any]] | None:
    """Run aiosqlite work inline.

    This interpreter build stops delivering asyncio thread wakeups after the
    first ``sqlite3`` call in a worker thread, which deadlocks aiosqlite's
    normal thread queue. The SQLAlchemy async API used by the tests stays the
    same; only aiosqlite's internal thread hop is removed.
    """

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
async def harness(app, tmp_path, monkeypatch) -> Harness:
    async with open_harness(tmp_path, monkeypatch) as instance:
        yield instance


async def count_rows(harness: Harness, model: Any, *conditions: Any) -> int:
    async with harness.sessions() as session:
        statement = select(func.count()).select_from(model)
        for condition in conditions:
            statement = statement.where(condition)
        return (await session.execute(statement)).scalar_one()


async def create_event(
    harness: Harness,
    *,
    slug: str = "cup",
    rule: RuleSpec | None = None,
    status: str = "active",
    visibility: str = "public",
    allowed_group_ids: list[str] | None = None,
) -> Any:
    event = await harness.tournaments.create_tournament(
        harness.admin,
        slug=slug,
        name=slug,
        rule_spec=rule or build_rule(),
    )
    if status != "draft" or visibility != "public" or allowed_group_ids is not None:
        event = await harness.tournaments.update_meta(
            harness.admin,
            event.id,
            expected_version=event.rule_version,
            status=status,
            visibility_mode=visibility,
            allowed_group_ids=allowed_group_ids,
        )
    return event


async def add_member(
    harness: Harness,
    event: Any,
    user_id: str,
    *,
    role_preset: str | None = None,
    permissions: list[str] | None = None,
) -> Any:
    return await harness.tournaments.upsert_member(
        harness.admin,
        event.id,
        target_user_id=user_id,
        role_preset=role_preset,
        permissions=permissions,
    )


async def register_and_select(
    harness: Harness,
    event: Any,
    *,
    display_name: str = "选手",
    games: tuple[str, ...] = ("g1",),
) -> Any:
    participant = await harness.participants.register_participant(
        harness.admin,
        event.id,
        display_name=display_name,
    )
    await harness.participants.set_stage_selection(
        harness.admin,
        event.id,
        "qual",
        participant_id=participant.id,
        selected_games=list(games),
    )
    return participant


async def test_non_admin_cannot_create_but_capability_owner_is_recorded(harness: Harness):
    with pytest.raises(PermissionDeniedError):
        await harness.tournaments.create_tournament(
            harness.outsider,
            slug="forbidden",
            name="Forbidden",
            rule_spec=build_rule(),
        )

    event = await create_event(harness, slug="alpha")

    from src.plugins.tournament.service.permissions import TournamentPerm
    from src.plugins.tournament.storage.repository import TournamentRepository

    async with harness.sessions() as session:
        perms = await harness.permissions.get_member_permissions(session, harness.admin, event.id)
        member = await TournamentRepository(session).get_member(event.id, "1001")

    assert perms == frozenset(TournamentPerm)
    assert member is not None
    assert member.role_preset == "owner"
    assert set(member.permissions) == {perm.value for perm in TournamentPerm}


async def test_owner_of_one_tournament_cannot_manage_or_score_another(harness: Harness):
    event_a = await create_event(harness, slug="alpha")
    event_b = await harness.tournaments.create_tournament(
        harness.other_admin,
        slug="beta",
        name="Beta",
        rule_spec=build_rule(),
    )
    event_b = await harness.tournaments.update_meta(
        harness.other_admin,
        event_b.id,
        expected_version=event_b.rule_version,
        status="active",
    )
    participant_b = await harness.participants.register_participant(
        harness.other_admin,
        event_b.id,
        display_name="B 选手",
    )
    await harness.participants.set_stage_selection(
        harness.other_admin,
        event_b.id,
        "qual",
        participant_id=participant_b.id,
        selected_games=["g1"],
    )
    await add_member(harness, event_a, harness.scorer.user_id, role_preset="scorer")

    with pytest.raises(PermissionDeniedError):
        await harness.tournaments.update_meta(
            harness.admin,
            event_b.id,
            expected_version=event_b.rule_version,
            name="hijacked",
        )
    with pytest.raises(PermissionDeniedError):
        await harness.participants.register_participant(
            harness.admin,
            event_b.id,
            display_name="越权选手",
        )
    with pytest.raises(PermissionDeniedError):
        await harness.scoring.preview_score(
            harness.scorer,
            event_b.id,
            "qual",
            participant_b.id,
            "g1",
            "t1",
            payload(),
        )


async def test_scorer_can_submit_but_cannot_manage_participants_override_or_rules(harness: Harness):
    event = await create_event(harness)
    await add_member(harness, event, harness.scorer.user_id, role_preset="scorer")
    participant = await register_and_select(harness, event)

    result = await harness.scoring.submit_score(
        harness.scorer,
        event.id,
        "qual",
        participant.id,
        "g1",
        "t1",
        payload(),
    )

    assert result.action == "create"
    assert result.total_points == pytest.approx(2.0)
    assert result.counts_toward_quota is False

    with pytest.raises(PermissionDeniedError):
        await harness.participants.register_participant(
            harness.scorer,
            event.id,
            display_name="越权选手",
        )
    with pytest.raises(PermissionDeniedError):
        await harness.scoring.override_score(
            harness.scorer,
            event.id,
            "qual",
            participant.id,
            "g1",
            "t1",
            payload(),
            reason="越权强改",
        )
    with pytest.raises(PermissionDeniedError):
        await harness.tournaments.update_rule(
            harness.scorer,
            event.id,
            expected_version=event.rule_version,
            rule_spec=build_rule(),
        )


async def test_referee_can_manage_participants_and_submit_but_not_override(harness: Harness):
    event = await create_event(harness)
    await add_member(harness, event, harness.referee.user_id, role_preset="referee")

    participant = await harness.participants.register_participant(
        harness.referee,
        event.id,
        display_name="裁判建人",
        external_code="OFF-9",
    )
    await harness.participants.bind_participant_identity(
        harness.referee,
        event.id,
        participant.id,
        user_id="7777",
    )
    await harness.participants.set_stage_selection(
        harness.referee,
        event.id,
        "qual",
        participant_id=participant.id,
        selected_games=["g1"],
    )

    result = await harness.scoring.submit_score(
        harness.referee,
        event.id,
        "qual",
        participant.id,
        "g1",
        "t1",
        payload(difficulty="2"),
    )
    assert result.action == "create"
    assert result.total_points == pytest.approx(3.0)

    with pytest.raises(PermissionDeniedError):
        await harness.scoring.override_score(
            harness.referee,
            event.id,
            "qual",
            participant.id,
            "g1",
            "t1",
            payload(),
            reason="裁判强改",
        )
    with pytest.raises(PermissionDeniedError):
        await harness.tournaments.update_rule(
            harness.referee,
            event.id,
            expected_version=event.rule_version,
            rule_spec=build_rule(),
        )


async def test_last_manage_event_member_is_protected_and_revocation_is_immediate(harness: Harness):
    event = await create_event(harness)

    with pytest.raises(InvalidStateError):
        await harness.tournaments.remove_member(
            harness.admin,
            event.id,
            target_user_id=harness.admin.user_id,
        )

    await harness.tournaments.upsert_member(
        harness.admin,
        event.id,
        target_user_id=harness.co_admin.user_id,
        permissions=["manage_event"],
    )
    await harness.tournaments.remove_member(
        harness.admin,
        event.id,
        target_user_id=harness.admin.user_id,
    )

    from src.plugins.tournament.service.permissions import TournamentPerm

    async with harness.sessions() as session:
        co_admin_perms = await harness.permissions.get_member_permissions(
            session, harness.co_admin, event.id
        )
    assert co_admin_perms == frozenset({TournamentPerm.MANAGE_EVENT})

    with pytest.raises(InvalidStateError):
        await harness.tournaments.upsert_member(
            harness.co_admin,
            event.id,
            target_user_id=harness.co_admin.user_id,
            permissions=["submit_score"],
        )

    await harness.tournaments.upsert_member(
        harness.co_admin,
        event.id,
        target_user_id="7007",
        permissions=["manage_event"],
    )
    await harness.tournaments.upsert_member(
        harness.co_admin,
        event.id,
        target_user_id="7007",
        permissions=[],
    )
    with pytest.raises(PermissionDeniedError):
        await harness.tournaments.update_meta(
            harness.co_admin.__class__(user_id="7007"),
            event.id,
            expected_version=event.rule_version,
            name="revoked",
        )


async def test_update_rule_optimistic_lock_and_recalculate_audits_without_quota(harness: Harness):
    from src.plugins.tournament.storage.models import TournamentScoreRecord
    from src.plugins.tournament.storage.repository import TournamentRepository

    rule_v1 = build_rule(tasks_per_game=2)
    event = await create_event(harness, rule=rule_v1)
    participant = await register_and_select(harness, event)
    for task_id in ("t1", "t2"):
        await harness.scoring.submit_score(
            harness.admin,
            event.id,
            "qual",
            participant.id,
            "g1",
            task_id,
            payload(),
        )

    rule_v2 = build_rule(
        tasks_per_game=2,
        difficulty_points={"1": 2.0, "2": 4.0, "3": 6.0, "4": 8.0},
    )
    with pytest.raises(RuleVersionConflictError):
        await harness.tournaments.update_rule(
            harness.admin,
            event.id,
            expected_version=event.rule_version + 5,
            rule_spec=rule_v2,
        )

    current = await harness.tournaments.get_tournament(harness.admin, tournament_id=event.id)
    updated = await harness.tournaments.update_rule(
        harness.admin,
        event.id,
        expected_version=current.rule_version,
        rule_spec=rule_v2,
    )
    assert updated.rule_version == current.rule_version + 1

    result = await harness.tournaments.recalculate_stage(harness.admin, event.id, "qual")
    assert result.updated_count == 2
    assert result.unchanged_count == 0
    assert result.skipped_count == 0

    async with harness.sessions() as session:
        records = (
            await session.execute(
                select(TournamentScoreRecord).where(
                    TournamentScoreRecord.tournament_id == event.id
                )
            )
        ).scalars().all()
        logs = await TournamentRepository(session).list_score_logs(
            event.id,
            offset=0,
            limit=50,
        )
        quota_logs = await TournamentRepository(session).count_quota_logs(
            event.id, "qual", participant.id
        )

    assert [record.total_points for record in records] == [pytest.approx(3.0)] * 2
    recalculate_logs = [log for log in logs if log.action == "recalculate"]
    assert len(recalculate_logs) == 2
    assert all(log.counts_toward_quota is False for log in recalculate_logs)
    assert quota_logs == 0

    board = await harness.tournaments.get_leaderboard(harness.admin, event.id, "individual")
    assert board[0].total_points == pytest.approx(6.0)

    second = await harness.tournaments.recalculate_stage(harness.admin, event.id, "qual")
    assert second.updated_count == 0
    assert second.unchanged_count == 2


async def test_group_visibility_restricts_non_members(harness: Harness):
    from src.plugins.tournament.service.permissions import ActorContext

    event = await create_event(
        harness,
        visibility="groups",
        allowed_group_ids=["777"],
    )
    with pytest.raises(PermissionDeniedError):
        await harness.tournaments.get_tournament(harness.outsider, tournament_id=event.id)

    allowed_outsider = ActorContext(user_id="2002", group_id="777")
    loaded = await harness.tournaments.get_tournament(
        allowed_outsider, tournament_id=event.id
    )
    assert loaded.id == event.id

    await add_member(harness, event, harness.scorer.user_id, role_preset="scorer")
    loaded_as_member = await harness.tournaments.get_tournament(
        harness.scorer, tournament_id=event.id
    )
    assert loaded_as_member.id == event.id

    draft = await create_event(harness, slug="draft-cup", status="draft")
    with pytest.raises(PermissionDeniedError):
        await harness.tournaments.get_tournament(harness.outsider, tournament_id=draft.id)


async def test_should_block_blacklisted_and_plugin_blocked_users_from_view_and_self_service(
    harness: Harness,
):
    from src.plugins.tournament.service.permissions import ActorContext

    # Arrange: public active event + blacklisted normal user + blocked-group superuser
    event = await create_event(harness, slug="public-cup", status="active", visibility="public")
    harness.manager.add_to_blacklist(2002)
    harness.manager.block_in_group("tournament", 888)
    blocked_su = ActorContext(user_id="9999", group_id="888", is_superuser=True)

    # Act & Assert: blacklisted user cannot view, list, read leaderboard/logs, or self-register
    with pytest.raises(PermissionDeniedError):
        await harness.tournaments.get_tournament(harness.outsider, tournament_id=event.id)
    assert await harness.tournaments.list_visible_tournaments(harness.outsider) == []
    with pytest.raises(PermissionDeniedError):
        await harness.tournaments.get_leaderboard(harness.outsider, event.id, "individual")
    with pytest.raises(PermissionDeniedError):
        await harness.scoring.list_score_logs(harness.outsider, event.id)
    with pytest.raises(PermissionDeniedError):
        await harness.participants.self_register(
            harness.outsider, event.id, display_name="黑名单选手"
        )

    # Blocked group even denies superuser in view & manageable lists
    assert await harness.tournaments.list_manageable_tournaments(blocked_su) == []
    assert await harness.tournaments.list_visible_tournaments(blocked_su) == []
    with pytest.raises(PermissionDeniedError):
        await harness.tournaments.get_tournament(blocked_su, tournament_id=event.id)


async def test_should_keep_leaderboard_consistent_after_track_switch_rule_edit_and_reject_bad_timezone(
    harness: Harness,
):
    from src.plugins.tournament.domain import RuleValidationError

    # 1. Invalid IANA timezone rejected on create_tournament and update_meta
    with pytest.raises(RuleValidationError):
        await harness.tournaments.create_tournament(
            harness.admin,
            slug="bad-tz",
            name="坏时区",
            rule_spec=build_rule(),
            timezone="UTC+8",
        )

    # 2. Multi-track rule: participant scores on track_a then switches to track_b -> leaderboard does not crash
    base = build_rule(allow_change_after_submit=True)
    multi_track_rule = base.model_copy(
        update={
            "tracks": [
                TrackSpec(track_id="track_a", name="赛道A"),
                TrackSpec(track_id="track_b", name="赛道B"),
            ],
            "stages": [
                base.stages[0].model_copy(
                    update={
                        "track_pools": {
                            "track_a": {"g1": [TaskSpec(task_id="t_a")]},
                            "track_b": {"g1": [TaskSpec(task_id="t_b")]},
                        }
                    }
                )
            ],
        }
    )
    event = await create_event(harness, slug="track-switch-lb", rule=multi_track_rule)
    with pytest.raises(RuleValidationError):
        await harness.tournaments.update_meta(
            harness.admin,
            event.id,
            expected_version=event.rule_version,
            timezone="Mars/Phobos",
        )

    p1 = await harness.participants.register_participant(
        harness.admin, event.id, display_name="切赛道选手", user_id="5001", track_id="track_a"
    )
    await harness.participants.set_stage_selection(
        harness.admin, event.id, "qual", participant_id=p1.id, selected_games=["g1"]
    )
    await harness.scoring.submit_score(
        harness.admin, event.id, "qual", p1.id, "g1", "t_a", payload(difficulty="1", score=100)
    )
    # Before switch: persisted total is 2.0 (diff 1 + score 1)
    assert (await harness.tournaments.get_leaderboard(harness.admin, event.id, "individual"))[
        0
    ].total_points == pytest.approx(2.0)

    # Rule update changes difficulty "1" -> 9.0 WITHOUT calling recalculate_stage yet:
    # leaderboard must still reflect persisted score (2.0) until recalculate_stage runs!
    updated_rule = multi_track_rule.model_copy(
        update={
            "games": [
                multi_track_rule.games[0].model_copy(
                    update={
                        "scoring": multi_track_rule.games[0].scoring.model_copy(
                            update={
                                "components": [
                                    multi_track_rule.games[0].scoring.components[0].model_copy(
                                        update={"mapping": {"1": 9.0, "2": 2.0, "3": 3.0, "4": 4.0}}
                                    ),
                                    multi_track_rule.games[0].scoring.components[1],
                                ]
                            }
                        )
                    }
                )
            ]
        }
    )
    current = await harness.tournaments.get_tournament(harness.admin, tournament_id=event.id)
    await harness.tournaments.update_rule(
        harness.admin, event.id, expected_version=current.rule_version, rule_spec=updated_rule
    )
    before_recalc = await harness.tournaments.get_leaderboard(harness.admin, event.id, "individual")
    assert before_recalc[0].total_points == pytest.approx(2.0)

    # Now switch p1 to track_b (which only has t_b) -> get_leaderboard must NOT crash on old t_a record!
    await harness.participants.set_stage_selection(
        harness.admin,
        event.id,
        "qual",
        participant_id=p1.id,
        track_id="track_b",
        selected_games=["g1"],
    )
    after_switch = await harness.tournaments.get_leaderboard(harness.admin, event.id, "individual")
    assert after_switch == []


async def test_should_enforce_optimistic_lock_under_concurrent_meta_and_rule_updates(
    app, tmp_path, monkeypatch
):
    import asyncio
    import nonebot

    from src.plugins.permission_admin.core import PermissionManager
    from src.plugins.tournament.service import (
        ActorContext,
        PermissionService,
        TournamentService,
    )
    from src.plugins.tournament.storage import TOURNAMENT_TABLES
    from src.plugins.tournament.storage.repository import TournamentRepository

    Model = nonebot.require("nonebot_plugin_orm").Model
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'concurrent_opt_lock.db'}"
    )
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Model.metadata.create_all, tables=TOURNAMENT_TABLES)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        manager = PermissionManager()
        monkeypatch.setattr(PermissionManager, "_persist_to_disk", lambda self: None)
        manager.grant_capability("tournament.admin", 1001)
        permissions = PermissionService(lambda: manager)
        tournaments = TournamentService(sessions, permissions)
        admin = ActorContext(user_id="1001")

        event = await tournaments.create_tournament(
            admin, slug="opt-lock", name="并发版本赛", rule_spec=build_rule()
        )
        assert event.rule_version == 1

        original_get_event = TournamentRepository.get_event
        entered = 0
        both_entered = asyncio.Event()

        async def synced_get_event(self, *args, **kwargs):
            nonlocal entered
            result = await original_get_event(self, *args, **kwargs)
            entered += 1
            if entered >= 2:
                both_entered.set()
            else:
                try:
                    await asyncio.wait_for(both_entered.wait(), timeout=0.05)
                except asyncio.TimeoutError:
                    pass
            return result

        monkeypatch.setattr(TournamentRepository, "get_event", synced_get_event)

        # Act: two concurrent updates targeting the same expected_version=1
        results = await asyncio.gather(
            tournaments.update_meta(
                admin, event.id, expected_version=1, name="改名A"
            ),
            tournaments.update_rule(
                admin,
                event.id,
                expected_version=1,
                rule_spec=build_rule(difficulty_points={"1": 2.0, "2": 3.0, "3": 4.0, "4": 5.0}),
            ),
            return_exceptions=True,
        )

        # Assert: exactly one succeeds and the other fails with RuleVersionConflictError
        successes = [r for r in results if not isinstance(r, BaseException)]
        conflicts = [r for r in results if isinstance(r, RuleVersionConflictError)]
        other = [
            r
            for r in results
            if isinstance(r, BaseException) and not isinstance(r, RuleVersionConflictError)
        ]
        assert other == []
        assert len(successes) == 1
        assert len(conflicts) == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_should_prefer_candidate_order_reject_blank_event_name_and_validate_poll_interval(
    harness: Harness,
):
    from pydantic import ValidationError
    from src.plugins.tournament.config import TournamentConfig
    from src.plugins.tournament.storage.repository import TournamentRepository

    # Arrange: insert alias-old first (lower DB id), primary-new second (higher DB id)
    event = await create_event(harness, slug="priority-cup")
    await harness.tournaments.upsert_member(
        harness.admin, event.id, target_user_id="alias-old", role_preset="referee"
    )
    await harness.tournaments.upsert_member(
        harness.admin, event.id, target_user_id="primary-new", role_preset="co_admin"
    )
    await harness.participants.register_participant(
        harness.admin, event.id, display_name="旧绑定", user_id="alias-old"
    )
    await harness.participants.register_participant(
        harness.admin, event.id, display_name="主绑定", user_id="primary-new"
    )

    # Act 1: query with ("primary-new", "alias-old") must return primary-new first
    async with harness.sessions() as session:
        repo = TournamentRepository(session)
        member = await repo.get_member(event.id, ("primary-new", "alias-old"))
        participant = await repo.get_participant_by_identity(
            event.id, "qq", ("primary-new", "alias-old")
        )

    assert member is not None and member.user_id == "primary-new"
    assert participant is not None and participant.user_id == "primary-new"

    # Act 2: blank event name is rejected on update_meta and create_tournament
    with pytest.raises(InvalidStateError):
        await harness.tournaments.update_meta(
            harness.admin, event.id, expected_version=event.rule_version, name="   "
        )

    # Act 3: poll interval <= 0 is rejected by TournamentConfig
    with pytest.raises(ValidationError):
        TournamentConfig(tournament_sync_poll_interval_seconds=0)

