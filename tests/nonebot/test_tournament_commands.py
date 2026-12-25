from __future__ import annotations

from contextlib import asynccontextmanager
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

import asyncio
import pytest
import pytest_asyncio
from nonebot.exception import FinishedException
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.plugins.tournament.domain import (
    GameSelectionSpec,
    GameSpec,
    InputFieldSpec,
    RangeRuleSpec,
    RuleSpec,
    ScoreComponentSpec,
    ScoringSpec,
    SortKeySpec,
    LeaderboardSpec,
    StageSpec,
    SubmissionPolicySpec,
    TaskSpec,
    TrackSpec,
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
            )
        ],
    )


@dataclass
class CommandHarness:
    engine: Any
    sessions: async_sessionmaker[AsyncSession]
    tournament_id: int
    admin: Any
    runtime: Any


async def _build_harness(tmp_path, monkeypatch) -> CommandHarness:
    import nonebot

    Model = nonebot.require("nonebot_plugin_orm").Model

    from src.plugins.permission_admin.core import PermissionManager
    from src.plugins.tournament.commands.handlers import TourRuntime, configure_runtime
    from src.plugins.tournament.service import ActorContext, PermissionService
    from src.plugins.tournament.storage import TOURNAMENT_TABLES

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'commands.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Model.metadata.create_all, tables=TOURNAMENT_TABLES)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    manager = PermissionManager()
    monkeypatch.setattr(PermissionManager, "_persist_to_disk", lambda self: None)
    manager.grant_capability("tournament.admin", 1001)
    permissions = PermissionService(lambda: manager)
    runtime = TourRuntime.create(
        session_factory=sessions,
        permission_manager_getter=lambda: manager,
    )
    configure_runtime(runtime)

    admin = ActorContext(user_id="1001")
    event = await runtime.tournaments.create_tournament(
        admin,
        slug="star-cup",
        name="星空杯",
        rule_spec=_rule(),
    )
    event = await runtime.tournaments.update_meta(
        admin,
        event.id,
        expected_version=event.rule_version,
        status="active",
    )
    return CommandHarness(
        engine=engine,
        sessions=sessions,
        tournament_id=event.id,
        admin=admin,
        runtime=runtime,
    )


async def _dispose_harness(harness: CommandHarness) -> None:
    from src.plugins.tournament.commands.handlers import reset_runtime

    reset_runtime()
    await harness.engine.dispose()


@asynccontextmanager
async def open_harness(tmp_path, monkeypatch):
    harness = None
    try:
        harness = await _build_harness(tmp_path, monkeypatch)
        yield harness
    finally:
        if harness is not None:
            await _dispose_harness(harness)


@pytest_asyncio.fixture
async def command_harness(app, seeded_song_db, tmp_path, monkeypatch) -> CommandHarness:
    async with open_harness(tmp_path, monkeypatch) as harness:
        yield harness


@pytest_asyncio.fixture(autouse=True)
async def keep_event_loop_wakeable():
    """Keep the selector wakeable around aiosqlite + NoneBug on Python 3.12.16."""

    async def heartbeat():
        while True:
            await asyncio.sleep(0.02)

    task = asyncio.create_task(heartbeat())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


def _group_event(message, message_id: int, user_id: int = 1001):
    from nonebot.adapters.onebot.v11 import GroupMessageEvent

    return GroupMessageEvent(
        time=1,
        self_id=10000,
        post_type="message",
        sub_type="normal",
        user_id=user_id,
        message_type="group",
        message_id=message_id,
        message=message,
        raw_message=str(message),
        font=0,
        sender={"user_id": user_id, "nickname": "tester"},
        group_id=456,
    )


def _capture(monkeypatch) -> list[Any]:
    from src.plugins.tournament.commands import handlers

    views: list[Any] = []

    async def send(bot, event, *, plain_text, markdown=None, at_sender=False):
        from src.plugins.tournament.commands.formatter import RenderedView

        views.append(RenderedView(plain_text, markdown or plain_text))
        raise FinishedException

    monkeypatch.setattr(handlers, "send_rendered", send)
    return views


async def _dispatch(app, text: str, message_id: int, user_id: int = 1001):
    from nonebot.adapters.onebot.v11 import Adapter, Bot, Message
    from src.plugins.tournament.commands.handlers import tour_command

    async with app.test_matcher(tour_command) as ctx:
        bot = ctx.create_bot(
            base=Bot, adapter=ctx.create_adapter(base=Adapter), self_id="10000"
        )
        ctx.receive_event(
            bot, _group_event(Message(text), message_id, user_id=user_id)
        )


async def _dispatch_message(app, message, message_id: int, user_id: int = 1001):
    from nonebot.adapters.onebot.v11 import Adapter, Bot
    from src.plugins.tournament.commands.handlers import tour_command

    async with app.test_matcher(tour_command) as ctx:
        bot = ctx.create_bot(
            base=Bot, adapter=ctx.create_adapter(base=Adapter), self_id="10000"
        )
        ctx.receive_event(bot, _group_event(message, message_id, user_id=user_id))


