from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from functools import cmp_to_key
from typing import Any

from .errors import QuotaExceededError, RuleValidationError, ScoreValidationError
from .formula import evaluate_formula
from .schema import (
    AggregationSpec,
    GameSpec,
    InputFieldSpec,
    LeaderboardSpec,
    RuleSpec,
    ScoreComponentSpec,
    ScoringSpec,
    StageSpec,
    SubmissionPolicySpec,
    TaskSpec,
    TeamAggregationSpec,
)


@dataclass(frozen=True)
class ComputedTaskScore:
    task_id: str
    game_id: str
    components: dict[str, float]
    total_points: float
    tie_metrics: dict[str, float] = field(default_factory=dict)
    raw_payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class QuotaCheckResult:
    action: str
    counts_toward_quota: bool
    remaining_quota_after: int | None


@dataclass(frozen=True)
class ParticipantInfo:
    participant_id: str
    display_name: str
    team_id: str | None = None


@dataclass(frozen=True)
class TeamInfo:
    team_id: str
    name: str
    member_ids: Sequence[str] = ()


@dataclass(frozen=True)
class StageEntryInfo:
    participant_id: str
    stage_id: str
    selected_game_ids: Sequence[str] = ()
    team_id: str | None = None
    track_id: str | None = None
    locked: bool = False


@dataclass(frozen=True)
class ScoreRecordInput:
    participant_id: str
    stage_id: str
    game_id: str
    task_id: str
    task_score: ComputedTaskScore | None = None
    raw_payload: dict[str, Any] = field(default_factory=dict)
    achieved_at: datetime | None = None
    track_id: str | None = None
    is_voided: bool = False
    record_id: str | None = None


@dataclass(frozen=True)
class GameScoreSummary:
    game_id: str
    total_points: float
    raw_sum: dict[str, float]
    tie_sum: dict[str, float]
    task_count: int
    last_achieved_at: datetime | None
    task_scores: tuple[ComputedTaskScore, ...] = ()
    task_achieved_at: dict[str, datetime | None] = field(default_factory=dict)
    submitted_task_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ParticipantStageSummary:
    participant_id: str
    stage_id: str
    total_points: float
    raw_sum: dict[str, float]
    tie_sum: dict[str, float]
    task_count: int
    last_achieved_at: datetime | None
    game_scores: dict[str, GameScoreSummary] = field(default_factory=dict)
    counted_game_ids: tuple[str, ...] = ()
    track_id: str | None = None


@dataclass(frozen=True)
class LeaderboardRow:
    participant_id: str | None
    display_name: str
    rank: int
    total_points: float
    raw_sum: dict[str, float]
    tie_sum: dict[str, float]
    task_count: int
    last_achieved_at: datetime | None
    team_id: str | None = None
    member_ids: tuple[str, ...] = ()
    above_cutoff: bool = False
    selected_games: tuple[str, ...] = ()
    game_points: dict[str, float] = field(default_factory=dict)
    is_complete: bool = True
    completed_games: int = 0
    required_games: int = 0
    required_tasks: int = 0


def validate_raw_payload(
    raw_payload: Mapping[str, Any],
    input_fields: Sequence[InputFieldSpec],
) -> dict[str, Any]:
    """Validate raw player input against the declared field contract."""

    fields_by_key = {spec.key: spec for spec in input_fields}
    extra_keys = set(raw_payload) - set(fields_by_key)
    if extra_keys:
        raise ScoreValidationError(f"存在未声明的输入字段: {', '.join(sorted(extra_keys))}")
    validated: dict[str, Any] = {}
    for key, spec in fields_by_key.items():
        value = raw_payload.get(key)
        if value is None:
            if spec.required:
                raise ScoreValidationError(f"缺少必填输入字段: {key}")
            continue
        if spec.field_type == "enum":
            if not isinstance(value, str) or value not in (spec.options or []):
                raise ScoreValidationError(f"字段 {key} 的值不在枚举范围内")
        elif spec.field_type == "integer":
            if type(value) is not int:
                raise ScoreValidationError(f"字段 {key} 必须是整数")
            try:
                if not math.isfinite(float(value)):
                    raise ScoreValidationError(f"字段 {key} 超出有限数值范围")
            except OverflowError as exc:
                raise ScoreValidationError(f"字段 {key} 超出有限数值范围") from exc
        elif spec.field_type == "number":
            if type(value) not in (int, float) or (
                isinstance(value, float) and not math.isfinite(value)
            ):
                raise ScoreValidationError(f"字段 {key} 必须是有限数值")
            if type(value) is int:
                try:
                    float(value)
                except OverflowError as exc:
                    raise ScoreValidationError(f"字段 {key} 超出有限数值范围") from exc
        elif type(value) is not bool:
            raise ScoreValidationError(f"字段 {key} 必须是布尔值")
        if spec.field_type in ("integer", "number"):
            if spec.min_value is not None and value < spec.min_value:
                raise ScoreValidationError(f"字段 {key} 小于下限 {spec.min_value}")
            if spec.max_value is not None and value > spec.max_value:
                raise ScoreValidationError(f"字段 {key} 大于上限 {spec.max_value}")
        validated[key] = value
    return validated


