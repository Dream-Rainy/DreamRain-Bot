from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from src.plugins.tournament.commands.formatter import (
    render_leaderboard,
    render_participant_me,
    render_score_receipt,
    render_sync_summary,
    render_tournament_info,
)
from src.plugins.tournament.domain import (
    ComputedTaskScore,
    CutoffSpec,
    GameSelectionSpec,
    GameSpec,
    InputFieldSpec,
    LeaderboardRow,
    LeaderboardSpec,
    ParticipantStageSummary,
    RangeRuleSpec,
    RuleSpec,
    ScoreComponentSpec,
    ScoringSpec,
    SortKeySpec,
    StageSpec,
    SubmissionPolicySpec,
    TaskSpec,
    TrackSpec,
)
from src.plugins.tournament.providers.contracts import (
    SyncCandidateDecision,
    SyncGameResult,
    SyncRunSummary,
)


JACKET_URL = "https://cdn.example/jacket.png"


def _rule() -> RuleSpec:
    scoring = ScoringSpec(
        components=[
            ScoreComponentSpec(
                key="diff_pt",
                label="难度底分",
                kind="lookup",
                source_field="difficulty",
                mapping={"1": 1.0, "2": 2.0, "3": 3.0, "4": 4.0},
            ),
            ScoreComponentSpec(
                key="score_pt",
                label="分数底分",
                kind="range_table",
                source_field="score",
                rules=[RangeRuleSpec(min=100, value=1.0), RangeRuleSpec(min=0, value=0.0)],
            ),
        ],
        tie_metrics={"score": "score"},
    )
    game = GameSpec(
        game_id="g1",
        name="舞萌",
        input_fields=[
            InputFieldSpec(
                key="difficulty",
                label="难度",
                field_type="enum",
                options=["1", "2", "3", "4"],
            ),
            InputFieldSpec(key="score", label="分数", field_type="number"),
        ],
        scoring=scoring,
    )
    stage = StageSpec(
        stage_id="qual",
        name="预选",
        order=1,
        status="active",
        game_selection=GameSelectionSpec(min_games=1, max_games=1),
        submission_policy=SubmissionPolicySpec(
            quota_mode="updates_only",
            quota_scope="participant_total",
            max_count=3,
        ),
        track_pools={
            "default": {
                "g1": [
                    TaskSpec(
                        task_id="t1",
                        title="课题曲 1",
                        subtitle="Lv.14",
                        jacket_url=JACKET_URL,
                    )
                ]
            }
        },
    )
    return RuleSpec(
        games=[game],
        tracks=[TrackSpec(track_id="default", name="默认赛道")],
        stages=[stage],
        leaderboards=[
            LeaderboardSpec(
                leaderboard_id="individual",
                title="个人榜",
                subject="participant",
                stage_ids=["qual"],
                sort_keys=[SortKeySpec(field="total_points", order="desc")],
                cutoff=CutoffSpec(rank=1, label="晋级线"),
            )
        ],
    )


def _event():
    return SimpleNamespace(
        id=1,
        name="星空杯",
        slug="star-cup",
        status="active",
        timezone="Asia/Shanghai",
        description="测试赛事",
    )


def test_tournament_info_overview_shows_game_buttons_and_game_view_shows_tasks_and_catalog():
    from urllib.parse import unquote
    from src.plugins.tournament.catalog_bridge import TaskCatalogMetadata

    # Act 1: Overview hides raw task dump and shows clickable game entries
    overview = render_tournament_info(_event(), _rule(), stage_id="qual")
    overview_md = unquote(overview.markdown)

    assert "预选" in overview.plain_text and "预选" in overview_md
    assert "/tour info star-cup qual g1" in overview_md
    assert "课题曲 1" not in overview_md

    # Act 2: Game detail view renders tasks, jacket, and enriched catalog info
    detail = render_tournament_info(
        _event(),
        _rule(),
        stage_id="qual",
        game_id="g1",
        task_metadata={
            "t1": TaskCatalogMetadata(
                game_code="maimai",
                song_id="834",
                title="课题曲 1",
                artist="Omoi",
                chart_label="DX MASTER 14+ (14.7)",
                jacket_url=JACKET_URL,
                lookup_command="/mai.song 834",
            )
        },
    )
    detail_md = unquote(detail.markdown)

    assert "课题曲 1" in detail.plain_text
    assert "Omoi" in detail.plain_text
    assert JACKET_URL in detail.plain_text
    assert "- **课题曲 1**" in detail_md
    assert "DX MASTER 14+ (14.7)" in detail_md
    assert "![封面]" not in detail_md
    assert "/mai.song 834" in detail_md
    assert "/tour info star-cup" in detail_md

    # Act 3: Artist is not duplicated when subtitle already matches artist
    dup_rule = _rule().model_copy(
        update={
            "stages": [
                _rule().stages[0].model_copy(
                    update={
                        "track_pools": {
                            "default": {
                                "g1": [
                                    TaskSpec(
                                        task_id="t1",
                                        title="Trinity Departure",
                                        subtitle="Soleily",
                                        jacket_url=JACKET_URL,
                                    )
                                ]
                            }
                        }
                    }
                )
            ]
        }
    )
    dup_view = render_tournament_info(
        _event(),
        dup_rule,
        stage_id="qual",
        game_id="g1",
        task_metadata={
            "t1": TaskCatalogMetadata(
                game_code="ongeki",
                song_id="12",
                title="Trinity Departure",
                artist="Soleily",
                chart_label="",
                jacket_url=JACKET_URL,
                lookup_command="/arcade.song ongeki 12",
            )
        },
    )
    assert dup_view.markdown.count("Soleily") == 1
    assert dup_view.plain_text.count("Soleily") == 1


