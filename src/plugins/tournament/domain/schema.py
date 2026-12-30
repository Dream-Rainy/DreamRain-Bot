from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .errors import RuleValidationError
from .formula import validate_formula

KEY_PATTERN = r"^[a-z][a-z0-9_]{0,31}$"
_VALID_SORT_SCALARS = frozenset(
    {"total_points", "task_count", "display_name", "last_achieved_at"}
)


def _validate_cron_field(field: str, minimum: int, maximum: int) -> None:
    field = field.strip()
    if not field:
        raise ValueError("cron 字段不能为空")
    for raw_part in field.split(","):
        part = raw_part.strip()
        if not part:
            raise ValueError(f"cron 字段包含空项: {field}")
        step = 1
        base = part
        if "/" in part:
            base, step_text = part.split("/", 1)
            if not step_text.isdigit() or int(step_text) <= 0:
                raise ValueError(f"cron 步长非法: {part}")
            step = int(step_text)
        if base == "*":
            start, end = minimum, maximum
        elif "-" in base:
            start_text, end_text = base.split("-", 1)
            if not start_text.isdigit() or not end_text.isdigit():
                raise ValueError(f"cron 范围非法: {part}")
            start, end = int(start_text), int(end_text)
        else:
            if not base.isdigit():
                raise ValueError(f"cron 数值非法: {part}")
            start = int(base)
            end = maximum if step > 1 else start
        if start < minimum or end > maximum or start > end:
            raise ValueError(f"cron 数值超出范围 [{minimum}, {maximum}]: {part}")


def _validate_cron_expression(expr: str) -> None:
    parts = expr.split()
    if len(parts) != 5:
        raise ValueError("cron 表达式必须包含 5 个字段")
    _validate_cron_field(parts[0], 0, 59)
    _validate_cron_field(parts[1], 0, 23)
    _validate_cron_field(parts[2], 1, 31)
    _validate_cron_field(parts[3], 1, 12)
    _validate_cron_field(parts[4], 0, 7)


class _RuleModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class InputFieldSpec(_RuleModel):
    key: str = Field(pattern=KEY_PATTERN)
    label: str
    field_type: Literal["enum", "number", "integer", "boolean"]
    required: bool = True
    options: list[str] | None = None
    min_value: float | None = None
    max_value: float | None = None

    @model_validator(mode="after")
    def _validate_bounds(self) -> InputFieldSpec:
        if self.field_type == "enum":
            if not self.options:
                raise ValueError("枚举字段必须提供非空 options")
            if len(set(self.options)) != len(self.options):
                raise ValueError("枚举字段 options 不能重复")
        if self.field_type in ("enum", "boolean"):
            if self.min_value is not None or self.max_value is not None:
                raise ValueError(f"{self.field_type} 字段不支持 min_value/max_value 边界")
        if self.min_value is not None and self.max_value is not None:
            if self.min_value > self.max_value:
                raise ValueError("min_value 不能大于 max_value")
        return self


class RangeRuleSpec(_RuleModel):
    min: float | None = None
    min_inclusive: bool = True
    max: float | None = None
    max_inclusive: bool = True
    value: float


class ScoreComponentSpec(_RuleModel):
    key: str = Field(pattern=KEY_PATTERN)
    label: str
    kind: Literal["lookup", "range_table", "linear", "formula"]
    source_field: str | None = None
    mapping: dict[str, float] | None = None
    rules: list[RangeRuleSpec] | None = None
    default: float | None = None
    offset: float = 0.0
    factor: float = 1.0
    clamp_min: float | None = None
    clamp_max: float | None = None
    precision: int | None = None
    expression: str | None = None

    @model_validator(mode="after")
    def _validate_kind_fields(self) -> ScoreComponentSpec:
        if self.kind == "lookup":
            if not self.source_field:
                raise ValueError("lookup 组件必须提供 source_field")
            if not self.mapping:
                raise ValueError("lookup 组件必须提供非空 mapping")
        elif self.kind == "range_table":
            if not self.source_field:
                raise ValueError("range_table 组件必须提供 source_field")
            if not self.rules:
                raise ValueError("range_table 组件必须提供非空 rules")
        elif self.kind == "linear":
            if not self.source_field:
                raise ValueError("linear 组件必须提供 source_field")
        elif not self.expression or not self.expression.strip():
            raise ValueError("formula 组件必须提供非空 expression")
        if self.precision is not None and self.precision < 0:
            raise ValueError("precision 不能为负数")
        if self.clamp_min is not None and self.clamp_max is not None:
            if self.clamp_min > self.clamp_max:
                raise ValueError("clamp_min 不能大于 clamp_max")
        return self


