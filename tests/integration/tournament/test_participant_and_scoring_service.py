from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy import select

from src.plugins.tournament.domain import (
    ParticipantError,
    QuotaExceededError,
    RecordLockedError,
    ScoreValidationError,
)
from tests.integration.tournament.test_tournament_permissions_and_lifecycle import (
    Harness,
    build_rule,
    count_rows,
    create_event,
    open_harness,
    payload,
    register_and_select,
)


@pytest_asyncio.fixture
async def harness(app, tmp_path, monkeypatch) -> Harness:
    async with open_harness(tmp_path, monkeypatch) as instance:
        yield instance


async def test_offline_participant_can_be_bound_later_and_identity_cannot_be_duplicated(
    harness: Harness,
):
    from src.plugins.tournament.storage.models import TournamentParticipant

    event = await create_event(harness)
    participant = await harness.participants.register_participant(
        harness.admin,
        event.id,
        display_name="线下 A",
        external_code="OFL-1",
    )
    assert participant.user_id is None

    await harness.participants.set_stage_selection(
        harness.admin,
        event.id,
        "qual",
        participant_id=participant.id,
        selected_games=["g1"],
    )
    await harness.scoring.submit_score(
        harness.admin,
        event.id,
        "qual",
        participant.id,
        "g1",
        "t1",
        payload(),
    )
    await harness.participants.bind_participant_identity(
        harness.admin,
        event.id,
        participant.id,
        user_id="8888",
    )

    async with harness.sessions() as session:
        bound = await session.get(TournamentParticipant, participant.id)
        assert bound.user_id == "8888"
        assert bound.platform == "qq"

    second = await harness.participants.register_participant(
        harness.admin,
        event.id,
        display_name="线下 B",
        external_code="OFL-2",
    )
    with pytest.raises(ParticipantError):
        await harness.participants.bind_participant_identity(
            harness.admin,
            event.id,
            second.id,
            user_id="8888",
        )
    with pytest.raises(ParticipantError):
        await harness.participants.register_participant(
            harness.admin,
            event.id,
            display_name="重复编号",
            external_code="OFL-1",
        )

    from src.plugins.tournament.service.permissions import ActorContext

    with pytest.raises(ParticipantError):
        await harness.participants.self_register(
            ActorContext(user_id="8888"),
            event.id,
            display_name="重复报名",
        )


