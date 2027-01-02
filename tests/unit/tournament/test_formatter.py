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
    g1 = rule.games[0]
    g2 = g1.model_copy(update={"game_id": "g2", "name": "SDVX"})
    multi_rule = rule.model_copy(update={"games": [g1, g2]})
    detail = SimpleNamespace(
        participant_id=7,
        display_name="小明",
        stage_id="qual",
        track_id="default",
        selected_games=("g1", "g2"),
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
        multi_rule,
        detail,
        summary=summary,
        used_updates=1,
        remaining_updates=2,
    )

    assert "总分：4" in view.plain_text
    assert "剩余更新次数：2（已用 1）" in view.plain_text
    assert "- 舞萌：4分（1首）" in view.plain_text
    assert "- SDVX：未上传" in view.plain_text
    assert "难度底分" not in view.plain_text
    assert "原始" not in view.plain_text
    assert "- **舞萌**：4分（1首）" in view.markdown
    assert "- **SDVX**：未上传" in view.markdown
    assert "难度底分" not in view.markdown


def test_leaderboard_renders_ranks_totals_and_cutoff():
    rule = _rule()
    g1 = rule.games[0]
    g2 = g1.model_copy(update={"game_id": "g2", "name": "SDVX"})
    g3 = g1.model_copy(update={"game_id": "g3", "name": "IIDX"})
    multi_rule = rule.model_copy(
        update={
            "games": [
                g1.model_copy(update={"name": "中二"}),
                g2,
                g3,
            ],
            "leaderboards": [
                rule.leaderboards[0].model_copy(
                    update={"cutoff": rule.leaderboards[0].cutoff.model_copy(update={"rank": 2})}
                )
            ],
        }
    )
    board = multi_rule.get_leaderboard("individual")
    rows = [
        LeaderboardRow(
            participant_id="7",
            display_name="雪里屋里",
            rank=1,
            total_points=30.0,
            raw_sum={"score": 100.0},
            tie_sum={"score": 100.0},
            task_count=2,
            last_achieved_at=None,
            above_cutoff=True,
            selected_games=("g1", "g2", "g3"),
            game_points={"g1": 14.0, "g2": 16.0},
        ),
        LeaderboardRow(
            participant_id="8",
            display_name="秤秤秤砣子",
            rank=2,
            total_points=7.0,
            raw_sum={"score": 90.0},
            tie_sum={"score": 90.0},
            task_count=1,
            last_achieved_at=None,
            above_cutoff=True,
            selected_games=("g1", "g2", "g3"),
            game_points={"g2": 7.0},
        ),
        LeaderboardRow(
            participant_id="9",
            display_name="路人丙",
            rank=3,
            total_points=4.0,
            raw_sum={"score": 80.0},
            tie_sum={"score": 80.0},
            task_count=1,
            last_achieved_at=None,
            above_cutoff=False,
            selected_games=("g1",),
            game_points={"g1": 4.0},
        ),
    ]

    view = render_leaderboard(_event(), board, rows, rule=multi_rule, group=True)

    assert "1. 雪里屋里 — 总分30" in view.plain_text
    assert "[中二14  SDVX16  IIDX 未上传]" in view.plain_text
    assert "2. 秤秤秤砣子 — 总分7" in view.plain_text
    assert "[中二 未上传  SDVX7  IIDX 未上传]" in view.plain_text
    assert "--- 晋级线 ---" in view.plain_text
    assert "晋级线：前2名（目前第2名7分）" in view.plain_text
    assert "1. **雪里屋里** — 总分 **30**" in view.markdown
    assert "[中二14  SDVX16  IIDX 未上传]" in view.markdown
    assert "/tour rank" in view.markdown or "tour%20rank" in view.markdown

    # When fewer participants than cutoff rank, show shortage note with current last rank score
    short_board = board.model_copy(
        update={"cutoff": board.cutoff.model_copy(update={"rank": 4})}
    )
    short_view = render_leaderboard(
        _event(), short_board, rows[:2], rule=multi_rule, group=True
    )
    assert "晋级线：前4名（目前不足4人，当前第2名7分）" in short_view.plain_text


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


def test_should_escape_qq_markdown_tags_in_user_controlled_names():
    from src.plugins.tournament.domain.scoring import LeaderboardRow

    # Arrange: player name and event name contain QQ Official markdown injection tags
    evil_tag = "<qqbot-at-everyone />"
    evil_event = SimpleNamespace(
        id=1,
        slug="cup",
        name=f"测试赛 {evil_tag}",
        description=f"说明 {evil_tag}",
        status="active",
        timezone="Asia/Shanghai",
        rule_spec=_rule(),
    )
    board = _rule().get_leaderboard("individual")
    rows = [
        LeaderboardRow(
            participant_id="1",
            display_name=f"恶意选手 {evil_tag}",
            rank=1,
            total_points=10.0,
            raw_sum={},
            tie_sum={},
            task_count=1,
            last_achieved_at=None,
            above_cutoff=True,
        )
    ]

    # Act
    lb_view = render_leaderboard(evil_event, board, rows, rule=_rule(), group=True)
    info_view = render_tournament_info(evil_event, _rule(), stage_id="qual", group=True)

    # Assert: raw <qqbot-at-everyone /> must be HTML-escaped in markdown output
    assert evil_tag not in lb_view.markdown
    assert "&lt;qqbot-at-everyone /&gt;" in lb_view.markdown
    assert evil_tag not in info_view.markdown
    assert "&lt;qqbot-at-everyone /&gt;" in info_view.markdown


