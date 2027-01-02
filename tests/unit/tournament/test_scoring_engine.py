from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from src.plugins.tournament.domain.errors import (
    QuotaExceededError,
    ScoreValidationError,
)
from src.plugins.tournament.domain.schema import (
    AggregationSpec,
    CutoffSpec,
    GameSelectionSpec,
    GameSpec,
    InputFieldSpec,
    LeaderboardSpec,
    RangeRuleSpec,
    RuleSpec,
    ScoreComponentSpec,
    ScoringSpec,
    StageSpec,
    SubmissionPolicySpec,
    TaskSpec,
    TeamAggregationSpec,
    TrackSpec,
)
from src.plugins.tournament.domain.scoring import (
    ComputedTaskScore,
    ParticipantInfo,
    ScoreRecordInput,
    StageEntryInfo,
    TeamInfo,
    check_quota_and_update_eligibility,
    compute_leaderboard,
    compute_participant_stage_summary,
    compute_task_score,
    validate_raw_payload,
)


def _fields() -> list[InputFieldSpec]:
    return [
        InputFieldSpec(
            key="difficulty",
            label="难度",
            field_type="enum",
            options=["1", "2", "3", "4"],
        ),
        InputFieldSpec(key="score", label="分数", field_type="number", min_value=0, max_value=101),
    ]


def _component_scoring() -> ScoringSpec:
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


def _eight_pick_three_rule() -> RuleSpec:
    games = [
        GameSpec(
            game_id=f"game_{index}",
            name=f"GAME {index}",
            input_fields=_fields(),
            scoring=_component_scoring(),
        )
        for index in range(1, 9)
    ]
    pools = {
        f"game_{index}": [TaskSpec(task_id=f"song_{song}") for song in range(1, 4)]
        for index in range(1, 9)
    }
    return RuleSpec(
        games=games,
        tracks=[TrackSpec(track_id="default", name="默认赛道")],
        stages=[
            StageSpec(
                stage_id="qualifier",
                name="预选赛",
                status="active",
                track_pools={"default": pools},
                submission_policy=SubmissionPolicySpec(
                    quota_mode="updates_only",
                    quota_scope="participant_total",
                    max_count=3,
                ),
            )
        ],
        leaderboards=[
            LeaderboardSpec(
                leaderboard_id="qualifier_board",
                title="预选榜",
                stage_ids=["qualifier"],
                track_id="default",
            )
        ],
    )


class TestRawPayloadAndComponents:
    def test_should_reject_payload_when_bool_or_unknown_field_is_supplied(self) -> None:
        # Arrange
        fields = [
            InputFieldSpec(key="score", label="分数", field_type="number"),
            InputFieldSpec(key="play_count", label="次数", field_type="integer"),
        ]
        invalid_payloads = [
            {"score": True},
            {"score": 90, "play_count": True},
            {"score": 90, "unknown": 1},
        ]

        # Act & Assert
        for payload in invalid_payloads:
            with pytest.raises(ScoreValidationError):
                validate_raw_payload(payload, fields)

    def test_should_compute_all_component_kinds_when_payload_is_valid(self) -> None:
        # Arrange
        game = GameSpec(
            game_id="maimai",
            name="maimai",
            input_fields=_fields(),
            scoring=ScoringSpec(
                components=[
                    ScoreComponentSpec(
                        key="diff_pt",
                        label="难度",
                        kind="lookup",
                        source_field="difficulty",
                        mapping={"1": 1, "2": 2, "3": 3, "4": 4},
                    ),
                    ScoreComponentSpec(
                        key="score_pt",
                        label="分段",
                        kind="range_table",
                        source_field="score",
                        rules=[
                            RangeRuleSpec(min=100, value=4),
                            RangeRuleSpec(min=98, value=3),
                            RangeRuleSpec(min=95, value=2),
                            RangeRuleSpec(min=0, value=1),
                        ],
                    ),
                    ScoreComponentSpec(
                        key="linear_pt",
                        label="线性",
                        kind="linear",
                        source_field="score",
                        factor=0.5,
                        offset=1,
                        clamp_max=20,
                        precision=1,
                    ),
                    ScoreComponentSpec(
                        key="bonus_pt",
                        label="公式",
                        kind="formula",
                        expression="min(5, diff_pt + score_pt)",
                    ),
                ],
                total_formula="diff_pt + score_pt + linear_pt + bonus_pt",
                tie_metrics={"accuracy": "score * 2"},
            ),
        )
        task = TaskSpec(task_id="song_1")

        # Act
        score = compute_task_score({"difficulty": "4", "score": 99}, game, task)

        # Assert
        assert score.components == {
            "diff_pt": 4.0,
            "score_pt": 3.0,
            "linear_pt": 20.0,
            "bonus_pt": 5.0,
        }
        assert score.total_points == pytest.approx(32.0)
        assert score.tie_metrics == {"accuracy": pytest.approx(198.0)}


class TestEightPickThreeScenario:
    def test_should_sum_eighteen_component_points_when_nine_tasks_are_scored(self) -> None:
        # Arrange
        rule = _eight_pick_three_rule()
        selected_games = ["game_1", "game_2", "game_3"]
        records: list[ScoreRecordInput] = []
        for game_id in selected_games:
            for song in range(1, 4):
                task = rule.get_task("qualifier", "default", game_id, f"song_{song}")
                score = compute_task_score(
                    {"difficulty": "1", "score": 94},
                    rule.get_game(game_id),
                    task,
                )
                records.append(
                    ScoreRecordInput(
                        participant_id="p1",
                        stage_id="qualifier",
                        game_id=game_id,
                        task_id=task.task_id,
                        task_score=score,
                        raw_payload=dict(score.raw_payload),
                        track_id="default",
                    )
                )
        entry = StageEntryInfo(
            participant_id="p1",
            stage_id="qualifier",
            selected_game_ids=selected_games,
            track_id="default",
        )

        # Act
        summary = compute_participant_stage_summary(rule, "qualifier", entry, records)

        # Assert
        assert summary.total_points == pytest.approx(18.0)
        assert summary.task_count == 9
        assert summary.raw_sum["score"] == pytest.approx(846.0)
        assert summary.tie_sum["accuracy"] == pytest.approx(1692.0)
        assert {game_id: game.total_points for game_id, game in summary.game_scores.items()} == {
            "game_1": 6.0,
            "game_2": 6.0,
            "game_3": 6.0,
        }

    def test_should_allow_three_updates_and_reject_fourth_when_updates_only_quota(self) -> None:
        # Arrange
        rule = _eight_pick_three_rule()
        policy = rule.get_stage("qualifier").submission_policy
        initial = compute_task_score(
            {"difficulty": "1", "score": 100},
            rule.get_game("game_1"),
            rule.get_task("qualifier", "default", "game_1", "song_1"),
        )
        used_quota = 0

        # Act
        for _ in range(9):
            result = check_quota_and_update_eligibility(
                policy,
                existing_score=None,
                new_score=initial,
                used_quota_count=used_quota,
            )
            assert result.action == "create"
            assert result.counts_toward_quota is False
            assert result.remaining_quota_after == 3

        updated = compute_task_score(
            {"difficulty": "2", "score": 100},
            rule.get_game("game_1"),
            rule.get_task("qualifier", "default", "game_1", "song_1"),
        )
        for expected_remaining in (2, 1, 0):
            result = check_quota_and_update_eligibility(
                policy,
                existing_score=initial,
                new_score=updated,
                used_quota_count=used_quota,
            )
            assert result.action == "update"
            assert result.counts_toward_quota is True
            assert result.remaining_quota_after == expected_remaining
            used_quota += 1

        # Assert
        with pytest.raises(QuotaExceededError):
            check_quota_and_update_eligibility(
                policy,
                existing_score=initial,
                new_score=updated,
                used_quota_count=used_quota,
            )

    def test_should_reject_update_when_new_total_is_not_higher(self) -> None:
        # Arrange
        policy = SubmissionPolicySpec(require_higher_score=True)
        existing = ComputedTaskScore(
            task_id="song_1",
            game_id="game_1",
            components={"base": 10.0},
            total_points=10.0,
            tie_metrics={"accuracy": 100.0},
        )
        lower = ComputedTaskScore(
            task_id="song_1",
            game_id="game_1",
            components={"base": 9.0},
            total_points=10.0,
            tie_metrics={"accuracy": 99.0},
        )

        # Act
        with pytest.raises(ScoreValidationError):
            check_quota_and_update_eligibility(
                policy,
                existing_score=existing,
                new_score=lower,
                used_quota_count=0,
            )

        # Assert
        higher = ComputedTaskScore(
            task_id="song_1",
            game_id="game_1",
            components={"base": 11.0},
            total_points=10.0,
            tie_metrics={"accuracy": 101.0},
        )
        assert (
            check_quota_and_update_eligibility(
                policy,
                existing_score=existing,
                new_score=higher,
                used_quota_count=0,
            ).action
            == "update"
        )

    def test_should_count_every_submission_and_override_when_requested(self) -> None:
        # Arrange
        policy = SubmissionPolicySpec(quota_mode="all_submissions", max_count=2)
        score = ComputedTaskScore("song_1", "game_1", {"base": 10.0}, 10.0)

        # Act
        create_result = check_quota_and_update_eligibility(
            policy,
            existing_score=None,
            new_score=score,
            used_quota_count=0,
        )
        update_result = check_quota_and_update_eligibility(
            policy,
            existing_score=score,
            new_score=score,
            used_quota_count=1,
        )
        override_free = check_quota_and_update_eligibility(
            policy,
            existing_score=score,
            new_score=score,
            used_quota_count=2,
            is_override=True,
        )
        override_counted = check_quota_and_update_eligibility(
            policy,
            existing_score=score,
            new_score=score,
            used_quota_count=1,
            is_override=True,
            override_counts_quota=True,
        )

        # Assert
        assert (create_result.counts_toward_quota, create_result.remaining_quota_after) == (True, 1)
        assert (update_result.counts_toward_quota, update_result.remaining_quota_after) == (True, 0)
        assert (override_free.counts_toward_quota, override_free.remaining_quota_after) == (False, 0)
        assert (
            override_counted.counts_toward_quota,
            override_counted.remaining_quota_after,
        ) == (True, 0)