def _numeric_env(raw_payload: Mapping[str, Any]) -> dict[str, int | float | bool]:
    return {
        key: value
        for key, value in raw_payload.items()
        if type(value) is bool or type(value) in (int, float)
    }


def _source_number(value: Any, key: str) -> float:
    if type(value) not in (int, float):
        raise ScoreValidationError(f"字段 {key} 必须为数值")
    if isinstance(value, float) and not math.isfinite(value):
        raise ScoreValidationError(f"字段 {key} 必须是有限数值")
    return float(value)


def _lookup_value(
    component: ScoreComponentSpec,
    value: Any,
) -> float:
    mapping = component.mapping or {}
    key_value = str(value)
    if value in mapping:
        return float(mapping[value])
    if key_value in mapping:
        return float(mapping[key_value])
    if component.default is not None:
        return component.default
    raise ScoreValidationError(f"查表组件 {component.key} 未命中值: {value}")


def _range_value(component: ScoreComponentSpec, number: float) -> float:
    for rule in component.rules or []:
        lower_ok = rule.min is None or (
            number >= rule.min if rule.min_inclusive else number > rule.min
        )
        upper_ok = rule.max is None or (
            number <= rule.max if rule.max_inclusive else number < rule.max
        )
        if lower_ok and upper_ok:
            return rule.value
    if component.default is not None:
        return component.default
    raise ScoreValidationError(f"分段组件 {component.key} 未命中任何区间: {number}")


def _linear_value(component: ScoreComponentSpec, number: float) -> float:
    value = number * component.factor + component.offset
    if component.clamp_min is not None:
        value = max(value, component.clamp_min)
    if component.clamp_max is not None:
        value = min(value, component.clamp_max)
    if component.precision is not None:
        value = round(value, component.precision)
    return value


def _ensure_finite_score(value: float, label: str) -> float:
    if not math.isfinite(value):
        raise ScoreValidationError(f"{label} 计算结果不是有限数值")
    return value


def compute_task_score(
    raw_payload: Mapping[str, Any],
    game_spec: GameSpec,
    task_spec: TaskSpec,
) -> ComputedTaskScore:
    """Evaluate a task's declared components in order and return its points."""

    input_fields = (
        task_spec.input_fields_override
        if task_spec.input_fields_override is not None
        else game_spec.input_fields
    )
    scoring = task_spec.scoring_override or game_spec.scoring
    validated = validate_raw_payload(raw_payload, input_fields)
    formula_env = _numeric_env(validated)
    components: dict[str, float] = {}

    for component in scoring.components:
        if component.kind == "formula":
            value = evaluate_formula(component.expression or "", formula_env | components)
        else:
            source_value = validated.get(component.source_field or "")
            if component.source_field not in validated:
                if component.default is not None:
                    value = component.default
                else:
                    raise ScoreValidationError(f"组件 {component.key} 缺少来源字段")
            elif component.kind == "lookup":
                value = _lookup_value(component, source_value)
            elif component.kind == "range_table":
                value = _range_value(
                    component,
                    _source_number(source_value, component.source_field or ""),
                )
            else:
                value = _linear_value(
                    component,
                    _source_number(source_value, component.source_field or ""),
                )
        components[component.key] = _ensure_finite_score(float(value), component.key)
        formula_env[component.key] = components[component.key]

    if scoring.total_formula is not None:
        total_points = evaluate_formula(scoring.total_formula, formula_env)
    else:
        total_points = float(sum(components.values()))
    total_points = _ensure_finite_score(total_points, "total_points")
    tie_metrics = {
        key: _ensure_finite_score(evaluate_formula(expression, formula_env), f"tie_metrics.{key}")
        for key, expression in scoring.tie_metrics.items()
    }
    return ComputedTaskScore(
        task_id=task_spec.task_id,
        game_id=game_spec.game_id,
        components=components,
        total_points=total_points,
        tie_metrics=tie_metrics,
        raw_payload=validated,
    )


def _higher_score(existing: ComputedTaskScore, new: ComputedTaskScore) -> bool:
    if new.total_points > existing.total_points:
        return True
    if new.total_points < existing.total_points:
        return False
    if not new.tie_metrics:
        return False
    new_tuple = tuple(new.tie_metrics[key] for key in new.tie_metrics)
    existing_tuple = tuple(
        existing.tie_metrics.get(key, float("-inf")) for key in new.tie_metrics
    )
    return new_tuple > existing_tuple