async def test_eight_pick_three_flow_enforces_selection_quota_and_lock(harness: Harness):
    from src.plugins.tournament.storage.models import (
        TournamentScoreLog,
        TournamentScoreRecord,
        TournamentStageEntry,
    )

    rule = build_rule(
        game_count=8,
        tasks_per_game=3,
        min_games=3,
        max_games=3,
        quota_mode="updates_only",
        max_count=3,
    )
    event = await create_event(harness, rule=rule)
    participant = await harness.participants.register_participant(
        harness.admin,
        event.id,
        display_name="8选3选手",
    )

    with pytest.raises(ParticipantError):
        await harness.participants.set_stage_selection(
            harness.admin,
            event.id,
            "qual",
            participant_id=participant.id,
            selected_games=["g1", "g1", "g2"],
        )
    with pytest.raises(ParticipantError):
        await harness.participants.set_stage_selection(
            harness.admin,
            event.id,
            "qual",
            participant_id=participant.id,
            selected_games=["g1", "g2"],
        )

    await harness.participants.set_stage_selection(
        harness.admin,
        event.id,
        "qual",
        participant_id=participant.id,
        selected_games=["g1", "g2", "g3"],
    )

    expected_remaining = [3] * 9
    for index, game_id in enumerate(("g1", "g2", "g3")):
        for task_id in ("t1", "t2", "t3"):
            result = await harness.scoring.submit_score(
                harness.admin,
                event.id,
                "qual",
                participant.id,
                game_id,
                task_id,
                payload(),
            )
            assert result.action == "create"
            assert result.counts_toward_quota is False
            assert result.remaining_quota_after == expected_remaining[index * 3]

    async with harness.sessions() as session:
        records = (
            await session.execute(
                select(TournamentScoreRecord).where(
                    TournamentScoreRecord.tournament_id == event.id
                )
            )
        ).scalars().all()
        logs = (
            await session.execute(
                select(TournamentScoreLog).where(
                    TournamentScoreLog.tournament_id == event.id
                )
            )
        ).scalars().all()
        entry = (
            await session.execute(
                select(TournamentStageEntry).where(
                    TournamentStageEntry.tournament_id == event.id,
                    TournamentStageEntry.participant_id == participant.id,
                )
            )
        ).scalar_one()

    assert len(records) == 9
    assert sum(sum(record.computed_components.values()) for record in records) == pytest.approx(
        18.0
    )
    assert len(logs) == 9
    assert all(log.counts_toward_quota is False for log in logs)
    assert entry.selection_locked is True
    assert entry.selected_games == ["g1", "g2", "g3"]

    with pytest.raises(RecordLockedError):
        await harness.participants.set_stage_selection(
            harness.admin,
            event.id,
            "qual",
            participant_id=participant.id,
            selected_games=["g1", "g2", "g4"],
        )

    remaining_sequence = [2, 1, 0]
    for expected in remaining_sequence:
        result = await harness.scoring.submit_score(
            harness.admin,
            event.id,
            "qual",
            participant.id,
            "g1",
            "t1",
            payload(),
        )
        assert result.action == "update"
        assert result.counts_toward_quota is True
        assert result.remaining_quota_after == expected

    with pytest.raises(QuotaExceededError):
        await harness.scoring.submit_score(
            harness.admin,
            event.id,
            "qual",
            participant.id,
            "g1",
            "t1",
            payload(),
        )

    assert (
        await count_rows(
            harness,
            TournamentScoreLog,
            TournamentScoreLog.tournament_id == event.id,
            TournamentScoreLog.counts_toward_quota.is_(True),
        )
        == 3
    )
    board = await harness.tournaments.get_leaderboard(harness.admin, event.id, "individual")
    assert board[0].total_points == pytest.approx(18.0)


async def test_preview_returns_exact_values_without_mutating_database(harness: Harness):
    from src.plugins.tournament.storage.models import (
        TournamentScoreLog,
        TournamentScoreRecord,
        TournamentStageEntry,
    )

    rule = build_rule(
        game_count=2,
        quota_mode="updates_only",
        max_count=2,
    )
    event = await create_event(harness, rule=rule)
    participant = await register_and_select(harness, event, games=("g1",))

    preview = await harness.scoring.preview_score(
        harness.admin,
        event.id,
        "qual",
        participant.id,
        "g1",
        "t1",
        payload(),
    )
    assert preview.allowed is True
    assert preview.computed is not None
    assert preview.computed.components == {"diff_pt": 1.0, "score_pt": 1.0}
    assert preview.computed.total_points == pytest.approx(2.0)
    assert preview.action == "create"
    assert preview.counts_toward_quota is False
    assert preview.used_quota_before == 0
    assert preview.remaining_quota_after == 2
    assert preview.previous_total_points == pytest.approx(0.0)
    assert preview.delta_points == pytest.approx(2.0)

    rejected = await harness.scoring.preview_score(
        harness.admin,
        event.id,
        "qual",
        participant.id,
        "g2",
        "t1",
        payload(),
    )
    assert rejected.allowed is False
    assert rejected.rejection_code == "score_validation"
    assert rejected.computed is None

    assert await count_rows(harness, TournamentScoreRecord) == 0
    assert await count_rows(harness, TournamentScoreLog) == 0
    async with harness.sessions() as session:
        entry = (
            await session.execute(
                select(TournamentStageEntry).where(
                    TournamentStageEntry.participant_id == participant.id
                )
            )
        ).scalar_one()
        assert entry.selection_locked is False

    await harness.scoring.submit_score(
        harness.admin,
        event.id,
        "qual",
        participant.id,
        "g1",
        "t1",
        payload(),
    )
    preview_update = await harness.scoring.preview_score(
        harness.admin,
        event.id,
        "qual",
        participant.id,
        "g1",
        "t1",
        payload(),
    )
    assert preview_update.allowed is True
    assert preview_update.action == "update"
    assert preview_update.counts_toward_quota is True
    assert preview_update.used_quota_before == 0
    assert preview_update.remaining_quota_after == 1
    assert preview_update.previous_total_points == pytest.approx(2.0)
    assert preview_update.delta_points == pytest.approx(0.0)
    assert await count_rows(harness, TournamentScoreRecord) == 1
    assert await count_rows(harness, TournamentScoreLog) == 1


