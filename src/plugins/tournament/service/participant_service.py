"""Participant registration, identity binding, teams and stage selections."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from nonebot_plugin_orm import get_session

from ..domain import (
    InvalidStateError,
    ParticipantError,
    PermissionDeniedError,
    RecordLockedError,
    RuleSpec,
    RuleValidationError,
)
from ..storage.models import (
    TournamentEvent,
    TournamentParticipant,
    TournamentStageEntry,
    TournamentTeam,
)
from ..storage.repository import TournamentRepository
from .permissions import ActorContext, PermissionService, TournamentPerm

SessionFactory = Callable[[], AsyncSession]
_UNSET = object()
_PARTICIPANT_STATUS = {"active", "inactive", "withdrawn", "disqualified"}


@dataclass(frozen=True)
class StageSelection:
    participant_id: int
    stage_id: str
    track_id: str
    selected_games: tuple[str, ...]
    selection_locked: bool


@dataclass(frozen=True)
class ParticipantSummary:
    participant_id: int
    display_name: str
    platform: str
    user_id: str | None
    external_code: str | None
    team_id: int | None
    default_track_id: str
    status: str
    stage_id: str | None = None
    selected_games: tuple[str, ...] = ()
    selection_locked: bool | None = None


@dataclass(frozen=True)
class ScoreDetail:
    game_id: str
    task_id: str
    raw_payload: dict[str, Any]
    computed_components: dict[str, float]
    total_points: float
    status: str
    locked_by_override: bool
    revision: int
    achieved_at: datetime


@dataclass(frozen=True)
class ParticipantStageDetail:
    participant_id: int
    display_name: str
    stage_id: str
    track_id: str
    selected_games: tuple[str, ...]
    selection_locked: bool
    advancement_status: str
    scores: tuple[ScoreDetail, ...]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_rule(raw: Any) -> RuleSpec:
    if isinstance(raw, RuleSpec):
        return raw
    try:
        return RuleSpec.model_validate(raw)
    except ValidationError as exc:
        raise RuleValidationError(f"规则校验失败: {exc}") from exc


class ParticipantService:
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

    async def _require_view(
        self, session: AsyncSession, actor: ActorContext, event: TournamentEvent
    ) -> frozenset[TournamentPerm]:
        if not await self._permissions.is_context_allowed(actor):
            raise PermissionDeniedError("无权查看该赛事")
        member_perms = await self._permissions.get_member_permissions(
            session, actor, event.id
        )
        if not self._permissions.can_view_tournament(event, actor, member_perms):
            raise PermissionDeniedError("无权查看该赛事")
        return member_perms

    @staticmethod
    def _require_team_mode(rule: RuleSpec) -> None:
        if rule.participation.mode == "individual":
            raise ParticipantError("当前赛事为个人赛，不启用队伍")

    @staticmethod
    def _validate_track(rule: RuleSpec, track_id: str) -> None:
        try:
            rule.get_track(track_id)
        except KeyError as exc:
            raise ParticipantError(f"赛道不存在: {track_id}") from exc

    @staticmethod
    def _resolve_track_id(rule: RuleSpec, raw_track: str | None) -> str:
        if raw_track is None:
            return rule.tracks[0].track_id
        candidate = raw_track.strip()
        if not candidate:
            return rule.tracks[0].track_id
        for track in rule.tracks:
            if track.track_id == candidate:
                return track.track_id
        for track in rule.tracks:
            if track.name == candidate:
                return track.track_id
        lowered = candidate.lower()
        for track in rule.tracks:
            if track.track_id.lower() == lowered:
                return track.track_id
        for track in rule.tracks:
            if track.name.lower() == lowered:
                return track.track_id
        raise ParticipantError(f"赛道不存在: {raw_track}")

    @staticmethod
    def _filter_games_for_track(
        rule: RuleSpec,
        stage: Any,
        track_id: str,
        selected_games: list[str] | None,
    ) -> list[str]:
        if not selected_games:
            return []
        track = rule.get_track(track_id)
        pool = stage.track_pools.get(track_id, {})
        allowed = (
            set(track.allowed_game_ids)
            if track.allowed_game_ids is not None
            else None
        )
        return [
            game_id
            for game_id in selected_games
            if game_id in pool and (allowed is None or game_id in allowed)
        ]

    async def _ensure_stage_entry(
        self,
        repo: TournamentRepository,
        event: TournamentEvent,
        rule: RuleSpec,
        participant: TournamentParticipant,
        stage_id: str,
        track_id: str | None = None,
        *,
        for_update: bool = False,
    ) -> TournamentStageEntry:
        try:
            rule.get_stage(stage_id)
        except KeyError as exc:
            raise InvalidStateError(f"阶段不存在: {stage_id}") from exc
        existing = await repo.get_stage_entry(
            event.id, stage_id, participant.id, for_update=for_update
        )
        if existing is not None:
            return existing

        if track_id is not None:
            self._validate_track(rule, track_id)
            resolved_track = track_id
        elif any(track.track_id == participant.default_track_id for track in rule.tracks):
            resolved_track = participant.default_track_id
        else:
            resolved_track = rule.tracks[0].track_id
        entry = TournamentStageEntry(
            tournament_id=event.id,
            stage_id=stage_id,
            participant_id=participant.id,
            track_id=resolved_track,
            selected_games=[],
            selection_locked=False,
            advancement_status="active",
        )
        try:
            async with repo.session.begin_nested():
                return await repo.add_stage_entry(entry)
        except IntegrityError:
            found = await repo.get_stage_entry(
                event.id, stage_id, participant.id, for_update=for_update
            )
            if found is not None:
                return found
            raise

    async def _create_participant(
        self,
        repo: TournamentRepository,
        event: TournamentEvent,
        rule: RuleSpec,
        *,
        display_name: str,
        user_id: str | None,
        platform: str,
        external_code: str | None,
        track_id: str | None,
        team_id: int | None,
        created_by: str,
    ) -> TournamentParticipant:
        if not display_name.strip():
            raise ParticipantError("选手昵称不能为空")
        resolved_track = self._resolve_track_id(rule, track_id)
        if team_id is not None:
            self._require_team_mode(rule)
            team = await repo.get_team(team_id, for_update=True)
            if team is None or team.tournament_id != event.id:
                raise ParticipantError("队伍不存在")
            count = await self._team_member_count(repo, event.id, team_id)
            if count >= rule.participation.team_max_size:
                raise ParticipantError("队伍人数已满")
        if user_id is not None:
            duplicate = await repo.get_participant_by_identity(
                event.id, platform, user_id
            )
            if duplicate is not None:
                raise ParticipantError("该平台账号已绑定其他选手")
        if external_code is not None:
            code_owner = await repo.get_participant_by_external_code(
                event.id, external_code
            )
            if code_owner is not None:
                raise ParticipantError("该外部编号已被使用")

        participant = TournamentParticipant(
            tournament_id=event.id,
            platform=platform,
            user_id=user_id,
            external_code=external_code,
            display_name=display_name,
            team_id=team_id,
            default_track_id=resolved_track,
            status="active",
            created_by=created_by,
        )
        await repo.add_participant(participant)
        for stage in rule.stages:
            await self._ensure_stage_entry(
                repo, event, rule, participant, stage.stage_id, resolved_track
            )
        return participant

    async def register_participant(
        self,
        actor: ActorContext,
        tournament_id: int,
        *,
        display_name: str,
        user_id: str | None = None,
        platform: str = "qq",
        external_code: str | None = None,
        track_id: str | None = None,
        team_id: int | None = None,
    ) -> TournamentParticipant:
        async with self._session_factory() as session:
            repo = TournamentRepository(session)
            if team_id is not None:
                await repo.serialize_sqlite()
            event = await self._load_event(session, tournament_id)
            await self._permissions.require_tournament_perm(
                session, actor, tournament_id, TournamentPerm.MANAGE_PARTICIPANTS
            )
            if event.status == "archived":
                raise InvalidStateError("赛事已归档，不能新增选手")
            rule = _parse_rule(event.rule_spec)
            try:
                participant = await self._create_participant(
                    repo,
                    event,
                    rule,
                    display_name=display_name,
                    user_id=user_id,
                    platform=platform,
                    external_code=external_code,
                    track_id=track_id,
                    team_id=team_id,
                    created_by=actor.user_id,
                )
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                raise ParticipantError("该平台账号或外部编号已被占用") from exc
            await session.refresh(participant)
            return participant

    async def self_register(
        self,
        actor: ActorContext,
        tournament_id: int,
        *,
        display_name: str,
        track_id: str | None = None,
    ) -> TournamentParticipant:
        async with self._session_factory() as session:
            event = await self._load_event(session, tournament_id)
            await self._require_view(session, actor, event)
            if event.status not in {"registration", "active"}:
                raise InvalidStateError("当前赛事未开放报名")
            rule = _parse_rule(event.rule_spec)
            if not rule.participation.self_register:
                raise InvalidStateError("当前赛事不允许自主报名")
            repo = TournamentRepository(session)
            existing = await repo.get_participant_by_identity(
                event.id, actor.platform, actor.identity_ids
            )
            if existing is not None:
                if existing.status == "active":
                    raise ParticipantError("你已报名该赛事")
                if existing.status != "withdrawn":
                    raise ParticipantError(
                        f"当前报名状态（{existing.status}）无法重新报名"
                    )
                if track_id is not None:
                    resolved_track = self._resolve_track_id(rule, track_id)
                elif any(
                    track.track_id == existing.default_track_id
                    for track in rule.tracks
                ):
                    resolved_track = existing.default_track_id
                else:
                    resolved_track = rule.tracks[0].track_id
                if display_name.strip():
                    existing.display_name = display_name.strip()
                existing.default_track_id = resolved_track
                existing.status = "active"
                existing.updated_at = _now()
                for stage in rule.stages:
                    entry = await self._ensure_stage_entry(
                        repo, event, rule, existing, stage.stage_id, resolved_track
                    )
                    if (
                        not entry.selection_locked
                        or stage.game_selection.allow_change_after_submit
                    ):
                        entry.track_id = resolved_track
                        entry.selected_games = self._filter_games_for_track(
                            rule, stage, resolved_track, list(entry.selected_games or [])
                        )
                        entry.updated_at = _now()
                await session.commit()
                await session.refresh(existing)
                return existing

            participant = await self._create_participant(
                repo,
                event,
                rule,
                display_name=display_name,
                user_id=actor.user_id,
                platform=actor.platform,
                external_code=None,
                track_id=track_id,
                team_id=None,
                created_by=actor.user_id,
            )
            await session.commit()
            await session.refresh(participant)
            return participant

    async def self_withdraw(
        self,
        actor: ActorContext,
        tournament_id: int,
    ) -> TournamentParticipant:
        async with self._session_factory() as session:
            event = await self._load_event(session, tournament_id)
            await self._require_view(session, actor, event)
            if event.status not in {"registration", "active"}:
                raise InvalidStateError("当前赛事状态不支持自行退赛")
            repo = TournamentRepository(session)
            participant = await self._load_self_participant(repo, event, actor)
            if participant.status == "withdrawn":
                raise ParticipantError("你已退出该赛事")
            if participant.status != "active":
                raise ParticipantError(
                    f"当前状态（{participant.status}）无法自行退赛"
                )
            if participant.team_id is not None:
                team = await repo.get_team(participant.team_id)
                if team is not None and actor.matches_user(team.captain_user_id):
                    team.captain_user_id = None
                    team.updated_at = _now()
                participant.team_id = None
            participant.status = "withdrawn"
            participant.updated_at = _now()
            await session.commit()
            await session.refresh(participant)
            return participant

    async def self_switch_track(
        self,
        actor: ActorContext,
        tournament_id: int,
        track_id: str,
        *,
        stage_id: str | None = None,
    ) -> TournamentParticipant:
        async with self._session_factory() as session:
            repo = TournamentRepository(session)
            await repo.serialize_sqlite()
            event = await self._load_event(session, tournament_id)
            await self._require_view(session, actor, event)
            if event.status not in {"registration", "active"}:
                raise InvalidStateError("当前赛事未开放切换赛道")
            rule = _parse_rule(event.rule_spec)
            participant = await self._load_self_participant(repo, event, actor)
            if participant.status != "active":
                raise ParticipantError("当前未处于有效参赛状态，无法切换赛道")
            resolved_track = self._resolve_track_id(rule, track_id)
            if stage_id is not None:
                try:
                    target_stage = rule.get_stage(stage_id)
                except KeyError as exc:
                    raise InvalidStateError(f"阶段不存在: {stage_id}") from exc
                if target_stage.status == "frozen":
                    raise InvalidStateError("该阶段已冻结，无法切换赛道")
                target_stages = [target_stage]
            else:
                target_stages = [
                    stage for stage in rule.stages if stage.status != "frozen"
                ]
                if not target_stages:
                    raise InvalidStateError("当前所有阶段均已冻结，无法切换赛道")

            entries: list[tuple[Any, TournamentStageEntry]] = []
            for stage in target_stages:
                entry = await self._ensure_stage_entry(
                    repo,
                    event,
                    rule,
                    participant,
                    stage.stage_id,
                    resolved_track,
                    for_update=True,
                )
                if (
                    entry.selection_locked
                    and not stage.game_selection.allow_change_after_submit
                ):
                    raise RecordLockedError(
                        f"阶段 {stage.name} 选报已锁定，无法自行切换赛道"
                    )
                entries.append((stage, entry))

            for stage, entry in entries:
                entry.track_id = resolved_track
                entry.selected_games = self._filter_games_for_track(
                    rule, stage, resolved_track, list(entry.selected_games or [])
                )
                entry.updated_at = _now()
            participant.default_track_id = resolved_track
            participant.updated_at = _now()
            await session.commit()
            await session.refresh(participant)
            return participant

    async def bind_participant_identity(
        self,
        actor: ActorContext,
        tournament_id: int,
        participant_id: int,
        *,
        user_id: str | None,
        platform: str = "qq",
    ) -> TournamentParticipant:
        async with self._session_factory() as session:
            await self._load_event(session, tournament_id)
            await self._permissions.require_tournament_perm(
                session, actor, tournament_id, TournamentPerm.MANAGE_PARTICIPANTS
            )
            repo = TournamentRepository(session)
            participant = await repo.get_participant(participant_id)
            if participant is None or participant.tournament_id != tournament_id:
                raise ParticipantError("选手不存在")
            if user_id is not None:
                duplicate = await repo.get_participant_by_identity(
                    tournament_id, platform, user_id
                )
                if duplicate is not None and duplicate.id != participant.id:
                    raise ParticipantError("该平台账号已绑定其他选手")
                participant.platform = platform
            participant.user_id = user_id
            participant.updated_at = _now()
            try:
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                raise ParticipantError("该平台账号已绑定其他选手") from exc
            await session.refresh(participant)
            return participant

    async def update_participant(
        self,
        actor: ActorContext,
        tournament_id: int,
        participant_id: int,
        *,
        display_name: str | None = None,
        track_id: str | None = None,
        team_id: int | None | object = _UNSET,
        status: str | None = None,
        external_code: str | None | object = _UNSET,
    ) -> TournamentParticipant:
        async with self._session_factory() as session:
            repo = TournamentRepository(session)
            if team_id is not _UNSET and team_id is not None:
                await repo.serialize_sqlite()
            event = await self._load_event(session, tournament_id)
            await self._permissions.require_tournament_perm(
                session, actor, tournament_id, TournamentPerm.MANAGE_PARTICIPANTS
            )
            rule = _parse_rule(event.rule_spec)
            participant = await repo.get_participant(participant_id)
            if participant is None or participant.tournament_id != tournament_id:
                raise ParticipantError("选手不存在")

            if display_name is not None:
                if not display_name.strip():
                    raise ParticipantError("选手昵称不能为空")
                participant.display_name = display_name
            if track_id is not None:
                self._validate_track(rule, track_id)
                participant.default_track_id = track_id
            if team_id is not _UNSET:
                if team_id is None:
                    participant.team_id = None
                else:
                    self._require_team_mode(rule)
                    team = await repo.get_team(int(team_id), for_update=True)
                    if team is None or team.tournament_id != tournament_id:
                        raise ParticipantError("队伍不存在")
                    count = await self._team_member_count(
                        repo,
                        tournament_id,
                        int(team_id),
                        exclude_participant_id=participant.id,
                    )
                    if count >= rule.participation.team_max_size:
                        raise ParticipantError("队伍人数已满")
                    participant.team_id = int(team_id)
            if status is not None:
                if status not in _PARTICIPANT_STATUS:
                    raise ParticipantError(f"不支持的选手状态: {status}")
                participant.status = status
            if external_code is not _UNSET:
                if external_code is None:
                    participant.external_code = None
                else:
                    code = str(external_code).strip()
                    if not code:
                        raise ParticipantError("外部编号不能为空")
                    owner = await repo.get_participant_by_external_code(
                        tournament_id, code
                    )
                    if owner is not None and owner.id != participant.id:
                        raise ParticipantError("该外部编号已被使用")
                    participant.external_code = code
            participant.updated_at = _now()
            await session.commit()
            await session.refresh(participant)
            return participant

    async def _load_self_participant(
        self,
        repo: TournamentRepository,
        event: TournamentEvent,
        actor: ActorContext,
    ) -> TournamentParticipant:
        participant = await repo.get_participant_by_identity(
            event.id, actor.platform, actor.identity_ids
        )
        if participant is None:
            raise ParticipantError("尚未报名该赛事")
        return participant

    async def _team_member_count(
        self,
        repo: TournamentRepository,
        tournament_id: int,
        team_id: int,
        *,
        exclude_participant_id: int | None = None,
    ) -> int:
        participants = await repo.list_participants(tournament_id)
        return sum(
            1
            for participant in participants
            if participant.team_id == team_id
            and participant.status == "active"
            and participant.id != exclude_participant_id
        )

    async def create_team(
        self,
        actor: ActorContext,
        tournament_id: int,
        *,
        code: str,
        name: str,
        captain_user_id: str | None = None,
    ) -> TournamentTeam:
        async with self._session_factory() as session:
            event = await self._load_event(session, tournament_id)
            await self._permissions.require_tournament_perm(
                session, actor, tournament_id, TournamentPerm.MANAGE_PARTICIPANTS
            )
            rule = _parse_rule(event.rule_spec)
            self._require_team_mode(rule)
            if not code.strip() or not name.strip():
                raise ParticipantError("队伍短码和名称不能为空")
            repo = TournamentRepository(session)
            if await repo.get_team_by_code(tournament_id, code) is not None:
                raise ParticipantError(f"队伍短码已存在: {code}")
            team = TournamentTeam(
                tournament_id=tournament_id,
                code=code,
                name=name,
                captain_user_id=captain_user_id,
                meta={},
                created_by=actor.user_id,
            )
            try:
                await repo.add_team(team)
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                raise ParticipantError(f"队伍短码已存在: {code}") from exc
            await session.refresh(team)
            return team

    async def update_team(
        self,
        actor: ActorContext,
        tournament_id: int,
        team_id: int,
        *,
        code: str | None = None,
        name: str | None = None,
        captain_user_id: str | None = None,
    ) -> TournamentTeam:
        async with self._session_factory() as session:
            await self._load_event(session, tournament_id)
            await self._permissions.require_tournament_perm(
                session, actor, tournament_id, TournamentPerm.MANAGE_PARTICIPANTS
            )
            repo = TournamentRepository(session)
            team = await repo.get_team(team_id)
            if team is None or team.tournament_id != tournament_id:
                raise ParticipantError("队伍不存在")
            if code is not None and not code.strip():
                raise ParticipantError("队伍短码不能为空")
            if name is not None and not name.strip():
                raise ParticipantError("队伍名称不能为空")
            if code is not None and code != team.code:
                if await repo.get_team_by_code(tournament_id, code) is not None:
                    raise ParticipantError(f"队伍短码已存在: {code}")
                team.code = code
            if name is not None:
                team.name = name
            if captain_user_id is not None:
                team.captain_user_id = captain_user_id
            team.updated_at = _now()
            await session.commit()
            await session.refresh(team)
            return team

    async def assign_participant_team(
        self,
        actor: ActorContext,
        tournament_id: int,
        participant_id: int,
        team_id: int | None,
    ) -> TournamentParticipant:
        async with self._session_factory() as session:
            repo = TournamentRepository(session)
            if team_id is not None:
                await repo.serialize_sqlite()
            event = await self._load_event(session, tournament_id)
            await self._permissions.require_tournament_perm(
                session, actor, tournament_id, TournamentPerm.MANAGE_PARTICIPANTS
            )
            rule = _parse_rule(event.rule_spec)
            participant = await repo.get_participant(participant_id)
            if participant is None or participant.tournament_id != tournament_id:
                raise ParticipantError("选手不存在")
            if team_id is not None:
                self._require_team_mode(rule)
                team = await repo.get_team(team_id, for_update=True)
                if team is None or team.tournament_id != tournament_id:
                    raise ParticipantError("队伍不存在")
                count = await self._team_member_count(
                    repo,
                    tournament_id,
                    team_id,
                    exclude_participant_id=participant.id,
                )
                if count >= rule.participation.team_max_size:
                    raise ParticipantError("队伍人数已满")
            participant.team_id = team_id
            participant.updated_at = _now()
            await session.commit()
            await session.refresh(participant)
            return participant

    async def self_create_team(
        self,
        actor: ActorContext,
        tournament_id: int,
        *,
        code: str,
        name: str,
    ) -> TournamentTeam:
        async with self._session_factory() as session:
            event = await self._load_event(session, tournament_id)
            await self._require_view(session, actor, event)
            if event.status not in {"registration", "active"}:
                raise InvalidStateError("当前赛事未开放自行组队")
            rule = _parse_rule(event.rule_spec)
            if not rule.participation.self_team_manage:
                raise PermissionDeniedError("当前赛事不允许自行组队")
            self._require_team_mode(rule)
            repo = TournamentRepository(session)
            participant = await self._load_self_participant(repo, event, actor)
            if participant.status != "active":
                raise ParticipantError("当前未处于有效参赛状态，无法创建队伍")
            if participant.team_id is not None:
                raise ParticipantError("已加入队伍，不能重复创建")
            if not code.strip() or not name.strip():
                raise ParticipantError("队伍短码和名称不能为空")
            if await repo.get_team_by_code(tournament_id, code) is not None:
                raise ParticipantError(f"队伍短码已存在: {code}")
            team = TournamentTeam(
                tournament_id=tournament_id,
                code=code,
                name=name,
                captain_user_id=actor.user_id,
                meta={},
                created_by=actor.user_id,
            )
            try:
                await repo.add_team(team)
                participant.team_id = team.id
                participant.updated_at = _now()
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                raise ParticipantError(f"队伍短码已存在: {code}") from exc
            await session.refresh(team)
            return team

    async def self_join_team(
        self,
        actor: ActorContext,
        tournament_id: int,
        team_id: int,
    ) -> TournamentParticipant:
        async with self._session_factory() as session:
            repo = TournamentRepository(session)
            await repo.serialize_sqlite()
            event = await self._load_event(session, tournament_id)
            await self._require_view(session, actor, event)
            if event.status not in {"registration", "active"}:
                raise InvalidStateError("当前赛事未开放加入队伍")
            rule = _parse_rule(event.rule_spec)
            if not rule.participation.self_team_manage:
                raise PermissionDeniedError("当前赛事不允许自行组队")
            self._require_team_mode(rule)
            participant = await self._load_self_participant(repo, event, actor)
            if participant.status != "active":
                raise ParticipantError("当前未处于有效参赛状态，无法加入队伍")
            if participant.team_id is not None:
                raise ParticipantError("已加入队伍")
            team = await repo.get_team(team_id, for_update=True)
            if team is None or team.tournament_id != tournament_id:
                raise ParticipantError("队伍不存在")
            count = await self._team_member_count(repo, tournament_id, team_id)
            if count >= rule.participation.team_max_size:
                raise ParticipantError("队伍人数已满")
            participant.team_id = team_id
            participant.updated_at = _now()
            await session.commit()
            await session.refresh(participant)
            return participant

    async def self_leave_team(
        self,
        actor: ActorContext,
        tournament_id: int,
    ) -> TournamentParticipant:
        async with self._session_factory() as session:
            event = await self._load_event(session, tournament_id)
            await self._require_view(session, actor, event)
            if event.status not in {"registration", "active"}:
                raise InvalidStateError("当前赛事未开放退出队伍")
            rule = _parse_rule(event.rule_spec)
            if not rule.participation.self_team_manage:
                raise PermissionDeniedError("当前赛事不允许自行组队")
            self._require_team_mode(rule)
            repo = TournamentRepository(session)
            participant = await self._load_self_participant(repo, event, actor)
            if participant.status != "active":
                raise ParticipantError("当前未处于有效参赛状态，无法退出队伍")
            if participant.team_id is None:
                return participant
            team = await repo.get_team(participant.team_id)
            if team is not None and actor.matches_user(team.captain_user_id):
                team.captain_user_id = None
                team.updated_at = _now()
            participant.team_id = None
            participant.updated_at = _now()
            await session.commit()
            await session.refresh(participant)
            return participant

    @staticmethod
    def _validate_selection(
        rule: RuleSpec,
        stage: Any,
        track_id: str,
        selected_games: list[str],
        *,
        allow_partial: bool = False,
    ) -> list[str]:
        if len(set(selected_games)) != len(selected_games):
            raise ParticipantError("同一阶段不能重复选择同一游戏")
        selection = stage.game_selection
        if allow_partial:
            if len(selected_games) > selection.max_games:
                raise ParticipantError(f"本阶段最多选择 {selection.max_games} 个游戏")
        elif not selection.min_games <= len(selected_games) <= selection.max_games:
            count_text = (
                f"{selection.min_games}"
                if selection.min_games == selection.max_games
                else f"{selection.min_games}~{selection.max_games}"
            )
            raise ParticipantError(f"本阶段需选择 {count_text} 个游戏")
        try:
            track = rule.get_track(track_id)
        except KeyError as exc:
            raise ParticipantError(f"赛道不存在: {track_id}") from exc
        game_pool = stage.track_pools.get(track_id, {})
        for game_id in selected_games:
            try:
                rule.get_game(game_id)
            except KeyError as exc:
                raise ParticipantError(f"游戏不存在: {game_id}") from exc
            if (
                track.allowed_game_ids is not None
                and game_id not in track.allowed_game_ids
            ):
                raise ParticipantError(f"赛道 {track_id} 不允许选择游戏 {game_id}")
            if game_id not in game_pool:
                raise ParticipantError(f"赛道 {track_id} 在本阶段没有游戏 {game_id}")
        return list(dict.fromkeys(selected_games))

    async def set_stage_selection(
        self,
        actor: ActorContext,
        tournament_id: int,
        stage_id: str,
        *,
        participant_id: int | None = None,
        track_id: str | None = None,
        selected_games: list[str],
        force_unlock: bool = False,
        lock: bool | None = None,
        allow_partial: bool = False,
    ) -> StageSelection:
        async with self._session_factory() as session:
            if not await self._permissions.is_context_allowed(actor):
                raise PermissionDeniedError("无权操作该赛事")
            repo = TournamentRepository(session)
            await repo.serialize_sqlite()
            event = await self._load_event(session, tournament_id)
            rule = _parse_rule(event.rule_spec)
            try:
                stage = rule.get_stage(stage_id)
            except KeyError as exc:
                raise InvalidStateError(f"阶段不存在: {stage_id}") from exc
            member_perms = await self._permissions.get_member_permissions(
                session, actor, tournament_id
            )
            is_staff = TournamentPerm.MANAGE_PARTICIPANTS in member_perms
            if not is_staff:
                if not self._permissions.can_view_tournament(event, actor, member_perms):
                    raise PermissionDeniedError("无权查看该赛事")
                if event.status not in {"registration", "active"}:
                    raise InvalidStateError("当前赛事未开放选报游戏")
                if stage.status == "frozen":
                    raise InvalidStateError("该阶段已冻结，无法修改选报")
            if participant_id is None:
                participant = await self._load_self_participant(repo, event, actor)
            else:
                participant = await repo.get_participant(participant_id)
                if participant is None or participant.tournament_id != tournament_id:
                    raise ParticipantError("选手不存在")
            if not is_staff and (
                participant.platform != actor.platform
                or not actor.matches_user(participant.user_id)
            ):
                raise PermissionDeniedError("只能修改自己的选报")
            if not is_staff and participant.status != "active":
                raise ParticipantError("当前未处于有效参赛状态，无法选报游戏")
            if (force_unlock or lock is not None) and not is_staff:
                raise PermissionDeniedError("只有赛事工作人员可以修改选报锁定状态")

            entry = await self._ensure_stage_entry(
                repo, event, rule, participant, stage_id, track_id, for_update=True
            )
            if entry.selection_locked and not stage.game_selection.allow_change_after_submit:
                if is_staff and force_unlock:
                    entry.selection_locked = False
                else:
                    raise RecordLockedError("该阶段选报已锁定，需工作人员强制解锁")

            resolved_track = track_id or entry.track_id
            validated_games = self._validate_selection(
                rule,
                stage,
                resolved_track,
                selected_games,
                allow_partial=allow_partial,
            )
            entry.track_id = resolved_track
            entry.selected_games = validated_games
            if lock is not None:
                entry.selection_locked = lock
            entry.updated_at = _now()
            participant.default_track_id = resolved_track
            participant.updated_at = _now()
            result = StageSelection(
                participant_id=participant.id,
                stage_id=stage_id,
                track_id=resolved_track,
                selected_games=tuple(validated_games),
                selection_locked=entry.selection_locked,
            )
            await session.commit()
            return result

    async def modify_stage_selection(
        self,
        actor: ActorContext,
        tournament_id: int,
        stage_id: str,
        *,
        participant_id: int | None = None,
        add_games: list[str] | tuple[str, ...] = (),
        remove_games: list[str] | tuple[str, ...] = (),
        clear: bool = False,
        force_unlock: bool = False,
    ) -> StageSelection:
        async with self._session_factory() as session:
            if not await self._permissions.is_context_allowed(actor):
                raise PermissionDeniedError("无权操作该赛事")
            repo = TournamentRepository(session)
            await repo.serialize_sqlite()
            event = await self._load_event(session, tournament_id)
            rule = _parse_rule(event.rule_spec)
            try:
                stage = rule.get_stage(stage_id)
            except KeyError as exc:
                raise InvalidStateError(f"阶段不存在: {stage_id}") from exc
            member_perms = await self._permissions.get_member_permissions(
                session, actor, tournament_id
            )
            is_staff = TournamentPerm.MANAGE_PARTICIPANTS in member_perms
            if not is_staff:
                if not self._permissions.can_view_tournament(event, actor, member_perms):
                    raise PermissionDeniedError("无权查看该赛事")
                if event.status not in {"registration", "active"}:
                    raise InvalidStateError("当前赛事未开放选报游戏")
                if stage.status == "frozen":
                    raise InvalidStateError("该阶段已冻结，无法修改选报")
            if participant_id is None:
                participant = await self._load_self_participant(repo, event, actor)
            else:
                participant = await repo.get_participant(participant_id)
                if participant is None or participant.tournament_id != tournament_id:
                    raise ParticipantError("选手不存在")
            if not is_staff and (
                participant.platform != actor.platform
                or not actor.matches_user(participant.user_id)
            ):
                raise PermissionDeniedError("只能修改自己的选报")
            if not is_staff and participant.status != "active":
                raise ParticipantError("当前未处于有效参赛状态，无法选报游戏")
            if force_unlock and not is_staff:
                raise PermissionDeniedError("只有赛事工作人员可以强制解锁选报")

            entry = await self._ensure_stage_entry(
                repo, event, rule, participant, stage_id, for_update=True
            )
            if entry.selection_locked and not stage.game_selection.allow_change_after_submit:
                if is_staff and force_unlock:
                    entry.selection_locked = False
                else:
                    raise RecordLockedError("该阶段选报已锁定，需工作人员强制解锁")

            current = [] if clear else list(entry.selected_games or [])
            for game_id in remove_games:
                if game_id not in current:
                    raise ParticipantError(f"当前未选择该游戏: {game_id}")
                current.remove(game_id)
            for game_id in add_games:
                if game_id in current:
                    raise ParticipantError(f"已选过该游戏: {game_id}")
                current.append(game_id)

            validated_games = self._validate_selection(
                rule,
                stage,
                entry.track_id,
                current,
                allow_partial=True,
            )
            entry.selected_games = validated_games
            entry.updated_at = _now()
            participant.updated_at = _now()
            result = StageSelection(
                participant_id=participant.id,
                stage_id=stage_id,
                track_id=entry.track_id,
                selected_games=tuple(validated_games),
                selection_locked=entry.selection_locked,
            )
            await session.commit()
            return result

    async def list_participants(
        self,
        actor: ActorContext,
        tournament_id: int,
        *,
        stage_id: str | None = None,
    ) -> list[ParticipantSummary]:
        async with self._session_factory() as session:
            event = await self._load_event(session, tournament_id)
            await self._require_view(session, actor, event)
            repo = TournamentRepository(session)
            participants = await repo.list_participants(tournament_id)
            entries = {
                entry.participant_id: entry
                for entry in await repo.list_stage_entries(
                    tournament_id, stage_id=stage_id
                )
            }
            return [
                ParticipantSummary(
                    participant_id=participant.id,
                    display_name=participant.display_name,
                    platform=participant.platform,
                    user_id=participant.user_id,
                    external_code=participant.external_code,
                    team_id=participant.team_id,
                    default_track_id=participant.default_track_id,
                    status=participant.status,
                    stage_id=stage_id,
                    selected_games=tuple(
                        entries[participant.id].selected_games or []
                    )
                    if stage_id is not None and participant.id in entries
                    else (),
                    selection_locked=entries[participant.id].selection_locked
                    if stage_id is not None and participant.id in entries
                    else None,
                )
                for participant in participants
            ]

    async def get_participant_stage_detail(
        self,
        actor: ActorContext,
        tournament_id: int,
        stage_id: str,
        participant_id: int,
    ) -> ParticipantStageDetail:
        async with self._session_factory() as session:
            event = await self._load_event(session, tournament_id)
            member_perms = await self._require_view(session, actor, event)
            repo = TournamentRepository(session)
            participant = await repo.get_participant(participant_id)
            if participant is None or participant.tournament_id != tournament_id:
                raise ParticipantError("选手不存在")
            is_staff = TournamentPerm.MANAGE_PARTICIPANTS in member_perms
            if not is_staff and (
                participant.platform != actor.platform
                or not actor.matches_user(participant.user_id)
            ):
                raise PermissionDeniedError("只能查看自己的阶段详情")
            entry = await repo.get_stage_entry(tournament_id, stage_id, participant_id)
            if entry is None:
                raise ParticipantError("选手尚未进入该阶段")
            records = await repo.list_score_records(
                tournament_id,
                stage_id=stage_id,
                participant_id=participant_id,
            )
            scores = tuple(
                ScoreDetail(
                    game_id=record.game_id,
                    task_id=record.task_id,
                    raw_payload=dict(record.raw_payload or {}),
                    computed_components=dict(record.computed_components or {}),
                    total_points=record.total_points,
                    status=record.status,
                    locked_by_override=record.locked_by_override,
                    revision=record.revision,
                    achieved_at=record.achieved_at,
                )
                for record in records
            )
            return ParticipantStageDetail(
                participant_id=participant.id,
                display_name=participant.display_name,
                stage_id=stage_id,
                track_id=entry.track_id,
                selected_games=tuple(entry.selected_games or []),
                selection_locked=entry.selection_locked,
                advancement_status=entry.advancement_status,
                scores=scores,
            )
