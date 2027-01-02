from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio

from src.plugins.tournament.domain import (
    PermissionDeniedError,
    RuleSpec,
    SyncPolicySpec,
)
from src.plugins.tournament.providers.contracts import IncomingScoreCandidate
from src.plugins.tournament.providers.registry import (
    clear_score_providers,
    get_score_provider,
    list_score_providers,
    register_score_provider,
    unregister_score_provider,
)
from tests.integration.tournament.test_tournament_permissions_and_lifecycle import (
    Harness,
    add_member,
    build_rule,
    count_rows,
    create_event,
    open_harness,
    payload,
    register_and_select,
)


class MockScoreProvider:
    def __init__(
        self,
        provider_id: str,
        *,
        display_name: str | None = None,
        candidates: tuple[IncomingScoreCandidate, ...] = (),
        error: Exception | None = None,
        supported_game_codes: frozenset[str] = frozenset({"code-g1"}),
    ) -> None:
        self.provider_id = provider_id
        self.display_name = display_name or provider_id
        self.supported_game_codes = supported_game_codes
        self._candidates = candidates
        self._error = error
        self.contexts = []

    async def fetch_candidates(self, context):
        self.contexts.append(context)
        if self._error is not None:
            raise self._error
        return list(self._candidates)


def sync_policy(provider_id: str, **kwargs) -> SyncPolicySpec:
    return SyncPolicySpec(provider_id=provider_id, **kwargs)


def build_sync_rule(
    *,
    game_count: int = 1,
    min_games: int = 1,
    max_games: int = 1,
    quota_mode: str = "unlimited",
    max_count: int | None = None,
    policies: dict[str, SyncPolicySpec] | None = None,
) -> RuleSpec:
    rule = build_rule(
        game_count=game_count,
        tasks_per_game=1,
        min_games=min_games,
        max_games=max_games,
        quota_mode=quota_mode,
        max_count=max_count,
    )
    data = rule.model_dump(mode="json")
    for index, game in enumerate(data["games"], start=1):
        game["provider_game_code"] = f"code-g{index}"
    data["stages"][0]["sync_policies"] = {
        game_id: policy.model_dump(mode="json")
        for game_id, policy in (policies or {}).items()
    }
    return RuleSpec.model_validate(data)


def candidate(
    participant_id: int,
    *,
    game_id: str = "g1",
    task_id: str = "t1",
    external_record_id: str = "rec-1",
    raw_payload: dict | None = None,
    achieved_at: datetime | None = None,
) -> IncomingScoreCandidate:
    return IncomingScoreCandidate(
        participant_id=participant_id,
        game_id=game_id,
        task_id=task_id,
        raw_payload=raw_payload or payload(),
        achieved_at=achieved_at or datetime(2026, 1, 5, 9, 0, tzinfo=timezone.utc),
        external_record_id=external_record_id,
    )


def make_sync(harness: Harness):
    from src.plugins.tournament.service import SyncService

    return SyncService(
        session_factory=harness.sessions,
        permission_service=harness.permissions,
        scoring_service=harness.scoring,
    )


async def count_model(harness: Harness, model_name: str) -> int:
    from src.plugins.tournament.storage import models

    return await count_rows(harness, getattr(models, model_name))


async def load_record_and_quota(
    harness: Harness, tournament_id: int, participant_id: int
):
    from src.plugins.tournament.storage.repository import TournamentRepository

    async with harness.sessions() as session:
        repo = TournamentRepository(session)
        record = await repo.get_score_record(
            tournament_id, "qual", participant_id, "g1", "t1"
        )
        used_quota = await repo.count_quota_logs(
            tournament_id, "qual", participant_id
        )
    return record, used_quota


@pytest.fixture(autouse=True)
def isolated_provider_registry():
    clear_score_providers()
    yield
    clear_score_providers()


@pytest_asyncio.fixture
async def harness(app, tmp_path, monkeypatch) -> Harness:
    async with open_harness(tmp_path, monkeypatch) as instance:
        yield instance