async def test_override_bypasses_quota_locks_record_and_void_preserves_audit(harness: Harness):
    from src.plugins.tournament.storage.models import (
        TournamentScoreLog,
        TournamentScoreRecord,
    )

    rule = build_rule(
        tasks_per_game=2,
        quota_mode="updates_only",
        max_count=0,
    )
    event = await create_event(harness, rule=rule)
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

    with pytest.raises(QuotaExceededError):
        await harness.scoring.submit_score(
            harness.admin,
            event.id,
            "qual",
            participant.id,
            "g1",
            "t1",
            payload(),
        )
    with pytest.raises(ScoreValidationError):
        await harness.scoring.override_score(
            harness.admin,
            event.id,
            "qual",
            participant.id,
            "g1",
            "t1",
            payload(),
            reason="   ",
        )

    override = await harness.scoring.override_score(
        harness.admin,
        event.id,
        "qual",
        participant.id,
        "g1",
        "t1",
        payload(difficulty="2"),
        reason="裁判修正",
    )
    assert override.action == "override"
    assert override.total_points == pytest.approx(3.0)

    async with harness.sessions() as session:
        record = (
            await session.execute(
                select(TournamentScoreRecord).where(
                    TournamentScoreRecord.tournament_id == event.id,
                    TournamentScoreRecord.task_id == "t1",
                )
            )
        ).scalar_one()
        assert record.locked_by_override is True

    with pytest.raises(RecordLockedError):
        await harness.scoring.submit_score(
            harness.admin,
            event.id,
            "qual",
            participant.id,
            "g1",
            "t1",
            payload(),
        )

    board = await harness.tournaments.get_leaderboard(harness.admin, event.id, "individual")
    assert board[0].total_points == pytest.approx(5.0)

    await harness.scoring.void_score(
        harness.admin,
        event.id,
        "qual",
        participant.id,
        "g1",
        "t1",
        reason="作废",
    )
    board_after = await harness.tournaments.get_leaderboard(
        harness.admin, event.id, "individual"
    )
    assert board_after[0].total_points == pytest.approx(2.0)
    assert board_after[0].task_count == 1

    async with harness.sessions() as session:
        records = (
            await session.execute(
                select(TournamentScoreRecord).where(
                    TournamentScoreRecord.tournament_id == event.id
                )
            )
        ).scalars().all()
        logs = (
            await session.execute(
                select(TournamentScoreLog)
                .where(TournamentScoreLog.tournament_id == event.id)
                .order_by(TournamentScoreLog.id)
            )
        ).scalars().all()

    assert len(records) == 2
    voided = next(record for record in records if record.task_id == "t1")
    assert voided.status == "voided"
    assert voided.locked_by_override is True
    assert [log.action for log in logs] == ["create", "create", "override", "void"]
    assert logs[2].reason == "裁判修正"
    assert logs[3].reason == "作废"
    assert logs[3].counts_toward_quota is False