class ScoringSpec(_RuleModel):
    components: list[ScoreComponentSpec]
    total_formula: str | None = None
    tie_metrics: dict[str, str] = Field(default_factory=dict)

    @field_validator("components")
    @classmethod
    def _validate_components(cls, value: list[ScoreComponentSpec]) -> list[ScoreComponentSpec]:
        if not value:
            raise ValueError("components 不能为空")
        keys = [component.key for component in value]
        if len(set(keys)) != len(keys):
            raise ValueError("component key 必须唯一")
        return value


class ChartRefSpec(_RuleModel):
    game_code: str
    song_id: str
    chart_type: str | None = None
    level_index: int | None = None


class TaskSpec(_RuleModel):
    task_id: str
    title: str | None = None
    subtitle: str | None = None
    jacket_url: str | None = None
    chart_ref: ChartRefSpec | None = None
    input_fields_override: list[InputFieldSpec] | None = None
    scoring_override: ScoringSpec | None = None

    @field_validator("jacket_url")
    @classmethod
    def _validate_jacket_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if value.startswith(("http://", "https://")):
            return value
        if value.startswith("/") and not value.startswith("//"):
            return value
        raise ValueError("jacket_url 仅允许 http(s) 或受控相对路径")


class GameSpec(_RuleModel):
    game_id: str
    name: str
    provider_game_code: str | None = None
    weight: float = 1.0
    input_fields: list[InputFieldSpec]
    scoring: ScoringSpec


class TrackSpec(_RuleModel):
    track_id: str
    name: str
    allowed_game_ids: list[str] | None = None


class GameSelectionSpec(_RuleModel):
    min_games: int = 1
    max_games: int = 1
    allow_change_after_submit: bool = False
    duplicate_games_allowed: Literal[False] = False

    @model_validator(mode="after")
    def _validate_game_counts(self) -> GameSelectionSpec:
        if not 1 <= self.min_games <= self.max_games:
            raise ValueError("必须满足 1 <= min_games <= max_games")
        return self


class SubmissionPolicySpec(_RuleModel):
    quota_mode: Literal["unlimited", "updates_only", "all_submissions"] = "unlimited"
    quota_scope: Literal["participant_total", "per_game", "per_task"] = "participant_total"
    max_count: int | None = None
    require_higher_score: bool = False

    @model_validator(mode="after")
    def _validate_quota(self) -> SubmissionPolicySpec:
        if self.quota_mode != "unlimited":
            if self.max_count is None or self.max_count < 0:
                raise ValueError("非 unlimited 配额模式必须提供 max_count >= 0")
        return self


class SyncPolicySpec(_RuleModel):
    provider_id: str | None = None
    auto_sync_enabled: bool = False
    schedule_kind: Literal["interval", "cron"] | None = None
    interval_minutes: int | None = None
    cron_expr: str | None = None

    @model_validator(mode="after")
    def _validate_sync(self) -> SyncPolicySpec:
        if self.auto_sync_enabled:
            if not self.provider_id:
                raise ValueError("启用自动同步时必须提供 provider_id")
            if self.schedule_kind is None:
                raise ValueError("启用自动同步时必须提供 schedule_kind")
        if self.schedule_kind == "interval":
            if self.interval_minutes is None or self.interval_minutes < 5:
                raise ValueError("interval 调度必须提供 interval_minutes >= 5")
        elif self.schedule_kind == "cron":
            if not self.cron_expr or not self.cron_expr.strip():
                raise ValueError("cron 调度必须提供非空 cron_expr")
            _validate_cron_expression(self.cron_expr)
        return self