def test_registry_supports_register_duplicate_replace_unregister_and_sorting():
    # Arrange
    first = MockScoreProvider("provider-b")
    second = MockScoreProvider("provider-a")

    # Act
    register_score_provider(first)
    register_score_provider(second)

    # Assert
    assert [provider.provider_id for provider in list_score_providers()] == [
        "provider-a",
        "provider-b",
    ]

    # Act / Assert
    with pytest.raises(ValueError):
        register_score_provider(MockScoreProvider("provider-a"))

    replacement = MockScoreProvider("provider-a", display_name="替换后")
    register_score_provider(replacement, replace=True)
    assert get_score_provider("provider-a") is replacement

    assert unregister_score_provider("provider-a") is True
    assert get_score_provider("provider-a") is None
    assert unregister_score_provider("provider-a") is False

    with pytest.raises(ValueError):
        register_score_provider(MockScoreProvider("   "))


async def test_sync_permissions_require_sync_score(harness: Harness):
    # Arrange
    event = await create_event(
        harness,
        slug="sync-perm",
        rule=build_sync_rule(policies={"g1": sync_policy("mock")}),
    )
    participant = await register_and_select(harness, event, games=("g1",))
    register_score_provider(MockScoreProvider("mock", candidates=(candidate(participant.id),)))
    await add_member(harness, event, harness.scorer.user_id, role_preset="scorer")
    await add_member(harness, event, harness.co_admin.user_id, role_preset="co_admin")
    sync = make_sync(harness)

    # Act / Assert
    with pytest.raises(PermissionDeniedError):
        await sync.preview_sync(harness.scorer, event.id, "qual")
    with pytest.raises(PermissionDeniedError):
        await sync.apply_sync(harness.scorer, event.id, "qual")

    summary = await sync.preview_sync(harness.co_admin, event.id, "qual")
    assert summary.games[0].decisions[0].outcome == "would_apply"


async def test_preview_sync_is_dry_run_and_writes_no_rows(harness: Harness):
    # Arrange
    event = await create_event(
        harness,
        slug="sync-preview",
        rule=build_sync_rule(
            quota_mode="updates_only",
            max_count=3,
            policies={"g1": sync_policy("mock")},
        ),
    )
    participant = await register_and_select(harness, event, games=("g1",))
    register_score_provider(
        MockScoreProvider(
            "mock",
            candidates=(candidate(participant.id, raw_payload={"difficulty": "1", "score": 100}),),
        )
    )
    sync = make_sync(harness)

    # Act
    summary = await sync.preview_sync(harness.admin, event.id, "qual")

    # Assert
    decision = summary.games[0].decisions[0]
    assert summary.dry_run is True
    assert decision.outcome == "would_apply"
    assert decision.total_points == pytest.approx(2.0)
    assert decision.delta_points == pytest.approx(2.0)
    assert summary.total_applied == 0
    assert await count_model(harness, "TournamentScoreRecord") == 0
    assert await count_model(harness, "TournamentScoreLog") == 0


async def test_apply_sync_persists_provider_source_and_skips_duplicate_records(
    harness: Harness,
):
    # Arrange
    event = await create_event(
        harness,
        slug="sync-apply",
        rule=build_sync_rule(
            quota_mode="updates_only",
            max_count=2,
            policies={"g1": sync_policy("mock")},
        ),
    )
    participant = await register_and_select(harness, event, games=("g1",))
    register_score_provider(
        MockScoreProvider(
            "mock",
            candidates=(candidate(participant.id, external_record_id="rec-42"),),
        )
    )
    sync = make_sync(harness)

    # Act
    first = await sync.apply_sync(harness.admin, event.id, "qual")
    second = await sync.apply_sync(harness.admin, event.id, "qual")

    # Assert
    assert first.games[0].decisions[0].outcome == "applied"
    assert second.games[0].decisions[0].outcome == "skipped_duplicate"
    assert await count_model(harness, "TournamentScoreRecord") == 1
    assert await count_model(harness, "TournamentScoreLog") == 1

    record, used_quota = await load_record_and_quota(
        harness, event.id, participant.id
    )
    assert record is not None
    assert record.source == "provider:mock"
    assert record.external_record_id == "rec-42"
    assert record.total_points == pytest.approx(2.0)
    assert used_quota == 0


