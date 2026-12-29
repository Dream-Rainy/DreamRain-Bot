from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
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
        elif spec.field_type == "number":
            if type(value) not in (int, float) or (
                isinstance(value, float) and not math.isfinite(value)
            ):
                raise ScoreValidationError(f"字段 {key} 必须是有限数值")
        elif type(value) is not bool:
            raise ScoreValidationError(f"字段 {key} 必须是布尔值")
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
                raise ScoreValidationError(f"组件 {component.key} 缺少来源字段")
            if component.kind == "lookup":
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
    if counts_toward_quota and policy.quota_mode != "unlimited":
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
    return value.timestamp() if value is not None else None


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
        if record.track_id is not None:
            return record.track_id == entry.track_id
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


def _aggregate_scores(
    scores: Sequence[ComputedTaskScore],
    aggregation: AggregationSpec,
) -> list[ComputedTaskScore]:
    if aggregation.mode == "top_n":
        ordered = sorted(scores, key=lambda score: score.total_points, reverse=True)
        return ordered[: aggregation.top_n]
    return list(scores)


def _game_summary(
    game_id: str,
    scores: Sequence[ComputedTaskScore],
    aggregation: AggregationSpec,
) -> GameScoreSummary:
    selected = _aggregate_scores(scores, aggregation)
    return GameScoreSummary(
        game_id=game_id,
        total_points=sum(score.total_points for score in selected),
        raw_sum=_raw_sums(selected),
        tie_sum=_tie_sums(selected),
        task_count=len(selected),
        last_achieved_at=None,
        task_scores=tuple(selected),
    )


def compute_participant_stage_summary(
    rule_spec: RuleSpec,
    stage_id: str,
    entry: StageEntryInfo,
    records: Sequence[ScoreRecordInput],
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
    scores_by_game: dict[str, list[ComputedTaskScore]] = {}
    for record, score in resolved:
        scores_by_game.setdefault(record.game_id, []).append(score)

    game_ids = list(dict.fromkeys(entry.selected_game_ids)) or list(scores_by_game)
    game_scores: dict[str, GameScoreSummary] = {}
    for game_id in game_ids:
        summary = _game_summary(
            game_id,
            scores_by_game.get(game_id, []),
            stage.task_aggregation,
        )
        selected_score_ids = {id(score) for score in summary.task_scores}
        task_achieved_at: dict[str, datetime | None] = {}
        achieved: datetime | None = None
        for record, score in resolved:
            if record.game_id == game_id and id(score) in selected_score_ids:
                task_achieved_at[score.task_id] = record.achieved_at
                achieved = _later(achieved, record.achieved_at)
        game_scores[game_id] = replace(
            summary,
            last_achieved_at=achieved,
            task_achieved_at=task_achieved_at,
        )

    ordered_games = list(game_scores.values())
    if stage.game_aggregation.mode == "top_n":
        selected_games = sorted(
            ordered_games,
            key=lambda summary: summary.total_points,
            reverse=True,
        )[: stage.game_aggregation.top_n]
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
    )