async def test_list_and_info_show_visible_tournament_and_tasks(
    app, command_harness, monkeypatch
):
    views = _capture(monkeypatch)

    await _dispatch(app, "/tour list", 1)
    await _dispatch(app, "/tour info star-cup qual", 2)

    assert "星空杯" in views[0].plain_text
    assert "课题曲 1" in views[1].plain_text
    assert JACKET_URL in views[1].plain_text
    assert f"![封面]({JACKET_URL})" in views[1].markdown


async def test_join_and_pick_select_games_for_self(
    app, command_harness, monkeypatch
):
    from src.plugins.tournament.storage.repository import TournamentRepository

    views = _capture(monkeypatch)

    await _dispatch(app, "/tour join star-cup", 3)
    await _dispatch(app, "/tour pick star-cup 舞萌", 4)

    assert "报名成功" in views[0].plain_text
    assert "已选游戏：舞萌" in views[1].plain_text
    participants = await command_harness.runtime.participants.list_participants(
        command_harness.admin, command_harness.tournament_id
    )
    participant_id = next(
        item.participant_id for item in participants if item.display_name == "tester"
    )
    async with command_harness.sessions() as session:
        entry = await TournamentRepository(session).get_stage_entry(
            command_harness.tournament_id, "qual", participant_id
        )
    assert entry.selected_games == ["g1"]


async def test_offline_register_score_and_at_binding_flow(
    app, command_harness, monkeypatch
):
    from nonebot.adapters.onebot.v11 import Message, MessageSegment
    from src.plugins.tournament.storage.repository import TournamentRepository

    views = _capture(monkeypatch)

    await _dispatch(app, "/tour register star-cup 路人甲 -", 5)
    participants = await command_harness.runtime.participants.list_participants(
        command_harness.admin, command_harness.tournament_id
    )
    participant_id = next(
        item.participant_id for item in participants if item.display_name == "路人甲"
    )
    await command_harness.runtime.participants.set_stage_selection(
        command_harness.admin,
        command_harness.tournament_id,
        "qual",
        participant_id=participant_id,
        selected_games=["g1"],
    )

    await _dispatch(
        app,
        "/tour score star-cup 路人甲 舞萌 t1 difficulty=3 score=100",
        6,
    )
    binding_message = (
        Message("/tour bind star-cup 路人甲 ") + MessageSegment.at(2002)
    )
    await _dispatch_message(app, binding_message, 7)

    assert "未绑定 QQ" in views[0].plain_text
    assert "diff_pt 3" in views[1].plain_text
    assert "单曲总分：4（变化 +4）" in views[1].plain_text
    assert "剩余更新次数：3" in views[1].plain_text
    assert "绑定到 QQ 2002" in views[2].plain_text
    async with command_harness.sessions() as session:
        bound = await TournamentRepository(session).get_participant(participant_id)
    assert bound.user_id == "2002"


async def test_me_and_rank_show_components_and_leaderboard(
    app, command_harness, monkeypatch
):
    views = _capture(monkeypatch)

    await _dispatch(app, "/tour join star-cup", 8)
    await _dispatch(app, "/tour pick star-cup 舞萌", 9)
    await _dispatch(
        app,
        "/tour score star-cup tester 舞萌 t1 difficulty=2 score=100",
        10,
    )
    await _dispatch(app, "/tour me star-cup qual", 11)
    await _dispatch(app, "/tour rank star-cup individual", 12)

    assert "已选游戏：g1" in views[3].plain_text
    assert "难度底分 2" in views[3].plain_text
    assert "剩余更新次数：3（已用 0）" in views[3].plain_text
    assert "1. tester — 3" in views[4].plain_text


async def test_sync_dry_run_reports_no_policy_without_provider(
    app, command_harness, monkeypatch
):
    views = _capture(monkeypatch)

    await _dispatch(app, "/tour sync star-cup qual --dry-run", 13)

    assert "Dry-run 预览" in views[0].plain_text
    assert "没有可同步的游戏策略" in views[0].plain_text


async def test_unauthorized_score_and_register_return_permission_errors(
    app, command_harness, monkeypatch
):
    views = _capture(monkeypatch)

    await _dispatch(app, "/tour register star-cup 路人甲 -", 14, user_id=3003)
    await _dispatch(
        app,
        "/tour score star-cup 路人甲 舞萌 t1 difficulty=1 score=100",
        15,
        user_id=3003,
    )

    assert "赛事操作失败" in views[0].plain_text
    assert "manage_participants" in views[0].plain_text
    assert "赛事操作失败" in views[1].plain_text
    assert "submit_score" in views[1].plain_text