async def test_hybrid_individual_and_team_leaderboards(harness: Harness):
    rule = build_rule(
        participation_mode="hybrid",
        include_team_board=True,
    )
    event = await create_event(harness, rule=rule)
    team_a = await harness.participants.create_team(
        harness.admin, event.id, code="A", name="Alpha"
    )
    team_b = await harness.participants.create_team(
        harness.admin, event.id, code="B", name="Beta"
    )

    participants = []
    for name in ("P1", "P2", "P3"):
        participant = await harness.participants.register_participant(
            harness.admin,
            event.id,
            display_name=name,
        )
        await harness.participants.set_stage_selection(
            harness.admin,
            event.id,
            "qual",
            participant_id=participant.id,
            selected_games=["g1"],
        )
        participants.append(participant)

    await harness.participants.assign_participant_team(
        harness.admin, event.id, participants[0].id, team_a.id
    )
    await harness.participants.assign_participant_team(
        harness.admin, event.id, participants[1].id, team_a.id
    )
    await harness.participants.assign_participant_team(
        harness.admin, event.id, participants[2].id, team_b.id
    )

    for participant, difficulty in zip(participants, ("1", "3", "2"), strict=True):
        await harness.scoring.submit_score(
            harness.admin,
            event.id,
            "qual",
            participant.id,
            "g1",
            "t1",
            payload(difficulty=difficulty),
        )

    individual = await harness.tournaments.get_leaderboard(
        harness.admin, event.id, "individual"
    )
    assert [(row.display_name, row.total_points) for row in individual] == [
        ("P2", pytest.approx(4.0)),
        ("P3", pytest.approx(3.0)),
        ("P1", pytest.approx(2.0)),
    ]

    team_board = await harness.tournaments.get_leaderboard(harness.admin, event.id, "team")
    assert [(row.display_name, row.total_points) for row in team_board] == [
        ("Alpha", pytest.approx(6.0)),
        ("Beta", pytest.approx(3.0)),
    ]
    assert team_board[0].member_ids == (str(participants[0].id), str(participants[1].id))


async def test_should_allow_incremental_game_picks_and_block_scoring_and_leaderboard_until_min_games_met(
    harness: Harness,
):
    from src.plugins.tournament.domain import ScoreValidationError

    # Arrange: 8-pick-3 tournament
    rule = build_rule(
        game_count=8,
        tasks_per_game=2,
        min_games=3,
        max_games=3,
    )
    event = await create_event(harness, rule=rule)
    participant = await harness.participants.register_participant(
        harness.admin,
        event.id,
        display_name="逐个选游选手",
        user_id="30001",
    )

    # Act 1: Pick 1 game incrementally
    sel1 = await harness.participants.modify_stage_selection(
        harness.admin,
        event.id,
        "qual",
        participant_id=participant.id,
        add_games=["g1"],
    )
    assert sel1.selected_games == ("g1",)

    # Assert 1: Normal score submission is rejected until min_games (3) are selected
    with pytest.raises(ScoreValidationError, match="选满 3 个游戏"):
        await harness.scoring.submit_score(
            harness.admin,
            event.id,
            "qual",
            participant.id,
            "g1",
            "t1",
            payload(),
        )

    # Even an admin override score while incomplete must NOT appear on leaderboard
    await harness.scoring.override_score(
        harness.admin,
        event.id,
        "qual",
        participant.id,
        "g1",
        "t1",
        payload(),
        reason="临时补录测试",
        lock_record=False,
    )
    board_incomplete = await harness.tournaments.get_leaderboard(
        harness.admin, event.id, "individual"
    )
    assert board_incomplete == []

    # Act 2: Add g2, remove g2, then finish selecting g2 and g3
    sel2 = await harness.participants.modify_stage_selection(
        harness.admin,
        event.id,
        "qual",
        participant_id=participant.id,
        add_games=["g2"],
    )
    assert sel2.selected_games == ("g1", "g2")

    sel_removed = await harness.participants.modify_stage_selection(
        harness.admin,
        event.id,
        "qual",
        participant_id=participant.id,
        remove_games=["g2"],
    )
    assert sel_removed.selected_games == ("g1",)

    sel3 = await harness.participants.modify_stage_selection(
        harness.admin,
        event.id,
        "qual",
        participant_id=participant.id,
        add_games=["g2", "g3"],
    )
    assert sel3.selected_games == ("g1", "g2", "g3")

    # Assert 2: Normal score submission & leaderboard now succeed
    submitted = await harness.scoring.submit_score(
        harness.admin,
        event.id,
        "qual",
        participant.id,
        "g2",
        "t1",
        payload(difficulty="3"),
    )
    assert submitted.total_points == pytest.approx(4.0)
    board_complete = await harness.tournaments.get_leaderboard(
        harness.admin, event.id, "individual"
    )
    assert len(board_complete) == 1
    assert board_complete[0].display_name == "逐个选游选手"


