"""Contracts shared between the tournament core and score sync providers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol, runtime_checkable

from ..domain.schema import ChartRefSpec


@dataclass(frozen=True)
class SyncParticipantTarget:
    participant_id: int
    platform: str
    user_id: str | None
    external_code: str | None
    display_name: str
    track_id: str


@dataclass(frozen=True)
class SyncTaskTarget:
    game_id: str
    task_id: str
    title: str | None
    chart_ref: ChartRefSpec | None
    track_id: str | None = None


@dataclass(frozen=True)
class SyncContext:
    tournament_id: int
    tournament_slug: str
    stage_id: str
    game_id: str
    provider_game_code: str | None
    start_time: datetime | None
    end_time: datetime | None
    participants: tuple[SyncParticipantTarget, ...]
    tasks: tuple[SyncTaskTarget, ...]
    now: datetime


@dataclass(frozen=True)
class IncomingScoreCandidate:
    participant_id: int
    game_id: str
    task_id: str
    raw_payload: dict[str, Any]
    achieved_at: datetime
    external_record_id: str


@dataclass(frozen=True)
class SyncCandidateDecision:
    participant_id: int
    game_id: str
    task_id: str
    external_record_id: str
    outcome: Literal[
        "applied",
        "would_apply",
        "skipped_duplicate",
        "skipped_locked",
        "skipped_rejected",
        "error",
    ]
    reason: str | None = None
    total_points: float | None = None
    delta_points: float | None = None


@dataclass(frozen=True)
class SyncGameResult:
    game_id: str
    provider_id: str | None
    status: Literal["ok", "provider_missing", "provider_error", "skipped"]
    error: str | None = None
    fetched_count: int = 0
    applied_count: int = 0
    skipped_count: int = 0
    decisions: tuple[SyncCandidateDecision, ...] = ()


@dataclass(frozen=True)
class SyncRunSummary:
    tournament_id: int
    stage_id: str
    dry_run: bool
    started_at: datetime
    finished_at: datetime
    games: tuple[SyncGameResult, ...] = ()

    @property
    def total_applied(self) -> int:
        return sum(result.applied_count for result in self.games)

    @property
    def total_skipped(self) -> int:
        return sum(result.skipped_count for result in self.games)

    @property
    def has_errors(self) -> bool:
        return any(
            result.status in {"provider_missing", "provider_error"}
            or any(decision.outcome == "error" for decision in result.decisions)
            for result in self.games
        )


@runtime_checkable
class ScoreSyncProvider(Protocol):
    provider_id: str
    display_name: str
    supported_game_codes: frozenset[str]

    async def fetch_candidates(
        self, context: SyncContext
    ) -> list[IncomingScoreCandidate]: ...
