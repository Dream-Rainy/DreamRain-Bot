from __future__ import annotations

from datetime import datetime

import pytest
from pydantic import ValidationError

from src.plugins.tournament.domain.schema import (
    GameSelectionSpec,
    GameSpec,
    InputFieldSpec,
    LeaderboardSpec,
    ParticipationSpec,
    RangeRuleSpec,
    RuleSpec,
    ScoreComponentSpec,
    ScoringSpec,
    StageSpec,
    SubmissionPolicySpec,
    SyncPolicySpec,
    TaskSpec,
    TrackSpec,
)


def _input_fields() -> list[InputFieldSpec]:
    return [
        InputFieldSpec(
            key="difficulty",
            label="难度",
            field_type="enum",
            options=["1", "2", "3", "4"],
        ),
        InputFieldSpec(key="score", label="分数", field_type="number", min_value=0, max_value=101),
    ]


def _scoring() -> ScoringSpec:
    return ScoringSpec(
        components=[
            ScoreComponentSpec(
                key="diff_pt",
                label="难度底分",
                kind="lookup",
                source_field="difficulty",
                mapping={"1": 1, "2": 2, "3": 3, "4": 4},
            ),
            ScoreComponentSpec(
                key="score_pt",
                label="分数底分",
                kind="range_table",
                source_field="score",
                rules=[
                    RangeRuleSpec(min=100, value=4),
                    RangeRuleSpec(min=98, value=3),
                    RangeRuleSpec(min=95, value=2),
                    RangeRuleSpec(min=0, value=1),
                ],
            ),
        ],
        tie_metrics={"accuracy": "score * 2"},
    )


def _game(game_id: str = "maimai") -> GameSpec:
    return GameSpec(
        game_id=game_id,
        name=game_id.upper(),
        input_fields=_input_fields(),
        scoring=_scoring(),
    )


def _stage(stage_id: str = "qualifier", track_id: str = "default") -> StageSpec:
    return StageSpec(
        stage_id=stage_id,
        name="预选赛",
        order=1,
        status="active",
        track_pools={
            track_id: {
                "maimai": [
                    TaskSpec(task_id="song_1", title="课题曲 1"),
                    TaskSpec(task_id="song_2"),
                    TaskSpec(task_id="song_3"),
                ]
            }
        },
    )


def _rule() -> RuleSpec:
    return RuleSpec(
        games=[_game(), _game("chunithm")],
        tracks=[TrackSpec(track_id="default", name="默认赛道")],
        stages=[_stage()],
        leaderboards=[
            LeaderboardSpec(
                leaderboard_id="qualifier_board",
                title="预选榜",
                stage_ids=["qualifier"],
                track_id="default",
            )
        ],
    )


class TestFieldAndComponentValidation:
    def test_should_reject_enum_field_when_options_are_missing_or_duplicated(self) -> None:
        # Arrange
        invalid_options = [None, [], ["1", "1"]]

        # Act & Assert
        for options in invalid_options:
            with pytest.raises(ValidationError):
                InputFieldSpec(key="difficulty", label="难度", field_type="enum", options=options)
        with pytest.raises(ValidationError):
            InputFieldSpec(key="difficulty", label="难度", field_type="enum")

    def test_should_reject_invalid_field_key_and_reversed_range(self) -> None:
        # Arrange
        invalid_key = {"key": "Score", "label": "分数", "field_type": "number"}
        invalid_range = {
            "key": "score",
            "label": "分数",
            "field_type": "number",
            "min_value": 10,
            "max_value": 5,
        }

        # Act & Assert
        with pytest.raises(ValidationError):
            InputFieldSpec.model_validate(invalid_key)
        with pytest.raises(ValidationError):
            InputFieldSpec.model_validate(invalid_range)

    @pytest.mark.parametrize(
        "payload",
        [
            {"key": "diff_pt", "label": "难度", "kind": "lookup"},
            {"key": "score_pt", "label": "分数", "kind": "range_table", "source_field": "score"},
            {"key": "linear_pt", "label": "线性", "kind": "linear"},
            {"key": "formula_pt", "label": "公式", "kind": "formula"},
        ],
    )
    def test_should_reject_component_when_kind_required_field_is_missing(self, payload: dict[str, object]) -> None:
        # Arrange
        component_payload = payload

        # Act
        with pytest.raises(ValidationError):
            ScoreComponentSpec.model_validate(component_payload)

        # Assert
        assert True

    def test_should_reject_duplicate_component_keys_when_scoring_is_built(self) -> None:
        # Arrange
        component = ScoreComponentSpec(
            key="diff_pt",
            label="难度",
            kind="lookup",
            source_field="difficulty",
            mapping={"1": 1},
        )

        # Act
        with pytest.raises(ValidationError):
            ScoringSpec(components=[component, component])

        # Assert
        assert True

    def test_should_reject_unknown_field_when_rule_model_uses_extra_forbid(self) -> None:
        # Arrange
        payload = {
            "components": [
                {
                    "key": "base",
                    "label": "底分",
                    "kind": "formula",
                    "expression": "1",
                }
            ],
            "unexpected": True,
        }

        # Act
        with pytest.raises(ValidationError):
            ScoringSpec.model_validate(payload)

        # Assert
        assert True