def check_quota_and_update_eligibility(
    policy: SubmissionPolicySpec,
    *,
    existing_score: ComputedTaskScore | None,
    new_score: ComputedTaskScore,
    used_quota_count: int,
    is_override: bool = False,
    override_counts_quota: bool = False,
) -> QuotaCheckResult:
    """Decide the submission action and enforce quota and score-improvement rules."""

    action = "override" if is_override else ("update" if existing_score is not None else "create")
    if policy.quota_mode == "unlimited":
        counts_toward_quota = False
    elif is_override:
        counts_toward_quota = override_counts_quota
    elif policy.quota_mode == "updates_only":
        counts_toward_quota = action == "update"
    else:
        counts_toward_quota = True

    if not is_override and existing_score is not None and policy.require_higher_score:
        if not _higher_score(existing_score, new_score):
            raise ScoreValidationError("新成绩必须严格高于已有成绩")

    max_count = policy.max_count
    if not is_override and counts_toward_quota and policy.quota_mode != "unlimited":
        if max_count is not None and used_quota_count >= max_count:
            raise QuotaExceededError("更新次数已用尽")

    remaining: int | None
    if policy.quota_mode == "unlimited" or max_count is None:
        remaining = None
    else:
        remaining = max_count - used_quota_count - int(counts_toward_quota)
    return QuotaCheckResult(
        action=action,
        counts_toward_quota=counts_toward_quota,
        remaining_quota_after=remaining,
    )


def _timestamp(value: datetime | None) -> float | None:
    if value is None:
        return None
    aware = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    return aware.timestamp()


def _later(left: datetime | None, right: datetime | None) -> datetime | None:
    if left is None:
        return right
    if right is None:
        return left
    return left if _timestamp(left) >= _timestamp(right) else right


def _add_sums(target: dict[str, float], source: Mapping[str, float]) -> None:
    for key, value in source.items():
        target[key] = target.get(key, 0.0) + value


def _raw_sums(scores: Iterable[ComputedTaskScore]) -> dict[str, float]:
    totals: dict[str, float] = {}
    for score in scores:
        for key, value in score.raw_payload.items():
            if type(value) in (int, float):
                totals[key] = totals.get(key, 0.0) + float(value)
    return totals


def _tie_sums(scores: Iterable[ComputedTaskScore]) -> dict[str, float]:
    totals: dict[str, float] = {}
    for score in scores:
        _add_sums(totals, score.tie_metrics)
    return totals


def _task_belongs_to_track(stage: StageSpec, track_id: str, game_id: str, task_id: str) -> bool:
    tasks = stage.track_pools.get(track_id, {}).get(game_id, [])
    return any(task.task_id == task_id for task in tasks)


def _record_matches_entry(
    stage: StageSpec,
    entry: StageEntryInfo,
    record: ScoreRecordInput,
) -> bool:
    if record.participant_id != entry.participant_id or record.stage_id != entry.stage_id:
        return False
    if record.is_voided:
        return False
    if entry.selected_game_ids and record.game_id not in entry.selected_game_ids:
        return False
    if entry.track_id is not None:
        if record.track_id is not None and record.track_id != entry.track_id:
            return False
        return _task_belongs_to_track(stage, entry.track_id, record.game_id, record.task_id)
    return True


def _latest_records(records: Iterable[ScoreRecordInput]) -> list[ScoreRecordInput]:
    latest: dict[tuple[str, str], ScoreRecordInput] = {}
    for record in records:
        key = (record.game_id, record.task_id)
        current = latest.get(key)
        if current is None:
            latest[key] = record
            continue
        if record.achieved_at is not None:
            if current.achieved_at is None or _timestamp(record.achieved_at) >= _timestamp(
                current.achieved_at
            ):
                latest[key] = record
        elif current.achieved_at is None:
            latest[key] = record
    return list(latest.values())


def _find_task_and_game(
    rule_spec: RuleSpec,
    stage: StageSpec,
    record: ScoreRecordInput,
) -> tuple[GameSpec, TaskSpec]:
    track_ids = [record.track_id] if record.track_id in stage.track_pools else list(
        stage.track_pools
    )
    for track_id in track_ids:
        for task in stage.track_pools.get(track_id, {}).get(record.game_id, []):
            if task.task_id == record.task_id:
                return rule_spec.get_game(record.game_id), task
    raise ScoreValidationError(f"找不到成绩对应的任务: {record.task_id}")


