"""Unified score preview, submission, override, void and audit pipeline."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from nonebot_plugin_orm import get_session

from ..domain import (
    ComputedTaskScore,
    DuplicateSubmissionError,
    InvalidStateError,
    PermissionDeniedError,
    QuotaCheckResult,
    RecordLockedError,
    RuleSpec,
    RuleValidationError,
    ScoreValidationError,
    StageSpec,
    TournamentError,
    check_quota_and_update_eligibility,
    compute_task_score,
)
from ..storage.models import (
    TournamentEvent,
    TournamentParticipant,
    TournamentScoreLog,
    TournamentScoreRecord,
    TournamentStageEntry,
)
from ..storage.repository import TournamentRepository
from .permissions import ActorContext, PermissionService, TournamentPerm

SessionFactory = Callable[[], AsyncSession]


@dataclass(frozen=True)
class ScorePreview:
    allowed: bool
    rejection_code: str | None
    rejection_reason: str | None
    computed: ComputedTaskScore | None
    action: str | None
    counts_toward_quota: bool
    used_quota_before: int
    remaining_quota_after: int | None
    previous_total_points: float
    delta_points: float


@dataclass(frozen=True)
class ScoreSubmissionResult:
    action: str
    record_id: int
    participant_id: int
    stage_id: str
    game_id: str
    task_id: str
    computed: ComputedTaskScore
    previous_total_points: float
    total_points: float
    delta_points: float
    counts_toward_quota: bool
    remaining_quota_after: int | None
    selection_locked: bool


@dataclass(frozen=True)
class ScoreLogView:
    id: int
    tournament_id: int
    stage_id: str
    participant_id: int
    game_id: str
    task_id: str
    action: str
    source: str
    external_record_id: str | None
    counts_toward_quota: bool
    before_payload: dict[str, Any] | None
    after_payload: dict[str, Any] | None
    computed_snapshot: dict[str, Any] | None
    reason: str
    operator_id: str
    created_at: datetime


@dataclass(frozen=True)
class _Prepared:
    event: TournamentEvent
    rule: RuleSpec
    stage: StageSpec
    participant: TournamentParticipant
    entry: TournamentStageEntry
    existing: TournamentScoreRecord | None
    computed: ComputedTaskScore
    quota: QuotaCheckResult
    used_quota: int
    previous_total_points: float
    delta_points: float


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _parse_rule(raw: Any) -> RuleSpec:
    if isinstance(raw, RuleSpec):
        return raw
    try:
        return RuleSpec.model_validate(raw)
    except ValidationError as exc:
        raise RuleValidationError(f"规则校验失败: {exc}") from exc


def _snapshot(computed: ComputedTaskScore) -> dict[str, Any]:
    return {
        "components": computed.components,
        "total_points": computed.total_points,
        "tie_metrics": computed.tie_metrics,
    }


def _computed_from_record(record: TournamentScoreRecord) -> ComputedTaskScore:
    return ComputedTaskScore(
        task_id=record.task_id,
        game_id=record.game_id,
        components=dict(record.computed_components or {}),
        total_points=record.total_points,
        tie_metrics=dict(record.tie_metrics or {}),
        raw_payload=dict(record.raw_payload or {}),
    )


class ScoringService:
    def __init__(
        self,
        session_factory: SessionFactory = get_session,
        permission_service: PermissionService | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._permissions = permission_service or PermissionService()

    async def _load_event(
        self, session: AsyncSession, tournament_id: int
    ) -> TournamentEvent:
        event = await TournamentRepository(session).get_event(tournament_id)
        if event is None:
            raise InvalidStateError(f"赛事不存在: {tournament_id}")
        return event

    def _check_time_window(self, stage: StageSpec, current: datetime) -> None:
        current = _aware(current)
        if stage.start_time is not None and current < _aware(stage.start_time):
            raise InvalidStateError("阶段尚未开始")
        if stage.end_time is not None and current > _aware(stage.end_time):
            raise InvalidStateError("阶段已结束")

    async def _used_quota(
        self,
        repo: TournamentRepository,
        event: TournamentEvent,
        stage: StageSpec,
        participant_id: int,
        game_id: str,
        task_id: str,
    ) -> int:
        policy = stage.submission_policy
        if policy.quota_scope == "participant_total":
            return await repo.count_quota_logs(
                event.id, stage.stage_id, participant_id
            )
        if policy.quota_scope == "per_game":
            return await repo.count_quota_logs(
                event.id,
                stage.stage_id,
                participant_id,
                game_id=game_id,
            )
        return await repo.count_quota_logs(
            event.id,
            stage.stage_id,
            participant_id,
            game_id=game_id,
            task_id=task_id,
        )

    async def _prepare(
        self,
        session: AsyncSession,
        actor: ActorContext,
        tournament_id: int,
        stage_id: str,
        participant_id: int,
        game_id: str,
        task_id: str,
        raw_payload: dict[str, Any],
        *,
        is_override: bool,
        current: datetime,
        required_perm: TournamentPerm | None,
        override_counts_quota: bool = False,
        lock_entry: bool = False,
        extra_used_quota: int = 0,
        simulated_existing_score: ComputedTaskScore | None = None,
    ) -> _Prepared:
        if required_perm is not None:
            await self._permissions.require_tournament_perm(
                session, actor, tournament_id, required_perm
            )
        event = await self._load_event(session, tournament_id)
        rule = _parse_rule(event.rule_spec)
        try:
            stage = rule.get_stage(stage_id)
        except KeyError as exc:
            raise InvalidStateError(f"阶段不存在: {stage_id}") from exc

        repo = TournamentRepository(session)
        participant = await repo.get_participant(participant_id)
        if participant is None or participant.tournament_id != tournament_id:
            raise InvalidStateError(f"选手不存在: {participant_id}")
        if participant.status != "active":
            raise InvalidStateError("选手当前不在参赛状态")
        entry = await repo.get_stage_entry(
            tournament_id, stage_id, participant_id, for_update=lock_entry
        )
        if entry is None:
            raise InvalidStateError("选手尚未进入该阶段")

        if not is_override:
            if event.status != "active":
                raise InvalidStateError("赛事未处于进行中")
            if stage.status != "active":
                raise InvalidStateError("阶段未开放录分")
            self._check_time_window(stage, current)

        selected_games = list(entry.selected_games or [])
        if not is_override and len(selected_games) < stage.game_selection.min_games:
            raise ScoreValidationError(
                f"当前仅选报 {len(selected_games)}/{stage.game_selection.min_games} 个游戏，"
                f"请先选满 {stage.game_selection.min_games} 个游戏后再提交成绩"
            )
        if game_id not in selected_games:
            raise ScoreValidationError("该游戏不在选手本阶段的选报中")
        try:
            task = rule.get_task(stage_id, entry.track_id, game_id, task_id)
        except KeyError as exc:
            raise ScoreValidationError(f"课题不存在: {task_id}") from exc

        existing = await repo.get_score_record(
            tournament_id, stage_id, participant_id, game_id, task_id
        )
        if existing is not None and existing.locked_by_override and not is_override:
            raise RecordLockedError("该成绩已被强改锁定，不能普通覆盖")
        existing_active = (
            simulated_existing_score is not None
            or (existing is not None and existing.status == "active")
        )
        existing_score = (
            simulated_existing_score
            if simulated_existing_score is not None
            else (_computed_from_record(existing) if existing_active and existing else None)
        )

        game = rule.get_game(game_id)
        computed = compute_task_score(raw_payload, game, task)
        used_quota = (
            await self._used_quota(
                repo, event, stage, participant_id, game_id, task_id
            )
            + extra_used_quota
        )
        if is_override:
            policy = stage.submission_policy
            counts = override_counts_quota and policy.quota_mode != "unlimited"
            remaining: int | None = None
            if policy.quota_mode != "unlimited" and policy.max_count is not None:
                remaining = policy.max_count - used_quota - int(counts)
            quota = QuotaCheckResult(
                action="override",
                counts_toward_quota=counts,
                remaining_quota_after=remaining,
            )
        else:
            quota = check_quota_and_update_eligibility(
                stage.submission_policy,
                existing_score=existing_score,
                new_score=computed,
                used_quota_count=used_quota,
                is_override=False,
            )
        previous_total = existing_score.total_points if existing_score is not None else 0.0
        return _Prepared(
            event=event,
            rule=rule,
            stage=stage,
            participant=participant,
            entry=entry,
            existing=existing,
            computed=computed,
            quota=quota,
            used_quota=used_quota,
            previous_total_points=previous_total,
            delta_points=computed.total_points - previous_total,
        )

    async def preview_score(
        self,
        actor: ActorContext,
        tournament_id: int,
        stage_id: str,
        participant_id: int,
        game_id: str,
        task_id: str,
        raw_payload: dict[str, Any],
        *,
        mode: str = "normal",
        override_counts_quota: bool = False,
        now: datetime | None = None,
        required_perm: TournamentPerm | None = None,
        skip_permission_check: bool = False,
        extra_used_quota: int = 0,
        simulated_existing_score: ComputedTaskScore | None = None,
    ) -> ScorePreview:
        if mode not in {"normal", "override"}:
            raise ScoreValidationError(f"不支持的预览模式: {mode}")
        is_override = mode == "override"
        current = now or _now()
        async with self._session_factory() as session:
            try:
                prepared = await self._prepare(
                    session,
                    actor,
                    tournament_id,
                    stage_id,
                    participant_id,
                    game_id,
                    task_id,
                    raw_payload,
                    is_override=is_override,
                    current=current,
                    required_perm=(
                        None
                        if skip_permission_check
                        else (
                            required_perm
                            if required_perm is not None
                            else (
                                TournamentPerm.OVERRIDE_SCORE
                                if is_override
                                else TournamentPerm.SUBMIT_SCORE
                            )
                        )
                    ),
                    override_counts_quota=override_counts_quota,
                    extra_used_quota=extra_used_quota,
                    simulated_existing_score=simulated_existing_score,
                )
            except PermissionDeniedError:
                raise
            except TournamentError as exc:
                return ScorePreview(
                    allowed=False,
                    rejection_code=exc.code,
                    rejection_reason=exc.message,
                    computed=None,
                    action=None,
                    counts_toward_quota=False,
                    used_quota_before=0,
                    remaining_quota_after=None,
                    previous_total_points=0.0,
                    delta_points=0.0,
                )
            used_quota = prepared.used_quota
        return ScorePreview(
            allowed=True,
            rejection_code=None,
            rejection_reason=None,
            computed=prepared.computed,
            action=prepared.quota.action,
            counts_toward_quota=prepared.quota.counts_toward_quota,
            used_quota_before=used_quota,
            remaining_quota_after=prepared.quota.remaining_quota_after,
            previous_total_points=prepared.previous_total_points,
            delta_points=prepared.delta_points,
        )

    async def submit_score(
        self,
        actor: ActorContext,
        tournament_id: int,
        stage_id: str,
        participant_id: int,
        game_id: str,
        task_id: str,
        raw_payload: dict[str, Any],
        *,
        source: str = "manual",
        external_record_id: str | None = None,
        achieved_at: datetime | None = None,
        now: datetime | None = None,
        skip_permission_check: bool = False,
        required_perm: TournamentPerm = TournamentPerm.SUBMIT_SCORE,
    ) -> ScoreSubmissionResult:
        current = now or _now()
        async with self._session_factory() as session:
            repo = TournamentRepository(session)
            await repo.serialize_sqlite()
            prepared = await self._prepare(
                session,
                actor,
                tournament_id,
                stage_id,
                participant_id,
                game_id,
                task_id,
                raw_payload,
                is_override=False,
                current=current,
                required_perm=(
                    None if skip_permission_check else required_perm
                ),
                lock_entry=True,
            )
            if external_record_id and await repo.has_external_record_log(
                tournament_id,
                stage_id,
                participant_id,
                game_id,
                task_id,
                external_record_id,
            ):
                raise DuplicateSubmissionError("external_record_id 已处理")
            record, before_payload = await self._upsert_record(
                repo,
                prepared,
                actor,
                source=source,
                external_record_id=external_record_id,
                achieved_at=achieved_at or current,
                lock_record=False,
                current=current,
                reason="",
                action=prepared.quota.action,
            )
            if not prepared.stage.game_selection.allow_change_after_submit:
                prepared.entry.selection_locked = True
            selection_locked = prepared.entry.selection_locked
            result = ScoreSubmissionResult(
                action=prepared.quota.action,
                record_id=record.id,
                participant_id=participant_id,
                stage_id=stage_id,
                game_id=game_id,
                task_id=task_id,
                computed=prepared.computed,
                previous_total_points=prepared.previous_total_points,
                total_points=prepared.computed.total_points,
                delta_points=prepared.delta_points,
                counts_toward_quota=prepared.quota.counts_toward_quota,
                remaining_quota_after=prepared.quota.remaining_quota_after,
                selection_locked=selection_locked,
            )
            await session.commit()
            return result

    async def _upsert_record(
        self,
        repo: TournamentRepository,
        prepared: _Prepared,
        actor: ActorContext,
        *,
        source: str,
        external_record_id: str | None,
        achieved_at: datetime,
        lock_record: bool,
        current: datetime,
        reason: str,
        action: str,
    ) -> tuple[TournamentScoreRecord, dict[str, Any] | None]:
        existing = prepared.existing
        before_payload = (
            dict(existing.raw_payload or {}) if existing is not None else None
        )
        if existing is None:
            record = TournamentScoreRecord(
                tournament_id=prepared.event.id,
                stage_id=prepared.stage.stage_id,
                participant_id=prepared.participant.id,
                game_id=prepared.computed.game_id,
                task_id=prepared.computed.task_id,
                raw_payload=prepared.computed.raw_payload,
                computed_components=prepared.computed.components,
                total_points=prepared.computed.total_points,
                tie_metrics=prepared.computed.tie_metrics,
                revision=1,
                source=source,
                external_record_id=external_record_id,
                locked_by_override=lock_record,
                status="active",
                achieved_at=achieved_at,
                updated_by=actor.user_id,
                updated_at=current,
            )
            await repo.add_score_record(record)
        else:
            record = existing
            record.raw_payload = prepared.computed.raw_payload
            record.computed_components = prepared.computed.components
            record.total_points = prepared.computed.total_points
            record.tie_metrics = prepared.computed.tie_metrics
            record.revision += 1
            record.source = source
            record.external_record_id = external_record_id
            record.locked_by_override = lock_record
            record.status = "active"
            record.achieved_at = achieved_at
            record.updated_by = actor.user_id
            record.updated_at = current

        await repo.add_score_log(
            TournamentScoreLog(
                tournament_id=prepared.event.id,
                stage_id=prepared.stage.stage_id,
                participant_id=prepared.participant.id,
                game_id=prepared.computed.game_id,
                task_id=prepared.computed.task_id,
                action=action,
                source=source,
                external_record_id=external_record_id,
                counts_toward_quota=prepared.quota.counts_toward_quota,
                before_payload=before_payload,
                after_payload=dict(prepared.computed.raw_payload),
                computed_snapshot=_snapshot(prepared.computed),
                reason=reason,
                operator_id=actor.user_id,
                created_at=current,
            )
        )
        return record, before_payload

    async def override_score(
        self,
        actor: ActorContext,
        tournament_id: int,
        stage_id: str,
        participant_id: int,
        game_id: str,
        task_id: str,
        raw_payload: dict[str, Any],
        *,
        reason: str,
        count_quota: bool = False,
        lock_record: bool = True,
        achieved_at: datetime | None = None,
    ) -> ScoreSubmissionResult:
        if not reason.strip():
            raise ScoreValidationError("强改成绩必须填写原因")
        current = _now()
        async with self._session_factory() as session:
            repo = TournamentRepository(session)
            await repo.serialize_sqlite()
            prepared = await self._prepare(
                session,
                actor,
                tournament_id,
                stage_id,
                participant_id,
                game_id,
                task_id,
                raw_payload,
                is_override=True,
                current=current,
                required_perm=TournamentPerm.OVERRIDE_SCORE,
                override_counts_quota=count_quota,
                lock_entry=True,
            )
            record, _ = await self._upsert_record(
                repo,
                prepared,
                actor,
                source="manual",
                external_record_id=None,
                achieved_at=achieved_at or current,
                lock_record=lock_record,
                current=current,
                reason=reason,
                action="override",
            )
            result = ScoreSubmissionResult(
                action="override",
                record_id=record.id,
                participant_id=participant_id,
                stage_id=stage_id,
                game_id=game_id,
                task_id=task_id,
                computed=prepared.computed,
                previous_total_points=prepared.previous_total_points,
                total_points=prepared.computed.total_points,
                delta_points=prepared.delta_points,
                counts_toward_quota=prepared.quota.counts_toward_quota,
                remaining_quota_after=prepared.quota.remaining_quota_after,
                selection_locked=prepared.entry.selection_locked,
            )
            await session.commit()
            return result

    async def void_score(
        self,
        actor: ActorContext,
        tournament_id: int,
        stage_id: str,
        participant_id: int,
        game_id: str,
        task_id: str,
        *,
        reason: str,
        lock_record: bool = True,
    ) -> None:
        if not reason.strip():
            raise ScoreValidationError("作废成绩必须填写原因")
        current = _now()
        async with self._session_factory() as session:
            repo = TournamentRepository(session)
            await repo.serialize_sqlite()
            await self._load_event(session, tournament_id)
            await self._permissions.require_tournament_perm(
                session, actor, tournament_id, TournamentPerm.OVERRIDE_SCORE
            )
            await repo.get_stage_entry(
                tournament_id, stage_id, participant_id, for_update=True
            )
            record = await repo.get_score_record(
                tournament_id, stage_id, participant_id, game_id, task_id
            )
            if record is None:
                raise InvalidStateError("成绩记录不存在")
            before_payload = dict(record.raw_payload or {})
            computed_snapshot = {
                "components": dict(record.computed_components or {}),
                "total_points": record.total_points,
                "tie_metrics": dict(record.tie_metrics or {}),
            }
            record.status = "voided"
            record.locked_by_override = lock_record
            record.revision += 1
            record.updated_by = actor.user_id
            record.updated_at = current
            await repo.add_score_log(
                TournamentScoreLog(
                    tournament_id=tournament_id,
                    stage_id=stage_id,
                    participant_id=participant_id,
                    game_id=game_id,
                    task_id=task_id,
                    action="void",
                    source=record.source,
                    external_record_id=None,
                    counts_toward_quota=False,
                    before_payload=before_payload,
                    after_payload=None,
                    computed_snapshot=computed_snapshot,
                    reason=reason,
                    operator_id=actor.user_id,
                    created_at=current,
                )
            )
            await session.commit()

    async def list_score_logs(
        self,
        actor: ActorContext,
        tournament_id: int,
        *,
        stage_id: str | None = None,
        participant_id: int | None = None,
        game_id: str | None = None,
        task_id: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> list[ScoreLogView]:
        async with self._session_factory() as session:
            if not await self._permissions.is_context_allowed(actor):
                raise PermissionDeniedError("无权查看该赛事")
            event = await self._load_event(session, tournament_id)
            member_perms = await self._permissions.get_member_permissions(
                session, actor, tournament_id
            )
            if not self._permissions.can_view_tournament(
                event, actor, member_perms
            ):
                raise PermissionDeniedError("无权查看该赛事")
            logs = await TournamentRepository(session).list_score_logs(
                tournament_id,
                stage_id=stage_id,
                participant_id=participant_id,
                game_id=game_id,
                task_id=task_id,
                offset=offset,
                limit=limit,
            )
            return [
                ScoreLogView(
                    id=log.id,
                    tournament_id=log.tournament_id,
                    stage_id=log.stage_id,
                    participant_id=log.participant_id,
                    game_id=log.game_id,
                    task_id=log.task_id,
                    action=log.action,
                    source=log.source,
                    external_record_id=log.external_record_id,
                    counts_toward_quota=log.counts_toward_quota,
                    before_payload=log.before_payload,
                    after_payload=log.after_payload,
                    computed_snapshot=log.computed_snapshot,
                    reason=log.reason,
                    operator_id=log.operator_id,
                    created_at=log.created_at,
                )
                for log in logs
            ]
