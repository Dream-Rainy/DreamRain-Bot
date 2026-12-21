from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from src.plugins.tournament.domain.errors import (
    QuotaExceededError,
    ScoreValidationError,
)
from src.plugins.tournament.domain.schema import (
    AggregationSpec,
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