def _resolve_score(
    rule_spec: RuleSpec,
    stage: StageSpec,
    record: ScoreRecordInput,
) -> ComputedTaskScore:
    if record.task_score is None:
        game, task = _find_task_and_game(rule_spec, stage, record)
        return compute_task_score(record.raw_payload, game, task)
    raw_payload = record.task_score.raw_payload or record.raw_payload
    if raw_payload is record.task_score.raw_payload:
        return record.task_score
    return replace(record.task_score, raw_payload=dict(raw_payload))


def _candidate_row(
    *,
    total_points: float,
    raw_sum: Mapping[str, float],
    tie_sum: Mapping[str, float],
    task_count: int,
    last_achieved_at: datetime | None,
) -> LeaderboardRow:
    return LeaderboardRow(
        participant_id="",
        display_name="",
        rank=0,
        total_points=total_points,
        raw_sum=dict(raw_sum),
        tie_sum=dict(tie_sum),
        task_count=task_count,
        last_achieved_at=last_achieved_at,
    )


def _compare_candidate_rows(
    left: LeaderboardRow,
    right: LeaderboardRow,
    leaderboard: LeaderboardSpec | None = None,
) -> int:
    if leaderboard is not None:
        has_total_sort = any(key.field == "total_points" for key in leaderboard.sort_keys)
        if not has_total_sort and left.total_points != right.total_points:
            return -1 if left.total_points > right.total_points else 1
        comparison = _compare_rows(left, right, leaderboard)
        if comparison != 0:
            return comparison
    elif left.total_points != right.total_points:
        return -1 if left.total_points > right.total_points else 1
    for key in sorted(set(left.tie_sum) | set(right.tie_sum)):
        left_val = left.tie_sum.get(key, float("-inf"))
        right_val = right.tie_sum.get(key, float("-inf"))
        if left_val != right_val:
            return -1 if left_val > right_val else 1
    for key in sorted(set(left.raw_sum) | set(right.raw_sum)):
        left_val = left.raw_sum.get(key, float("-inf"))
        right_val = right.raw_sum.get(key, float("-inf"))
        if left_val != right_val:
            return -1 if left_val > right_val else 1
    left_ts = _timestamp(left.last_achieved_at)
    right_ts = _timestamp(right.last_achieved_at)
    if left_ts != right_ts:
        if left_ts is None:
            return 1
        if right_ts is None:
            return -1
        return -1 if left_ts < right_ts else 1
    return 0


def _aggregate_score_entries(
    entries: Sequence[tuple[ComputedTaskScore, datetime | None]],
    aggregation: AggregationSpec,
    leaderboard: LeaderboardSpec | None = None,
) -> list[tuple[ComputedTaskScore, datetime | None]]:
    if aggregation.mode == "top_n":
        def _cmp(
            left: tuple[ComputedTaskScore, datetime | None],
            right: tuple[ComputedTaskScore, datetime | None],
        ) -> int:
            comparison = _compare_candidate_rows(
                _candidate_row(
                    total_points=left[0].total_points,
                    raw_sum=_raw_sums((left[0],)),
                    tie_sum=_tie_sums((left[0],)),
                    task_count=1,
                    last_achieved_at=left[1],
                ),
                _candidate_row(
                    total_points=right[0].total_points,
                    raw_sum=_raw_sums((right[0],)),
                    tie_sum=_tie_sums((right[0],)),
                    task_count=1,
                    last_achieved_at=right[1],
                ),
                leaderboard,
            )
            if comparison != 0:
                return comparison
            return (left[0].task_id > right[0].task_id) - (left[0].task_id < right[0].task_id)

        ordered = sorted(entries, key=cmp_to_key(_cmp))
        return ordered[: aggregation.top_n]
    return list(entries)


def _game_summary(
    game_id: str,
    entries: Sequence[tuple[ComputedTaskScore, datetime | None]],
    aggregation: AggregationSpec,
    leaderboard: LeaderboardSpec | None = None,
) -> GameScoreSummary:
    selected_entries = _aggregate_score_entries(entries, aggregation, leaderboard)
    selected = [score for score, _ in selected_entries]
    task_achieved_at = {score.task_id: achieved for score, achieved in selected_entries}
    last_achieved_at: datetime | None = None
    for _, achieved in selected_entries:
        last_achieved_at = _later(last_achieved_at, achieved)
    return GameScoreSummary(
        game_id=game_id,
        total_points=sum(score.total_points for score in selected),
        raw_sum=_raw_sums(selected),
        tie_sum=_tie_sums(selected),
        task_count=len(selected),
        last_achieved_at=last_achieved_at,
        task_scores=tuple(selected),
        task_achieved_at=task_achieved_at,
        submitted_task_ids=tuple(score.task_id for score, _ in entries),
    )