def test_should_include_stage_flag_in_score_guide_prefill_and_survive_deleted_selected_game():
    from urllib.parse import unquote
    from src.plugins.tournament.commands.formatter import render_score_guide
    from src.plugins.tournament.service.participant_service import ParticipantStageDetail

    # Arrange: rule with per_game quota scope; participant still has a deleted game_id in selected_games
    base_rule = _rule()
    per_game_stage = base_rule.stages[0].model_copy(
        update={
            "stage_id": "final",
            "submission_policy": base_rule.stages[0].submission_policy.model_copy(
                update={"quota_mode": "updates_only", "quota_scope": "per_game", "max_count": 2}
            ),
        }
    )
    rule = base_rule.model_copy(update={"stages": [per_game_stage]})
    participant = SimpleNamespace(id=7, display_name="小明")
    entry = SimpleNamespace(track_id="default", selected_games=["g1", "removed_game"])
    detail = ParticipantStageDetail(
        participant_id=7,
        display_name="小明",
        stage_id="final",
        track_id="default",
        selected_games=("g1", "removed_game"),
        selection_locked=False,
        advancement_status="active",
        scores=(),
    )

    # Act 1: render_participant_me survives removed_game and does NOT claim "不限" for per_game quota
    me_view = render_participant_me(
        _event(), rule, detail, used_updates=2, remaining_updates=None, group=True
    )
    # Act 2: render_score_guide survives removed_game in game-selection step
    game_guide = render_score_guide(
        _event(), rule, per_game_stage, participant=participant, entry=entry, stage_option="final", group=True
    )
    # Act 3: render_score_guide includes --stage=final in QQ markdown prefill commands (task list & field prompt)
    game = rule.get_game("g1")
    task = rule.get_task("final", "default", "g1", "t1")
    task_guide = render_score_guide(
        _event(), rule, per_game_stage, participant=participant, entry=entry, game=game, stage_option="final", group=True
    )
    field_guide = render_score_guide(
        _event(), rule, per_game_stage, participant=participant, entry=entry, game=game, task=task, fields=game.input_fields, stage_option="final", group=True
    )

    # Assert
    assert "removed_game" in me_view.plain_text
    assert "剩余更新次数：不限" not in me_view.plain_text
    assert "removed_game" in game_guide.plain_text
    assert "--stage=final" in unquote(task_guide.markdown)
    assert "--stage=final" in unquote(field_guide.markdown)


def test_should_render_distinct_scoped_task_metadata_for_same_task_id_across_tracks():
    from src.plugins.tournament.catalog_bridge import TaskCatalogMetadata
    from src.plugins.tournament.domain.schema import TaskSpec, TrackSpec

    # Arrange: two tracks share task_id="t1" under the same game "g1"
    base = _rule()
    rule = base.model_copy(
        update={
            "tracks": [
                TrackSpec(track_id="open", name="公开组"),
                TrackSpec(track_id="master", name="大师组"),
            ],
            "stages": [
                base.stages[0].model_copy(
                    update={
                        "track_pools": {
                            "open": {"g1": [TaskSpec(task_id="t1")]},
                            "master": {"g1": [TaskSpec(task_id="t1")]},
                        }
                    }
                )
            ],
        }
    )
    scoped_meta = {
        ("qual", "open", "t1"): TaskCatalogMetadata(
            game_code="maimai",
            song_id="101",
            title="公开组曲目",
            artist="Artist 1",
            chart_label="DX EXPERT 12",
            jacket_url=None,
            lookup_command="/mai.song 101",
        ),
        ("qual", "master", "t1"): TaskCatalogMetadata(
            game_code="maimai",
            song_id="202",
            title="大师组曲目",
            artist="Artist 2",
            chart_label="DX MASTER 14",
            jacket_url=None,
            lookup_command="/mai.song 202",
        ),
    }

    # Act
    view = render_tournament_info(
        _event(), rule, stage_id="qual", game_id="g1", task_metadata=scoped_meta
    )

    # Assert
    assert "公开组曲目" in view.plain_text
    assert "/mai.song 101" in view.plain_text
    assert "大师组曲目" in view.plain_text
    assert "/mai.song 202" in view.plain_text