class AggregationSpec(_RuleModel):
    mode: Literal["sum", "top_n", "weighted_sum"] = "sum"
    top_n: int | None = None

    @model_validator(mode="after")
    def _validate_top_n(self) -> AggregationSpec:
        if self.mode == "top_n":
            if self.top_n is None or self.top_n < 1:
                raise ValueError("top_n 聚合必须提供 top_n >= 1")
        return self


class StageSpec(_RuleModel):
    stage_id: str
    name: str
    order: int = 1
    status: Literal["pending", "active", "frozen"] = "pending"
    start_time: datetime | None = None
    end_time: datetime | None = None
    game_selection: GameSelectionSpec = Field(default_factory=GameSelectionSpec)
    submission_policy: SubmissionPolicySpec = Field(default_factory=SubmissionPolicySpec)
    track_pools: dict[str, dict[str, list[TaskSpec]]]
    task_aggregation: AggregationSpec = Field(default_factory=AggregationSpec)
    game_aggregation: AggregationSpec = Field(default_factory=AggregationSpec)
    sync_policies: dict[str, SyncPolicySpec] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_time_window(self) -> StageSpec:
        if self.start_time is not None and self.end_time is not None:
            start = (
                self.start_time
                if self.start_time.tzinfo is not None
                else self.start_time.replace(tzinfo=timezone.utc)
            )
            end = (
                self.end_time
                if self.end_time.tzinfo is not None
                else self.end_time.replace(tzinfo=timezone.utc)
            )
            if start >= end:
                raise ValueError("start_time 必须早于 end_time")
        return self


class TeamAggregationSpec(_RuleModel):
    mode: Literal["sum_member_totals", "top_k_members", "best_per_task", "formula"] = (
        "sum_member_totals"
    )
    top_k: int | None = None
    formula: str | None = None

    @model_validator(mode="after")
    def _validate_mode_fields(self) -> TeamAggregationSpec:
        if self.mode == "top_k_members":
            if self.top_k is None or self.top_k < 1:
                raise ValueError("top_k_members 模式必须提供 top_k >= 1")
        elif self.mode == "formula":
            if not self.formula or not self.formula.strip():
                raise ValueError("formula 模式必须提供非空 formula")
        return self


class SortKeySpec(_RuleModel):
    field: str
    order: Literal["desc", "asc"] = "desc"


class CutoffSpec(_RuleModel):
    rank: int = Field(ge=1)
    label: str = "晋级线"


class LeaderboardSpec(_RuleModel):
    leaderboard_id: str
    title: str
    subject: Literal["participant", "team"] = "participant"
    stage_ids: list[str] = Field(min_length=1)
    track_id: str | None = None
    team_aggregation: TeamAggregationSpec | None = None
    sort_keys: list[SortKeySpec] = Field(
        default_factory=lambda: [SortKeySpec(field="total_points", order="desc")]
    )
    cutoff: CutoffSpec | None = None
    completion_requirement: Literal["none", "all_selected_games", "all_tasks"] = "none"


class ParticipationSpec(_RuleModel):
    mode: Literal["individual", "team", "hybrid"] = "individual"
    team_min_size: int = 1
    team_max_size: int = 4
    self_register: bool = True
    self_team_manage: bool = True

    @model_validator(mode="after")
    def _validate_team_sizes(self) -> ParticipationSpec:
        if not 1 <= self.team_min_size <= self.team_max_size:
            raise ValueError("必须满足 1 <= team_min_size <= team_max_size")
        return self


def _raw_formula_vars(fields: list[InputFieldSpec]) -> set[str]:
    return {
        field.key
        for field in fields
        if field.field_type in ("number", "integer", "boolean")
    }


