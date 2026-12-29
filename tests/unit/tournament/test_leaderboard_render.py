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
    assert ctx["rows"][2]["show_cutoff_after"] is False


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
