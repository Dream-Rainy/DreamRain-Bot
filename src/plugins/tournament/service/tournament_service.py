"""Tournament event, rule, member and leaderboard lifecycle."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone as dt_timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from nonebot_plugin_orm import get_session

from ..domain import (
    ComputedTaskScore,
    InvalidStateError,
    LeaderboardRow,
    ParticipantInfo,
    PermissionDeniedError,
    RuleSpec,
    RuleValidationError,
    RuleVersionConflictError,
    ScoreRecordInput,
    StageEntryInfo,
    TeamInfo,
    TournamentError,
    compute_leaderboard,
    compute_task_score,
)
from ..storage.models import (
    TournamentEvent,
    TournamentMember,
    TournamentScoreLog,
)
from ..storage.repository import TournamentRepository
from .permissions import (
    ALL_TOURNAMENT_PERMS,
    ActorContext,
    PermissionService,
    TournamentPerm,
    permissions_for_preset,
)

SessionFactory = Callable[[], AsyncSession]

_VALID_STATUS = {"draft", "registration", "active", "frozen", "archived"}
_VALID_VISIBILITY = {"public", "groups"}


@dataclass(frozen=True)
class RecalculateResult:
    stage_id: str
    updated_count: int
    unchanged_count: int
    skipped_count: int


def _parse_rule(raw: Any) -> RuleSpec:
    if isinstance(raw, RuleSpec):
        return raw
    try:
        return RuleSpec.model_validate(raw)
    except ValidationError as exc:
        raise RuleValidationError(f"规则校验失败: {exc}") from exc


def _validate_timezone(tz_name: str) -> str:
    cleaned = tz_name.strip()
    if not cleaned:
        raise RuleValidationError("时区不能为空")
    try:
        ZoneInfo(cleaned)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise RuleValidationError(f"不支持的 IANA 时区: {tz_name}") from exc
    return cleaned


def _validate_rule(raw: Any) -> RuleSpec:
    try:
        return RuleSpec.model_validate(raw)
    except ValidationError as exc:
        raise RuleValidationError(f"规则校验失败: {exc}") from exc


def _parse_permissions(values: list[str] | None) -> frozenset[TournamentPerm]:
    try:
        return frozenset(TournamentPerm(value) for value in values or [])
    except ValueError as exc:
        raise InvalidStateError(f"未知赛事权限点: {exc}") from exc


class TournamentService:
    def __init__(
        self,
        session_factory: SessionFactory = get_session,
        permission_service: PermissionService | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._permissions = permission_service or PermissionService()

    async def _load_event(
        self,
        session: AsyncSession,
        tournament_id: int,
        *,
        for_update: bool = False,
    ) -> TournamentEvent:
        event = await TournamentRepository(session).get_event(
            tournament_id, for_update=for_update
        )
        if event is None:
            raise InvalidStateError(f"赛事不存在: {tournament_id}")
        return event

    async def create_tournament(
        self,
        actor: ActorContext,
        *,
        slug: str,
        name: str,
        rule_spec: RuleSpec | dict[str, Any],
        description: str = "",
        visibility_mode: str = "public",
        allowed_group_ids: list[str] | None = None,
        timezone: str = "Asia/Shanghai",
    ) -> TournamentEvent:
        await self._permissions.require_create_tournament(actor)
        slug = slug.strip()
        name = name.strip()
        if not slug:
            raise RuleValidationError("赛事短码不能为空")
        if not name:
            raise RuleValidationError("赛事名称不能为空")
        if visibility_mode not in _VALID_VISIBILITY:
            raise RuleValidationError(f"不支持的可见性模式: {visibility_mode}")
        timezone = _validate_timezone(timezone)
        rule = _validate_rule(rule_spec)

        async with self._session_factory() as session:
            repo = TournamentRepository(session)
            if await repo.get_event_by_slug(slug) is not None:
                raise InvalidStateError(f"赛事短码已存在: {slug}")
            event = TournamentEvent(
                slug=slug,
                name=name,
                description=description,
                status="draft",
                visibility_mode=visibility_mode,
                allowed_group_ids=[str(group_id) for group_id in allowed_group_ids or []],
                timezone=timezone,
                rule_spec=rule.model_dump(mode="json"),
                rule_version=1,
                created_by=actor.user_id,
            )
            try:
                await repo.add_event(event)
                await repo.add_member(
                    TournamentMember(
                        tournament_id=event.id,
                        user_id=actor.user_id,
                        role_preset="owner",
                        permissions=sorted(perm.value for perm in ALL_TOURNAMENT_PERMS),
                        granted_by=actor.user_id,
                    )
                )
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                raise InvalidStateError(f"赛事短码已存在: {slug}") from exc
            await session.refresh(event)
            return event

    async def get_tournament(
        self,
        actor: ActorContext,
        *,
        tournament_id: int | None = None,
        slug: str | None = None,
    ) -> TournamentEvent:
        if (tournament_id is None) == (slug is None):
            raise InvalidStateError("必须且只能指定 tournament_id 或 slug")

        async with self._session_factory() as session:
            if not await self._permissions.is_context_allowed(actor):
                raise PermissionDeniedError("无权查看该赛事")
            repo = TournamentRepository(session)
            event = (
                await repo.get_event(tournament_id)
                if tournament_id is not None
                else await repo.get_event_by_slug(slug or "")
            )
            if event is None:
                raise InvalidStateError("赛事不存在")
            member_perms = await self._permissions.get_member_permissions(
                session, actor, event.id
            )
            if not self._permissions.can_view_tournament(event, actor, member_perms):
                raise PermissionDeniedError("无权查看该赛事")
            return event

    async def list_visible_tournaments(
        self,
        actor: ActorContext,
        *,
        enforce_group_scope: bool = False,
    ) -> list[TournamentEvent]:
        if not await self._permissions.is_context_allowed(actor):
            return []
        async with self._session_factory() as session:
            repo = TournamentRepository(session)
            visible: list[TournamentEvent] = []
            for event in await repo.list_events():
                member_perms = await self._permissions.get_member_permissions(
                    session, actor, event.id
                )
                if self._permissions.can_view_tournament(
                    event,
                    actor,
                    member_perms,
                    enforce_group_scope=enforce_group_scope,
                ):
                    visible.append(event)
            return visible

    async def list_manageable_tournaments(
        self, actor: ActorContext
    ) -> list[TournamentEvent]:
        if not await self._permissions.is_context_allowed(actor):
            return []
        async with self._session_factory() as session:
            repo = TournamentRepository(session)
            if actor.is_superuser:
                return await repo.list_events()
            manageable: list[TournamentEvent] = []
            for event in await repo.list_events():
                member_perms = await self._permissions.get_member_permissions(
                    session, actor, event.id
                )
                if member_perms:
                    manageable.append(event)
            return manageable

    async def update_meta(
        self,
        actor: ActorContext,
        tournament_id: int,
        *,
        expected_version: int,
        name: str | None = None,
        description: str | None = None,
        status: str | None = None,
        visibility_mode: str | None = None,
        allowed_group_ids: list[str] | None = None,
        timezone: str | None = None,
    ) -> TournamentEvent:
        async with self._session_factory() as session:
            repo = TournamentRepository(session)
            await repo.serialize_sqlite()
            event = await self._load_event(session, tournament_id, for_update=True)
            await self._permissions.require_tournament_perm(
                session, actor, tournament_id, TournamentPerm.MANAGE_EVENT
            )
            if event.rule_version != expected_version:
                raise RuleVersionConflictError(
                    f"赛事版本冲突: 期望 {expected_version}, 当前 {event.rule_version}"
                )
            if status is not None:
                if status not in _VALID_STATUS:
                    raise InvalidStateError(f"不支持的赛事状态: {status}")
                event.status = status
            if visibility_mode is not None:
                if visibility_mode not in _VALID_VISIBILITY:
                    raise InvalidStateError(f"不支持的可见性模式: {visibility_mode}")
                event.visibility_mode = visibility_mode
            if name is not None:
                cleaned_name = name.strip()
                if not cleaned_name:
                    raise InvalidStateError("赛事名称不能为空")
                event.name = cleaned_name
            if description is not None:
                event.description = description
            if allowed_group_ids is not None:
                event.allowed_group_ids = [str(group_id) for group_id in allowed_group_ids]
            if timezone is not None:
                event.timezone = _validate_timezone(timezone)
            event.rule_version += 1
            event.updated_at = datetime.now(dt_timezone.utc)
            await session.commit()
            await session.refresh(event)
            return event

    async def update_rule(
        self,
        actor: ActorContext,
        tournament_id: int,
        *,
        expected_version: int,
        rule_spec: RuleSpec | dict[str, Any],
    ) -> TournamentEvent:
        async with self._session_factory() as session:
            repo = TournamentRepository(session)
            await repo.serialize_sqlite()
            event = await self._load_event(session, tournament_id, for_update=True)
            await self._permissions.require_tournament_perm(
                session, actor, tournament_id, TournamentPerm.MANAGE_EVENT
            )
            if event.rule_version != expected_version:
                raise RuleVersionConflictError(
                    f"赛事版本冲突: 期望 {expected_version}, 当前 {event.rule_version}"
                )
            rule = _validate_rule(rule_spec)
            event.rule_spec = rule.model_dump(mode="json")
            event.rule_version += 1
            event.updated_at = datetime.now(dt_timezone.utc)
            await session.commit()
            await session.refresh(event)
            return event

    async def upsert_member(
        self,
        actor: ActorContext,
        tournament_id: int,
        *,
        target_user_id: str,
        role_preset: str | None = None,
        permissions: list[str] | None = None,
    ) -> TournamentMember:
        if not target_user_id:
            raise InvalidStateError("目标用户 ID 不能为空")

        async with self._session_factory() as session:
            repo = TournamentRepository(session)
            await repo.serialize_sqlite()
            await self._load_event(session, tournament_id, for_update=True)
            await self._permissions.require_tournament_perm(
                session, actor, tournament_id, TournamentPerm.MANAGE_EVENT
            )
            existing = await repo.get_member(tournament_id, target_user_id)

            if permissions is not None:
                resolved = _parse_permissions(permissions)
                resolved_preset = role_preset or "custom"
            elif role_preset is not None:
                resolved = permissions_for_preset(role_preset)
                resolved_preset = role_preset
            elif existing is not None:
                resolved = frozenset(
                    perm
                    for perm in TournamentPerm
                    if perm.value in (existing.permissions or [])
                )
                resolved_preset = existing.role_preset
            else:
                resolved = frozenset()
                resolved_preset = "custom"

            if (
                existing is not None
                and TournamentPerm.MANAGE_EVENT.value in (existing.permissions or [])
                and TournamentPerm.MANAGE_EVENT not in resolved
                and not actor.is_superuser
            ):
                holders = await repo.count_members_with_permission(
                    tournament_id, TournamentPerm.MANAGE_EVENT.value
                )
                if holders <= 1:
                    raise InvalidStateError("不能撤销最后一位赛事管理者的 manage_event 权限")

            stored_permissions = sorted(perm.value for perm in resolved)
            try:
                if existing is None:
                    member = TournamentMember(
                        tournament_id=tournament_id,
                        user_id=target_user_id,
                        role_preset=resolved_preset,
                        permissions=stored_permissions,
                        granted_by=actor.user_id,
                    )
                    await repo.add_member(member)
                else:
                    member = existing
                    member.role_preset = resolved_preset
                    member.permissions = stored_permissions
                    member.granted_by = actor.user_id
                    member.updated_at = datetime.now(dt_timezone.utc)
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                raise InvalidStateError("赛事成员记录发生并发冲突，请重试") from exc
            await session.refresh(member)
            return member

    async def remove_member(
        self,
        actor: ActorContext,
        tournament_id: int,
        *,
        target_user_id: str,
    ) -> None:
        async with self._session_factory() as session:
            repo = TournamentRepository(session)
            await repo.serialize_sqlite()
            await self._load_event(session, tournament_id, for_update=True)
            await self._permissions.require_tournament_perm(
                session, actor, tournament_id, TournamentPerm.MANAGE_EVENT
            )
            member = await repo.get_member(tournament_id, target_user_id)
            if member is None:
                raise InvalidStateError("赛事成员不存在")
            if (
                TournamentPerm.MANAGE_EVENT.value in (member.permissions or [])
                and not actor.is_superuser
            ):
                holders = await repo.count_members_with_permission(
                    tournament_id, TournamentPerm.MANAGE_EVENT.value
                )
                if holders <= 1:
                    raise InvalidStateError("不能移除最后一位赛事管理者")
            await repo.delete_member(member)
            await session.commit()

    async def recalculate_stage(
        self,
        actor: ActorContext,
        tournament_id: int,
        stage_id: str,
    ) -> RecalculateResult:
        now = datetime.now(dt_timezone.utc)
        async with self._session_factory() as session:
            event = await self._load_event(session, tournament_id)
            await self._permissions.require_tournament_perm(
                session, actor, tournament_id, TournamentPerm.MANAGE_EVENT
            )
            rule = _parse_rule(event.rule_spec)
            try:
                stage = rule.get_stage(stage_id)
            except KeyError as exc:
                raise InvalidStateError(f"阶段不存在: {stage_id}") from exc
            repo = TournamentRepository(session)
            entries = await repo.list_stage_entries(tournament_id, stage_id=stage_id)
            entry_by_participant = {entry.participant_id: entry for entry in entries}
            records = await repo.list_score_records(
                tournament_id, stage_id=stage_id, status="active"
            )

            updated = 0
            unchanged = 0
            skipped = 0
            for record in records:
                entry = entry_by_participant.get(record.participant_id)
                track_ids: list[str] = []
                if entry is not None:
                    track_ids.append(entry.track_id)
                track_ids.extend(
                    track_id
                    for track_id in stage.track_pools
                    if track_id not in track_ids
                )
                task = None
                for track_id in track_ids:
                    try:
                        task = rule.get_task(
                            stage_id, track_id, record.game_id, record.task_id
                        )
                        break
                    except KeyError:
                        continue
                if task is None:
                    skipped += 1
                    continue
                try:
                    game = rule.get_game(record.game_id)
                    computed = compute_task_score(record.raw_payload, game, task)
                except TournamentError:
                    skipped += 1
                    continue

                if (
                    record.computed_components == computed.components
                    and record.total_points == computed.total_points
                    and (record.tie_metrics or {}) == computed.tie_metrics
                ):
                    unchanged += 1
                    continue

                before = {
                    "computed_components": record.computed_components,
                    "total_points": record.total_points,
                    "tie_metrics": record.tie_metrics,
                }
                after = {
                    "computed_components": computed.components,
                    "total_points": computed.total_points,
                    "tie_metrics": computed.tie_metrics,
                }
                record.computed_components = computed.components
                record.total_points = computed.total_points
                record.tie_metrics = computed.tie_metrics
                record.revision += 1
                record.updated_by = actor.user_id
                record.updated_at = now
                await repo.add_score_log(
                    TournamentScoreLog(
                        tournament_id=tournament_id,
                        stage_id=stage_id,
                        participant_id=record.participant_id,
                        game_id=record.game_id,
                        task_id=record.task_id,
                        action="recalculate",
                        source=record.source,
                        external_record_id=None,
                        counts_toward_quota=False,
                        before_payload=before,
                        after_payload=after,
                        computed_snapshot=after,
                        reason="按最新规则重算",
                        operator_id=actor.user_id,
                        created_at=now,
                    )
                )
                updated += 1

            await session.commit()
            return RecalculateResult(
                stage_id=stage_id,
                updated_count=updated,
                unchanged_count=unchanged,
                skipped_count=skipped,
            )

    async def get_leaderboard(
        self,
        actor: ActorContext,
        tournament_id: int,
        leaderboard_id: str,
    ) -> list[LeaderboardRow]:
        async with self._session_factory() as session:
            if not await self._permissions.is_context_allowed(actor):
                raise PermissionDeniedError("无权查看该赛事")
            event = await self._load_event(session, tournament_id)
            member_perms = await self._permissions.get_member_permissions(
                session, actor, tournament_id
            )
            if not self._permissions.can_view_tournament(event, actor, member_perms):
                raise PermissionDeniedError("无权查看该赛事")
            rule = _parse_rule(event.rule_spec)
            try:
                rule.get_leaderboard(leaderboard_id)
            except KeyError as exc:
                raise InvalidStateError(f"榜单不存在: {leaderboard_id}") from exc

            repo = TournamentRepository(session)
            participant_rows = [
                participant
                for participant in await repo.list_participants(tournament_id)
                if participant.status == "active"
            ]
            team_rows = await repo.list_teams(tournament_id)
            entries = await repo.list_stage_entries(tournament_id)
            records = await repo.list_score_records(tournament_id)

            participants = [
                ParticipantInfo(
                    participant_id=str(participant.id),
                    display_name=participant.display_name,
                    team_id=str(participant.team_id)
                    if participant.team_id is not None
                    else None,
                )
                for participant in participant_rows
            ]
            members_by_team: dict[int, list[str]] = {}
            for participant in participant_rows:
                if participant.team_id is not None:
                    members_by_team.setdefault(participant.team_id, []).append(
                        str(participant.id)
                    )
            teams = [
                TeamInfo(
                    team_id=str(team.id),
                    name=team.name,
                    member_ids=tuple(members_by_team.get(team.id, [])),
                )
                for team in team_rows
            ]
            participant_team = {
                participant.id: participant.team_id for participant in participant_rows
            }
            stage_min_games = {
                stage.stage_id: stage.game_selection.min_games
                for stage in rule.stages
            }
            stage_entries = [
                StageEntryInfo(
                    participant_id=str(entry.participant_id),
                    stage_id=entry.stage_id,
                    selected_game_ids=tuple(entry.selected_games or []),
                    team_id=str(participant_team[entry.participant_id])
                    if participant_team.get(entry.participant_id) is not None
                    else None,
                    track_id=entry.track_id,
                    locked=entry.selection_locked,
                )
                for entry in entries
                if len(entry.selected_games or []) >= stage_min_games.get(entry.stage_id, 1)
            ]
            score_inputs = [
                ScoreRecordInput(
                    participant_id=str(record.participant_id),
                    stage_id=record.stage_id,
                    game_id=record.game_id,
                    task_id=record.task_id,
                    task_score=ComputedTaskScore(
                        task_id=record.task_id,
                        game_id=record.game_id,
                        components=dict(record.computed_components or {}),
                        total_points=record.total_points,
                        tie_metrics=dict(record.tie_metrics or {}),
                        raw_payload=dict(record.raw_payload or {}),
                    ),
                    raw_payload=dict(record.raw_payload or {}),
                    achieved_at=record.achieved_at,
                    track_id=None,
                    is_voided=record.status == "voided",
                    record_id=str(record.id),
                )
                for record in records
            ]

            return compute_leaderboard(
                rule,
                leaderboard_id,
                participants,
                teams,
                stage_entries,
                score_inputs,
            )