async def test_apply_sync_does_not_overwrite_record_locked_by_override(
    harness: Harness,
):
    # Arrange
    event = await create_event(
        harness,
        slug="sync-locked",
        rule=build_sync_rule(policies={"g1": sync_policy("mock")}),
    )
    participant = await register_and_select(harness, event, games=("g1",))
    await add_member(harness, event, harness.co_admin.user_id, role_preset="co_admin")
    await harness.scoring.override_score(
        harness.co_admin,
        event.id,
        "qual",
        participant.id,
        "g1",
        "t1",
        payload("1", 100),
        reason="裁判修正",
    )
    register_score_provider(
        MockScoreProvider(
            "mock",
            candidates=(candidate(participant.id, raw_payload=payload("1", 0)),),
        )
    )
    sync = make_sync(harness)

    # Act
    summary = await sync.apply_sync(harness.admin, event.id, "qual")

    # Assert
    decision = summary.games[0].decisions[0]
    assert decision.outcome == "skipped_locked"
    record, _ = await load_record_and_quota(harness, event.id, participant.id)
    assert record is not None
    assert record.total_points == pytest.approx(2.0)
    assert record.external_record_id is None


async def test_provider_failure_is_isolated_from_other_games(harness: Harness):
    # Arrange
    event = await create_event(
        harness,
        slug="sync-isolation",
        rule=build_sync_rule(
            game_count=2,
            min_games=2,
            max_games=2,
            policies={
                "g1": sync_policy("broken"),
                "g2": sync_policy("healthy"),
            },
        ),
    )
    participant = await register_and_select(harness, event, games=("g1", "g2"))
    register_score_provider(
        MockScoreProvider("broken", error=RuntimeError("upstream down"))
    )
    register_score_provider(
        MockScoreProvider(
            "healthy",
            candidates=(
                candidate(
                    participant.id,
                    game_id="g2",
                    external_record_id="rec-g2",
                ),
            ),
        )
    )
    sync = make_sync(harness)

    # Act
    summary = await sync.apply_sync(harness.admin, event.id, "qual")

    # Assert
    results = {result.game_id: result for result in summary.games}
    assert results["g1"].status == "provider_error"
    assert "upstream down" in (results["g1"].error or "")
    assert results["g2"].status == "ok"
    assert results["g2"].applied_count == 1
    assert results["g2"].decisions[0].outcome == "applied"
    assert summary.has_errors is True


async def test_scheduler_skips_inactive_and_out_of_window_events_and_respects_interval(
    harness: Harness,
):
    # Arrange
    now = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
    live_rule = build_sync_rule(
        policies={
            "g1": sync_policy(
                "mock",
                auto_sync_enabled=True,
                schedule_kind="interval",
                interval_minutes=5,
            )
        }
    )
    live_data = live_rule.model_dump(mode="json")
    live_data["stages"][0]["start_time"] = (now - timedelta(hours=1)).isoformat()
    live_data["stages"][0]["end_time"] = (now + timedelta(hours=1)).isoformat()
    live_rule = RuleSpec.model_validate(live_data)

    live_event = await create_event(harness, slug="sched-live", rule=live_rule)

    inactive_rule = RuleSpec.model_validate(live_data)
    await create_event(
        harness,
        slug="sched-inactive",
        rule=inactive_rule,
        status="draft",
    )

    old_data = live_rule.model_dump(mode="json")
    old_data["stages"][0]["start_time"] = (now - timedelta(hours=3)).isoformat()
    old_data["stages"][0]["end_time"] = (now - timedelta(hours=2)).isoformat()
    old_rule = RuleSpec.model_validate(old_data)
    await create_event(harness, slug="sched-old", rule=old_rule)

    participant = await register_and_select(harness, live_event, games=("g1",))
    register_score_provider(
        MockScoreProvider(
            "mock",
            candidates=(candidate(participant.id, external_record_id="rec-sched"),),
        )
    )
    from src.plugins.tournament.service.sync_service import SyncScheduler

    sync = make_sync(harness)
    scheduler = SyncScheduler(
        session_factory=harness.sessions,
        sync_service=sync,
        poll_interval_seconds=60,
    )

    # Act
    first = await scheduler.run_due_once(now=now)
    second = await scheduler.run_due_once(now=now + timedelta(minutes=1))
    third = await scheduler.run_due_once(now=now + timedelta(minutes=5))

    # Assert
    assert len(first) == 1
    assert first[0].tournament_id == live_event.id
    assert first[0].total_applied == 1
    assert second == []
    assert len(third) == 1
    assert third[0].total_skipped == 1