class TestSummaryAndLeaderboard:
    def test_should_apply_task_and_game_top_n_aggregation_when_configured(self) -> None:
        # Arrange
        rule = RuleSpec(
            games=[
                GameSpec(
                    game_id="game_1",
                    name="GAME 1",
                    input_fields=_fields(),
                    scoring=ScoringSpec(
                        components=[
                            ScoreComponentSpec(
                                key="base",
                                label="底分",
                                kind="formula",
                                expression="score",
                            )
                        ]
                    ),
                ),
                GameSpec(
                    game_id="game_2",
                    name="GAME 2",
                    input_fields=_fields(),
                    scoring=ScoringSpec(
                        components=[
                            ScoreComponentSpec(
                                key="base",
                                label="底分",
                                kind="formula",
                                expression="score",
                            )
                        ]
                    ),
                ),
            ],
            tracks=[TrackSpec(track_id="default", name="默认赛道")],
            stages=[
                StageSpec(
                    stage_id="s1",
                    name="阶段",
                    track_pools={
                        "default": {
                            "game_1": [
                                TaskSpec(task_id="t1"),
                                TaskSpec(task_id="t2"),
                                TaskSpec(task_id="t3"),
                            ],
                            "game_2": [TaskSpec(task_id="t4")],
                        }
                    },
                    task_aggregation=AggregationSpec(mode="top_n", top_n=2),
                    game_aggregation=AggregationSpec(mode="top_n", top_n=1),
                )
            ],
        )
        entry = StageEntryInfo(
            participant_id="p1",
            stage_id="s1",
            selected_game_ids=["game_1", "game_2"],
            track_id="default",
        )
        scores = [("game_1", "t1", 10), ("game_1", "t2", 20), ("game_1", "t3", 30), ("game_2", "t4", 100)]

        # Act
        summary = compute_participant_stage_summary(
            rule,
            "s1",
            entry,
            [
                ScoreRecordInput(
                    participant_id="p1",
                    stage_id="s1",
                    game_id=game_id,
                    task_id=task_id,
                    raw_payload={"difficulty": "1", "score": score},
                    track_id="default",
                )
                for game_id, task_id, score in scores
            ],
        )

        # Assert
        assert summary.game_scores["game_1"].total_points == pytest.approx(50.0)
        assert summary.game_scores["game_2"].total_points == pytest.approx(100.0)
        assert summary.total_points == pytest.approx(100.0)
        assert summary.task_count == 1
        assert summary.raw_sum == {"score": pytest.approx(100.0)}

    def test_should_apply_game_weights_when_weighted_sum_is_configured(self) -> None:
        # Arrange
        rule = RuleSpec(
            games=[
                GameSpec(
                    game_id="game_1",
                    name="GAME 1",
                    weight=1.5,
                    input_fields=_fields(),
                    scoring=ScoringSpec(
                        components=[
                            ScoreComponentSpec(
                                key="base",
                                label="底分",
                                kind="formula",
                                expression="score",
                            )
                        ]
                    ),
                ),
                GameSpec(
                    game_id="game_2",
                    name="GAME 2",
                    weight=0.5,
                    input_fields=_fields(),
                    scoring=ScoringSpec(
                        components=[
                            ScoreComponentSpec(
                                key="base",
                                label="底分",
                                kind="formula",
                                expression="score",
                            )
                        ]
                    ),
                ),
            ],
            tracks=[TrackSpec(track_id="default", name="默认赛道")],
            stages=[
                StageSpec(
                    stage_id="s1",
                    name="阶段",
                    track_pools={
                        "default": {
                            "game_1": [TaskSpec(task_id="t1")],
                            "game_2": [TaskSpec(task_id="t2")],
                        }
                    },
                    game_aggregation=AggregationSpec(mode="weighted_sum"),
                )
            ],
        )
        entry = StageEntryInfo(
            participant_id="p1",
            stage_id="s1",
            selected_game_ids=["game_1", "game_2"],
            track_id="default",
        )
        records = [
            ScoreRecordInput(
                participant_id="p1",
                stage_id="s1",
                game_id="game_1",
                task_id="t1",
                task_score=ComputedTaskScore("t1", "game_1", {"base": 60.0}, 60.0),
                track_id="default",
            ),
            ScoreRecordInput(
                participant_id="p1",
                stage_id="s1",
                game_id="game_2",
                task_id="t2",
                task_score=ComputedTaskScore("t2", "game_2", {"base": 100.0}, 100.0),
                track_id="default",
            ),
        ]

        # Act
        summary = compute_participant_stage_summary(rule, "s1", entry, records)

        # Assert
        assert summary.total_points == pytest.approx(140.0)
        assert summary.task_count == 2

    def test_should_filter_multi_stage_leaderboard_by_track_when_track_id_is_set(self) -> None:
        # Arrange
        rule = RuleSpec(
            games=[
                GameSpec(
                    game_id="maimai",
                    name="maimai",
                    input_fields=_fields(),
                    scoring=ScoringSpec(
                        components=[
                            ScoreComponentSpec(
                                key="base",
                                label="底分",
                                kind="formula",
                                expression="score",
                            )
                        ]
                    ),
                )
            ],
            tracks=[
                TrackSpec(track_id="main", name="主赛道"),
                TrackSpec(track_id="side", name="副赛道"),
            ],
            stages=[
                StageSpec(
                    stage_id="s1",
                    name="阶段一",
                    track_pools={
                        "main": {"maimai": [TaskSpec(task_id="main_1")]},
                        "side": {"maimai": [TaskSpec(task_id="side_1")]},
                    },
                ),
                StageSpec(
                    stage_id="s2",
                    name="阶段二",
                    track_pools={
                        "main": {"maimai": [TaskSpec(task_id="main_2")]},
                        "side": {"maimai": [TaskSpec(task_id="side_2")]},
                    },
                ),
            ],
            leaderboards=[
                LeaderboardSpec(
                    leaderboard_id="main_board",
                    title="主赛道总榜",
                    stage_ids=["s1", "s2"],
                    track_id="main",
                )
            ],
        )
        participant = ParticipantInfo(participant_id="p1", display_name="选手一")
        entries = [
            StageEntryInfo(
                participant_id="p1",
                stage_id="s1",
                selected_game_ids=["maimai"],
                track_id="main",
            ),
            StageEntryInfo(
                participant_id="p1",
                stage_id="s1",
                selected_game_ids=["maimai"],
                track_id="side",
            ),
            StageEntryInfo(
                participant_id="p1",
                stage_id="s2",
                selected_game_ids=["maimai"],
                track_id="main",
            ),
            StageEntryInfo(
                participant_id="p1",
                stage_id="s2",
                selected_game_ids=["maimai"],
                track_id="side",
            ),
        ]
        records = [
            ScoreRecordInput(
                participant_id="p1",
                stage_id="s1",
                game_id="maimai",
                task_id="main_1",
                task_score=ComputedTaskScore("main_1", "maimai", {"base": 10.0}, 10.0),
                track_id="main",
            ),
            ScoreRecordInput(
                participant_id="p1",
                stage_id="s1",
                game_id="maimai",
                task_id="side_1",
                task_score=ComputedTaskScore("side_1", "maimai", {"base": 100.0}, 100.0),
                track_id="side",
            ),
            ScoreRecordInput(
                participant_id="p1",
                stage_id="s2",
                game_id="maimai",
                task_id="main_2",
                task_score=ComputedTaskScore("main_2", "maimai", {"base": 20.0}, 20.0),
                track_id="main",
            ),
            ScoreRecordInput(
                participant_id="p1",
                stage_id="s2",
                game_id="maimai",
                task_id="side_2",
                task_score=ComputedTaskScore("side_2", "maimai", {"base": 200.0}, 200.0),
                track_id="side",
            ),
        ]

        # Act
        rows = compute_leaderboard(
            rule,
            "main_board",
            participants=[participant],
            teams=[],
            stage_entries=entries,
            records=records,
        )

        # Assert
        assert len(rows) == 1
        assert rows[0].total_points == pytest.approx(30.0)
        assert rows[0].task_count == 2

    def test_should_rank_by_multiple_sort_keys_and_mark_cutoff(self) -> None:
        # Arrange
        rule = RuleSpec(
            games=[
                GameSpec(
                    game_id="maimai",
                    name="maimai",
                    input_fields=_fields(),
                    scoring=ScoringSpec(
                        components=[
                            ScoreComponentSpec(
                                key="base",
                                label="底分",
                                kind="formula",
                                expression="score",
                            )
                        ],
                        tie_metrics={"accuracy": "score * 2"},
                    ),
                )
            ],
            tracks=[TrackSpec(track_id="default", name="默认赛道")],
            stages=[
                StageSpec(
                    stage_id="s1",
                    name="阶段一",
                    track_pools={"default": {"maimai": [TaskSpec(task_id="t1")]}},
                )
            ],
            leaderboards=[
                LeaderboardSpec(
                    leaderboard_id="board",
                    title="总榜",
                    stage_ids=["s1"],
                    sort_keys=[
                        {"field": "total_points", "order": "desc"},
                        {"field": "raw_sum.score", "order": "desc"},
                    ],
                    cutoff={"rank": 2},
                )
            ],
        )
        participants = [
            ParticipantInfo(participant_id=f"p{index}", display_name=f"选手{index}")
            for index in (1, 2, 3)
        ]
        entries = [
            StageEntryInfo(
                participant_id=participant.participant_id,
                stage_id="s1",
                selected_game_ids=["maimai"],
                track_id="default",
            )
            for participant in participants
        ]
        records = [
            ScoreRecordInput(
                participant_id="p1",
                stage_id="s1",
                game_id="maimai",
                task_id="t1",
                task_score=ComputedTaskScore(
                    "t1",
                    "maimai",
                    {"base": 100.0},
                    100.0,
                    {"accuracy": 100.0},
                    {"score": 50.0},
                ),
                raw_payload={"score": 50.0},
            ),
            ScoreRecordInput(
                participant_id="p2",
                stage_id="s1",
                game_id="maimai",
                task_id="t1",
                task_score=ComputedTaskScore(
                    "t1",
                    "maimai",
                    {"base": 100.0},
                    100.0,
                    {"accuracy": 160.0},
                    {"score": 80.0},
                ),
                raw_payload={"score": 80.0},
            ),
            ScoreRecordInput(
                participant_id="p3",
                stage_id="s1",
                game_id="maimai",
                task_id="t1",
                task_score=ComputedTaskScore(
                    "t1",
                    "maimai",
                    {"base": 100.0},
                    100.0,
                    {"accuracy": 120.0},
                    {"score": 60.0},
                ),
                raw_payload={"score": 60.0},
            ),
        ]

        # Act
        rows = compute_leaderboard(
            rule,
            "board",
            participants=participants,
            teams=[],
            stage_entries=entries,
            records=records,
        )

        # Assert
        assert [row.participant_id for row in rows] == ["p2", "p3", "p1"]
        assert [row.rank for row in rows] == [1, 2, 3]
        assert [row.above_cutoff for row in rows] == [True, True, False]

    def test_should_support_all_team_aggregation_modes_when_team_board_is_requested(self) -> None:
        # Arrange
        rule = RuleSpec(
            games=[
                GameSpec(
                    game_id="maimai",
                    name="maimai",
                    input_fields=_fields(),
                    scoring=ScoringSpec(
                        components=[
                            ScoreComponentSpec(
                                key="base",
                                label="底分",
                                kind="formula",
                                expression="score",
                            )
                        ]
                    ),
                )
            ],
            tracks=[TrackSpec(track_id="default", name="默认赛道")],
            stages=[
                StageSpec(
                    stage_id="s1",
                    name="团队赛",
                    track_pools={
                        "default": {
                            "maimai": [
                                TaskSpec(task_id="t1"),
                                TaskSpec(task_id="t2"),
                            ]
                        }
                    },
                )
            ],
            leaderboards=[
                LeaderboardSpec(
                    leaderboard_id="sum_board",
                    title="成员求和",
                    subject="team",
                    stage_ids=["s1"],
                    team_aggregation=TeamAggregationSpec(mode="sum_member_totals"),
                ),
                LeaderboardSpec(
                    leaderboard_id="top_board",
                    title="前二成员",
                    subject="team",
                    stage_ids=["s1"],
                    team_aggregation=TeamAggregationSpec(mode="top_k_members", top_k=2),
                ),
                LeaderboardSpec(
                    leaderboard_id="best_board",
                    title="每曲最高",
                    subject="team",
                    stage_ids=["s1"],
                    team_aggregation=TeamAggregationSpec(mode="best_per_task"),
                ),
                LeaderboardSpec(
                    leaderboard_id="formula_board",
                    title="组合公式",
                    subject="team",
                    stage_ids=["s1"],
                    team_aggregation=TeamAggregationSpec(
                        mode="formula",
                        formula="member_sum + member_max",
                    ),
                ),
            ],
        )
        members = [
            ParticipantInfo(participant_id="p1", display_name="甲", team_id="team_1"),
            ParticipantInfo(participant_id="p2", display_name="乙", team_id="team_1"),
            ParticipantInfo(participant_id="p3", display_name="丙", team_id="team_1"),
        ]
        team = TeamInfo(team_id="team_1", name="一队", member_ids=("p1", "p2", "p3"))
        entries = [
            StageEntryInfo(
                participant_id=member.participant_id,
                stage_id="s1",
                selected_game_ids=["maimai"],
                team_id="team_1",
                track_id="default",
            )
            for member in members
        ]
        scores = {
            ("p1", "t1"): 10.0,
            ("p1", "t2"): 5.0,
            ("p2", "t1"): 20.0,
            ("p3", "t1"): 12.0,
            ("p3", "t2"): 8.0,
        }
        records = [
            ScoreRecordInput(
                participant_id=participant_id,
                stage_id="s1",
                game_id="maimai",
                task_id=task_id,
                task_score=ComputedTaskScore(
                    task_id,
                    "maimai",
                    {"base": points},
                    points,
                ),
                track_id="default",
            )
            for (participant_id, task_id), points in scores.items()
        ]

        # Act
        totals = {
            board_id: compute_leaderboard(
                rule,
                board_id,
                participants=members,
                teams=[team],
                stage_entries=entries,
                records=records,
            )[0].total_points
            for board_id in ("sum_board", "top_board", "best_board", "formula_board")
        }

        # Assert
        assert totals == {
            "sum_board": pytest.approx(55.0),
            "top_board": pytest.approx(40.0),
            "best_board": pytest.approx(28.0),
            "formula_board": pytest.approx(75.0),
        }

    def test_should_order_equal_subjects_deterministically_when_sort_keys_tie(self) -> None:
        # Arrange
        rule = RuleSpec(
            games=[
                GameSpec(
                    game_id="maimai",
                    name="maimai",
                    input_fields=_fields(),
                    scoring=ScoringSpec(
                        components=[
                            ScoreComponentSpec(
                                key="base",
                                label="底分",
                                kind="formula",
                                expression="score",
                            )
                        ]
                    ),
                )
            ],
            tracks=[TrackSpec(track_id="default", name="默认赛道")],
            stages=[
                StageSpec(
                    stage_id="s1",
                    name="阶段",
                    track_pools={"default": {"maimai": [TaskSpec(task_id="t1")]}},
                )
            ],
            leaderboards=[
                LeaderboardSpec(
                    leaderboard_id="board",
                    title="总榜",
                    stage_ids=["s1"],
                    sort_keys=[{"field": "total_points", "order": "desc"}],
                )
            ],
        )
        participants = [
            ParticipantInfo(participant_id="p2", display_name="乙"),
            ParticipantInfo(participant_id="p10", display_name="甲"),
        ]
        entries = [
            StageEntryInfo(participant_id=participant.participant_id, stage_id="s1", track_id="default")
            for participant in participants
        ]
        achieved = datetime(2026, 1, 1)
        records = [
            ScoreRecordInput(
                participant_id=participant.participant_id,
                stage_id="s1",
                game_id="maimai",
                task_id="t1",
                task_score=ComputedTaskScore("t1", "maimai", {"base": 10.0}, 10.0),
                achieved_at=achieved + timedelta(hours=index),
            )
            for index, participant in enumerate(participants)
        ]

        # Act
        rows = compute_leaderboard(
            rule,
            "board",
            participants=participants,
            teams=[],
            stage_entries=entries,
            records=records,
        )

        # Assert
        assert [row.participant_id for row in rows] == ["p10", "p2"]

    def test_should_exclude_incomplete_participants_from_formal_ranks_and_cutoff(self):
        # Arrange: 2-game pick-2 tournament with cutoff=1; p1 has higher total (30) across only 1 game,
        # p2 uploaded 1 task in each of the 2 selected games (total 20), p3 uploaded all 3 tasks across 2 games (total 15).
        scoring = ScoringSpec(
            components=[
                ScoreComponentSpec(
                    key="base",
                    label="底分",
                    kind="formula",
                    expression="score",
                )
            ]
        )
        rule = RuleSpec(
            games=[
                GameSpec(game_id="g1", name="中二", input_fields=_fields(), scoring=scoring),
                GameSpec(game_id="g2", name="SDVX", input_fields=_fields(), scoring=scoring),
            ],
            tracks=[TrackSpec(track_id="default", name="默认赛道")],
            stages=[
                StageSpec(
                    stage_id="s1",
                    name="预选",
                    game_selection=GameSelectionSpec(min_games=2, max_games=2),
                    track_pools={
                        "default": {
                            "g1": [TaskSpec(task_id="a1"), TaskSpec(task_id="a2")],
                            "g2": [TaskSpec(task_id="b1")],
                        }
                    },
                )
            ],
            leaderboards=[
                LeaderboardSpec(
                    leaderboard_id="by_game",
                    title="每游完赛榜",
                    stage_ids=["s1"],
                    cutoff=CutoffSpec(rank=1, label="晋级线"),
                    completion_requirement="all_selected_games",
                ),
                LeaderboardSpec(
                    leaderboard_id="by_task",
                    title="全曲完赛榜",
                    stage_ids=["s1"],
                    cutoff=CutoffSpec(rank=1, label="晋级线"),
                    completion_requirement="all_tasks",
                ),
            ],
        )
        participants = [
            ParticipantInfo(participant_id="p1", display_name="高分未完赛"),
            ParticipantInfo(participant_id="p2", display_name="每游传一首"),
            ParticipantInfo(participant_id="p3", display_name="全曲完赛"),
        ]
        entries = [
            StageEntryInfo(
                participant_id=p.participant_id,
                stage_id="s1",
                selected_game_ids=["g1", "g2"],
                track_id="default",
            )
            for p in participants
        ]
        records = [
            # p1: 30 pts in g1 only (missing g2)
            ScoreRecordInput("p1", "s1", "g1", "a1", ComputedTaskScore("a1", "g1", {"base": 30.0}, 30.0)),
            # p2: 10 in g1 + 10 in g2 (2/2 games, 2/3 tasks)
            ScoreRecordInput("p2", "s1", "g1", "a1", ComputedTaskScore("a1", "g1", {"base": 10.0}, 10.0)),
            ScoreRecordInput("p2", "s1", "g2", "b1", ComputedTaskScore("b1", "g2", {"base": 10.0}, 10.0)),
            # p3: 5+5 in g1 + 5 in g2 (2/2 games, 3/3 tasks)
            ScoreRecordInput("p3", "s1", "g1", "a1", ComputedTaskScore("a1", "g1", {"base": 5.0}, 5.0)),
            ScoreRecordInput("p3", "s1", "g1", "a2", ComputedTaskScore("a2", "g1", {"base": 5.0}, 5.0)),
            ScoreRecordInput("p3", "s1", "g2", "b1", ComputedTaskScore("b1", "g2", {"base": 5.0}, 5.0)),
        ]

        # Act 1: all_selected_games -> p2 (#1, qualified), p3 (#2, chasing), p1 (rank=0, incomplete)
        by_game_rows = compute_leaderboard(rule, "by_game", participants, [], entries, records)
        # Act 2: all_tasks -> p3 (#1, qualified), p1 (rank=0, 30pt), p2 (rank=0, 20pt)
        by_task_rows = compute_leaderboard(rule, "by_task", participants, [], entries, records)

        # Assert
        assert [(r.participant_id, r.rank, r.is_complete, r.above_cutoff) for r in by_game_rows] == [
            ("p2", 1, True, True),
            ("p3", 2, True, False),
            ("p1", 0, False, False),
        ]
        assert [(r.participant_id, r.rank, r.is_complete, r.above_cutoff) for r in by_task_rows] == [
            ("p3", 1, True, True),
            ("p1", 0, False, False),
            ("p2", 0, False, False),
        ]

    def test_should_compute_best_per_task_last_achieved_at_only_from_selected_scores(self) -> None:
        # Arrange
        rule = RuleSpec(
            games=[
                GameSpec(
                    game_id="maimai",
                    name="maimai",
                    input_fields=_fields(),
                    scoring=ScoringSpec(
                        components=[
                            ScoreComponentSpec(
                                key="base",
                                label="底分",
                                kind="formula",
                                expression="score",
                            )
                        ]
                    ),
                )
            ],
            tracks=[TrackSpec(track_id="default", name="默认赛道")],
            stages=[
                StageSpec(
                    stage_id="s1",
                    name="团队赛",
                    track_pools={"default": {"maimai": [TaskSpec(task_id="t1")]}},
                )
            ],
            leaderboards=[
                LeaderboardSpec(
                    leaderboard_id="team_best",
                    title="团队每题最高",
                    subject="team",
                    stage_ids=["s1"],
                    team_aggregation=TeamAggregationSpec(mode="best_per_task"),
                    sort_keys=[
                        {"field": "total_points", "order": "desc"},
                        {"field": "last_achieved_at", "order": "asc"},
                    ],
                )
            ],
        )
        participants = [
            ParticipantInfo(participant_id="a1", display_name="甲一", team_id="team_a"),
            ParticipantInfo(participant_id="a2", display_name="甲二", team_id="team_a"),
            ParticipantInfo(participant_id="b1", display_name="乙一", team_id="team_b"),
        ]
        teams = [
            TeamInfo(team_id="team_a", name="甲队", member_ids=("a1", "a2")),
            TeamInfo(team_id="team_b", name="乙队", member_ids=("b1",)),
        ]
        entries = [
            StageEntryInfo(
                participant_id=p.participant_id,
                stage_id="s1",
                selected_game_ids=["maimai"],
                team_id=p.team_id,
                track_id="default",
            )
            for p in participants
        ]
        t_10 = datetime(2026, 1, 1, 10, 0)
        t_11 = datetime(2026, 1, 1, 11, 0)
        t_12 = datetime(2026, 1, 1, 12, 0)
        records = [
            ScoreRecordInput(
                participant_id="a1",
                stage_id="s1",
                game_id="maimai",
                task_id="t1",
                task_score=ComputedTaskScore("t1", "maimai", {"base": 100.0}, 100.0),
                achieved_at=t_10,
                track_id="default",
            ),
            ScoreRecordInput(
                participant_id="a2",
                stage_id="s1",
                game_id="maimai",
                task_id="t1",
                task_score=ComputedTaskScore("t1", "maimai", {"base": 80.0}, 80.0),
                achieved_at=t_12,
                track_id="default",
            ),
            ScoreRecordInput(
                participant_id="b1",
                stage_id="s1",
                game_id="maimai",
                task_id="t1",
                task_score=ComputedTaskScore("t1", "maimai", {"base": 100.0}, 100.0),
                achieved_at=t_11,
                track_id="default",
            ),
        ]

        # Act
        rows = compute_leaderboard(
            rule,
            "team_best",
            participants=participants,
            teams=teams,
            stage_entries=entries,
            records=records,
        )

        # Assert
        assert [row.team_id for row in rows] == ["team_a", "team_b"]
        assert rows[0].last_achieved_at == t_10
        assert rows[1].last_achieved_at == t_11

    def test_should_break_best_per_task_ties_by_leaderboard_sort_keys_invariantly_across_member_ids(
        self,
    ) -> None:
        # Arrange
        rule = RuleSpec(
            games=[
                GameSpec(
                    game_id="maimai",
                    name="maimai",
                    input_fields=_fields(),
                    scoring=ScoringSpec(
                        components=[
                            ScoreComponentSpec(
                                key="base",
                                label="底分",
                                kind="formula",
                                expression="score",
                            )
                        ],
                        tie_metrics={"accuracy": "score"},
                    ),
                )
            ],
            tracks=[TrackSpec(track_id="default", name="默认赛道")],
            stages=[
                StageSpec(
                    stage_id="s1",
                    name="团队赛",
                    track_pools={"default": {"maimai": [TaskSpec(task_id="t1")]}},
                )
            ],
            leaderboards=[
                LeaderboardSpec(
                    leaderboard_id="team_best",
                    title="团队每题最高",
                    subject="team",
                    stage_ids=["s1"],
                    team_aggregation=TeamAggregationSpec(mode="best_per_task"),
                    sort_keys=[
                        {"field": "total_points", "order": "desc"},
                        {"field": "tie_sum.accuracy", "order": "desc"},
                        {"field": "last_achieved_at", "order": "asc"},
                    ],
                )
            ],
        )
        t_10 = datetime(2026, 1, 1, 10, 0)
        t_11 = datetime(2026, 1, 1, 11, 0)

        def run_with_order(first_acc: float, second_acc: float):
            participants = [
                ParticipantInfo(participant_id="a1", display_name="甲一", team_id="team_a"),
                ParticipantInfo(participant_id="a2", display_name="甲二", team_id="team_a"),
                ParticipantInfo(participant_id="b1", display_name="乙一", team_id="team_b"),
            ]
            teams = [
                TeamInfo(team_id="team_a", name="甲队", member_ids=("a1", "a2")),
                TeamInfo(team_id="team_b", name="乙队", member_ids=("b1",)),
            ]
            entries = [
                StageEntryInfo(
                    participant_id=p.participant_id,
                    stage_id="s1",
                    selected_game_ids=["maimai"],
                    team_id=p.team_id,
                    track_id="default",
                )
                for p in participants
            ]
            records = [
                ScoreRecordInput(
                    participant_id="a1",
                    stage_id="s1",
                    game_id="maimai",
                    task_id="t1",
                    task_score=ComputedTaskScore(
                        "t1",
                        "maimai",
                        {"base": 100.0},
                        100.0,
                        {"accuracy": first_acc},
                        {"score": first_acc},
                    ),
                    raw_payload={"score": first_acc},
                    achieved_at=t_10,
                    track_id="default",
                ),
                ScoreRecordInput(
                    participant_id="a2",
                    stage_id="s1",
                    game_id="maimai",
                    task_id="t1",
                    task_score=ComputedTaskScore(
                        "t1",
                        "maimai",
                        {"base": 100.0},
                        100.0,
                        {"accuracy": second_acc},
                        {"score": second_acc},
                    ),
                    raw_payload={"score": second_acc},
                    achieved_at=t_11,
                    track_id="default",
                ),
                ScoreRecordInput(
                    participant_id="b1",
                    stage_id="s1",
                    game_id="maimai",
                    task_id="t1",
                    task_score=ComputedTaskScore(
                        "t1",
                        "maimai",
                        {"base": 100.0},
                        100.0,
                        {"accuracy": 92.0},
                        {"score": 92.0},
                    ),
                    raw_payload={"score": 92.0},
                    achieved_at=t_10,
                    track_id="default",
                ),
            ]
            return compute_leaderboard(
                rule,
                "team_best",
                participants=participants,
                teams=teams,
                stage_entries=entries,
                records=records,
            )

        # Act
        normal_rows = run_with_order(90.0, 95.0)
        swapped_rows = run_with_order(95.0, 90.0)

        # Assert
        assert [row.team_id for row in normal_rows] == ["team_a", "team_b"]
        assert normal_rows[0].tie_sum["accuracy"] == pytest.approx(95.0)
        assert normal_rows[0].last_achieved_at == t_11
        assert [row.team_id for row in swapped_rows] == ["team_a", "team_b"]
        assert swapped_rows[0].tie_sum["accuracy"] == pytest.approx(95.0)
        assert swapped_rows[0].last_achieved_at == t_10
        assert normal_rows[0].total_points == swapped_rows[0].total_points
        assert normal_rows[0].tie_sum == swapped_rows[0].tie_sum
        assert normal_rows[0].raw_sum == swapped_rows[0].raw_sum

    def test_should_evaluate_all_tasks_completion_from_valid_submissions_under_top_n_aggregation(
        self,
    ) -> None:
        # Arrange: 2 required tasks (t1, t2) with top_n=1 scoring + all_tasks completion + cutoff=1.
        # p1 submits both (t1=10, t2=5) -> complete, rank=1, above_cutoff=True, total_points=10 (top-1).
        # p2 submits only t1=20 -> incomplete, rank=0, above_cutoff=False.
        # p3 submits t1=15 and voided t2=8 -> incomplete, rank=0, above_cutoff=False.
        rule = RuleSpec(
            games=[
                GameSpec(
                    game_id="g1",
                    name="GAME 1",
                    input_fields=_fields(),
                    scoring=ScoringSpec(
                        components=[
                            ScoreComponentSpec(
                                key="base",
                                label="底分",
                                kind="formula",
                                expression="score",
                            )
                        ]
                    ),
                )
            ],
            tracks=[TrackSpec(track_id="default", name="默认赛道")],
            stages=[
                StageSpec(
                    stage_id="s1",
                    name="预选",
                    game_selection=GameSelectionSpec(min_games=1, max_games=1),
                    task_aggregation=AggregationSpec(mode="top_n", top_n=1),
                    track_pools={
                        "default": {
                            "g1": [TaskSpec(task_id="t1"), TaskSpec(task_id="t2")],
                        }
                    },
                )
            ],
            leaderboards=[
                LeaderboardSpec(
                    leaderboard_id="top1_all_tasks",
                    title="Top1 全曲完赛榜",
                    stage_ids=["s1"],
                    cutoff=CutoffSpec(rank=1, label="晋级线"),
                    completion_requirement="all_tasks",
                )
            ],
        )
        participants = [
            ParticipantInfo(participant_id="p1", display_name="完赛选手"),
            ParticipantInfo(participant_id="p2", display_name="缺曲高分"),
            ParticipantInfo(participant_id="p3", display_name="作废未完赛"),
        ]
        entries = [
            StageEntryInfo(
                participant_id=p.participant_id,
                stage_id="s1",
                selected_game_ids=["g1"],
                track_id="default",
            )
            for p in participants
        ]
        records = [
            ScoreRecordInput("p1", "s1", "g1", "t1", ComputedTaskScore("t1", "g1", {"base": 10.0}, 10.0)),
            ScoreRecordInput("p1", "s1", "g1", "t2", ComputedTaskScore("t2", "g1", {"base": 5.0}, 5.0)),
            ScoreRecordInput("p2", "s1", "g1", "t1", ComputedTaskScore("t1", "g1", {"base": 20.0}, 20.0)),
            ScoreRecordInput("p3", "s1", "g1", "t1", ComputedTaskScore("t1", "g1", {"base": 15.0}, 15.0)),
            ScoreRecordInput(
                "p3",
                "s1",
                "g1",
                "t2",
                ComputedTaskScore("t2", "g1", {"base": 8.0}, 8.0),
                is_voided=True,
            ),
        ]

        # Act
        rows = compute_leaderboard(rule, "top1_all_tasks", participants, [], entries, records)

        # Assert
        assert [
            (r.participant_id, r.rank, r.is_complete, r.above_cutoff, r.total_points, r.task_count)
            for r in rows
        ] == [
            ("p1", 1, True, True, pytest.approx(10.0), 1),
            ("p2", 0, False, False, pytest.approx(20.0), 1),
            ("p3", 0, False, False, pytest.approx(15.0), 1),
        ]

    def test_should_break_task_and_game_top_n_ties_and_ignore_unsubmitted_games(self) -> None:
        # Arrange: task_aggregation=top_n(1), game_aggregation=top_n(1), tie broken by accuracy desc then earlier time.
        scoring = ScoringSpec(
            components=[
                ScoreComponentSpec(
                    key="base",
                    label="底分",
                    kind="range_table",
                    source_field="score",
                    rules=[
                        RangeRuleSpec(min=90, value=10.0),
                        RangeRuleSpec(min=0, value=0.0),
                    ],
                )
            ],
            tie_metrics={"accuracy": "score"},
        )
        rule = RuleSpec(
            games=[
                GameSpec(game_id="g1", name="G1", input_fields=_fields(), scoring=scoring),
                GameSpec(game_id="g2", name="G2", input_fields=_fields(), scoring=scoring),
            ],
            tracks=[TrackSpec(track_id="default", name="默认赛道")],
            stages=[
                StageSpec(
                    stage_id="s1",
                    name="预选",
                    game_selection=GameSelectionSpec(min_games=2, max_games=2),
                    task_aggregation=AggregationSpec(mode="top_n", top_n=1),
                    game_aggregation=AggregationSpec(mode="top_n", top_n=1),
                    track_pools={
                        "default": {
                            "g1": [TaskSpec(task_id="a1"), TaskSpec(task_id="a2")],
                            "g2": [TaskSpec(task_id="b1")],
                        }
                    },
                )
            ],
            leaderboards=[
                LeaderboardSpec(
                    leaderboard_id="board",
                    title="Top1 榜",
                    stage_ids=["s1"],
                    sort_keys=[
                        {"field": "total_points", "order": "desc"},
                        {"field": "tie_sum.accuracy", "order": "desc"},
                        {"field": "last_achieved_at", "order": "asc"},
                    ],
                )
            ],
        )
        t_10 = datetime(2026, 1, 1, 10, 0)
        t_11 = datetime(2026, 1, 1, 11, 0)
        participants = [
            ParticipantInfo("p_tie", "同分择优"),
            ParticipantInfo("p_zero", "零分有效提交"),
        ]
        entries = [
            StageEntryInfo("p_tie", "s1", selected_game_ids=["g1", "g2"], track_id="default"),
            StageEntryInfo("p_zero", "s1", selected_game_ids=["g1", "g2"], track_id="default"),
        ]
        records = [
            # p_tie: g1 has two 10pt tasks (a1 acc=91 later, a2 acc=94 earlier -> must pick a2),
            # g2 has 10pt b1 acc=96 (even higher than g1's a2 -> top_n(1) game must pick g2 over g1!)
            ScoreRecordInput(
                "p_tie",
                "s1",
                "g1",
                "a1",
                ComputedTaskScore("a1", "g1", {"base": 10.0}, 10.0, {"accuracy": 91.0}, {"score": 91.0}),
                raw_payload={"score": 91.0},
                achieved_at=t_11,
                track_id="default",
            ),
            ScoreRecordInput(
                "p_tie",
                "s1",
                "g1",
                "a2",
                ComputedTaskScore("a2", "g1", {"base": 10.0}, 10.0, {"accuracy": 94.0}, {"score": 94.0}),
                raw_payload={"score": 94.0},
                achieved_at=t_10,
                track_id="default",
            ),
            ScoreRecordInput(
                "p_tie",
                "s1",
                "g2",
                "b1",
                ComputedTaskScore("b1", "g2", {"base": 10.0}, 10.0, {"accuracy": 96.0}, {"score": 96.0}),
                raw_payload={"score": 96.0},
                achieved_at=t_11,
                track_id="default",
            ),
            # p_zero: g1 unsubmitted (0 tasks), g2 submitted valid 0pt score -> must NOT be dropped by empty g1
            ScoreRecordInput(
                "p_zero",
                "s1",
                "g2",
                "b1",
                ComputedTaskScore("b1", "g2", {"base": 0.0}, 0.0, {"accuracy": 50.0}, {"score": 50.0}),
                raw_payload={"score": 50.0},
                achieved_at=t_10,
                track_id="default",
            ),
        ]

        # Act
        rows = compute_leaderboard(rule, "board", participants, [], entries, records)
        # Also check standalone stage summary picks a2 (acc=94) inside g1 and g2 (acc=96) overall
        stage_summary = compute_participant_stage_summary(rule, "s1", entries[0], records)

        # Assert
        assert [row.participant_id for row in rows] == ["p_tie", "p_zero"]
        assert rows[0].tie_sum["accuracy"] == pytest.approx(96.0)
        assert rows[1].total_points == pytest.approx(0.0)
        assert rows[1].task_count == 1
        assert stage_summary.game_scores["g1"].task_scores[0].task_id == "a2"
        assert stage_summary.tie_sum["accuracy"] == pytest.approx(96.0)

    def test_should_break_top_k_members_ties_invariantly_and_apply_weighted_sum_in_best_per_task(
        self,
    ) -> None:
        # Arrange
        scoring = ScoringSpec(
            components=[
                ScoreComponentSpec(
                    key="base",
                    label="底分",
                    kind="formula",
                    expression="score",
                )
            ],
            tie_metrics={"accuracy": "score"},
        )
        rule = RuleSpec(
            games=[
                GameSpec(game_id="g1", name="G1", weight=2.0, input_fields=_fields(), scoring=scoring),
                GameSpec(game_id="g2", name="G2", weight=0.5, input_fields=_fields(), scoring=scoring),
            ],
            tracks=[TrackSpec(track_id="default", name="默认赛道")],
            stages=[
                StageSpec(
                    stage_id="s1",
                    name="团队赛",
                    game_selection=GameSelectionSpec(min_games=1, max_games=2),
                    game_aggregation=AggregationSpec(mode="weighted_sum"),
                    track_pools={
                        "default": {
                            "g1": [TaskSpec(task_id="t1")],
                            "g2": [TaskSpec(task_id="t2")],
                        }
                    },
                )
            ],
            leaderboards=[
                LeaderboardSpec(
                    leaderboard_id="top1_member",
                    title="最强成员",
                    subject="team",
                    stage_ids=["s1"],
                    team_aggregation=TeamAggregationSpec(mode="top_k_members", top_k=1),
                    sort_keys=[
                        {"field": "total_points", "order": "desc"},
                        {"field": "tie_sum.accuracy", "order": "desc"},
                        {"field": "last_achieved_at", "order": "asc"},
                    ],
                ),
                LeaderboardSpec(
                    leaderboard_id="weighted_best",
                    title="加权每题最高",
                    subject="team",
                    stage_ids=["s1"],
                    team_aggregation=TeamAggregationSpec(mode="best_per_task"),
                ),
                LeaderboardSpec(
                    leaderboard_id="weighted_formula",
                    title="加权公式",
                    subject="team",
                    stage_ids=["s1"],
                    team_aggregation=TeamAggregationSpec(
                        mode="formula", formula="best_per_task_sum"
                    ),
                ),
            ],
        )
        t_10 = datetime(2026, 1, 1, 10, 0)
        t_11 = datetime(2026, 1, 1, 11, 0)

        def run_top_k(first_acc: float, second_acc: float):
            participants = [
                ParticipantInfo("a1", "甲一", team_id="team_a"),
                ParticipantInfo("a2", "甲二", team_id="team_a"),
                ParticipantInfo("b1", "乙一", team_id="team_b"),
            ]
            teams = [
                TeamInfo("team_a", "甲队", member_ids=("a1", "a2")),
                TeamInfo("team_b", "乙队", member_ids=("b1",)),
            ]
            entries = [
                StageEntryInfo(p.participant_id, "s1", selected_game_ids=["g1"], team_id=p.team_id, track_id="default")
                for p in participants
            ]
            records = [
                ScoreRecordInput(
                    "a1", "s1", "g1", "t1",
                    ComputedTaskScore("t1", "g1", {"base": 10.0}, 10.0, {"accuracy": first_acc}, {"score": first_acc}),
                    raw_payload={"score": first_acc},
                    achieved_at=t_11,
                    track_id="default",
                ),
                ScoreRecordInput(
                    "a2", "s1", "g1", "t1",
                    ComputedTaskScore("t1", "g1", {"base": 10.0}, 10.0, {"accuracy": second_acc}, {"score": second_acc}),
                    raw_payload={"score": second_acc},
                    achieved_at=t_10,
                    track_id="default",
                ),
                ScoreRecordInput(
                    "b1", "s1", "g1", "t1",
                    ComputedTaskScore("t1", "g1", {"base": 10.0}, 10.0, {"accuracy": 92.0}, {"score": 92.0}),
                    raw_payload={"score": 92.0},
                    achieved_at=t_10,
                    track_id="default",
                ),
            ]
            return compute_leaderboard(rule, "top1_member", participants, teams, entries, records)

        # Act 1: top_k_members tie-break invariance
        normal_top_k = run_top_k(90.0, 95.0)
        swapped_top_k = run_top_k(95.0, 90.0)

        # Act 2: best_per_task & formula best_per_task_sum apply game weights (g1=2.0, g2=0.5)
        w_participants = [
            ParticipantInfo("m1", "队员1", team_id="team_w"),
            ParticipantInfo("m2", "队员2", team_id="team_w"),
        ]
        w_teams = [TeamInfo("team_w", "加权队", member_ids=("m1", "m2"))]
        w_entries = [
            StageEntryInfo("m1", "s1", selected_game_ids=["g1", "g2"], team_id="team_w", track_id="default"),
            StageEntryInfo("m2", "s1", selected_game_ids=["g1", "g2"], team_id="team_w", track_id="default"),
        ]
        w_records = [
            ScoreRecordInput("m1", "s1", "g1", "t1", ComputedTaskScore("t1", "g1", {"base": 10.0}, 10.0), track_id="default"),
            ScoreRecordInput("m2", "s1", "g1", "t1", ComputedTaskScore("t1", "g1", {"base": 6.0}, 6.0), track_id="default"),
            ScoreRecordInput("m2", "s1", "g2", "t2", ComputedTaskScore("t2", "g2", {"base": 20.0}, 20.0), track_id="default"),
        ]
        weighted_best_rows = compute_leaderboard(rule, "weighted_best", w_participants, w_teams, w_entries, w_records)
        weighted_formula_rows = compute_leaderboard(rule, "weighted_formula", w_participants, w_teams, w_entries, w_records)

        # Assert
        assert [row.team_id for row in normal_top_k] == ["team_a", "team_b"]
        assert [row.team_id for row in swapped_top_k] == ["team_a", "team_b"]
        assert normal_top_k[0].tie_sum["accuracy"] == pytest.approx(95.0)
        assert swapped_top_k[0].tie_sum["accuracy"] == pytest.approx(95.0)
        # g1: 10 * 2.0 = 20, g2: 20 * 0.5 = 10 -> total 30.0
        assert weighted_best_rows[0].total_points == pytest.approx(30.0)
        assert weighted_formula_rows[0].total_points == pytest.approx(30.0)

    def test_should_sort_missing_last_achieved_at_after_present_timestamps_in_asc_and_desc(
        self,
    ) -> None:
        # Arrange
        scoring = ScoringSpec(
            components=[
                ScoreComponentSpec(key="base", label="底分", kind="formula", expression="score")
            ]
        )
        rule = RuleSpec(
            games=[GameSpec(game_id="g1", name="G1", input_fields=_fields(), scoring=scoring)],
            tracks=[TrackSpec(track_id="default", name="默认赛道")],
            stages=[
                StageSpec(
                    stage_id="s1",
                    name="阶段",
                    track_pools={"default": {"g1": [TaskSpec(task_id="t1")]}},
                )
            ],
            leaderboards=[
                LeaderboardSpec(
                    leaderboard_id="asc_board",
                    title="早达成优先",
                    stage_ids=["s1"],
                    sort_keys=[
                        {"field": "total_points", "order": "desc"},
                        {"field": "last_achieved_at", "order": "asc"},
                    ],
                ),
                LeaderboardSpec(
                    leaderboard_id="desc_board",
                    title="晚达成优先",
                    stage_ids=["s1"],
                    sort_keys=[
                        {"field": "total_points", "order": "desc"},
                        {"field": "last_achieved_at", "order": "desc"},
                    ],
                ),
            ],
        )
        participants = [
            ParticipantInfo("p_missing", "无时间"),
            ParticipantInfo("p_dated", "有时间"),
        ]
        entries = [
            StageEntryInfo(p.participant_id, "s1", selected_game_ids=["g1"], track_id="default")
            for p in participants
        ]
        records = [
            ScoreRecordInput(
                "p_missing", "s1", "g1", "t1",
                ComputedTaskScore("t1", "g1", {"base": 100.0}, 100.0),
                achieved_at=None,
                track_id="default",
            ),
            ScoreRecordInput(
                "p_dated", "s1", "g1", "t1",
                ComputedTaskScore("t1", "g1", {"base": 100.0}, 100.0),
                achieved_at=datetime(2026, 1, 1, 10, 0),
                track_id="default",
            ),
        ]

        # Act
        asc_rows = compute_leaderboard(rule, "asc_board", participants, [], entries, records)
        desc_rows = compute_leaderboard(rule, "desc_board", participants, [], entries, records)

        # Assert: missing timestamp always sorts after present timestamp regardless of asc/desc
        assert [row.participant_id for row in asc_rows] == ["p_dated", "p_missing"]
        assert [row.participant_id for row in desc_rows] == ["p_dated", "p_missing"]

    def test_should_handle_utc_naive_timestamps_cross_track_best_per_task_and_top_n_game_isolation(
        self,
    ) -> None:
        from datetime import timezone

        # Arrange: naive UTC 10:00 vs aware UTC 09:00 -> aware 09:00 must rank earlier even on non-UTC hosts
        scoring = ScoringSpec(
            components=[
                ScoreComponentSpec(key="base", label="底分", kind="formula", expression="score")
            ]
        )
        rule = RuleSpec(
            games=[
                GameSpec(game_id="g1", name="G1", input_fields=_fields(), scoring=scoring),
                GameSpec(game_id="g2", name="G2", input_fields=_fields(), scoring=scoring),
            ],
            tracks=[
                TrackSpec(track_id="track_a", name="赛道A"),
                TrackSpec(track_id="track_b", name="赛道B"),
            ],
            stages=[
                StageSpec(
                    stage_id="s1",
                    name="阶段",
                    game_selection=GameSelectionSpec(min_games=1, max_games=2),
                    game_aggregation=AggregationSpec(mode="top_n", top_n=1),
                    track_pools={
                        "track_a": {
                            "g1": [TaskSpec(task_id="t1")],
                            "g2": [TaskSpec(task_id="t2")],
                        },
                        "track_b": {
                            "g1": [TaskSpec(task_id="t1")],
                        },
                    },
                )
            ],
            leaderboards=[
                LeaderboardSpec(
                    leaderboard_id="ind_time",
                    title="个人时间榜",
                    subject="participant",
                    stage_ids=["s1"],
                    sort_keys=[
                        {"field": "total_points", "order": "desc"},
                        {"field": "last_achieved_at", "order": "asc"},
                    ],
                ),
                LeaderboardSpec(
                    leaderboard_id="team_cross_track",
                    title="跨赛道团队榜",
                    subject="team",
                    stage_ids=["s1"],
                    track_id=None,
                    team_aggregation=TeamAggregationSpec(mode="best_per_task"),
                ),
            ],
        )
        participants = [
            ParticipantInfo("p_naive", "Naive10UTC", team_id="team_1"),
            ParticipantInfo("p_aware", "Aware09UTC", team_id="team_1"),
        ]
        teams = [TeamInfo("team_1", "一队", member_ids=("p_naive", "p_aware"))]
        entries = [
            StageEntryInfo("p_naive", "s1", selected_game_ids=["g1", "g2"], team_id="team_1", track_id="track_a"),
            StageEntryInfo("p_aware", "s1", selected_game_ids=["g1"], team_id="team_1", track_id="track_b"),
        ]
        records = [
            # p_naive: g1=100 at 10:00 naive UTC, g2=50 (excluded by game_aggregation=top_n(1))
            ScoreRecordInput(
                "p_naive", "s1", "g1", "t1",
                ComputedTaskScore("t1", "g1", {"base": 100.0}, 100.0),
                achieved_at=datetime(2026, 5, 1, 10, 0),
                track_id="track_a",
            ),
            ScoreRecordInput(
                "p_naive", "s1", "g2", "t2",
                ComputedTaskScore("t2", "g2", {"base": 50.0}, 50.0),
                achieved_at=datetime(2026, 5, 1, 10, 5),
                track_id="track_a",
            ),
            # p_aware: g1=100 at 09:00+00:00 on track_b (same task_id="t1" as track_a!)
            ScoreRecordInput(
                "p_aware", "s1", "g1", "t1",
                ComputedTaskScore("t1", "g1", {"base": 100.0}, 100.0),
                achieved_at=datetime(2026, 5, 1, 9, 0, tzinfo=timezone.utc),
                track_id="track_b",
            ),
        ]

        # Act
        ind_rows = compute_leaderboard(rule, "ind_time", participants, teams, entries, records)
        team_rows = compute_leaderboard(rule, "team_cross_track", participants, teams, entries, records)

        # Assert 1: 09:00 UTC beats 10:00 naive UTC, and dropped g2 is excluded from game_points
        assert [r.participant_id for r in ind_rows] == ["p_aware", "p_naive"]
        assert ind_rows[1].game_points == {"g1": pytest.approx(100.0)}
        # Assert 2: cross-track t1 scores don't collide (100 + 100 = 200) and dropped g2 (50) is NOT leaked
        assert team_rows[0].total_points == pytest.approx(200.0)
        assert team_rows[0].task_count == 2

    def test_should_verify_track_pool_membership_optional_default_overflow_int_and_override_quota(
        self,
    ) -> None:
        # Arrange 1: optional source_field with default + huge integer overflow check
        opt_fields = [
            InputFieldSpec(key="score", label="分数", field_type="integer", required=False),
        ]
        game = GameSpec(
            game_id="g1",
            name="G1",
            input_fields=opt_fields,
            scoring=ScoringSpec(
                components=[
                    ScoreComponentSpec(
                        key="pt",
                        label="分",
                        kind="range_table",
                        source_field="score",
                        rules=[RangeRuleSpec(min=100, value=5.0)],
                        default=1.0,
                    )
                ]
            ),
        )
        rule = RuleSpec(
            games=[game],
            tracks=[
                TrackSpec(track_id="track_a", name="A"),
                TrackSpec(track_id="track_b", name="B"),
            ],
            stages=[
                StageSpec(
                    stage_id="s1",
                    name="阶段",
                    track_pools={
                        "track_a": {"g1": [TaskSpec(task_id="t_a")]},
                        "track_b": {"g1": [TaskSpec(task_id="t_b")]},
                    },
                )
            ],
        )

        # Act & Assert 1: omitted optional field uses component.default; huge int raises ScoreValidationError
        computed_default = compute_task_score({}, game, TaskSpec(task_id="t_a"))
        assert computed_default.total_points == pytest.approx(1.0)
        with pytest.raises(ScoreValidationError):
            validate_raw_payload({"score": 10**309}, opt_fields)

        # Act & Assert 2: record from track_a stamped with track_b is ignored cleanly (no crash)
        entry_b = StageEntryInfo("p1", "s1", selected_game_ids=["g1"], track_id="track_b")
        stale_record = ScoreRecordInput(
            "p1", "s1", "g1", "t_a", raw_payload={"score": 100}, track_id="track_b"
        )
        summary = compute_participant_stage_summary(rule, "s1", entry_b, [stale_record])
        assert summary.task_count == 0

        # Act & Assert 3: override with override_counts_quota=True succeeds even when quota is exhausted
        policy = SubmissionPolicySpec(quota_mode="all_submissions", max_count=1)
        score = ComputedTaskScore("t_a", "g1", {"pt": 5.0}, 5.0)
        override_check = check_quota_and_update_eligibility(
            policy,
            existing_score=score,
            new_score=score,
            used_quota_count=1,
            is_override=True,
            override_counts_quota=True,
        )
        assert override_check.action == "override"
        assert override_check.counts_toward_quota is True