async def test_should_serialize_concurrent_score_submissions_for_last_remaining_quota(
    app, tmp_path, monkeypatch
):
    import asyncio

    import nonebot
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from src.plugins.permission_admin.core import PermissionManager
    from src.plugins.tournament.service import (
        ActorContext,
        ParticipantService,
        PermissionService,
        ScoringService,
        TournamentService,
    )
    from src.plugins.tournament.storage import TOURNAMENT_TABLES
    from src.plugins.tournament.storage.models import (
        TournamentScoreLog,
        TournamentScoreRecord,
    )
    from src.plugins.tournament.storage.repository import TournamentRepository

    Model = nonebot.require("nonebot_plugin_orm").Model

    # Arrange: real multi-connection aiosqlite engine (no inline patch) so two concurrent
    # DB sessions contend on SQLite locks just like concurrent workers.
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'concurrent_quota.db'}"
    )
    try:
        async with engine.begin() as connection:
            await connection.run_sync(
                Model.metadata.create_all, tables=TOURNAMENT_TABLES
            )
        sessions = async_sessionmaker(engine, expire_on_commit=False)

        manager = PermissionManager()
        monkeypatch.setattr(PermissionManager, "_persist_to_disk", lambda self: None)
        manager.grant_capability("tournament.admin", 1001)
        permissions = PermissionService(lambda: manager)
        tournaments = TournamentService(sessions, permissions)
        participants = ParticipantService(sessions, permissions)
        scoring = ScoringService(sessions, permissions)
        admin = ActorContext(user_id="1001")
        ref1 = ActorContext(user_id="4001")
        ref2 = ActorContext(user_id="4002")

        rule = build_rule(
            game_count=1,
            tasks_per_game=2,
            min_games=1,
            max_games=1,
            quota_mode="all_submissions",
            max_count=1,
        )
        event = await tournaments.create_tournament(
            admin,
            slug="concurrent-quota",
            name="并发配额测试",
            rule_spec=rule,
        )
        event = await tournaments.update_meta(
            admin,
            event.id,
            expected_version=event.rule_version,
            status="active",
        )
        await tournaments.upsert_member(
            admin, event.id, target_user_id=ref1.user_id, role_preset="referee"
        )
        await tournaments.upsert_member(
            admin, event.id, target_user_id=ref2.user_id, role_preset="referee"
        )
        participant = await participants.register_participant(
            admin, event.id, display_name="并发选手"
        )
        await participants.set_stage_selection(
            admin,
            event.id,
            "qual",
            participant_id=participant.id,
            selected_games=["g1"],
        )

        # Force maximum interleaving at the quota check: if two sessions can both
        # reach count_quota_logs concurrently, the barrier releases both together;
        # if properly serialized, the second waits for the lock before reaching here.
        original_count_quota = TournamentRepository.count_quota_logs
        entered = 0
        both_entered = asyncio.Event()

        async def synced_count_quota(self, *args, **kwargs):
            nonlocal entered
            result = await original_count_quota(self, *args, **kwargs)
            entered += 1
            if entered >= 2:
                both_entered.set()
            else:
                try:
                    await asyncio.wait_for(both_entered.wait(), timeout=0.05)
                except asyncio.TimeoutError:
                    pass
            return result

        monkeypatch.setattr(
            TournamentRepository, "count_quota_logs", synced_count_quota
        )

        # Act: two referees concurrently submit different tasks against the last 1 quota
        results = await asyncio.gather(
            scoring.submit_score(
                ref1, event.id, "qual", participant.id, "g1", "t1", payload()
            ),
            scoring.submit_score(
                ref2, event.id, "qual", participant.id, "g1", "t2", payload()
            ),
            return_exceptions=True,
        )

        # Assert: exactly one succeeds and the other fails cleanly with QuotaExceededError
        successes = [r for r in results if not isinstance(r, BaseException)]
        quota_errors = [r for r in results if isinstance(r, QuotaExceededError)]
        other_errors = [
            r
            for r in results
            if isinstance(r, BaseException) and not isinstance(r, QuotaExceededError)
        ]
        assert other_errors == []
        assert len(successes) == 1
        assert len(quota_errors) == 1

        async with sessions() as session:
            records = (
                await session.execute(
                    select(TournamentScoreRecord).where(
                        TournamentScoreRecord.tournament_id == event.id
                    )
                )
            ).scalars().all()
            quota_logs = (
                await session.execute(
                    select(TournamentScoreLog).where(
                        TournamentScoreLog.tournament_id == event.id,
                        TournamentScoreLog.counts_toward_quota.is_(True),
                    )
                )
            ).scalars().all()
        assert len(records) == 1
        assert len(quota_logs) == 1

        # Also assert PostgreSQL dialect compiles get_stage_entry(for_update=True) with FOR UPDATE
        captured_statements: list[Any] = []

        class _CaptureSession:
            async def execute(self, statement):
                captured_statements.append(statement)

                class _Empty:
                    def scalar_one_or_none(self):
                        return None

                return _Empty()

        capture_repo = TournamentRepository(_CaptureSession())  # type: ignore[arg-type]
        await capture_repo.get_stage_entry(event.id, "qual", participant.id, for_update=True)
        await capture_repo.get_stage_entry(event.id, "qual", participant.id, for_update=False)
        locked_sql = str(
            captured_statements[0].compile(dialect=postgresql.dialect())
        )
        unlocked_sql = str(
            captured_statements[1].compile(dialect=postgresql.dialect())
        )
        assert "FOR UPDATE" in locked_sql
        assert "FOR UPDATE" not in unlocked_sql
    finally:
        await engine.dispose()