def compute_participant_stage_summary(
    rule_spec: RuleSpec,
    stage_id: str,
    entry: StageEntryInfo,
    records: Sequence[ScoreRecordInput],
    *,
    leaderboard: LeaderboardSpec | None = None,
) -> ParticipantStageSummary:
    """Aggregate one participant's current records for a single stage."""

    stage = rule_spec.get_stage(stage_id)
    matching = [
        record
        for record in records
        if _record_matches_entry(stage, entry, record)
    ]
    latest = _latest_records(matching)
    resolved = [(record, _resolve_score(rule_spec, stage, record)) for record in latest]
    scores_by_game: dict[str, list[tuple[ComputedTaskScore, datetime | None]]] = {}
    for record, score in resolved:
        scores_by_game.setdefault(record.game_id, []).append((score, record.achieved_at))

    game_ids = list(dict.fromkeys(entry.selected_game_ids)) or list(scores_by_game)
    game_scores: dict[str, GameScoreSummary] = {}
    for game_id in game_ids:
        game_scores[game_id] = _game_summary(
            game_id,
            scores_by_game.get(game_id, []),
            stage.task_aggregation,
            leaderboard=leaderboard,
        )

    ordered_games = list(game_scores.values())
    if stage.game_aggregation.mode == "top_n":
        submitted_games = [summary for summary in ordered_games if summary.task_count > 0]

        def _cmp_game(left: GameScoreSummary, right: GameScoreSummary) -> int:
            comparison = _compare_candidate_rows(
                _candidate_row(
                    total_points=left.total_points,
                    raw_sum=left.raw_sum,
                    tie_sum=left.tie_sum,
                    task_count=left.task_count,
                    last_achieved_at=left.last_achieved_at,
                ),
                _candidate_row(
                    total_points=right.total_points,
                    raw_sum=right.raw_sum,
                    tie_sum=right.tie_sum,
                    task_count=right.task_count,
                    last_achieved_at=right.last_achieved_at,
                ),
                leaderboard,
            )
            if comparison != 0:
                return comparison
            return (left.game_id > right.game_id) - (left.game_id < right.game_id)

        selected_games = sorted(submitted_games, key=cmp_to_key(_cmp_game))[
            : stage.game_aggregation.top_n
        ]
    else:
        selected_games = ordered_games

    total_points = 0.0
    raw_sum: dict[str, float] = {}
    tie_sum: dict[str, float] = {}
    for summary in selected_games:
        weight = (
            rule_spec.get_game(summary.game_id).weight
            if stage.game_aggregation.mode == "weighted_sum"
            else 1.0
        )
        total_points += summary.total_points * weight
        _add_sums(raw_sum, summary.raw_sum)
        _add_sums(tie_sum, summary.tie_sum)

    last_achieved_at: datetime | None = None
    for summary in selected_games:
        last_achieved_at = _later(last_achieved_at, summary.last_achieved_at)
    task_count = sum(summary.task_count for summary in selected_games)
    return ParticipantStageSummary(
        participant_id=entry.participant_id,
        stage_id=stage_id,
        total_points=total_points,
        raw_sum=raw_sum,
        tie_sum=tie_sum,
        task_count=task_count,
        last_achieved_at=last_achieved_at,
        game_scores=game_scores,
        counted_game_ids=tuple(summary.game_id for summary in selected_games),
        track_id=entry.track_id,
    )


def _combine_summaries(
    rule_spec: RuleSpec,
    summaries: Sequence[ParticipantStageSummary],
) -> dict[str, Any]:
    raw_sum: dict[str, float] = {}
    tie_sum: dict[str, float] = {}
    task_scores: dict[tuple[str, str | None, str, str], ComputedTaskScore] = {}
    task_achieved_at: dict[tuple[str, str | None, str, str], datetime | None] = {}
    task_weights: dict[tuple[str, str | None, str, str], float] = {}
    selected_games: list[str] = []
    game_points: dict[str, float] = {}
    total_points = 0.0
    last_achieved_at: datetime | None = None
    for summary in summaries:
        stage = rule_spec.get_stage(summary.stage_id)
        total_points += summary.total_points
        _add_sums(raw_sum, summary.raw_sum)
        _add_sums(tie_sum, summary.tie_sum)
        last_achieved_at = _later(last_achieved_at, summary.last_achieved_at)
        counted_ids = (
            set(summary.counted_game_ids)
            if summary.counted_game_ids
            else set(summary.game_scores)
        )
        for game_id, game_summary in summary.game_scores.items():
            if game_id not in selected_games:
                selected_games.append(game_id)
            if game_id not in counted_ids:
                continue
            weight = (
                rule_spec.get_game(game_id).weight
                if stage.game_aggregation.mode == "weighted_sum"
                else 1.0
            )
            if game_summary.task_count > 0:
                game_points[game_id] = (
                    game_points.get(game_id, 0.0) + game_summary.total_points * weight
                )
            for score in game_summary.task_scores:
                key = (summary.stage_id, summary.track_id, game_id, score.task_id)
                task_scores[key] = score
                task_achieved_at[key] = game_summary.task_achieved_at.get(score.task_id)
                task_weights[key] = weight
    return {
        "total_points": total_points,
        "raw_sum": raw_sum,
        "tie_sum": tie_sum,
        "task_count": sum(summary.task_count for summary in summaries),
        "last_achieved_at": last_achieved_at,
        "task_scores": task_scores,
        "task_achieved_at": task_achieved_at,
        "task_weights": task_weights,
        "selected_games": tuple(selected_games),
        "game_points": game_points,
    }


