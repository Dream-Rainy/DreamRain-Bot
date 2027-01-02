from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.plugins.tournament.domain import (
    CutoffSpec,
    GameSelectionSpec,
    GameSpec,
    InputFieldSpec,
    LeaderboardRow,
    LeaderboardSpec,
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


def _sample_rule() -> RuleSpec:
    scoring = ScoringSpec(
        components=[
            ScoreComponentSpec(
                key="score_pt",
                label="分数底分",
                kind="range_table",
                source_field="score",
                rules=[RangeRuleSpec(min=0, value=1.0)],
            )
        ]
    )
    fields = [InputFieldSpec(key="score", label="分数", field_type="number")]
    return RuleSpec(
        games=[
            GameSpec(game_id="chuni", name="中二", input_fields=fields, scoring=scoring),
            GameSpec(game_id="sdvx", name="SDVX", input_fields=fields, scoring=scoring),
            GameSpec(game_id="iidx", name="IIDX", input_fields=fields, scoring=scoring),
        ],
        tracks=[TrackSpec(track_id="default", name="默认赛道")],
        stages=[
            StageSpec(
                stage_id="qual",
                name="预选",
                order=1,
                status="active",
                game_selection=GameSelectionSpec(min_games=3, max_games=3),
                submission_policy=SubmissionPolicySpec(quota_mode="unlimited"),
                track_pools={
                    "default": {
                        "chuni": [TaskSpec(task_id="c1", title="中二曲")],
                        "sdvx": [TaskSpec(task_id="s1", title="SDVX曲")],
                        "iidx": [TaskSpec(task_id="i1", title="IIDX曲")],
                    }
                },
            )
        ],
        leaderboards=[
            LeaderboardSpec(
                leaderboard_id="individual",
                title="个人总榜",
                subject="participant",
                stage_ids=["qual"],
                sort_keys=[SortKeySpec(field="total_points", order="desc")],
                cutoff=CutoffSpec(rank=2, label="晋级线"),
            )
        ],
    )


def _sample_event() -> SimpleNamespace:
    return SimpleNamespace(
        id=1,
        slug="tri-2027",
        name="新宿铁人三项积分赛2027",
        timezone="Asia/Shanghai",
    )


def _sample_rows() -> list[LeaderboardRow]:
    return [
        LeaderboardRow(
            participant_id="1",
            display_name="雪里屋里",
            rank=1,
            total_points=30.0,
            raw_sum={},
            tie_sum={},
            task_count=2,
            last_achieved_at=None,
            above_cutoff=True,
            selected_games=("chuni", "sdvx", "iidx"),
            game_points={"chuni": 14.0, "sdvx": 16.0},
        ),
        LeaderboardRow(
            participant_id="2",
            display_name="秤秤秤砣子",
            rank=2,
            total_points=7.0,
            raw_sum={},
            tie_sum={},
            task_count=1,
            last_achieved_at=None,
            above_cutoff=True,
            selected_games=("chuni", "sdvx", "iidx"),
            game_points={"sdvx": 7.0},
        ),
        LeaderboardRow(
            participant_id="3",
            display_name="路人丙",
            rank=3,
            total_points=4.0,
            raw_sum={},
            tie_sum={},
            task_count=1,
            last_achieved_at=None,
            above_cutoff=False,
            selected_games=("chuni",),
            game_points={"chuni": 4.0},
        ),
    ]


@pytest.mark.asyncio
async def test_should_render_leaderboard_image_with_full_page_template_and_cutoff_context(
    monkeypatch,
):
    from src.plugins.tournament.commands import render as rank_render

    # Arrange
    captured: dict = {}

    async def fake_template_to_pic(**kwargs):
        captured.update(kwargs)
        return b"\x89PNG\r\n\x1a\nfake-png"

    monkeypatch.setattr(rank_render, "template_to_pic", fake_template_to_pic)
    rule = _sample_rule()
    board = rule.get_leaderboard("individual")

    # Act
    img = await rank_render.render_leaderboard_image(
        _sample_event(), rule, board, _sample_rows()
    )

    # Assert
    assert img == b"\x89PNG\r\n\x1a\nfake-png"
    assert captured["template_name"] == "leaderboard.html"
    assert captured["full_page"] is True
    assert captured["pages"]["base_url"].endswith(
        "/chiffon_bot/shared/render_templates/fonts"
    )
    ctx = captured["templates"]
    assert ctx["event_name"] == "新宿铁人三项积分赛2027"
    assert ctx["board_title"] == "个人总榜"
    assert ctx["cutoff_summary"] == "晋级线：前2名（目前第2名7分）"
    assert len(ctx["rows"]) == 3
    assert ctx["rows"][0]["games"] == [
        {"name": "中二", "score": "14", "uploaded": True},
        {"name": "SDVX", "score": "16", "uploaded": True},
        {"name": "IIDX", "score": "未上传", "uploaded": False},
    ]
    assert ctx["rows"][1]["show_cutoff_after"] is True
    assert ctx["rows"][1]["cutoff_gap"] is None
    assert ctx["rows"][2]["show_cutoff_after"] is False
    assert ctx["rows"][2]["cutoff_gap"] == "-3"
    assert ctx["rows"][0]["uploaded_count"] == 2
    assert ctx["rows"][0]["selected_count"] == 3
    assert ctx["event_slug"] == "tri-2027"


@pytest.mark.asyncio
async def test_should_return_none_when_playwright_render_fails(monkeypatch):
    from src.plugins.tournament.commands import render as rank_render

    # Arrange
    async def boom(**kwargs):
        raise RuntimeError("playwright offline")

    monkeypatch.setattr(rank_render, "template_to_pic", boom)
    rule = _sample_rule()
    board = rule.get_leaderboard("individual")

    # Act
    img = await rank_render.render_leaderboard_image(
        _sample_event(), rule, board, _sample_rows()
    )

    # Assert
    assert img is None


@pytest.mark.asyncio
async def test_should_send_image_with_markdown_buttons_on_official_qq(monkeypatch):
    from nonebot.adapters.qq import Message as QQMessage, MessageSegment as QQSegment
    from src.plugins.platform_adapter import capability, sender

    # Arrange: fake official QQ bot with MARKDOWN capability
    sent_messages: list[object] = []

    class FakeQQBot:
        async def send(self, event, message):
            sent_messages.append(message)
            return {"id": "ok"}

    bot = FakeQQBot()
    monkeypatch.setattr(
        capability,
        "get_capabilities",
        lambda _bot: frozenset({capability.AdapterCapability.MARKDOWN}),
    )
    monkeypatch.setattr(
        sender,
        "get_capabilities",
        lambda _bot: frozenset({capability.AdapterCapability.MARKDOWN}),
    )

    # Act
    await sender.send_rendered(
        bot,
        object(),
        plain_text="fallback",
        markdown="### 快捷操作\n按钮",
        image=b"\x89PNG\r\n\x1a\nfake",
    )

    # Assert: single mixed QQMessage containing file_image + markdown
    assert len(sent_messages) == 1
    msg = sent_messages[0]
    assert isinstance(msg, QQMessage)
    assert [seg.type for seg in msg] == ["file_image", "markdown"]
    assert msg[0].data["content"] == b"\x89PNG\r\n\x1a\nfake"


def test_should_separate_incomplete_rows_in_formatter_and_render_context():
    from src.plugins.tournament.commands.formatter import render_leaderboard
    from src.plugins.tournament.commands.render import build_leaderboard_template_context

    # Arrange: 1 completed row (rank 1, cutoff=1) and 1 incomplete row (rank 0, higher provisional score)
    rule = _sample_rule()
    board = rule.get_leaderboard("individual").model_copy(
        update={
            "cutoff": CutoffSpec(rank=1, label="晋级线"),
            "completion_requirement": "all_selected_games",
        }
    )
    rows = [
        LeaderboardRow(
            participant_id="2",
            display_name="完赛选手",
            rank=1,
            total_points=24.0,
            raw_sum={},
            tie_sum={},
            task_count=3,
            last_achieved_at=None,
            above_cutoff=True,
            selected_games=("chuni", "sdvx", "iidx"),
            game_points={"chuni": 8.0, "sdvx": 8.0, "iidx": 8.0},
            is_complete=True,
            completed_games=3,
            required_games=3,
            required_tasks=3,
        ),
        LeaderboardRow(
            participant_id="1",
            display_name="雪里屋里",
            rank=0,
            total_points=30.0,
            raw_sum={},
            tie_sum={},
            task_count=2,
            last_achieved_at=None,
            above_cutoff=False,
            selected_games=("chuni", "sdvx", "iidx"),
            game_points={"chuni": 14.0, "sdvx": 16.0},
            is_complete=False,
            completed_games=2,
            required_games=3,
            required_tasks=3,
        ),
    ]

    # Act
    view = render_leaderboard(_sample_event(), board, rows, rule=rule, group=True)
    ctx = build_leaderboard_template_context(_sample_event(), rule, board, rows)

    # Assert text/markdown separates incomplete section and cutoff uses completed #1 (24 pts, not 30)
    assert "1. 完赛选手 — 总分24" in view.plain_text
    assert "晋级线：前1名（目前第1名24分）" in view.plain_text
    assert "未完赛" in view.plain_text
    assert "— 雪里屋里 — 总分30" in view.plain_text

    # Assert Playwright context splits qualified_rows vs incomplete_rows
    assert len(ctx["qualified_rows"]) == 1
    assert len(ctx["chasing_rows"]) == 0
    assert len(ctx["incomplete_rows"]) == 1
    assert ctx["incomplete_rows"][0]["display_name"] == "雪里屋里"
    assert ctx["cutoff_summary"] == "晋级线：前1名（目前第1名24分）"


def test_should_html_escape_untrusted_names_in_leaderboard_template():
    from pathlib import Path
    import jinja2

    from src.plugins.tournament.commands import render as render_mod
    from src.plugins.tournament.commands.render import (
        build_leaderboard_template_context,
    )

    # Arrange: player name and event name contain HTML/XSS payloads and benign angle brackets
    rule = _sample_rule()
    board = rule.get_leaderboard("individual")
    event = SimpleNamespace(
        id=1,
        slug="cup<xss>",
        name='<img src=x onerror="alert(1)">杯',
        timezone="Asia/Shanghai",
    )
    rows = [
        LeaderboardRow(
            participant_id="1",
            display_name='<script>alert("x")</script> <Alice>',
            rank=1,
            total_points=30.0,
            raw_sum={},
            tie_sum={},
            task_count=1,
            last_achieved_at=None,
            above_cutoff=True,
            selected_games=("chuni",),
            game_points={"chuni": 30.0},
            is_complete=True,
        ),
    ]
    ctx = build_leaderboard_template_context(event, rule, board, rows)

    # Act: render with default Jinja2 autoescape=False (matching html_render._template_environment)
    template_dir = Path(render_mod.__file__).resolve().parents[1] / "templates"
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(template_dir)),
        enable_async=False,
    )
    rendered = env.get_template("leaderboard.html").render(**ctx)

    # Assert: raw HTML tags are escaped while template structure remains valid HTML
    assert "<script>" not in rendered
    assert '<img src=x onerror="alert(1)">' not in rendered
    assert "&lt;script&gt;alert(&#34;x&#34;)&lt;/script&gt; &lt;Alice&gt;" in rendered
    assert "&lt;img src=x onerror=&#34;alert(1)&#34;&gt;杯" in rendered
    assert '<div class="rank-row rank-1">' in rendered

