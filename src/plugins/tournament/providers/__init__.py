"""External score sync provider contracts and registry."""

from __future__ import annotations

from .contracts import (
    IncomingScoreCandidate,
    ScoreSyncProvider,
    SyncCandidateDecision,
    SyncContext,
    SyncGameResult,
    SyncParticipantTarget,
    SyncRunSummary,
    SyncTaskTarget,
)
from .registry import (
    ScoreProviderRegistry,
    clear_score_providers,
    get_score_provider,
    list_score_providers,
    register_score_provider,
    unregister_score_provider,
)

__all__ = [
    "IncomingScoreCandidate",
    "ScoreProviderRegistry",
    "ScoreSyncProvider",
    "SyncCandidateDecision",
    "SyncContext",
    "SyncGameResult",
    "SyncParticipantTarget",
    "SyncRunSummary",
    "SyncTaskTarget",
    "clear_score_providers",
    "get_score_provider",
    "list_score_providers",
    "register_score_provider",
    "unregister_score_provider",
]
