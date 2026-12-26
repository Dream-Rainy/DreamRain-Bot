"""Tournament persistence layer."""

from __future__ import annotations

from nonebot import require

require("nonebot_plugin_orm")

from .models import (
    TournamentEvent,
    TournamentMember,
    TournamentParticipant,
    TournamentScoreLog,
    TournamentScoreRecord,
    TournamentStageEntry,
    TournamentTeam,
)
from .repository import TournamentRepository

TOURNAMENT_TABLES = [
    TournamentEvent.__table__,
    TournamentMember.__table__,
    TournamentTeam.__table__,
    TournamentParticipant.__table__,
    TournamentStageEntry.__table__,
    TournamentScoreRecord.__table__,
    TournamentScoreLog.__table__,
]

__all__ = [
    "TOURNAMENT_TABLES",
    "TournamentEvent",
    "TournamentMember",
    "TournamentParticipant",
    "TournamentRepository",
    "TournamentScoreLog",
    "TournamentScoreRecord",
    "TournamentStageEntry",
    "TournamentTeam",
]