class TestPolicyValidation:
    def test_should_reject_game_selection_when_min_exceeds_max(self) -> None:
        # Arrange
        payload = {"min_games": 4, "max_games": 3}

        # Act
        with pytest.raises(ValidationError):
            GameSelectionSpec(**payload)

        # Assert
        assert True

    def test_should_reject_quota_mode_when_max_count_is_missing(self) -> None:
        # Arrange
        payload = {"quota_mode": "updates_only", "max_count": None}

        # Act
        with pytest.raises(ValidationError):
            SubmissionPolicySpec(**payload)

        # Assert
        assert True

    @pytest.mark.parametrize(
        "payload",
        [
            {"schedule_kind": "interval", "interval_minutes": 4},
            {"schedule_kind": "cron", "cron_expr": "  "},
            {"auto_sync_enabled": True},
        ],
    )
    def test_should_reject_sync_policy_when_schedule_is_incomplete(self, payload: dict[str, object]) -> None:
        # Arrange
        policy_payload = payload

        # Act
        with pytest.raises(ValidationError):
            SyncPolicySpec.model_validate(policy_payload)

        # Assert
        assert True

    def test_should_reject_participation_when_team_sizes_are_invalid(self) -> None:
        # Arrange
        payload = {"team_min_size": 5, "team_max_size": 4}

        # Act
        with pytest.raises(ValidationError):
            ParticipationSpec(**payload)

        # Assert
        assert True