def _entry_matches_board(entry: StageEntryInfo, leaderboard: LeaderboardSpec) -> bool:
    return (
        entry.stage_id in leaderboard.stage_ids
        and (
            leaderboard.track_id is None
            or entry.track_id is None
            or entry.track_id == leaderboard.track_id
        )
    )


def _participant_aggregate(
    rule_spec: RuleSpec,
    leaderboard: LeaderboardSpec,
    participant_id: str,
    entries: Sequence[StageEntryInfo],
    records: Sequence[ScoreRecordInput],
) -> dict[str, Any]:
    requirement = leaderboard.completion_requirement
    summaries: list[ParticipantStageSummary] = []
    matched_stages: set[str] = set()
    completed_games = 0
    required_games = 0
    required_tasks = 0
    all_stages_complete = True

    for entry in entries:
        if entry.participant_id != participant_id or not _entry_matches_board(entry, leaderboard):
            continue
        effective_entry = (
            replace(entry, track_id=leaderboard.track_id)
            if entry.track_id is None and leaderboard.track_id is not None
            else entry
        )
        summary = compute_participant_stage_summary(
            rule_spec,
            effective_entry.stage_id,
            effective_entry,
            records,
            leaderboard=leaderboard,
        )
        summaries.append(summary)
        matched_stages.add(effective_entry.stage_id)

        stage = rule_spec.get_stage(effective_entry.stage_id)
        min_games = stage.game_selection.min_games
        selected_ids = list(dict.fromkeys(effective_entry.selected_game_ids))
        effective_games = selected_ids or list(summary.game_scores)
        stage_req_games = max(min_games, len(selected_ids))
        submitted_by_game = {
            gid: (
                set(game_summary.submitted_task_ids)
                if game_summary is not None and game_summary.submitted_task_ids
                else (
                    {score.task_id for score in game_summary.task_scores}
                    if game_summary is not None
                    else set()
                )
            )
            for gid in effective_games
            for game_summary in (summary.game_scores.get(gid),)
        }
        stage_comp_games = sum(
            1
            for gid in effective_games
            if submitted_by_game[gid]
        )
        required_games += stage_req_games
        completed_games += stage_comp_games

        track_id = (
            effective_entry.track_id
            or leaderboard.track_id
            or (rule_spec.tracks[0].track_id if rule_spec.tracks else "default")
        )
        stage_pools = stage.track_pools.get(track_id, {})
        stage_all_tasks_done = len(effective_games) >= min_games
        for gid in effective_games:
            pool_tasks = stage_pools.get(gid, [])
            required_tasks += len(pool_tasks)
            scored_task_ids = submitted_by_game[gid]
            if pool_tasks:
                if any(task.task_id not in scored_task_ids for task in pool_tasks):
                    stage_all_tasks_done = False
            elif not scored_task_ids:
                stage_all_tasks_done = False

        if requirement == "all_selected_games":
            if len(effective_games) < min_games or stage_comp_games < len(effective_games):
                all_stages_complete = False
        elif requirement == "all_tasks":
            if not stage_all_tasks_done:
                all_stages_complete = False

    if requirement != "none" and any(sid not in matched_stages for sid in leaderboard.stage_ids):
        all_stages_complete = False

    combined = _combine_summaries(rule_spec, summaries)
    combined["is_complete"] = True if requirement == "none" else all_stages_complete
    combined["completed_games"] = completed_games
    combined["required_games"] = required_games
    combined["required_tasks"] = required_tasks
    return combined


