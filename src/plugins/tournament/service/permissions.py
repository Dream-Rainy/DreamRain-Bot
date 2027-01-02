"""Two-layer tournament permission checks."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy.ext.asyncio import AsyncSession

from src.plugins.permission_admin.core import (
    PermissionManager,
    get_permission_manager,
)
from src.plugins.tournament.domain import InvalidStateError, PermissionDeniedError

from ..storage.models import TournamentEvent
from ..storage.repository import TournamentRepository

TOURNAMENT_ADMIN_CAPABILITY = "tournament.admin"
TOURNAMENT_PLUGIN_ID = "tournament"


class TournamentPerm(StrEnum):
    MANAGE_EVENT = "manage_event"
    MANAGE_PARTICIPANTS = "manage_participants"
    SUBMIT_SCORE = "submit_score"
    OVERRIDE_SCORE = "override_score"
    SYNC_SCORE = "sync_score"


ALL_TOURNAMENT_PERMS = frozenset(TournamentPerm)

ROLE_PRESETS: dict[str, frozenset[TournamentPerm]] = {
    "owner": ALL_TOURNAMENT_PERMS,
    "co_admin": frozenset(
        {
            TournamentPerm.MANAGE_PARTICIPANTS,
            TournamentPerm.SUBMIT_SCORE,
            TournamentPerm.OVERRIDE_SCORE,
            TournamentPerm.SYNC_SCORE,
        }
    ),
    "referee": frozenset(
        {
            TournamentPerm.MANAGE_PARTICIPANTS,
            TournamentPerm.SUBMIT_SCORE,
        }
    ),
    "scorer": frozenset({TournamentPerm.SUBMIT_SCORE}),
    "custom": frozenset(),
}


@dataclass(frozen=True)
class ActorContext:
    user_id: str
    platform: str = "qq"
    is_superuser: bool = False
    group_id: str | None = None
    subjects: tuple[str, ...] = ()
    group_subject: str | None = None
    aliases: tuple[str, ...] = ()
    member_group_ids: tuple[str, ...] = ()
    group_aliases: tuple[str, ...] = ()

    @property
    def identity_ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys((self.user_id, *self.aliases, *self.subjects)))

    @property
    def is_group_context(self) -> bool:
        return (
            self.group_id is not None
            or self.group_subject is not None
            or bool(self.group_aliases)
        )

    @property
    def current_group_ids(self) -> frozenset[str]:
        return frozenset(
            gid
            for gid in (self.group_id, self.group_subject, *self.group_aliases)
            if gid is not None
        )

    def matches_user(self, value: str | None) -> bool:
        return value is not None and value in self.identity_ids


def permissions_for_preset(preset: str) -> frozenset[TournamentPerm]:
    try:
        return ROLE_PRESETS[preset]
    except KeyError as exc:
        raise InvalidStateError(f"未知角色预设: {preset}") from exc


def _int_or_none(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


class PermissionService:
    def __init__(
        self,
        permission_manager_getter: Callable[[], PermissionManager] = get_permission_manager,
    ) -> None:
        self._permission_manager_getter = permission_manager_getter

    @property
    def manager(self) -> PermissionManager:
        return self._permission_manager_getter()

    async def _context_allowed(self, actor: ActorContext) -> bool:
        if not self.manager.is_context_allowed(
            TOURNAMENT_PLUGIN_ID,
            _int_or_none(actor.user_id),
            _int_or_none(actor.group_id),
            check_blacklist=True,
        ):
            return False
        if actor.subjects or actor.group_subject:
            from src.plugins.permission_admin import store
            from src.plugins.platform_adapter import identity

            async with identity.get_session() as db, db.begin():
                if not await store.is_allowed(
                    db,
                    TOURNAMENT_PLUGIN_ID,
                    user=actor.subjects or None,
                    group=actor.group_subject,
                ):
                    return False
        return True

    async def is_context_allowed(self, actor: ActorContext) -> bool:
        return await self._context_allowed(actor)

    async def can_create_tournament(self, actor: ActorContext) -> bool:
        if not await self._context_allowed(actor):
            return False
        if actor.is_superuser:
            return True
        if self.manager.has_capability(
            _int_or_none(actor.user_id),
            TOURNAMENT_ADMIN_CAPABILITY,
            is_superuser=False,
        ):
            return True
        if actor.subjects:
            from src.plugins.permission_admin import store
            from src.plugins.platform_adapter import identity

            async with identity.get_session() as db, db.begin():
                if await store.has_capability(
                    db, TOURNAMENT_ADMIN_CAPABILITY, actor.subjects
                ):
                    return True
        return False

    async def require_create_tournament(self, actor: ActorContext) -> None:
        if not await self.can_create_tournament(actor):
            raise PermissionDeniedError("需要赛事管理员权限才能创建赛事")

    async def get_member_permissions(
        self,
        session: AsyncSession,
        actor: ActorContext,
        tournament_id: int,
    ) -> frozenset[TournamentPerm]:
        if not await self._context_allowed(actor):
            return frozenset()
        if actor.is_superuser:
            return ALL_TOURNAMENT_PERMS
        member = await TournamentRepository(session).get_member(
            tournament_id, actor.identity_ids
        )
        if member is None:
            return frozenset()
        return frozenset(
            perm
            for perm in TournamentPerm
            if perm.value in (member.permissions or [])
        )

    async def require_tournament_perm(
        self,
        session: AsyncSession,
        actor: ActorContext,
        tournament_id: int,
        perm: TournamentPerm,
    ) -> frozenset[TournamentPerm]:
        permissions = await self.get_member_permissions(session, actor, tournament_id)
        if perm not in permissions:
            raise PermissionDeniedError(f"缺少赛事权限: {perm.value}")
        return permissions

    def can_view_tournament(
        self,
        event: TournamentEvent,
        actor: ActorContext,
        member_perms: frozenset[TournamentPerm],
        *,
        enforce_group_scope: bool = False,
    ) -> bool:
        if enforce_group_scope and actor.is_group_context:
            if event.status == "draft":
                return False
            if event.visibility_mode == "public":
                return True
            return bool(
                actor.current_group_ids.intersection(event.allowed_group_ids or ())
            )
        if member_perms or actor.is_superuser:
            return True
        if event.status == "draft":
            return False
        if event.visibility_mode == "public":
            return True
        group_ids = set(actor.current_group_ids) | {
            gid for gid in actor.member_group_ids if gid is not None
        }
        return bool(group_ids.intersection(event.allowed_group_ids or ()))