class TestTaskAndRuleValidation:
    def test_should_accept_safe_jacket_urls_and_reject_data_uri(self) -> None:
        # Arrange
        safe_urls = ["https://example.com/a.png", "http://example.com/a.png", "/static/a.png"]
        unsafe_url = "data:image/png;base64,AAAA"

        # Act & Assert
        for url in safe_urls:
            assert TaskSpec(task_id="song", jacket_url=url).jacket_url == url
        with pytest.raises(ValidationError):
            TaskSpec(task_id="song", jacket_url=unsafe_url)

    def test_should_reject_rule_when_ids_and_references_are_inconsistent(self) -> None:
        # Arrange
        payload = _rule().model_dump()
        payload["games"].append(payload["games"][0])
        payload["stages"][0]["track_pools"]["default"]["unknown_game"] = [
            {"task_id": "song"}
        ]

        # Act
        with pytest.raises(ValidationError):
            RuleSpec.model_validate(payload)

        # Assert
        assert True

    def test_should_reject_unknown_component_source_field_when_rule_is_built(self) -> None:
        # Arrange
        payload = _rule().model_dump()
        payload["games"][0]["scoring"]["components"][0]["source_field"] = "missing_field"

        # Act
        with pytest.raises(ValidationError):
            RuleSpec.model_validate(payload)

        # Assert
        assert True

    def test_should_reject_invalid_total_or_tie_formula_when_rule_is_built(self) -> None:
        # Arrange
        payload = _rule().model_dump()
        payload["games"][0]["scoring"]["total_formula"] = "import(os)"
        payload["games"][0]["scoring"]["tie_metrics"] = {"accuracy": "unknown_metric"}

        # Act
        with pytest.raises(ValidationError) as exc_info:
            RuleSpec.model_validate(payload)

        # Assert
        assert "total_formula" in str(exc_info.value) or "tie_metrics" in str(exc_info.value)

    def test_should_resolve_helper_lookups_when_rule_is_valid(self) -> None:
        # Arrange
        rule = _rule()

        # Act
        game = rule.get_game("maimai")
        track = rule.get_track("default")
        stage = rule.get_stage("qualifier")
        task = rule.get_task("qualifier", "default", "maimai", "song_1")
        board = rule.get_leaderboard("qualifier_board")

        # Assert
        assert (game.game_id, track.track_id, stage.stage_id, task.task_id, board.leaderboard_id) == (
            "maimai",
            "default",
            "qualifier",
            "song_1",
            "qualifier_board",
        )

    def test_should_reject_stage_when_start_is_not_before_end(self) -> None:
        # Arrange
        payload = _stage().model_dump()
        payload["start_time"] = datetime(2026, 1, 2, 12, 0)
        payload["end_time"] = datetime(2026, 1, 1, 12, 0)

        # Act
        with pytest.raises(ValidationError):
            StageSpec.model_validate(payload)

        # Assert
        assert True

    def test_should_reject_task_duplicate_when_same_stage_track_game_repeats_id(self) -> None:
        # Arrange
        payload = _rule().model_dump()
        payload["stages"][0]["track_pools"]["default"]["maimai"].append({"task_id": "song_1"})

        # Act
        with pytest.raises(ValidationError):
            RuleSpec.model_validate(payload)

        # Assert
        assert True

    def test_should_reject_invalid_bounds_mixed_tz_nan_sort_keys_source_type_and_bad_cron(
        self,
    ) -> None:
        from datetime import timezone

        # 1. min_value / max_value forbidden on enum and boolean fields
        with pytest.raises(ValidationError):
            InputFieldSpec(key="grade", label="评级", field_type="enum", options=["S", "A"], min_value=0)
        with pytest.raises(ValidationError):
            InputFieldSpec(key="fc", label="全连", field_type="boolean", max_value=1)

        # 2. Mixed naive/aware datetimes in StageSpec: valid range succeeds, reversed raises ValidationError (not TypeError)
        valid_stage = _stage().model_dump()
        valid_stage["start_time"] = datetime(2026, 5, 1, 0, 0, tzinfo=timezone.utc)
        valid_stage["end_time"] = datetime(2026, 5, 2, 0, 0)
        assert StageSpec.model_validate(valid_stage).stage_id == "qualifier"

        reversed_stage = _stage().model_dump()
        reversed_stage["start_time"] = datetime(2026, 5, 2, 0, 0, tzinfo=timezone.utc)
        reversed_stage["end_time"] = datetime(2026, 5, 1, 0, 0)
        with pytest.raises(ValidationError):
            StageSpec.model_validate(reversed_stage)

        # 3. Non-finite floats rejected by _RuleModel
        nan_rule = _rule().model_dump()
        nan_rule["games"][0]["weight"] = float("nan")
        with pytest.raises(ValidationError):
            RuleSpec.model_validate(nan_rule)

        # 4. Unknown or empty-suffix sort_keys rejected
        for bad_field in ("points", "raw_sum.", "tie_sum."):
            bad_sort = _rule().model_dump()
            bad_sort["leaderboards"][0]["sort_keys"] = [{"field": bad_field, "order": "desc"}]
            with pytest.raises(ValidationError):
                RuleSpec.model_validate(bad_sort)

        # 5. linear / range_table pointing at enum field rejected
        bad_source = _rule().model_dump()
        bad_source["games"][0]["scoring"]["components"] = [
            {
                "key": "lin",
                "label": "线性",
                "kind": "linear",
                "source_field": "difficulty",
                "factor": 1.0,
            }
        ]
        with pytest.raises(ValidationError):
            RuleSpec.model_validate(bad_source)

        # 6. Invalid cron expression or auto_sync_enabled without schedule_kind rejected
        with pytest.raises(ValidationError):
            SyncPolicySpec(provider_id="mock", auto_sync_enabled=True, schedule_kind="cron", cron_expr="99 * * * *")
        with pytest.raises(ValidationError):
            SyncPolicySpec(provider_id="mock", auto_sync_enabled=True, schedule_kind=None)