def _validate_scoring(
    scoring: ScoringSpec,
    fields: list[InputFieldSpec],
    label: str,
) -> None:
    fields_by_key = {field.key: field for field in fields}
    raw_vars = _raw_formula_vars(fields)
    component_keys: set[str] = set()
    for component in scoring.components:
        if component.kind != "formula":
            source_spec = fields_by_key.get(component.source_field or "")
            if source_spec is None:
                raise ValueError(f"{label} 组件的 source_field 不存在: {component.source_field}")
            if component.kind in ("linear", "range_table") and source_spec.field_type not in (
                "number",
                "integer",
            ):
                raise ValueError(
                    f"{label} 的 {component.kind} 组件 {component.key} 只能引用数值型字段: {source_spec.key}"
                )
        else:
            try:
                validate_formula(component.expression or "", raw_vars | component_keys)
            except RuleValidationError as exc:
                raise ValueError(f"{label} 组件 {component.key} 公式非法: {exc}") from exc
        component_keys.add(component.key)
    total_vars = raw_vars | component_keys
    if scoring.total_formula is not None:
        try:
            validate_formula(scoring.total_formula, total_vars)
        except RuleValidationError as exc:
            raise ValueError(f"{label} total_formula 非法: {exc}") from exc
    for metric, expression in scoring.tie_metrics.items():
        try:
            validate_formula(expression, total_vars)
        except RuleValidationError as exc:
            raise ValueError(f"{label} tie_metrics.{metric} 非法: {exc}") from exc