async def test_should_serialize_concurrent_team_joins_at_team_max_size(
    app, tmp_path, monkeypatch
):
    import asyncio

    import nonebot
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from src.plugins.permission_admin.core import PermissionManager
    from src.plugins.tournament.service import (
        ActorContext,
        ParticipantService,
        PermissionService,
        TournamentService,
    )
    from src.plugins.tournament.storage import TOURNAMENT_TABLES
    from src.plugins.tournament.storage.models import TournamentParticipant
    from src.plugins.tournament.storage.repository import TournamentRepository

    Model = nonebot.require("nonebot_plugin_orm").Model

    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'concurrent_team_join.db'}"
    )
    try:
        async with engine.begin() as connection:
            await connection.run_sync(
                Model.metadata.create_all, tables=TOURNAMENT_TABLES
            )
        sessions = async_sessionmaker(engine, expire_on_commit=False)

        manager = PermissionManager()
        monkeypatch.setattr(PermissionManager, "_persist_to_disk", lambda self: None)
        manager.grant_capability("tournament.admin", 1001)
        permissions = PermissionService(lambda: manager)
        tournaments = TournamentService(sessions, permissions)
        participants = ParticipantService(sessions, permissions)
        admin = ActorContext(user_id="1001")
        user_a = ActorContext(user_id="6001")
        user_b = ActorContext(user_id="6002")

        rule = build_rule(
            participation_mode="team",
            team_max_size=1,
            include_team_board=True,
        )
        event = await tournaments.create_tournament(
            admin,
            slug="concurrent-team-join",
            name="并发入队测试",
            rule_spec=rule,
        )
        event = await tournaments.update_meta(
            admin,
            event.id,
            expected_version=event.rule_version,
            status="active",
        )
        team = await participants.create_team(
            admin, event.id, code="T1", name="单人名额队"
        )
        await participants.self_register(user_a, event.id, display_name="选手甲")
        await participants.self_register(user_b, event.id, display_name="选手乙")

        # Force maximum interleaving at the team size check
        original_list_participants = TournamentRepository.list_participants
        entered = 0
        both_entered = asyncio.Event()

        async def synced_list_participants(self, *args, **kwargs):
            nonlocal entered
            result = await original_list_participants(self, *args, **kwargs)
            entered += 1
            if entered >= 2:
                both_entered.set()
            else:
                try:
                    await asyncio.wait_for(both_entered.wait(), timeout=0.05)
                except asyncio.TimeoutError:
                    pass
            return result

        monkeypatch.setattr(
            TournamentRepository, "list_participants", synced_list_participants
        )

        # Act: two participants concurrently join a team with max_size=1
        results = await asyncio.gather(
            participants.self_join_team(user_a, event.id, team.id),
            participants.self_join_team(user_b, event.id, team.id),
            return_exceptions=True,
        )

        # Assert: exactly one succeeds and the other receives ParticipantError
        successes = [r for r in results if not isinstance(r, BaseException)]
        team_errors = [r for r in results if isinstance(r, ParticipantError)]
        other_errors = [
            r
            for r in results
            if isinstance(r, BaseException) and not isinstance(r, ParticipantError)
        ]
        assert other_errors == []
        assert len(successes) == 1
        assert len(team_errors) == 1

        async with sessions() as session:
            members = (
                await session.execute(
                    select(TournamentParticipant).where(
                        TournamentParticipant.tournament_id == event.id,
                        TournamentParticipant.team_id == team.id,
                    )
                )
            ).scalars().all()
        assert len(members) == 1

        # Verify PostgreSQL dialect compiles get_team(for_update=True) with FOR UPDATE
        captured: list[object] = []

        class _CaptureSession:
            async def execute(self, statement):
                captured.append(statement)

                class _Empty:
                    def scalar_one_or_none(self):
                        return None

                return _Empty()

        capture_repo = TournamentRepository(_CaptureSession())  # type: ignore[arg-type]
        await capture_repo.get_team(team.id, for_update=True)
        locked_sql = str(captured[0].compile(dialect=postgresql.dialect()))
        assert "FOR UPDATE" in locked_sql
    finally:
        await engine.dispose()