def _combine_summaries(
    rule_spec: RuleSpec,
    summaries: Sequence[ParticipantStageSummary],
) -> dict[str, Any]:
    raw_sum: dict[str, float] = {}
    tie_sum: dict[str, float] = {}
    task_scores: dict[tuple[str, str, str], ComputedTaskScore] = {}
    task_achieved_at: dict[tuple[str, str, str], datetime | None] = {}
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
        for game_id, game_summary in summary.game_scores.items():
            if game_id not in selected_games:
                selected_games.append(game_id)
            if game_summary.task_count > 0:
                weight = (
                    rule_spec.get_game(game_id).weight
                    if stage.game_aggregation.mode == "weighted_sum"
                    else 1.0
                )
                game_points[game_id] = (
                    game_points.get(game_id, 0.0) + game_summary.total_points * weight
                )
            for score in game_summary.task_scores:
                key = (summary.stage_id, game_id, score.task_id)
                task_scores[key] = score
                task_achieved_at[key] = game_summary.task_achieved_at.get(score.task_id)
    return {
        "total_points": total_points,
        "raw_sum": raw_sum,
        "tie_sum": tie_sum,
        "task_count": sum(summary.task_count for summary in summaries),
        "last_achieved_at": last_achieved_at,
        "task_scores": task_scores,
        "task_achieved_at": task_achieved_at,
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
        )
        summaries.append(summary)
        matched_stages.add(effective_entry.stage_id)

        stage = rule_spec.get_stage(effective_entry.stage_id)
        min_games = stage.game_selection.min_games
        selected_ids = list(dict.fromkeys(effective_entry.selected_game_ids))
        effective_games = selected_ids or list(summary.game_scores)
        stage_req_games = max(min_games, len(selected_ids))
        stage_comp_games = sum(
            1
            for gid in effective_games
            if gid in summary.game_scores and summary.game_scores[gid].task_count > 0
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
            game_summary = summary.game_scores.get(gid)
            scored_task_ids = (
                {score.task_id for score in game_summary.task_scores}
                if game_summary is not None
                else set()
            )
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


def _task_candidate_row(
    score: ComputedTaskScore,
    achieved_at: datetime | None,
) -> LeaderboardRow:
    return LeaderboardRow(
        participant_id="",
        display_name="",
        rank=0,
        total_points=score.total_points,
        raw_sum=_raw_sums((score,)),
        tie_sum=_tie_sums((score,)),
        task_count=1,
        last_achieved_at=achieved_at,
    )


def _compare_task_candidates(
    left: tuple[ComputedTaskScore, datetime | None],
    right: tuple[ComputedTaskScore, datetime | None],
    leaderboard: LeaderboardSpec,
) -> int:
    left_score, left_achieved = left
    right_score, right_achieved = right
    has_total_sort = any(key.field == "total_points" for key in leaderboard.sort_keys)
    if not has_total_sort and left_score.total_points != right_score.total_points:
        return -1 if left_score.total_points > right_score.total_points else 1
    comparison = _compare_rows(
        _task_candidate_row(left_score, left_achieved),
        _task_candidate_row(right_score, right_achieved),
        leaderboard,
    )
    if comparison != 0:
        return comparison
    for key in sorted(set(left_score.tie_metrics) | set(right_score.tie_metrics)):
        left_val = left_score.tie_metrics.get(key, float("-inf"))
        right_val = right_score.tie_metrics.get(key, float("-inf"))
        if left_val != right_val:
            return -1 if left_val > right_val else 1
    left_raw = _raw_sums((left_score,))
    right_raw = _raw_sums((right_score,))
    for key in sorted(set(left_raw) | set(right_raw)):
        left_val = left_raw.get(key, float("-inf"))
        right_val = right_raw.get(key, float("-inf"))
        if left_val != right_val:
            return -1 if left_val > right_val else 1
    left_ts = _timestamp(left_achieved)
    right_ts = _timestamp(right_achieved)
    if left_ts != right_ts:
        if left_ts is None:
            return 1
        if right_ts is None:
            return -1
        return -1 if left_ts < right_ts else 1
    return 0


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
        tuple[str, str, str], tuple[ComputedTaskScore, datetime | None]
    ] = {}
    for _, aggregate in sorted(active, key=lambda item: item[0]):
        task_times = aggregate.get("task_achieved_at", {})
        for key, score in aggregate["task_scores"].items():
            candidate = (score, task_times.get(key))
            current = best_entries.get(key)
            if (
                current is None
                or _compare_task_candidates(candidate, current, leaderboard) < 0
            ):
                best_entries[key] = candidate

    if aggregation.mode == "sum_member_totals":
        selected = active
    elif aggregation.mode == "top_k_members":
        selected = sorted(
            active,
            key=lambda item: item[1]["total_points"],
            reverse=True,
        )[: aggregation.top_k]
    else:
        selected = active

    raw_sum: dict[str, float] = {}
    tie_sum: dict[str, float] = {}
    last_achieved_at: datetime | None = None
    if aggregation.mode == "best_per_task":
        chosen = [score for score, _ in best_entries.values()]
        total_points = sum(score.total_points for score in chosen)
        _add_sums(raw_sum, _raw_sums(chosen))
        _add_sums(tie_sum, _tie_sums(chosen))
        task_count = len(chosen)
        for _, achieved_at in best_entries.values():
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
                score.total_points for score, _ in best_entries.values()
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
            comparison = -1
        elif right_value is None:
            comparison = 1
        elif left_value < right_value:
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
