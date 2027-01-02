"""External score sync orchestration, dry-run/apply execution and scheduler."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from nonebot.log import logger
from nonebot_plugin_orm import get_session
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from ..domain import (
    DuplicateSubmissionError,
    InvalidStateError,
    RecordLockedError,
    RuleSpec,
    RuleValidationError,
    StageSpec,
    SyncPolicySpec,
    TournamentError,
)
from ..providers.contracts import (
    IncomingScoreCandidate,
    ScoreSyncProvider,
    SyncCandidateDecision,
    SyncContext,
    SyncGameResult,
    SyncParticipantTarget,
    SyncRunSummary,
    SyncTaskTarget,
)
from ..providers.registry import get_score_provider, list_score_providers
from ..storage.repository import TournamentRepository
from .permissions import ActorContext, PermissionService, TournamentPerm
from .scoring_service import ScoringService

SessionFactory = Callable[[], AsyncSession]
ProviderGetter = Callable[[str], ScoreSyncProvider | None]

SYSTEM_SYNC_ACTOR = ActorContext(user_id="system:sync_scheduler")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _parse_rule(raw: object) -> RuleSpec:
    if isinstance(raw, RuleSpec):
        return raw
    try:
        return RuleSpec.model_validate(raw)
    except ValidationError as exc:
        raise RuleValidationError(f"规则校验失败: {exc}") from exc


# ── cron matching ────────────────────────────────────────────


def parse_cron_field(field: str, minimum: int, maximum: int) -> set[int]:
    field = field.strip()
    if not field:
        raise RuleValidationError("cron 字段不能为空")

    values: set[int] = set()
    for raw_part in field.split(","):
        part = raw_part.strip()
        if not part:
            raise RuleValidationError(f"cron 字段包含空项: {field}")

        step = 1
        base = part
        if "/" in part:
            base, step_text = part.split("/", 1)
            if not step_text.isdigit() or int(step_text) <= 0:
                raise RuleValidationError(f"cron 步长非法: {part}")
            step = int(step_text)

        if base == "*":
            start, end = minimum, maximum
        elif "-" in base:
            start_text, end_text = base.split("-", 1)
            if not start_text.isdigit() or not end_text.isdigit():
                raise RuleValidationError(f"cron 范围非法: {part}")
            start, end = int(start_text), int(end_text)
        else:
            if not base.isdigit():
                raise RuleValidationError(f"cron 数值非法: {part}")
            start = int(base)
            end = maximum if step > 1 else start

        if start < minimum or end > maximum or start > end:
            raise RuleValidationError(
                f"cron 数值超出范围 [{minimum}, {maximum}]: {part}"
            )
        values.update(range(start, end + 1, step))

    return values


def cron_matches(expr: str, dt: datetime) -> bool:
    parts = expr.split()
    if len(parts) != 5:
        raise RuleValidationError("cron 表达式必须包含 5 个字段")

    minutes = parse_cron_field(parts[0], 0, 59)
    hours = parse_cron_field(parts[1], 0, 23)
    days = parse_cron_field(parts[2], 1, 31)
    months = parse_cron_field(parts[3], 1, 12)
    weekdays = {
        0 if value == 7 else value
        for value in parse_cron_field(parts[4], 0, 7)
    }

    day_matches = dt.day in days
    weekday_matches = (dt.weekday() + 1) % 7 in weekdays
    if parts[2] != "*" and parts[4] != "*":
        date_matches = day_matches or weekday_matches
    else:
        date_matches = day_matches and weekday_matches

    return (
        dt.minute in minutes
        and dt.hour in hours
        and dt.month in months
        and date_matches
    )


def is_policy_due(
    policy: SyncPolicySpec,
    *,
    now: datetime,
    last_run_at: datetime | None,
    tz_name: str = "Asia/Shanghai",
) -> bool:
    if policy.schedule_kind == "interval":
        if policy.interval_minutes is None:
            return False
        if last_run_at is None:
            return True
        return _aware(now) - _aware(last_run_at) >= timedelta(
            minutes=policy.interval_minutes
        )

    if policy.schedule_kind == "cron":
        if not policy.cron_expr:
            return False
        timezone_info = ZoneInfo(tz_name)
        local_now = _aware(now).astimezone(timezone_info)
        if not cron_matches(policy.cron_expr, local_now):
            return False
        if last_run_at is None:
            return True
        local_last = _aware(last_run_at).astimezone(timezone_info)
        return local_last.replace(
            second=0, microsecond=0
        ) != local_now.replace(second=0, microsecond=0)

    return False


# ── sync service ─────────────────────────────────────────────


@dataclass(frozen=True)
class _ParticipantSnapshot:
    participant_id: int
    platform: str
    user_id: str | None
    external_code: str | None
    display_name: str
    track_id: str
    selected_games: tuple[str, ...]


@dataclass(frozen=True)
class _LoadedStage:
    tournament_id: int
    tournament_slug: str
    rule: RuleSpec
    stage: StageSpec
    participants: tuple[_ParticipantSnapshot, ...]


def _now_or_default(now: datetime | None) -> datetime:
    return _aware(now) if now is not None else _utcnow()


class SyncService:
    def __init__(
        self,
        session_factory: SessionFactory = get_session,
        permission_service: PermissionService | None = None,
        scoring_service: ScoringService | None = None,
        provider_getter: ProviderGetter = get_score_provider,
    ) -> None:
        self._session_factory = session_factory
        self._permissions = permission_service or PermissionService()
        self._scoring = scoring_service or ScoringService(
            session_factory, self._permissions
        )
        self._provider_getter = provider_getter
        self.last_sync_summaries: dict[
            tuple[int, str, str | None], SyncRunSummary
        ] = {}

    def get_last_sync_summary(
        self,
        tournament_id: int,
        stage_id: str,
        game_id: str | None = None,
    ) -> SyncRunSummary | None:
        return self.last_sync_summaries.get((tournament_id, stage_id, game_id))

    async def preview_sync(
        self,
        actor: ActorContext,
        tournament_id: int,
        stage_id: str,
        *,
        game_ids: list[str] | None = None,
        now: datetime | None = None,
    ) -> SyncRunSummary:
        current = _now_or_default(now)
        loaded = await self._load_stage(
            actor, tournament_id, stage_id, check_permission=True
        )
        games = [
            await self._run_game(
                actor,
                loaded,
                game_id,
                loaded.stage.sync_policies[game_id],
                dry_run=True,
                skip_permission_check=False,
                now=current,
            )
            for game_id in self._selected_game_ids(loaded.stage, game_ids)
        ]
        summary = SyncRunSummary(
            tournament_id=tournament_id,
            stage_id=stage_id,
            dry_run=True,
            started_at=current,
            finished_at=current,
            games=tuple(games),
        )
        self._remember(summary)
        return summary

    async def apply_sync(
        self,
        actor: ActorContext,
        tournament_id: int,
        stage_id: str,
        *,
        game_ids: list[str] | None = None,
        now: datetime | None = None,
        skip_permission_check: bool = False,
    ) -> SyncRunSummary:
        current = _now_or_default(now)
        loaded = await self._load_stage(
            actor,
            tournament_id,
            stage_id,
            check_permission=not skip_permission_check,
        )
        games = [
            await self._run_game(
                actor,
                loaded,
                game_id,
                loaded.stage.sync_policies[game_id],
                dry_run=False,
                skip_permission_check=skip_permission_check,
                now=current,
            )
            for game_id in self._selected_game_ids(loaded.stage, game_ids)
        ]
        summary = SyncRunSummary(
            tournament_id=tournament_id,
            stage_id=stage_id,
            dry_run=False,
            started_at=current,
            finished_at=current,
            games=tuple(games),
        )
        self._remember(summary)
        return summary

    def _remember(self, summary: SyncRunSummary) -> None:
        stage_key = (summary.tournament_id, summary.stage_id, None)
        self.last_sync_summaries[stage_key] = summary
        for result in summary.games:
            game_key = (summary.tournament_id, summary.stage_id, result.game_id)
            self.last_sync_summaries[game_key] = replace(
                summary, games=(result,)
            )

    def _selected_game_ids(
        self, stage: StageSpec, game_ids: list[str] | None
    ) -> list[str]:
        if game_ids is None:
            return list(stage.sync_policies)
        requested = set(game_ids)
        return [
            game_id
            for game_id in stage.sync_policies
            if game_id in requested
        ]

    async def _load_stage(
        self,
        actor: ActorContext,
        tournament_id: int,
        stage_id: str,
        *,
        check_permission: bool,
    ) -> _LoadedStage:
        async with self._session_factory() as session:
            if check_permission:
                await self._permissions.require_tournament_perm(
                    session,
                    actor,
                    tournament_id,
                    TournamentPerm.SYNC_SCORE,
                )
            repo = TournamentRepository(session)
            event = await repo.get_event(tournament_id)
            if event is None:
                raise InvalidStateError(f"赛事不存在: {tournament_id}")
            rule = _parse_rule(event.rule_spec)
            try:
                stage = rule.get_stage(stage_id)
            except KeyError as exc:
                raise InvalidStateError(f"阶段不存在: {stage_id}") from exc

            entries = await repo.list_stage_entries(
                tournament_id, stage_id=stage_id
            )
            participants = {
                participant.id: participant
                for participant in await repo.list_participants(tournament_id)
            }
            snapshots = []
            for entry in entries:
                participant = participants.get(entry.participant_id)
                if participant is None or participant.status != "active":
                    continue
                if len(entry.selected_games or []) < stage.game_selection.min_games:
                    continue
                snapshots.append(
                    _ParticipantSnapshot(
                        participant_id=participant.id,
                        platform=participant.platform,
                        user_id=participant.user_id,
                        external_code=participant.external_code,
                        display_name=participant.display_name,
                        track_id=entry.track_id,
                        selected_games=tuple(entry.selected_games or []),
                    )
                )
            return _LoadedStage(
                tournament_id=event.id,
                tournament_slug=event.slug,
                rule=rule,
                stage=stage,
                participants=tuple(snapshots),
            )

    def _build_context(
        self, loaded: _LoadedStage, game_id: str, now: datetime
    ) -> SyncContext:
        game = loaded.rule.get_game(game_id)
        participants = tuple(
            SyncParticipantTarget(
                participant_id=participant.participant_id,
                platform=participant.platform,
                user_id=participant.user_id,
                external_code=participant.external_code,
                display_name=participant.display_name,
                track_id=participant.track_id,
            )
            for participant in loaded.participants
            if game_id in participant.selected_games
        )
        tasks: dict[tuple[str, str], SyncTaskTarget] = {}
        for track_id in sorted({participant.track_id for participant in participants}):
            for task in loaded.stage.track_pools.get(track_id, {}).get(
                game_id, []
            ):
                tasks.setdefault(
                    (track_id, task.task_id),
                    SyncTaskTarget(
                        game_id=game_id,
                        task_id=task.task_id,
                        title=task.title,
                        chart_ref=task.chart_ref,
                        track_id=track_id,
                    ),
                )
        return SyncContext(
            tournament_id=loaded.tournament_id,
            tournament_slug=loaded.tournament_slug,
            stage_id=loaded.stage.stage_id,
            game_id=game_id,
            provider_game_code=game.provider_game_code,
            start_time=loaded.stage.start_time,
            end_time=loaded.stage.end_time,
            participants=participants,
            tasks=tuple(tasks.values()),
            now=now,
        )

    async def _run_game(
        self,
        actor: ActorContext,
        loaded: _LoadedStage,
        game_id: str,
        policy: SyncPolicySpec,
        *,
        dry_run: bool,
        skip_permission_check: bool,
        now: datetime,
    ) -> SyncGameResult:
        provider_id = policy.provider_id
        if not provider_id:
            return SyncGameResult(
                game_id=game_id,
                provider_id=None,
                status="skipped",
                error="未绑定外置拉分插件",
            )

        provider = self._provider_getter(provider_id)
        if provider is None:
            return SyncGameResult(
                game_id=game_id,
                provider_id=provider_id,
                status="provider_missing",
                error=f"拉分插件未注册: {provider_id}",
            )

        try:
            context = self._build_context(loaded, game_id, now)
        except KeyError as exc:
            return SyncGameResult(
                game_id=game_id,
                provider_id=provider_id,
                status="skipped",
                error=str(exc),
            )

        try:
            candidates = await provider.fetch_candidates(context)
        except Exception as exc:
            logger.warning(
                "tournament sync provider %s failed: %s", provider_id, exc
            )
            return SyncGameResult(
                game_id=game_id,
                provider_id=provider_id,
                status="provider_error",
                error=str(exc) or type(exc).__name__,
            )

        decisions = []
        seen: set[tuple[int, str, str, str]] = set()
        dry_quota_delta: dict[tuple[Any, ...], int] = {}
        dry_scores: dict[tuple[int, str, str], Any] = {}
        for candidate in candidates:
            if candidate.game_id != game_id:
                decisions.append(
                    SyncCandidateDecision(
                        participant_id=candidate.participant_id,
                        game_id=candidate.game_id,
                        task_id=candidate.task_id,
                        external_record_id=candidate.external_record_id,
                        outcome="skipped_rejected",
                        reason=(
                            f"candidate.game_id ({candidate.game_id}) "
                            f"与当前同步游戏 {game_id} 不匹配"
                        ),
                    )
                )
                continue
            key = (
                candidate.participant_id,
                candidate.game_id,
                candidate.task_id,
                candidate.external_record_id,
            )
            if key in seen:
                decisions.append(self._duplicate_decision(candidate))
                continue
            seen.add(key)
            if await self._has_external_record_log(loaded, candidate):
                decisions.append(self._duplicate_decision(candidate))
                continue
            decisions.append(
                await self._process_candidate(
                    actor,
                    loaded,
                    provider,
                    candidate,
                    dry_run=dry_run,
                    skip_permission_check=skip_permission_check,
                    now=now,
                    dry_quota_delta=dry_quota_delta if dry_run else None,
                    dry_scores=dry_scores if dry_run else None,
                )
            )

        applied_count = sum(
            1 for decision in decisions if decision.outcome == "applied"
        )
        skipped_count = sum(
            1
            for decision in decisions
            if decision.outcome.startswith("skipped")
            or decision.outcome == "error"
        )
        return SyncGameResult(
            game_id=game_id,
            provider_id=provider_id,
            status="ok",
            fetched_count=len(candidates),
            applied_count=applied_count,
            skipped_count=skipped_count,
            decisions=tuple(decisions),
        )

    def _duplicate_decision(
        self, candidate: IncomingScoreCandidate
    ) -> SyncCandidateDecision:
        return SyncCandidateDecision(
            participant_id=candidate.participant_id,
            game_id=candidate.game_id,
            task_id=candidate.task_id,
            external_record_id=candidate.external_record_id,
            outcome="skipped_duplicate",
            reason="external_record_id 已处理",
        )

    async def _has_external_record_log(
        self, loaded: _LoadedStage, candidate: IncomingScoreCandidate
    ) -> bool:
        async with self._session_factory() as session:
            return await TournamentRepository(session).has_external_record_log(
                loaded.tournament_id,
                loaded.stage.stage_id,
                candidate.participant_id,
                candidate.game_id,
                candidate.task_id,
                candidate.external_record_id,
            )

    def _quota_scope_key(
        self, loaded: _LoadedStage, candidate: IncomingScoreCandidate
    ) -> tuple[Any, ...]:
        scope = loaded.stage.submission_policy.quota_scope
        if scope == "participant_total":
            return (candidate.participant_id,)
        if scope == "per_game":
            return (candidate.participant_id, candidate.game_id)
        return (candidate.participant_id, candidate.game_id, candidate.task_id)

    async def _process_candidate(
        self,
        actor: ActorContext,
        loaded: _LoadedStage,
        provider: ScoreSyncProvider,
        candidate: IncomingScoreCandidate,
        *,
        dry_run: bool,
        skip_permission_check: bool,
        now: datetime,
        dry_quota_delta: dict[tuple[Any, ...], int] | None = None,
        dry_scores: dict[tuple[int, str, str], Any] | None = None,
    ) -> SyncCandidateDecision:
        base = {
            "participant_id": candidate.participant_id,
            "game_id": candidate.game_id,
            "task_id": candidate.task_id,
            "external_record_id": candidate.external_record_id,
        }
        if dry_run:
            quota_key = self._quota_scope_key(loaded, candidate)
            score_key = (
                candidate.participant_id,
                candidate.game_id,
                candidate.task_id,
            )
            preview = await self._scoring.preview_score(
                actor,
                loaded.tournament_id,
                loaded.stage.stage_id,
                candidate.participant_id,
                candidate.game_id,
                candidate.task_id,
                candidate.raw_payload,
                now=now,
                required_perm=TournamentPerm.SYNC_SCORE,
                skip_permission_check=skip_permission_check,
                extra_used_quota=(
                    dry_quota_delta.get(quota_key, 0)
                    if dry_quota_delta is not None
                    else 0
                ),
                simulated_existing_score=(
                    dry_scores.get(score_key) if dry_scores is not None else None
                ),
            )
            if preview.allowed:
                if dry_quota_delta is not None and preview.counts_toward_quota:
                    dry_quota_delta[quota_key] = (
                        dry_quota_delta.get(quota_key, 0) + 1
                    )
                if dry_scores is not None and preview.computed is not None:
                    dry_scores[score_key] = preview.computed
                return SyncCandidateDecision(
                    **base,
                    outcome="would_apply",
                    total_points=(
                        preview.computed.total_points
                        if preview.computed is not None
                        else None
                    ),
                    delta_points=preview.delta_points,
                )
            if preview.rejection_code == RecordLockedError.code:
                outcome = "skipped_locked"
            else:
                outcome = "skipped_rejected"
            return SyncCandidateDecision(
                **base,
                outcome=outcome,
                reason=preview.rejection_reason or preview.rejection_code,
            )

        try:
            result = await self._scoring.submit_score(
                actor,
                loaded.tournament_id,
                loaded.stage.stage_id,
                candidate.participant_id,
                candidate.game_id,
                candidate.task_id,
                candidate.raw_payload,
                source=f"provider:{provider.provider_id}",
                external_record_id=candidate.external_record_id,
                achieved_at=candidate.achieved_at,
                now=now,
                skip_permission_check=skip_permission_check,
                required_perm=TournamentPerm.SYNC_SCORE,
            )
        except DuplicateSubmissionError:
            return self._duplicate_decision(candidate)
        except RecordLockedError as exc:
            return SyncCandidateDecision(
                **base, outcome="skipped_locked", reason=exc.message
            )
        except TournamentError as exc:
            return SyncCandidateDecision(
                **base,
                outcome="skipped_rejected",
                reason=f"{exc.code}: {exc.message}",
            )
        except Exception as exc:
            logger.exception(
                "tournament sync candidate failed for %s", candidate.external_record_id
            )
            return SyncCandidateDecision(
                **base,
                outcome="error",
                reason=f"{type(exc).__name__}: {exc}",
            )

        return SyncCandidateDecision(
            **base,
            outcome="applied",
            total_points=result.total_points,
            delta_points=result.delta_points,
        )


# ── scheduler ────────────────────────────────────────────────


class SyncScheduler:
    def __init__(
        self,
        session_factory: SessionFactory = get_session,
        sync_service: SyncService | None = None,
        poll_interval_seconds: float = 60.0,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._session_factory = session_factory
        self._sync_service = sync_service or SyncService(session_factory)
        self._poll_interval_seconds = float(poll_interval_seconds)
        self._clock = clock
        self._task: asyncio.Task[None] | None = None
        self._last_run_at: dict[tuple[int, str, str], datetime] = {}

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        if self.is_running:
            return
        self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is None:
            return
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    async def _run_loop(self) -> None:
        while True:
            try:
                await self.run_due_once(now=self._clock())
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("tournament sync scheduler iteration failed")
            await asyncio.sleep(self._poll_interval_seconds)

    async def run_due_once(
        self, now: datetime | None = None
    ) -> list[SyncRunSummary]:
        if not list_score_providers():
            return []

        current = _now_or_default(now)
        plans: list[tuple[int, str, str]] = []
        async with self._session_factory() as session:
            events = [
                event
                for event in await TournamentRepository(session).list_events()
                if event.status == "active"
            ]
            for event in events:
                try:
                    rule = _parse_rule(event.rule_spec)
                except TournamentError as exc:
                    logger.warning(
                        "tournament sync skipped invalid rule for %s: %s",
                        event.id,
                        exc,
                    )
                    continue
                timezone_name = event.timezone or "Asia/Shanghai"
                for stage in rule.stages:
                    if stage.status != "active":
                        continue
                    if (
                        stage.start_time is not None
                        and current < _aware(stage.start_time)
                    ):
                        continue
                    if (
                        stage.end_time is not None
                        and current > _aware(stage.end_time)
                    ):
                        continue
                    for game_id, policy in stage.sync_policies.items():
                        if not policy.auto_sync_enabled or not policy.provider_id:
                            continue
                        if get_score_provider(policy.provider_id) is None:
                            continue
                        key = (event.id, stage.stage_id, game_id)
                        try:
                            due = is_policy_due(
                                policy,
                                now=current,
                                last_run_at=self._last_run_at.get(key),
                                tz_name=timezone_name,
                            )
                        except (TournamentError, ZoneInfoNotFoundError, ValueError) as exc:
                            logger.warning(
                                "tournament sync skipped invalid schedule for %s/%s/%s: %s",
                                event.id,
                                stage.stage_id,
                                game_id,
                                exc,
                            )
                            continue
                        if not due:
                            continue
                        plans.append(key)

        summaries: list[SyncRunSummary] = []
        for tournament_id, stage_id, game_id in plans:
            key = (tournament_id, stage_id, game_id)
            try:
                summary = await self._sync_service.apply_sync(
                    SYSTEM_SYNC_ACTOR,
                    tournament_id,
                    stage_id,
                    game_ids=[game_id],
                    now=current,
                    skip_permission_check=True,
                )
            except Exception:
                logger.exception(
                    "tournament scheduled sync failed for %s/%s/%s",
                    tournament_id,
                    stage_id,
                    game_id,
                )
                self._last_run_at[key] = current
                continue
            self._last_run_at[key] = current
            summaries.append(summary)
        return summaries