def test_participant_me_shows_components_total_and_remaining_quota():
    rule = _rule()
    detail = SimpleNamespace(
        participant_id=7,
        display_name="小明",
        stage_id="qual",
        track_id="default",
        selected_games=("g1",),
        selection_locked=False,
        advancement_status="active",
        scores=(
            SimpleNamespace(
                game_id="g1",
                task_id="t1",
                raw_payload={"difficulty": "3", "score": 100},
                computed_components={"diff_pt": 3.0, "score_pt": 1.0},
                total_points=4.0,
                status="active",
                locked_by_override=False,
                revision=1,
                achieved_at=datetime(2026, 12, 21, tzinfo=timezone.utc),
            ),
        ),
    )
    summary = ParticipantStageSummary(
        participant_id="7",
        stage_id="qual",
        total_points=4.0,
        raw_sum={"score": 100.0},
        tie_sum={"score": 100.0},
        task_count=1,
        last_achieved_at=None,
    )

    view = render_participant_me(
        _event(),
        rule,
        detail,
        summary=summary,
        used_updates=1,
        remaining_updates=2,
    )

    assert "已选游戏：g1" in view.plain_text
    assert "难度底分 3" in view.plain_text
    assert "分数底分 1" in view.plain_text
    assert "总分：4" in view.plain_text
    assert "剩余更新次数：2（已用 1）" in view.plain_text
    assert "难度底分 3，分数底分 1" in view.markdown


def test_leaderboard_renders_ranks_totals_and_cutoff():
    rule = _rule()
    board = rule.get_leaderboard("individual")
    rows = [
        LeaderboardRow(
            participant_id="7",
            display_name="小明",
            rank=1,
            total_points=4.0,
            raw_sum={"score": 100.0},
            tie_sum={"score": 100.0},
            task_count=1,
            last_achieved_at=None,
            above_cutoff=True,
        ),
        LeaderboardRow(
            participant_id="8",
            display_name="小红",
            rank=2,
            total_points=2.0,
            raw_sum={"score": 90.0},
            tie_sum={"score": 90.0},
            task_count=1,
            last_achieved_at=None,
        ),
    ]

    view = render_leaderboard(_event(), board, rows)

    assert "1. 小明 — 4" in view.plain_text
    assert "2. 小红 — 2" in view.plain_text
    assert "score=100" in view.plain_text
    assert "--- 晋级线 ---" in view.plain_text
    assert "2. **小红** — 2" in view.markdown


def test_score_receipt_renders_action_conversion_and_quota():
    result = SimpleNamespace(
        action="create",
        record_id=11,
        participant_id=7,
        stage_id="qual",
        game_id="g1",
        task_id="t1",
        computed=ComputedTaskScore(
            task_id="t1",
            game_id="g1",
            components={"diff_pt": 3.0, "score_pt": 1.0},
            total_points=4.0,
        ),
        previous_total_points=0.0,
        total_points=4.0,
        delta_points=4.0,
        counts_toward_quota=False,
        remaining_quota_after=3,
        selection_locked=True,
    )

    view = render_score_receipt(_event(), "小明", "舞萌", "课题曲 1", result)

    assert "首次录入" in view.plain_text
    assert "diff_pt 3" in view.plain_text
    assert "单曲总分：4（变化 +4）" in view.plain_text
    assert "本次计入更新次数：否 · 剩余更新次数：3" in view.plain_text
    assert "**4**" in view.markdown


def test_sync_summary_renders_mode_counts_and_errors():
    summary = SyncRunSummary(
        tournament_id=1,
        stage_id="qual",
        dry_run=True,
        started_at=datetime(2026, 12, 21, tzinfo=timezone.utc),
        finished_at=datetime(2026, 12, 21, tzinfo=timezone.utc),
        games=(
            SyncGameResult(
                game_id="g1",
                provider_id="mock",
                status="ok",
                fetched_count=1,
                applied_count=1,
                skipped_count=0,
                decisions=(
                    SyncCandidateDecision(
                        participant_id=7,
                        game_id="g1",
                        task_id="t1",
                        external_record_id="ext-1",
                        outcome="would_apply",
                        total_points=4.0,
                    ),
                ),
            ),
            SyncGameResult(
                game_id="g2",
                provider_id="mock",
                status="provider_error",
                error="timeout",
            ),
        ),
    )

    view = render_sync_summary(_event(), summary)

    assert "Dry-run 预览" in view.plain_text
    assert "应用 1 条，跳过 0 条" in view.plain_text
    assert "错误：timeout" in view.plain_text
    assert "would_apply" in view.markdown