async def test_should_isolate_invalid_timezone_and_bad_cron_during_scheduled_sync(
    harness: Harness,
):
    from sqlalchemy import update
    from src.plugins.tournament.service.sync_service import SyncScheduler
    from src.plugins.tournament.storage.models import TournamentEvent

    now = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)
    cron_rule = build_sync_rule(
        policies={
            "g1": sync_policy(
                "mock",
                auto_sync_enabled=True,
                schedule_kind="cron",
                cron_expr="0 * * * *",
            )
        }
    )
    bad_event = await create_event(harness, slug="sched-bad-tz", rule=cron_rule)
    good_rule = build_sync_rule(
        policies={
            "g1": sync_policy(
                "mock",
                auto_sync_enabled=True,
                schedule_kind="interval",
                interval_minutes=5,
            )
        }
    )
    good_event = await create_event(harness, slug="sched-good", rule=good_rule)

    # Corrupt bad_event's persisted timezone directly in DB (simulating legacy bad row)
    async with harness.sessions() as session:
        await session.execute(
            update(TournamentEvent)
            .where(TournamentEvent.id == bad_event.id)
            .values(timezone="Invalid/Zone")
        )
        await session.commit()

    participant = await register_and_select(harness, good_event, games=("g1",))
    register_score_provider(
        MockScoreProvider(
            "mock",
            candidates=(candidate(participant.id, external_record_id="rec-good"),),
        )
    )
    scheduler = SyncScheduler(
        session_factory=harness.sessions,
        sync_service=make_sync(harness),
        poll_interval_seconds=60,
    )

    # Act: bad_event must NOT abort good_event's scheduled sync
    summaries = await scheduler.run_due_once(now=now)

    # Assert
    assert len(summaries) == 1
    assert summaries[0].tournament_id == good_event.id
    assert summaries[0].total_applied == 1