def _team_summary(
    leaderboard: LeaderboardSpec,
    member_aggregates: Sequence[tuple[str, dict[str, Any]]],
) -> dict[str, Any]:
    aggregation = leaderboard.team_aggregation or TeamAggregationSpec()
    active = [
        (member_id, aggregate)
        for member_id, aggregate in member_aggregates
        if aggregate["task_count"] > 0
    ]
    best_entries: dict[
        tuple[str, str | None, str, str], tuple[ComputedTaskScore, datetime | None, float]
    ] = {}
    for _, aggregate in sorted(active, key=lambda item: item[0]):
        task_times = aggregate.get("task_achieved_at", {})
        task_weights = aggregate.get("task_weights", {})
        for key, score in aggregate["task_scores"].items():
            weight = task_weights.get(key, 1.0)
            candidate = (score, task_times.get(key), weight)
            current = best_entries.get(key)
            if current is None or (
                _compare_candidate_rows(
                    _candidate_row(
                        total_points=candidate[0].total_points * candidate[2],
                        raw_sum=_raw_sums((candidate[0],)),
                        tie_sum=_tie_sums((candidate[0],)),
                        task_count=1,
                        last_achieved_at=candidate[1],
                    ),
                    _candidate_row(
                        total_points=current[0].total_points * current[2],
                        raw_sum=_raw_sums((current[0],)),
                        tie_sum=_tie_sums((current[0],)),
                        task_count=1,
                        last_achieved_at=current[1],
                    ),
                    leaderboard,
                )
                < 0
            ):
                best_entries[key] = candidate

    if aggregation.mode == "sum_member_totals":
        selected = active
    elif aggregation.mode == "top_k_members":
        def _cmp_member(
            left: tuple[str, dict[str, Any]],
            right: tuple[str, dict[str, Any]],
        ) -> int:
            comparison = _compare_candidate_rows(
                _candidate_row(
                    total_points=left[1]["total_points"],
                    raw_sum=left[1]["raw_sum"],
                    tie_sum=left[1]["tie_sum"],
                    task_count=left[1]["task_count"],
                    last_achieved_at=left[1]["last_achieved_at"],
                ),
                _candidate_row(
                    total_points=right[1]["total_points"],
                    raw_sum=right[1]["raw_sum"],
                    tie_sum=right[1]["tie_sum"],
                    task_count=right[1]["task_count"],
                    last_achieved_at=right[1]["last_achieved_at"],
                ),
                leaderboard,
            )
            if comparison != 0:
                return comparison
            return (left[0] > right[0]) - (left[0] < right[0])

        selected = sorted(active, key=cmp_to_key(_cmp_member))[: aggregation.top_k]
    else:
        selected = active

    raw_sum: dict[str, float] = {}
    tie_sum: dict[str, float] = {}
    last_achieved_at: datetime | None = None
    if aggregation.mode == "best_per_task":
        chosen = [score for score, _, _ in best_entries.values()]
        total_points = sum(
            score.total_points * weight for score, _, weight in best_entries.values()
        )
        _add_sums(raw_sum, _raw_sums(chosen))
        _add_sums(tie_sum, _tie_sums(chosen))
        task_count = len(chosen)
        for _, achieved_at, _ in best_entries.values():
            last_achieved_at = _later(last_achieved_at, achieved_at)
    else:
        total_points = sum(aggregate["total_points"] for _, aggregate in selected)
        for _, aggregate in selected:
            _add_sums(raw_sum, aggregate["raw_sum"])
            _add_sums(tie_sum, aggregate["tie_sum"])
            last_achieved_at = _later(last_achieved_at, aggregate["last_achieved_at"])
        task_count = sum(aggregate["task_count"] for _, aggregate in selected)

    if aggregation.mode == "formula":
        totals = [aggregate["total_points"] for _, aggregate in active]
        member_sum = sum(totals)
        member_max = max(totals, default=0.0)
        member_count = len(member_aggregates)
        variables = {
            "member_sum": member_sum,
            "member_avg": member_sum / member_count if member_count else 0.0,
            "member_max": member_max,
            "best_per_task_sum": sum(
                score.total_points * weight for score, _, weight in best_entries.values()
            ),
            "member_count": member_count,
        }
        total_points = evaluate_formula(aggregation.formula or "", variables)

    return {
        "total_points": total_points,
        "raw_sum": raw_sum,
        "tie_sum": tie_sum,
        "task_count": task_count,
        "last_achieved_at": last_achieved_at,
    }


def _sort_value(row: LeaderboardRow, field_name: str) -> float | str | None:
    if field_name == "total_points":
        return row.total_points
    if field_name == "task_count":
        return float(row.task_count)
    if field_name == "display_name":
        return row.display_name
    if field_name == "last_achieved_at":
        return _timestamp(row.last_achieved_at)
    if field_name.startswith("raw_sum."):
        return row.raw_sum.get(field_name.removeprefix("raw_sum."), 0.0)
    if field_name.startswith("tie_sum."):
        return row.tie_sum.get(field_name.removeprefix("tie_sum."), 0.0)
    raise RuleValidationError(f"榜单包含不支持的排序字段: {field_name}")