async def test_should_handle_official_qq_group_and_private_commands_after_legacy_restriction(
    app, command_harness, qq_transport
):
    from types import SimpleNamespace
    from src.plugin_routing import restrict_legacy_matchers
    from src.plugins.tournament.commands.handlers import tour_command
    from tests.fixtures.qq import qq_message

    # Arrange official QQ bot with legacy matcher restriction applied as in bootstrap.py.
    bot, sent = qq_transport
    restrict_legacy_matchers([SimpleNamespace(matcher={tour_command})])

    group_event = qq_message(True, "/tour help")
    private_event = qq_message(False, "/赛事 列表").model_copy(
        update={"id": "msg-0008"}
    )

    # Act
    async with app.test_matcher(tour_command) as ctx:
        ctx.receive_event(bot, group_event)
        ctx.receive_event(bot, private_event)

    # Assert both official QQ channels enter the handler and send Markdown replies.
    assert [path for path, _ in sent] == [
        "/v2/groups/group-007/messages",
        "/v2/users/000123/messages",
    ]
    from urllib.parse import unquote

    assert "## 赛事系统指令" in sent[0][1]["markdown"]["content"]
    assert "/tour list" in unquote(sent[0][1]["markdown"]["content"])
    assert "星空杯" in sent[1][1]["markdown"]["content"]


async def test_should_resolve_official_superuser_legacy_keys_and_mention_user_on_qq(
    app, command_harness, uuid_storage, qq_transport, monkeypatch
):
    from nonebot.adapters.qq import Message as QQMessage, MessageSegment as QQSegment
    from src.plugins.tournament.commands.handlers import tour_command
    from src.plugins.tournament.storage.repository import TournamentRepository
    from src.qq_identity import GroupBinding, UserBinding
    from tests.fixtures.qq import qq_message

    # Arrange official C2C superuser + bound official group admin with mention_user segment.
    bot, sent = qq_transport
    monkeypatch.setattr(bot.config, "superusers", {f"qq:{bot.self_id}:000123"})
    await GroupBinding.create(
        app_id=bot.self_id,
        group_openid="group-007",
        legacy_group="456",
        delivery="qq",
    )
    await UserBinding.create(
        app_id=bot.self_id,
        room="group-007",
        openid="member-A",
        qq="1001",
        source="manual",
    )

    register_event = qq_message(False, "/tour register star-cup 官方选手 -").model_copy(
        update={"id": "msg-qq-reg"}
    )
    bind_event = qq_message(True, "/tour bind star-cup 官方选手").model_copy(
        update={"id": "msg-qq-bind"}
    )
    bind_event.message = (
        QQMessage("/tour bind star-cup 官方选手 ") + QQSegment.mention_user("member-B")
    )

    # Act
    async with app.test_matcher(tour_command) as ctx:
        ctx.receive_event(bot, register_event)
        ctx.receive_event(bot, bind_event)

    # Assert official superuser created participant and bound admin bound the mentioned member.
    assert len(sent) == 2
    assert "已创建选手" in sent[0][1]["markdown"]["content"]
    assert "member-B" in sent[1][1]["markdown"]["content"]
    async with command_harness.sessions() as session:
        participants = await TournamentRepository(session).list_participants(
            command_harness.tournament_id
        )
    bound = next(item for item in participants if item.display_name == "官方选手")
    assert bound.user_id == "member-B"


async def test_should_register_and_bind_plain_openid_and_uuid_for_pure_openid_staff(
    app, command_harness, uuid_storage, qq_transport
):
    from src.plugins.tournament.commands.handlers import tour_command
    from src.plugins.tournament.storage.repository import TournamentRepository
    from tests.fixtures.qq import qq_message

    # Arrange a pure-OpenID referee granted membership via their OpenID (same across C2C & group).
    bot, sent = qq_transport
    referee_openid = "AAAABBBBCCCCDDDD1111222233334444"
    player_openid = "11223344556677889900AABBCCDDEEFF"
    player_uuid = "550e8400-e29b-41d4-a716-446655440000"
    await command_harness.runtime.tournaments.upsert_member(
        command_harness.admin,
        command_harness.tournament_id,
        target_user_id=referee_openid,
        role_preset="referee",
    )

    reg_event = qq_message(
        True, f"/tour register star-cup 纯OpenID选手 {player_openid}"
    ).model_copy(update={"id": "msg-openid-reg"})
    reg_event.author.member_openid = referee_openid

    bind_event = qq_message(
        True, f"/tour bind star-cup 纯OpenID选手 {player_uuid}"
    ).model_copy(update={"id": "msg-uuid-bind"})
    bind_event.author.member_openid = referee_openid

    # Act
    async with app.test_matcher(tour_command) as ctx:
        ctx.receive_event(bot, reg_event)
        ctx.receive_event(bot, bind_event)

    # Assert both plain 32-hex OpenID registration and UUID rebinding succeeded.
    assert len(sent) == 2
    assert f"已绑定 {player_openid}" in sent[0][1]["markdown"]["content"]
    assert player_uuid in sent[1][1]["markdown"]["content"]
    async with command_harness.sessions() as session:
        participants = await TournamentRepository(session).list_participants(
            command_harness.tournament_id
        )
    bound = next(item for item in participants if item.display_name == "纯OpenID选手")
    assert bound.user_id == player_uuid