async def test_should_deduplicate_concurrent_sync_submissions_with_same_external_record_id(
    app, tmp_path, monkeypatch
):
    import asyncio
    import nonebot
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from src.plugins.permission_admin.core import PermissionManager
    from src.plugins.tournament.service import (
        ActorContext,
        ParticipantService,
        PermissionService,
        ScoringService,
        SyncService,
        TournamentService,
    )
    from src.plugins.tournament.storage import TOURNAMENT_TABLES
    from src.plugins.tournament.storage.models import TournamentScoreLog
    from src.plugins.tournament.storage.repository import TournamentRepository

    Model = nonebot.require("nonebot_plugin_orm").Model
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'concurrent_sync_dedup.db'}"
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
        participants = ParticipantService(sessions, permissions)
        scoring = ScoringService(sessions, permissions)
        sync = SyncService(sessions, permissions, scoring)
        admin = ActorContext(user_id="1001")

        rule = build_sync_rule(
            quota_mode="all_submissions",
            max_count=2,
            policies={"g1": sync_policy("mock")},
        )
        event = await tournaments.create_tournament(
            admin, slug="sync-dedup", name="并发去重赛", rule_spec=rule
        )
        event = await tournaments.update_meta(
            admin, event.id, expected_version=event.rule_version, status="active"
        )
        p = await participants.register_participant(admin, event.id, display_name="同步选手")
        await participants.set_stage_selection(
            admin, event.id, "qual", participant_id=p.id, selected_games=["g1"]
        )
        register_score_provider(
            MockScoreProvider(
                "mock",
                candidates=(candidate(p.id, external_record_id="ext-dup-1"),),
            )
        )

        # Force both concurrent apply_sync runs to finish pre-check before either submits
        original_precheck = SyncService._has_external_record_log
        entered = 0
        both_checked = asyncio.Event()

        async def synced_precheck(self, loaded, cand):
            nonlocal entered
            res = await original_precheck(self, loaded, cand)
            entered += 1
            if entered >= 2:
                both_checked.set()
            else:
                try:
                    await asyncio.wait_for(both_checked.wait(), timeout=0.05)
                except asyncio.TimeoutError:
                    pass
            return res

        monkeypatch.setattr(SyncService, "_has_external_record_log", synced_precheck)

        # Act: two concurrent apply_sync calls for the exact same external_record_id
        s1, s2 = await asyncio.gather(
            sync.apply_sync(admin, event.id, "qual"),
            sync.apply_sync(admin, event.id, "qual"),
        )

        # Assert: only 1 applied, the other skipped_duplicate, and only 1 quota log written
        assert s1.total_applied + s2.total_applied == 1
        outcomes = [s1.games[0].decisions[0].outcome, s2.games[0].decisions[0].outcome]
        assert sorted(outcomes) == ["applied", "skipped_duplicate"]
        async with sessions() as session:
            logs = (
                await session.execute(
                    select(TournamentScoreLog).where(
                        TournamentScoreLog.tournament_id == event.id,
                        TournamentScoreLog.counts_toward_quota.is_(True),
                    )
                )
            ).scalars().all()
        assert len(logs) == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_should_preserve_multitrack_targets_reject_mismatched_game_and_accumulate_dry_run_quota(
    harness: Harness,
):
    from src.plugins.tournament.domain.schema import ChartRefSpec, TaskSpec, TrackSpec

    # Arrange: two tracks both use task_id="t1" with different chart_refs; quota max_count=1
    base = build_sync_rule(
        game_count=2,
        min_games=1,
        max_games=2,
        quota_mode="all_submissions",
        max_count=1,
        policies={"g1": sync_policy("mock")},
    )
    data = base.model_dump(mode="json")
    data["tracks"] = [
        TrackSpec(track_id="track_a", name="赛道A").model_dump(mode="json"),
        TrackSpec(track_id="track_b", name="赛道B").model_dump(mode="json"),
    ]
    data["stages"][0]["track_pools"] = {
        "track_a": {
            "g1": [
                TaskSpec(
                    task_id="t1",
                    title="A曲",
                    chart_ref=ChartRefSpec(game_code="code-g1", song_id="101"),
                ).model_dump(mode="json")
            ]
        },
        "track_b": {
            "g1": [
                TaskSpec(
                    task_id="t1",
                    title="B曲",
                    chart_ref=ChartRefSpec(game_code="code-g1", song_id="202"),
                ).model_dump(mode="json")
            ]
        },
    }
    rule = RuleSpec.model_validate(data)
    event = await create_event(harness, slug="sync-p2", rule=rule, status="active")
    pa = await harness.participants.register_participant(
        harness.admin, event.id, display_name="A选手", track_id="track_a"
    )
    pb = await harness.participants.register_participant(
        harness.admin, event.id, display_name="B选手", track_id="track_b"
    )
    await harness.participants.set_stage_selection(
        harness.admin, event.id, "qual", participant_id=pa.id, selected_games=["g1"]
    )
    await harness.participants.set_stage_selection(
        harness.admin, event.id, "qual", participant_id=pb.id, selected_games=["g1"]
    )

    provider = MockScoreProvider(
        "mock",
        candidates=(
            candidate(pa.id, game_id="g2", task_id="t1", external_record_id="wrong-game"),
            candidate(pa.id, game_id="g1", task_id="t1", external_record_id="ok-1", raw_payload=payload(score=90)),
            candidate(pa.id, game_id="g1", task_id="t1", external_record_id="over-quota-2", raw_payload=payload(score=95)),
        ),
    )
    register_score_provider(provider)
    sync = make_sync(harness)

    # Act: preview_sync (dry-run)
    summary = await sync.preview_sync(harness.admin, event.id, "qual", game_ids=["g1"])

    # Assert 1: SyncContext preserves both tracks' chart_refs with track_id
    ctx_tasks = provider.contexts[0].tasks
    assert {(t.track_id, t.task_id, t.chart_ref.song_id) for t in ctx_tasks} == {
        ("track_a", "t1", "101"),
        ("track_b", "t1", "202"),
    }

    # Assert 2: wrong-game rejected; first valid candidate would_apply; second exceeds dry-run batch quota
    outcomes = {d.external_record_id: d.outcome for d in summary.games[0].decisions}
    assert outcomes == {
        "wrong-game": "skipped_rejected",
        "ok-1": "would_apply",
        "over-quota-2": "skipped_rejected",
    }