async def test_should_enforce_status_and_staff_guards_on_selection_track_and_team_mutations(
    harness: Harness,
):
    from src.plugins.tournament.domain import InvalidStateError, PermissionDeniedError
    from src.plugins.tournament.service.permissions import ActorContext

    # Arrange: team tournament with team_max_size=1
    rule = build_rule(
        participation_mode="team",
        team_max_size=1,
        include_team_board=True,
        allow_change_after_submit=True,
    )
    event = await create_event(harness, slug="guards-cup", rule=rule)
    team = await harness.participants.create_team(
        harness.admin, event.id, code="T1", name="一队"
    )
    u1 = ActorContext(user_id="7001")
    u2 = ActorContext(user_id="7002")
    p1 = await harness.participants.self_register(u1, event.id, display_name="选手一")
    await harness.participants.self_register(u2, event.id, display_name="选手二")

    # 1. Non-staff cannot pass lock=True to set_stage_selection
    with pytest.raises(PermissionDeniedError):
        await harness.participants.set_stage_selection(
            u1, event.id, "qual", selected_games=["g1"], lock=True
        )

    # 2. Disqualified member does not block team_max_size slot for an active member
    await harness.participants.self_join_team(u1, event.id, team.id)
    await harness.participants.update_participant(
        harness.admin, event.id, p1.id, status="disqualified"
    )
    joined_u2 = await harness.participants.self_join_team(u2, event.id, team.id)
    assert joined_u2.team_id == team.id

    # 3. Withdrawn / disqualified participant cannot call set_stage_selection or self_join_team
    with pytest.raises(ParticipantError):
        await harness.participants.set_stage_selection(
            u1, event.id, "qual", selected_games=["g1"]
        )

    # 4. Frozen tournament rejects non-staff selection & team leave mutations
    current = await harness.tournaments.get_tournament(harness.admin, tournament_id=event.id)
    await harness.tournaments.update_meta(
        harness.admin, event.id, expected_version=current.rule_version, status="frozen"
    )
    with pytest.raises(InvalidStateError):
        await harness.participants.set_stage_selection(
            u2, event.id, "qual", selected_games=["g1"]
        )
    with pytest.raises(InvalidStateError):
        await harness.participants.modify_stage_selection(
            u2, event.id, "qual", add_games=["g1"]
        )
    with pytest.raises(InvalidStateError):
        await harness.participants.self_leave_team(u2, event.id)

    # 5. assign_participant_team rejects team assignment in individual-mode tournament
    ind_event = await create_event(harness, slug="ind-only", rule=build_rule())
    ind_p = await harness.participants.register_participant(
        harness.admin, ind_event.id, display_name="个人选手"
    )
    with pytest.raises(ParticipantError):
        await harness.participants.assign_participant_team(
            harness.admin, ind_event.id, ind_p.id, team.id
        )
