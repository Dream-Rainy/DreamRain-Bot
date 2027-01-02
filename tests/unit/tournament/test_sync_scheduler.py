from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from src.plugins.tournament.domain import RuleValidationError, SyncPolicySpec
from src.plugins.tournament.providers.registry import clear_score_providers


def _sync_module():
    import nonebot

    nonebot.require("nonebot_plugin_orm")
    from src.plugins.tournament.service import sync_service

    return sync_service


def _utc_dt(year: int, month: int, day: int, hour: int, minute: int) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


def test_cron_matches_supports_wildcards_steps_ranges_and_lists(app):
    # Arrange
    moment = _utc_dt(2026, 1, 5, 9, 30)
    cron_matches = _sync_module().cron_matches

    # Act / Assert
    assert cron_matches("* * * * *", moment) is True
    assert cron_matches("*/15 * * * *", moment) is True
    assert cron_matches("10-40 * * * *", moment) is True
    assert cron_matches("5,30,45 * * * *", moment) is True
    assert cron_matches("*/15 * * * *", moment.replace(minute=7)) is False
    assert cron_matches("45-50 * * * *", moment) is False


def test_cron_matches_checks_hour_and_weekday_fields(app):
    # Arrange
    monday = _utc_dt(2026, 1, 5, 9, 0)
    cron_matches = _sync_module().cron_matches

    # Act / Assert
    assert cron_matches("0 9 * * 1", monday) is True
    assert cron_matches("0 10 * * 1", monday) is False
    assert cron_matches("0 9 * * 2", monday) is False


def test_parse_cron_field_rejects_malformed_expressions(app):
    # Arrange / Act / Assert
    sync_service = _sync_module()
    with pytest.raises(RuleValidationError):
        sync_service.parse_cron_field("61", 0, 59)
    with pytest.raises(RuleValidationError):
        sync_service.parse_cron_field("*/0", 0, 59)
    with pytest.raises(RuleValidationError):
        sync_service.parse_cron_field("a-b", 0, 59)
    with pytest.raises(RuleValidationError):
        sync_service.cron_matches("* * *", _utc_dt(2026, 1, 5, 9, 0))


def test_is_policy_due_interval_respects_elapsed_time(app):
    # Arrange
    is_policy_due = _sync_module().is_policy_due
    policy = SyncPolicySpec(
        provider_id="mock",
        auto_sync_enabled=True,
        schedule_kind="interval",
        interval_minutes=5,
    )
    now = _utc_dt(2026, 1, 5, 9, 0)

    # Act / Assert
    assert is_policy_due(policy, now=now, last_run_at=None) is True
    assert is_policy_due(
        policy, now=now, last_run_at=now - timedelta(minutes=4)
    ) is False
    assert is_policy_due(
        policy, now=now, last_run_at=now - timedelta(minutes=5)
    ) is True


def test_is_policy_due_cron_uses_event_timezone_and_dedupes_same_minute(app):
    # Arrange
    is_policy_due = _sync_module().is_policy_due
    policy = SyncPolicySpec(
        provider_id="mock",
        auto_sync_enabled=True,
        schedule_kind="cron",
        cron_expr="0 9 * * *",
    )
    nine_local = _utc_dt(2026, 1, 5, 1, 0)
    nine_utc = _utc_dt(2026, 1, 5, 9, 0)

    # Act / Assert
    assert is_policy_due(policy, now=nine_local, last_run_at=None) is True
    assert is_policy_due(
        policy,
        now=nine_local,
        last_run_at=nine_local.replace(second=23),
    ) is False
    assert is_policy_due(
        policy,
        now=nine_local,
        last_run_at=nine_local - timedelta(days=1),
    ) is True
    assert is_policy_due(policy, now=nine_utc, last_run_at=None) is False


def test_scheduler_start_stop_cancels_cleanly_without_providers(app):
    # Arrange
    clear_score_providers()
    SyncScheduler = _sync_module().SyncScheduler

    class _StubSyncService:
        async def apply_sync(self, *args, **kwargs):
            raise AssertionError("no provider should not trigger a sync")

    def _no_database():
        raise AssertionError("empty provider registry must not touch the database")

    scheduler = SyncScheduler(
        session_factory=_no_database,
        sync_service=_StubSyncService(),
        poll_interval_seconds=3600,
    )

    async def scenario() -> None:
        scheduler.start()
        assert scheduler.is_running is True
        await asyncio.sleep(0.02)
        await scheduler.stop()
        assert scheduler.is_running is False
        await scheduler.stop()
        scheduler.start()
        await scheduler.stop()
        assert scheduler.is_running is False

    # Act / Assert
    asyncio.run(scenario())
