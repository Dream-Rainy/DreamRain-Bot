from __future__ import annotations


class TournamentError(Exception):
    """Base error carrying a stable machine-readable code."""

    code = "tournament_error"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        self.message = message
        self.code = code or self.code
        super().__init__(message)


class PermissionDeniedError(TournamentError):
    code = "permission_denied"


class RuleValidationError(TournamentError):
    code = "rule_validation"


class RuleVersionConflictError(TournamentError):
    code = "rule_version_conflict"


class ParticipantError(TournamentError):
    code = "participant_error"


class QuotaExceededError(TournamentError):
    code = "quota_exceeded"


class ScoreValidationError(TournamentError):
    code = "score_validation"


class RecordLockedError(TournamentError):
    code = "record_locked"


class InvalidStateError(TournamentError):
    code = "invalid_state"


class DuplicateSubmissionError(TournamentError):
    code = "duplicate_submission"
