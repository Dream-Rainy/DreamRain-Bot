"""Async data access for tournament models.

The repository never commits: callers own the transaction boundary.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import false, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from .models import (
    TournamentEvent,
    TournamentMember,
    TournamentParticipant,
    TournamentScoreLog,
    TournamentScoreRecord,
    TournamentStageEntry,
    TournamentTeam,
)


class TournamentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def _add(self, instance: Any) -> Any:
        self.session.add(instance)
        await self.session.flush()
        return instance

    # ── events ────────────────────────────────────────────────

    async def add_event(self, event: TournamentEvent) -> TournamentEvent:
        return await self._add(event)

    async def get_event(
        self, tournament_id: int, *, for_update: bool = False
    ) -> TournamentEvent | None:
        if not for_update:
            return await self.session.get(TournamentEvent, tournament_id)
        statement = (
            select(TournamentEvent)
            .where(TournamentEvent.id == tournament_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def get_event_by_slug(self, slug: str) -> TournamentEvent | None:
        return (
            await self.session.execute(
                select(TournamentEvent).where(TournamentEvent.slug == slug)
            )
        ).scalar_one_or_none()

    async def list_events(self) -> list[TournamentEvent]:
        return list(
            (
                await self.session.execute(
                    select(TournamentEvent).order_by(TournamentEvent.id)
                )
            )
            .scalars()
            .all()
        )

    # ── members ───────────────────────────────────────────────

    async def add_member(self, member: TournamentMember) -> TournamentMember:
        return await self._add(member)

    async def get_member(
        self, tournament_id: int, user_id: str | tuple[str, ...] | list[str]
    ) -> TournamentMember | None:
        if isinstance(user_id, str):
            return (
                await self.session.execute(
                    select(TournamentMember)
                    .where(
                        TournamentMember.tournament_id == tournament_id,
                        TournamentMember.user_id == user_id,
                    )
                    .order_by(TournamentMember.id)
                    .limit(1)
                )
            ).scalar_one_or_none()
        candidates = tuple(dict.fromkeys(item for item in user_id if item))
        if not candidates:
            return None
        rows = list(
            (
                await self.session.execute(
                    select(TournamentMember)
                    .where(
                        TournamentMember.tournament_id == tournament_id,
                        TournamentMember.user_id.in_(candidates),
                    )
                    .order_by(TournamentMember.id)
                )
            )
            .scalars()
            .all()
        )
        if not rows:
            return None
        rank = {candidate: idx for idx, candidate in enumerate(candidates)}
        return min(rows, key=lambda row: (rank.get(row.user_id, len(rank)), row.id))

    async def list_members(self, tournament_id: int) -> list[TournamentMember]:
        return list(
            (
                await self.session.execute(
                    select(TournamentMember)
                    .where(TournamentMember.tournament_id == tournament_id)
                    .order_by(TournamentMember.id)
                )
            )
            .scalars()
            .all()
        )

    async def delete_member(self, member: TournamentMember) -> None:
        await self.session.delete(member)
        await self.session.flush()

    async def count_members_with_permission(
        self, tournament_id: int, permission: str
    ) -> int:
        members = await self.list_members(tournament_id)
        return sum(
            1 for member in members if permission in (member.permissions or [])
        )

    # ── teams ─────────────────────────────────────────────────

    async def add_team(self, team: TournamentTeam) -> TournamentTeam:
        return await self._add(team)

    async def get_team(
        self, team_id: int, *, for_update: bool = False
    ) -> TournamentTeam | None:
        if not for_update:
            return await self.session.get(TournamentTeam, team_id)
        statement = (
            select(TournamentTeam)
            .where(TournamentTeam.id == team_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def get_team_by_code(
        self, tournament_id: int, code: str
    ) -> TournamentTeam | None:
        return (
            await self.session.execute(
                select(TournamentTeam).where(
                    TournamentTeam.tournament_id == tournament_id,
                    TournamentTeam.code == code,
                )
            )
        ).scalar_one_or_none()

    async def list_teams(self, tournament_id: int) -> list[TournamentTeam]:
        return list(
            (
                await self.session.execute(
                    select(TournamentTeam)
                    .where(TournamentTeam.tournament_id == tournament_id)
                    .order_by(TournamentTeam.id)
                )
            )
            .scalars()
            .all()
        )

    # ── participants ──────────────────────────────────────────

    async def add_participant(
        self, participant: TournamentParticipant
    ) -> TournamentParticipant:
        return await self._add(participant)

    async def get_participant(
        self, participant_id: int
    ) -> TournamentParticipant | None:
        return await self.session.get(TournamentParticipant, participant_id)

    async def list_participants(
        self, tournament_id: int
    ) -> list[TournamentParticipant]:
        return list(
            (
                await self.session.execute(
                    select(TournamentParticipant)
                    .where(TournamentParticipant.tournament_id == tournament_id)
                    .order_by(TournamentParticipant.id)
                )
            )
            .scalars()
            .all()
        )

    async def get_participant_by_identity(
        self,
        tournament_id: int,
        platform: str,
        user_id: str | tuple[str, ...] | list[str],
    ) -> TournamentParticipant | None:
        if isinstance(user_id, str):
            return (
                await self.session.execute(
                    select(TournamentParticipant)
                    .where(
                        TournamentParticipant.tournament_id == tournament_id,
                        TournamentParticipant.platform == platform,
                        TournamentParticipant.user_id == user_id,
                    )
                    .order_by(TournamentParticipant.id)
                    .limit(1)
                )
            ).scalar_one_or_none()
        candidates = tuple(dict.fromkeys(item for item in user_id if item))
        if not candidates:
            return None
        rows = list(
            (
                await self.session.execute(
                    select(TournamentParticipant)
                    .where(
                        TournamentParticipant.tournament_id == tournament_id,
                        TournamentParticipant.platform == platform,
                        TournamentParticipant.user_id.in_(candidates),
                    )
                    .order_by(TournamentParticipant.id)
                )
            )
            .scalars()
            .all()
        )
        if not rows:
            return None
        rank = {candidate: idx for idx, candidate in enumerate(candidates)}
        return min(rows, key=lambda row: (rank.get(row.user_id, len(rank)), row.id))

    async def get_participant_by_external_code(
        self, tournament_id: int, external_code: str
    ) -> TournamentParticipant | None:
        return (
            await self.session.execute(
                select(TournamentParticipant).where(
                    TournamentParticipant.tournament_id == tournament_id,
                    TournamentParticipant.external_code == external_code,
                )
            )
        ).scalar_one_or_none()

    # ── stage entries ─────────────────────────────────────────

    async def serialize_sqlite(self) -> None:
        """Acquire SQLite's RESERVED write lock before any snapshot reads.

        SQLite ignores ``SELECT ... FOR UPDATE``; executing a no-op write on
        ``TournamentStageEntry`` at transaction start forces concurrent write
        sessions to serialize before checking quota logs.
        """
        connection = await self.session.connection(
            bind_arguments={"mapper": TournamentStageEntry}
        )
        transaction = self.session.sync_session.get_transaction()
        if (
            connection.dialect.name == "sqlite"
            and self.session.info.get("tournament_sqlite_write_tx") is not transaction
        ):
            await self.session.execute(
                update(TournamentStageEntry)
                .where(false())
                .values(selection_locked=False)
            )
            self.session.info["tournament_sqlite_write_tx"] = transaction

    async def add_stage_entry(
        self, entry: TournamentStageEntry
    ) -> TournamentStageEntry:
        return await self._add(entry)

    async def get_stage_entry(
        self,
        tournament_id: int,
        stage_id: str,
        participant_id: int,
        *,
        for_update: bool = False,
    ) -> TournamentStageEntry | None:
        statement = select(TournamentStageEntry).where(
            TournamentStageEntry.tournament_id == tournament_id,
            TournamentStageEntry.stage_id == stage_id,
            TournamentStageEntry.participant_id == participant_id,
        )
        if for_update:
            statement = statement.with_for_update().execution_options(
                populate_existing=True
            )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def list_stage_entries(
        self,
        tournament_id: int,
        *,
        stage_id: str | None = None,
        participant_id: int | None = None,
    ) -> list[TournamentStageEntry]:
        statement = select(TournamentStageEntry).where(
            TournamentStageEntry.tournament_id == tournament_id
        )
        if stage_id is not None:
            statement = statement.where(TournamentStageEntry.stage_id == stage_id)
        if participant_id is not None:
            statement = statement.where(
                TournamentStageEntry.participant_id == participant_id
            )
        return list(
            (await self.session.execute(statement.order_by(TournamentStageEntry.id)))
            .scalars()
            .all()
        )

    # ── score records ─────────────────────────────────────────

    async def add_score_record(
        self, record: TournamentScoreRecord
    ) -> TournamentScoreRecord:
        return await self._add(record)

    async def get_score_record(
        self,
        tournament_id: int,
        stage_id: str,
        participant_id: int,
        game_id: str,
        task_id: str,
    ) -> TournamentScoreRecord | None:
        return (
            await self.session.execute(
                select(TournamentScoreRecord).where(
                    TournamentScoreRecord.tournament_id == tournament_id,
                    TournamentScoreRecord.stage_id == stage_id,
                    TournamentScoreRecord.participant_id == participant_id,
                    TournamentScoreRecord.game_id == game_id,
                    TournamentScoreRecord.task_id == task_id,
                )
            )
        ).scalar_one_or_none()

    async def list_score_records(
        self,
        tournament_id: int,
        *,
        stage_id: str | None = None,
        participant_id: int | None = None,
        status: str | None = None,
    ) -> list[TournamentScoreRecord]:
        statement = select(TournamentScoreRecord).where(
            TournamentScoreRecord.tournament_id == tournament_id
        )
        if stage_id is not None:
            statement = statement.where(TournamentScoreRecord.stage_id == stage_id)
        if participant_id is not None:
            statement = statement.where(
                TournamentScoreRecord.participant_id == participant_id
            )
        if status is not None:
            statement = statement.where(TournamentScoreRecord.status == status)
        return list(
            (
                await self.session.execute(
                    statement.order_by(TournamentScoreRecord.id)
                )
            )
            .scalars()
            .all()
        )

    # ── score logs ────────────────────────────────────────────

    async def add_score_log(self, log: TournamentScoreLog) -> TournamentScoreLog:
        return await self._add(log)

    async def list_score_logs(
        self,
        tournament_id: int,
        *,
        stage_id: str | None = None,
        participant_id: int | None = None,
        game_id: str | None = None,
        task_id: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> list[TournamentScoreLog]:
        statement = select(TournamentScoreLog).where(
            TournamentScoreLog.tournament_id == tournament_id
        )
        if stage_id is not None:
            statement = statement.where(TournamentScoreLog.stage_id == stage_id)
        if participant_id is not None:
            statement = statement.where(
                TournamentScoreLog.participant_id == participant_id
            )
        if game_id is not None:
            statement = statement.where(TournamentScoreLog.game_id == game_id)
        if task_id is not None:
            statement = statement.where(TournamentScoreLog.task_id == task_id)
        return list(
            (
                await self.session.execute(
                    statement.order_by(TournamentScoreLog.id.desc())
                    .offset(max(offset, 0))
                    .limit(max(limit, 0))
                )
            )
            .scalars()
            .all()
        )

    async def count_quota_logs(
        self,
        tournament_id: int,
        stage_id: str,
        participant_id: int,
        *,
        game_id: str | None = None,
        task_id: str | None = None,
    ) -> int:
        statement = (
            select(func.count())
            .select_from(TournamentScoreLog)
            .where(
                TournamentScoreLog.tournament_id == tournament_id,
                TournamentScoreLog.stage_id == stage_id,
                TournamentScoreLog.participant_id == participant_id,
                TournamentScoreLog.counts_toward_quota.is_(True),
            )
        )
        if game_id is not None:
            statement = statement.where(TournamentScoreLog.game_id == game_id)
        if task_id is not None:
            statement = statement.where(TournamentScoreLog.task_id == task_id)
        return (await self.session.execute(statement)).scalar_one()

    async def has_external_record_log(
        self,
        tournament_id: int,
        stage_id: str,
        participant_id: int,
        game_id: str,
        task_id: str,
        external_record_id: str,
    ) -> bool:
        found = (
            await self.session.execute(
                select(TournamentScoreLog.id)
                .where(
                    TournamentScoreLog.tournament_id == tournament_id,
                    TournamentScoreLog.stage_id == stage_id,
                    TournamentScoreLog.participant_id == participant_id,
                    TournamentScoreLog.game_id == game_id,
                    TournamentScoreLog.task_id == task_id,
                    TournamentScoreLog.external_record_id == external_record_id,
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        return found is not None