class RuleSpec(_RuleModel):
    schema_version: Literal[1] = 1
    participation: ParticipationSpec = Field(default_factory=ParticipationSpec)
    games: list[GameSpec] = Field(min_length=1)
    tracks: list[TrackSpec] = Field(
        default_factory=lambda: [TrackSpec(track_id="default", name="默认赛道")]
    )
    stages: list[StageSpec] = Field(min_length=1)
    leaderboards: list[LeaderboardSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_references(self) -> RuleSpec:
        game_ids = [game.game_id for game in self.games]
        if len(set(game_ids)) != len(game_ids):
            raise ValueError("game_id 必须唯一")
        games_by_id = {game.game_id: game for game in self.games}

        track_ids = [track.track_id for track in self.tracks]
        if len(set(track_ids)) != len(track_ids):
            raise ValueError("track_id 必须唯一")
        track_id_set = set(track_ids)
        for track in self.tracks:
            for game_id in track.allowed_game_ids or []:
                if game_id not in games_by_id:
                    raise ValueError(f"赛道 {track.track_id} 引用了不存在的游戏: {game_id}")

        stage_ids = [stage.stage_id for stage in self.stages]
        if len(set(stage_ids)) != len(stage_ids):
            raise ValueError("stage_id 必须唯一")
        stage_id_set = set(stage_ids)

        leaderboard_ids = [leaderboard.leaderboard_id for leaderboard in self.leaderboards]
        if len(set(leaderboard_ids)) != len(leaderboard_ids):
            raise ValueError("leaderboard_id 必须唯一")

        for game in self.games:
            field_keys = [field.key for field in game.input_fields]
            if len(set(field_keys)) != len(field_keys):
                raise ValueError(f"游戏 {game.game_id} 的 input_fields key 必须唯一")
            _validate_scoring(game.scoring, game.input_fields, f"游戏 {game.game_id}")

        task_keys: set[tuple[str, str, str, str]] = set()
        for stage in self.stages:
            for game_id in stage.sync_policies:
                if game_id not in games_by_id:
                    raise ValueError(
                        f"阶段 {stage.stage_id} 的同步策略引用了不存在的游戏: {game_id}"
                    )
            for track_id, game_pools in stage.track_pools.items():
                if track_id not in track_id_set:
                    raise ValueError(f"阶段 {stage.stage_id} 引用了不存在的赛道: {track_id}")
                track = self.get_track(track_id)
                for game_id, tasks in game_pools.items():
                    if game_id not in games_by_id:
                        raise ValueError(f"阶段 {stage.stage_id} 引用了不存在的游戏: {game_id}")
                    if track.allowed_game_ids is not None and game_id not in track.allowed_game_ids:
                        raise ValueError(
                            f"赛道 {track_id} 不允许使用游戏: {game_id}"
                        )
                    for task in tasks:
                        task_key = (stage.stage_id, track_id, game_id, task.task_id)
                        if task_key in task_keys:
                            raise ValueError(f"任务 ID 在同一阶段/赛道/游戏内重复: {task.task_id}")
                        task_keys.add(task_key)
                        game = games_by_id[game_id]
                        fields = (
                            task.input_fields_override
                            if task.input_fields_override is not None
                            else game.input_fields
                        )
                        field_keys = [field.key for field in fields]
                        if len(set(field_keys)) != len(field_keys):
                            raise ValueError(f"任务 {task.task_id} 的 input_fields key 必须唯一")
                        scoring = task.scoring_override or game.scoring
                        _validate_scoring(scoring, fields, f"任务 {task.task_id}")

        for leaderboard in self.leaderboards:
            for stage_id in leaderboard.stage_ids:
                if stage_id not in stage_id_set:
                    raise ValueError(
                        f"榜单 {leaderboard.leaderboard_id} 引用了不存在的阶段: {stage_id}"
                    )
            if leaderboard.track_id is not None and leaderboard.track_id not in track_id_set:
                raise ValueError(
                    f"榜单 {leaderboard.leaderboard_id} 引用了不存在的赛道: {leaderboard.track_id}"
                )
            for sort_key in leaderboard.sort_keys:
                field_name = sort_key.field
                valid_sort = (
                    field_name in _VALID_SORT_SCALARS
                    or (field_name.startswith("raw_sum.") and len(field_name) > len("raw_sum."))
                    or (field_name.startswith("tie_sum.") and len(field_name) > len("tie_sum."))
                )
                if not valid_sort:
                    raise ValueError(
                        f"榜单 {leaderboard.leaderboard_id} 包含不支持的排序字段: {field_name}"
                    )
            aggregation = leaderboard.team_aggregation
            if leaderboard.subject == "team" and aggregation is not None:
                if aggregation.mode == "formula":
                    try:
                        validate_formula(
                            aggregation.formula or "",
                            {
                                "member_sum",
                                "member_avg",
                                "member_max",
                                "best_per_task_sum",
                                "member_count",
                            },
                        )
                    except RuleValidationError as exc:
                        raise ValueError(
                            f"榜单 {leaderboard.leaderboard_id} 团队公式非法: {exc}"
                        ) from exc
        return self

    def get_game(self, game_id: str) -> GameSpec:
        for game in self.games:
            if game.game_id == game_id:
                return game
        raise KeyError(f"游戏不存在: {game_id}")

    def get_track(self, track_id: str) -> TrackSpec:
        for track in self.tracks:
            if track.track_id == track_id:
                return track
        raise KeyError(f"赛道不存在: {track_id}")

    def get_stage(self, stage_id: str) -> StageSpec:
        for stage in self.stages:
            if stage.stage_id == stage_id:
                return stage
        raise KeyError(f"阶段不存在: {stage_id}")

    def get_task(self, stage_id: str, track_id: str, game_id: str, task_id: str) -> TaskSpec:
        stage = self.get_stage(stage_id)
        try:
            tasks = stage.track_pools[track_id][game_id]
        except KeyError as exc:
            raise KeyError(
                f"阶段 {stage_id} 赛道 {track_id} 游戏 {game_id} 不存在"
            ) from exc
        for task in tasks:
            if task.task_id == task_id:
                return task
        raise KeyError(f"任务不存在: {task_id}")

    def get_leaderboard(self, leaderboard_id: str) -> LeaderboardSpec:
        for leaderboard in self.leaderboards:
            if leaderboard.leaderboard_id == leaderboard_id:
                return leaderboard
        raise KeyError(f"榜单不存在: {leaderboard_id}")