def _compare_rows(left: LeaderboardRow, right: LeaderboardRow, leaderboard: LeaderboardSpec) -> int:
    for sort_key in leaderboard.sort_keys:
        left_value = _sort_value(left, sort_key.field)
        right_value = _sort_value(right, sort_key.field)
        if left_value is None and right_value is None:
            continue
        if left_value is None:
            return 1
        if right_value is None:
            return -1
        if left_value < right_value:
            comparison = -1
        elif left_value > right_value:
            comparison = 1
        else:
            continue
        if sort_key.order == "desc":
            comparison = -comparison
        if comparison:
            return comparison
    subject_key = left.participant_id or left.team_id or ""
    other_key = right.participant_id or right.team_id or ""
    return (subject_key > other_key) - (subject_key < other_key)


def compute_leaderboard(
    rule_spec: RuleSpec,
    leaderboard_id: str,
    participants: Sequence[ParticipantInfo],
    teams: Sequence[TeamInfo],
    stage_entries: Sequence[StageEntryInfo],
    records: Sequence[ScoreRecordInput],
) -> list[LeaderboardRow]:
    """Build a sorted participant or team leaderboard with cutoff marks."""

    leaderboard = rule_spec.get_leaderboard(leaderboard_id)
    rows: list[LeaderboardRow] = []
    if leaderboard.subject == "participant":
        for participant in participants:
            aggregate = _participant_aggregate(
                rule_spec,
                leaderboard,
                participant.participant_id,
                stage_entries,
                records,
            )
            if aggregate["task_count"] == 0:
                continue
            rows.append(
                LeaderboardRow(
                    participant_id=participant.participant_id,
                    display_name=participant.display_name,
                    rank=0,
                    total_points=aggregate["total_points"],
                    raw_sum=aggregate["raw_sum"],
                    tie_sum=aggregate["tie_sum"],
                    task_count=aggregate["task_count"],
                    last_achieved_at=aggregate["last_achieved_at"],
                    team_id=participant.team_id,
                    selected_games=aggregate["selected_games"],
                    game_points=aggregate["game_points"],
                    is_complete=aggregate["is_complete"],
                    completed_games=aggregate["completed_games"],
                    required_games=aggregate["required_games"],
                    required_tasks=aggregate["required_tasks"],
                )
            )
    else:
        participants_by_id = {participant.participant_id: participant for participant in participants}
        for team in teams:
            member_aggregates: list[tuple[str, dict[str, Any]]] = []
            for member_id in team.member_ids:
                if member_id not in participants_by_id:
                    continue
                member_aggregates.append(
                    (
                        member_id,
                        _participant_aggregate(
                            rule_spec,
                            leaderboard,
                            member_id,
                            stage_entries,
                            records,
                        ),
                    )
                )
            if not any(aggregate["task_count"] > 0 for _, aggregate in member_aggregates):
                continue
            aggregate = _team_summary(leaderboard, member_aggregates)
            team_complete = (
                True
                if leaderboard.completion_requirement == "none"
                else bool(member_aggregates)
                and all(item["is_complete"] for _, item in member_aggregates)
            )
            rows.append(
                LeaderboardRow(
                    participant_id=None,
                    display_name=team.name,
                    rank=0,
                    total_points=aggregate["total_points"],
                    raw_sum=aggregate["raw_sum"],
                    tie_sum=aggregate["tie_sum"],
                    task_count=aggregate["task_count"],
                    last_achieved_at=aggregate["last_achieved_at"],
                    team_id=team.team_id,
                    member_ids=tuple(team.member_ids),
                    is_complete=team_complete,
                    completed_games=sum(item["completed_games"] for _, item in member_aggregates),
                    required_games=sum(item["required_games"] for _, item in member_aggregates),
                    required_tasks=sum(item["required_tasks"] for _, item in member_aggregates),
                )
            )

    completed_rows = [row for row in rows if row.is_complete]
    incomplete_rows = [row for row in rows if not row.is_complete]
    completed_rows.sort(
        key=cmp_to_key(lambda left, right: _compare_rows(left, right, leaderboard))
    )
    incomplete_rows.sort(
        key=cmp_to_key(lambda left, right: _compare_rows(left, right, leaderboard))
    )
    cutoff_rank = leaderboard.cutoff.rank if leaderboard.cutoff is not None else None
    result: list[LeaderboardRow] = []
    for rank, row in enumerate(completed_rows, start=1):
        result.append(
            replace(
                row,
                rank=rank,
                above_cutoff=cutoff_rank is not None and rank <= cutoff_rank,
            )
        )
    for row in incomplete_rows:
        result.append(replace(row, rank=0, above_cutoff=False))
    return result
