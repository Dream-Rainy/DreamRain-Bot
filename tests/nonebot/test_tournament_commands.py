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

    async def send(
        bot, event, *, plain_text, markdown=None, image=None, at_sender=False
    ):
        from src.plugins.tournament.commands.formatter import RenderedView

        views.append(RenderedView(plain_text, markdown or plain_text, image=image))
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
    from urllib.parse import unquote

    views = _capture(monkeypatch)

    await _dispatch(app, "/tour list", 1)
    await _dispatch(app, "/tour info star-cup qual", 2)
    await _dispatch(app, "/tour info star-cup qual g1", 3)

    assert "星空杯" in views[0].plain_text
    assert "/tour info star-cup qual g1" in unquote(views[1].markdown)
    assert "课题曲 1" not in views[1].markdown
    assert "课题曲 1" in views[2].plain_text
    assert JACKET_URL in views[2].plain_text
    assert "- **课题曲 1**" in views[2].markdown
    assert "![封面]" not in views[2].markdown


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

    assert "总分：3" in views[3].plain_text
    assert "- 舞萌：3分（1首）" in views[3].plain_text
    assert "难度底分" not in views[3].plain_text
    assert "剩余更新次数：3（已用 0）" in views[3].plain_text
    assert "1. tester — 总分3" in views[4].plain_text
    assert "[舞萌3]" in views[4].plain_text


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


async def test_tour_list_and_info_render_clickable_actions_tracks_and_clean_formatting(
    app, command_harness, monkeypatch
):
    from urllib.parse import unquote

    # Arrange
    views = _capture(monkeypatch)

    # Act
    await _dispatch(app, "/tour list", 1)
    await _dispatch(app, "/tour info star-cup", 2)
    await _dispatch(app, "/tour info star-cup 舞萌", 3)

    # Assert 1: /tour list has clickable commands in markdown and clean plain text
    list_md = unquote(views[0].markdown)
    assert "/tour info star-cup" in list_md
    assert "/tour join star-cup" in list_md
    assert "/tour leave star-cup" in list_md
    assert "/tour me star-cup" in list_md
    assert "/tour rank star-cup" in list_md
    assert "<qqbot-cmd-" in views[0].markdown
    assert "<qqbot-cmd-" not in views[0].plain_text

    # Assert 2: /tour info overview simplifies "选 1 个游戏", shows game picker & quick actions
    info_md = unquote(views[1].markdown)
    assert "选 1 个游戏" in views[1].plain_text
    assert "选 1~1 个游戏" not in views[1].plain_text
    assert "选 1 个游戏" in info_md
    assert "### 赛道" in info_md
    assert "/tour info star-cup g1" in info_md
    assert "/tour join star-cup" in info_md
    assert "/tour leave star-cup" in info_md

    # Assert 3: /tour info <slug> <game> expands tasks and omits raw "default"
    game_md = unquote(views[2].markdown)
    assert "#### 预选 / 舞萌" in game_md
    assert "#### 预选 / default / 舞萌" not in game_md
    assert "课题曲 1" in game_md
    assert "/tour info star-cup" in game_md


async def test_tour_join_switch_track_leave_and_rejoin_lifecycle(
    app, command_harness, monkeypatch
):
    from urllib.parse import unquote
    from src.plugins.tournament.storage.repository import TournamentRepository

    # Arrange a multi-track tournament open for registration
    base = _rule()
    multi_rule = base.model_copy(
        update={
            "tracks": [
                TrackSpec(track_id="novice", name="萌新组"),
                TrackSpec(track_id="master", name="大师组"),
            ],
            "stages": [
                StageSpec(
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
                        "novice": {"g1": [TaskSpec(task_id="t1", title="萌新曲")]},
                        "master": {"g1": [TaskSpec(task_id="t2", title="大师曲")]},
                    },
                )
            ],
        }
    )
    multi = await command_harness.runtime.tournaments.create_tournament(
        command_harness.admin,
        slug="multi-cup",
        name="双赛道杯",
        rule_spec=multi_rule,
    )
    multi = await command_harness.runtime.tournaments.update_meta(
        command_harness.admin,
        multi.id,
        expected_version=multi.rule_version,
        status="registration",
    )
    views = _capture(monkeypatch)

    # Act 1: /tour info lists both tracks & game button; clicking game expands track pools with track names
    await _dispatch(app, "/tour info multi-cup", 10, user_id="20001")
    await _dispatch(app, "/tour info multi-cup g1", 100, user_id="20001")
    info_md = unquote(views[0].markdown)
    game_md = unquote(views[1].markdown)
    assert "萌新组" in info_md and "大师组" in info_md
    assert "/tour join multi-cup novice" in info_md
    assert "/tour track multi-cup master" in info_md
    assert "/tour info multi-cup g1" in info_md
    assert "#### 预选 / 萌新组 / 舞萌" in game_md

    # Act 2: join by Chinese track name -> switch track by Chinese name -> leave -> rejoin
    await _dispatch(app, "/tour join multi-cup 萌新组", 11, user_id="20001")
    await _dispatch(app, "/tour track multi-cup 大师组", 12, user_id="20001")
    await _dispatch(app, "/tour leave multi-cup", 13, user_id="20001")

    async with command_harness.sessions() as session:
        parts_after_leave = await TournamentRepository(session).list_participants(multi.id)
    part_after_leave = next(
        (item for item in parts_after_leave if item.user_id == "20001"), None
    )
    assert part_after_leave is not None
    assert part_after_leave.status == "withdrawn"
    assert part_after_leave.default_track_id == "master"

    await _dispatch(app, "/tour join multi-cup novice", 14, user_id="20001")
    async with command_harness.sessions() as session:
        parts_after_rejoin = await TournamentRepository(session).list_participants(multi.id)
    part_after_rejoin = next(
        (item for item in parts_after_rejoin if item.user_id == "20001"), None
    )
    assert part_after_rejoin is not None
    assert part_after_rejoin.status == "active"
    assert part_after_rejoin.default_track_id == "novice"


async def test_tour_switch_track_rejects_locked_stage(
    app, command_harness, monkeypatch
):
    # Arrange a multi-track tournament and lock the participant's stage selection
    base = _rule()
    multi_rule = base.model_copy(
        update={
            "tracks": [
                TrackSpec(track_id="novice", name="萌新组"),
                TrackSpec(track_id="master", name="大师组"),
            ],
            "stages": [
                StageSpec(
                    stage_id="qual",
                    name="预选",
                    order=1,
                    status="active",
                    game_selection=GameSelectionSpec(
                        min_games=1, max_games=1, allow_change_after_submit=False
                    ),
                    submission_policy=SubmissionPolicySpec(
                        quota_mode="updates_only",
                        quota_scope="participant_total",
                        max_count=3,
                    ),
                    track_pools={
                        "novice": {"g1": [TaskSpec(task_id="t1", title="萌新曲")]},
                        "master": {"g1": [TaskSpec(task_id="t2", title="大师曲")]},
                    },
                )
            ],
        }
    )
    multi = await command_harness.runtime.tournaments.create_tournament(
        command_harness.admin,
        slug="locked-cup",
        name="锁定杯",
        rule_spec=multi_rule,
    )
    multi = await command_harness.runtime.tournaments.update_meta(
        command_harness.admin,
        multi.id,
        expected_version=multi.rule_version,
        status="active",
    )
    views = _capture(monkeypatch)
    await _dispatch(app, "/tour join locked-cup novice", 20, user_id="20002")
    part = (
        await command_harness.runtime.participants.list_participants(
            command_harness.admin, multi.id
        )
    )[0]
    await command_harness.runtime.participants.set_stage_selection(
        command_harness.admin,
        multi.id,
        "qual",
        participant_id=part.participant_id,
        selected_games=["g1"],
        lock=True,
    )

    # Act
    await _dispatch(app, "/tour track locked-cup master", 21, user_id="20002")

    # Assert
    assert "锁定" in views[-1].plain_text


async def test_tour_info_game_enriches_chart_ref_from_arcade_helper(
    app, command_harness, monkeypatch
):
    from urllib.parse import unquote
    from src.plugins.tournament import catalog_bridge
    from src.plugins.tournament.domain import ChartRefSpec

    # Arrange a tournament task bound to arcade-helper via chart_ref
    base = _rule()
    linked_rule = base.model_copy(
        update={
            "stages": [
                StageSpec(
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
                                    task_id="t_teo",
                                    title="テオ",
                                    chart_ref=ChartRefSpec(
                                        game_code="maimai",
                                        song_id="834",
                                        chart_type="dx",
                                        level_index=3,
                                    ),
                                )
                            ]
                        }
                    },
                )
            ],
        }
    )
    linked = await command_harness.runtime.tournaments.create_tournament(
        command_harness.admin,
        slug="catalog-cup",
        name="曲库联动杯",
        rule_spec=linked_rule,
    )
    linked = await command_harness.runtime.tournaments.update_meta(
        command_harness.admin,
        linked.id,
        expected_version=linked.rule_version,
        status="active",
    )

    async def fake_resolve(tasks):
        return {
            "t_teo": catalog_bridge.TaskCatalogMetadata(
                game_code="maimai",
                song_id="834",
                title="テオ",
                artist="Omoi",
                chart_label="DX MASTER 14+ (14.7)",
                jacket_url="https://assets2.lxns.net/maimai/jacket/834.png",
                lookup_command="/mai.song 834",
            )
        }

    monkeypatch.setattr(
        catalog_bridge, "resolve_task_catalog_metadata", fake_resolve
    )
    views = _capture(monkeypatch)

    # Act
    await _dispatch(app, "/tour info catalog-cup g1", 30)

    # Assert
    view = views[0]
    md = unquote(view.markdown)
    assert "テオ" in view.plain_text
    assert "Omoi" in view.plain_text
    assert "https://assets2.lxns.net/maimai/jacket/834.png" in view.plain_text
    assert "DX MASTER 14+ (14.7)" in md
    assert "/mai.song 834" in md
    assert "![封面]" not in md


async def test_tour_pick_incremental_unpick_panel_and_score_guide_and_positional_payload(
    app, command_harness, monkeypatch
):
    from urllib.parse import unquote

    # Arrange: 3-game, pick-2 tournament
    base = _rule()
    g1 = base.games[0]
    g2 = g1.model_copy(update={"game_id": "g2", "name": "中二"})
    g3 = g1.model_copy(update={"game_id": "g3", "name": "SDVX"})
    pick_rule = base.model_copy(
        update={
            "games": [g1, g2, g3],
            "stages": [
                StageSpec(
                    stage_id="qual",
                    name="预选",
                    order=1,
                    status="active",
                    game_selection=GameSelectionSpec(min_games=2, max_games=2),
                    submission_policy=SubmissionPolicySpec(
                        quota_mode="updates_only",
                        quota_scope="participant_total",
                        max_count=3,
                    ),
                    track_pools={
                        "default": {
                            "g1": [TaskSpec(task_id="t1", title="舞萌曲")],
                            "g2": [TaskSpec(task_id="t2", title="中二曲")],
                            "g3": [TaskSpec(task_id="t3", title="SDVX曲")],
                        }
                    },
                )
            ],
        }
    )
    event = await command_harness.runtime.tournaments.create_tournament(
        command_harness.admin,
        slug="pick-cup",
        name="多选杯",
        rule_spec=pick_rule,
    )
    event = await command_harness.runtime.tournaments.update_meta(
        command_harness.admin,
        event.id,
        expected_version=event.rule_version,
        status="active",
    )
    views = _capture(monkeypatch)

    # Act 1: Join, incrementally pick 1 game, open panel, unpick, then complete 2/2
    await _dispatch(app, "/tour join pick-cup", 40)
    await _dispatch(app, "/tour pick pick-cup g1", 41)
    pick1_md = unquote(views[-1].markdown)
    assert "1/2" in views[-1].plain_text
    assert "/tour pick pick-cup g2" in pick1_md
    assert "/tour unpick pick-cup g1" in pick1_md

    await _dispatch(app, "/tour pick pick-cup", 42)
    assert "1/2" in views[-1].plain_text
    assert "/tour pick pick-cup g3" in unquote(views[-1].markdown)

    await _dispatch(app, "/tour unpick pick-cup g1", 43)
    assert "0/2" in views[-1].plain_text

    await _dispatch(app, "/tour pick pick-cup g1", 44)
    await _dispatch(app, "/tour pick pick-cup g2", 45)
    assert "2/2" in views[-1].plain_text

    # Act 2: Interactive /tour score guide (partial args) + positional shorthand submission
    parts = await command_harness.runtime.participants.list_participants(
        command_harness.admin, event.id
    )
    pid = parts[0].participant_id

    await _dispatch(app, "/tour score pick-cup", 46)
    assert f"/tour score pick-cup {pid}" in unquote(views[-1].markdown)

    await _dispatch(app, f"/tour score pick-cup {pid} g1", 47)
    guide_md = unquote(views[-1].markdown)
    assert "舞萌曲" in guide_md
    assert f"/tour score pick-cup {pid} g1 t1 " in guide_md

    await _dispatch(app, f"/tour score pick-cup {pid} g1 t1 3 100", 48)
    assert "单曲总分：4" in views[-1].plain_text


async def test_tour_list_hides_group_restricted_and_draft_tournaments_in_unrelated_group_even_for_admin(
    app, command_harness, monkeypatch
):
    from nonebot.adapters.onebot.v11 import Adapter, Bot, GroupMessageEvent, Message, PrivateMessageEvent
    from src.plugins.tournament.commands.handlers import tour_command

    # Arrange: admin (1001) creates one group-restricted event (group 777) and one draft event
    restricted = await command_harness.runtime.tournaments.create_tournament(
        command_harness.admin,
        slug="group777-cup",
        name="七七七专属杯",
        rule_spec=_rule(),
        visibility_mode="groups",
        allowed_group_ids=["777"],
    )
    await command_harness.runtime.tournaments.update_meta(
        command_harness.admin,
        restricted.id,
        expected_version=restricted.rule_version,
        status="active",
    )
    await command_harness.runtime.tournaments.create_tournament(
        command_harness.admin,
        slug="secret-draft",
        name="秘密草稿杯",
        rule_spec=_rule(),
    )
    views = _capture(monkeypatch)

    async def send_list(group_id: int | None, msg_id: int):
        async with app.test_matcher(tour_command) as ctx:
            bot = ctx.create_bot(
                base=Bot, adapter=ctx.create_adapter(base=Adapter), self_id="10000"
            )
            if group_id is None:
                event = PrivateMessageEvent(
                    time=1,
                    self_id=10000,
                    post_type="message",
                    sub_type="friend",
                    user_id=1001,
                    message_type="private",
                    message_id=msg_id,
                    message=Message("/tour list"),
                    raw_message="/tour list",
                    font=0,
                    sender={"user_id": 1001, "nickname": "admin"},
                )
            else:
                event = GroupMessageEvent(
                    time=1,
                    self_id=10000,
                    post_type="message",
                    sub_type="normal",
                    user_id=1001,
                    message_type="group",
                    message_id=msg_id,
                    message=Message("/tour list"),
                    raw_message="/tour list",
                    font=0,
                    sender={"user_id": 1001, "nickname": "admin"},
                    group_id=group_id,
                )
            ctx.receive_event(bot, event)

    # Act 1: Unrelated group 456 -> must NOT show restricted or draft even for admin
    await send_list(456, 60)
    assert "星空杯" in views[-1].plain_text
    assert "七七七专属杯" not in views[-1].plain_text
    assert "秘密草稿杯" not in views[-1].plain_text

    # Act 2: Allowed group 777 -> shows public + group777, still hides draft
    await send_list(777, 61)
    assert "星空杯" in views[-1].plain_text
    assert "七七七专属杯" in views[-1].plain_text
    assert "秘密草稿杯" not in views[-1].plain_text

    # Act 3: Private chat -> admin sees public + group777 + draft
    await send_list(None, 62)
    assert "星空杯" in views[-1].plain_text
    assert "七七七专属杯" in views[-1].plain_text
    assert "秘密草稿杯" in views[-1].plain_text


async def test_should_score_tasks_and_games_with_spaces_in_id_or_title(
    app, command_harness, monkeypatch
):
    # Arrange: tournament with space-containing game name, task_id, task title, and prefix-overlapping task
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
                rules=[
                    RangeRuleSpec(min=1008000, value=5.0),
                    RangeRuleSpec(min=1000000, value=3.0),
                    RangeRuleSpec(min=0, value=0.0),
                ],
            ),
        ],
        tie_metrics={"score": "score"},
    )
    rule = RuleSpec(
        games=[
            GameSpec(
                game_id="ogk",
                name="ONGEKI bright",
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
        ],
        tracks=[TrackSpec(track_id="default", name="默认赛道")],
        stages=[
            StageSpec(
                stage_id="qual",
                name="预选",
                order=1,
                status="active",
                game_selection=GameSelectionSpec(min_games=1, max_games=1),
                submission_policy=SubmissionPolicySpec(
                    quota_mode="unlimited",
                    quota_scope="participant_total",
                ),
                track_pools={
                    "default": {
                        "ogk": [
                            TaskSpec(task_id="Trinity", title="Trinity"),
                            TaskSpec(
                                task_id="Trinity Departure",
                                title="Trinity Departure",
                            ),
                            TaskSpec(
                                task_id="t_space",
                                title="Don't Fight The Music",
                            ),
                        ]
                    }
                },
            )
        ],
    )
    event = await command_harness.runtime.tournaments.create_tournament(
        command_harness.admin,
        slug="STC2027",
        name="STC 2027",
        rule_spec=rule,
    )
    await command_harness.runtime.tournaments.update_meta(
        command_harness.admin,
        event.id,
        expected_version=event.rule_version,
        status="active",
    )
    participant = await command_harness.runtime.participants.register_participant(
        command_harness.admin,
        event.id,
        display_name="Pro Player",
        user_id="2002",
    )
    await command_harness.runtime.participants.set_stage_selection(
        command_harness.admin,
        event.id,
        "qual",
        participant_id=participant.id,
        selected_games=["ogk"],
    )
    views = _capture(monkeypatch)

    # Act 1: Exact unquoted multi-word task_id (must beat shorter "Trinity" prefix)
    await _dispatch(
        app,
        f"/tour score STC2027 {participant.id} ogk Trinity Departure 4 1008246",
        70,
    )
    # Act 2: Multi-word participant nickname + multi-word game name + multi-word task title
    await _dispatch(
        app,
        "/tour score STC2027 Pro Player ONGEKI bright Don't Fight The Music 3 1005000",
        71,
    )
    # Act 3: Double-quoted multi-word task_id
    await _dispatch(
        app,
        f'/tour score STC2027 {participant.id} ogk "Trinity Departure" 4 1009000',
        72,
    )
    # Act 4: Partial command stopping at multi-word task_id renders task score guide
    await _dispatch(
        app,
        f"/tour score STC2027 {participant.id} ogk Trinity Departure",
        73,
    )

    # Assert
    assert "Trinity Departure" in views[0].plain_text
    assert "单曲总分：9" in views[0].plain_text
    assert "Don't Fight The Music" in views[1].plain_text
    assert "单曲总分：6" in views[1].plain_text
    assert "Trinity Departure" in views[2].plain_text
    assert "单曲总分：9" in views[2].plain_text
    assert "请补全成绩参数" in views[3].plain_text
    assert "Trinity Departure" in views[3].plain_text


async def test_should_resolve_mentioned_participant_on_onebot_and_official_qq(
    app, command_harness, uuid_storage, qq_transport, monkeypatch
):
    from nonebot.adapters.onebot.v11 import Message as OBMessage, MessageSegment as OBSegment
    from nonebot.adapters.qq import Message as QQMessage, MessageSegment as QQSegment
    from nonebot.adapters.qq.models.qq import GroupMentionUser
    from src.plugins.tournament.commands.handlers import tour_command
    from src.qq_identity import GroupBinding, UserBinding
    from tests.fixtures.qq import qq_message

    # Arrange: player bound to legacy QQ 2002 and official OpenID member-B in group-007
    bot, sent = qq_transport
    await UserBinding.create(
        app_id=bot.self_id,
        room="group-007",
        openid="member-A",
        qq="1001",
        source="manual",
    )
    await UserBinding.create(
        app_id=bot.self_id,
        room="group-007",
        openid="member-B",
        qq="2002",
        source="manual",
    )
    participant = await command_harness.runtime.participants.register_participant(
        command_harness.admin,
        command_harness.tournament_id,
        display_name="被艾特选手",
        user_id="2002",
    )
    await command_harness.runtime.participants.set_stage_selection(
        command_harness.admin,
        command_harness.tournament_id,
        "qual",
        participant_id=participant.id,
        selected_games=["g1"],
    )

    # Act 1: OneBot native @mention (both registered user and unregistered user)
    with monkeypatch.context() as scoped:
        views = _capture(scoped)
        ob_score_msg = (
            OBMessage("/tour score star-cup ")
            + OBSegment.at(2002)
            + OBMessage(" g1 t1 2 100")
        )
        ob_unknown_msg = (
            OBMessage("/tour score star-cup ")
            + OBSegment.at(9999)
            + OBMessage(" g1 t1 2 100")
        )
        await _dispatch_message(app, ob_score_msg, 80)
        await _dispatch_message(app, ob_unknown_msg, 81)

        assert "被艾特选手" in views[0].plain_text
        assert "单曲总分：3" in views[0].plain_text
        assert "尚未报名" in views[1].plain_text

    # Switch group 456 delivery to official QQ for QQ transport verification
    await GroupBinding.create(
        app_id=bot.self_id,
        group_openid="group-007",
        legacy_group="456",
        delivery="qq",
    )

    # Act 2: Official QQ inline mention_user segment resolving bound OpenID -> legacy QQ 2002
    inline_event = qq_message(True, "/tour score star-cup").model_copy(
        update={"id": "msg-qq-score-inline"}
    )
    inline_event.message = (
        QQMessage("/tour score star-cup ")
        + QQSegment.mention_user("member-B")
        + QQMessage(" g1 t1 3 100")
    )

    # Act 3: Official QQ out-of-band event.mentions (content stripped of @mention by QQ)
    oob_event = qq_message(True, "/tour score star-cup g1 t1 4 100").model_copy(
        update={"id": "msg-qq-score-oob"}
    )
    oob_event.mentions = [
        GroupMentionUser(
            scope="single",
            bot=True,
            is_you=True,
            id=bot.self_info.id,
            member_openid=bot.self_info.id,
            username="Bot",
        ),
        GroupMentionUser(
            scope="single",
            bot=False,
            is_you=False,
            id="member-B",
            member_openid="member-B",
            username="被艾特选手",
        ),
    ]

    async with app.test_matcher(tour_command) as ctx:
        ctx.receive_event(bot, inline_event)
        ctx.receive_event(bot, oob_event)

    assert len(sent) == 2
    assert "被艾特选手" in sent[0][1]["markdown"]["content"]
    assert "单曲总分：**4**" in sent[0][1]["markdown"]["content"]
    assert "被艾特选手" in sent[1][1]["markdown"]["content"]
    assert "单曲总分：**5**" in sent[1][1]["markdown"]["content"]


async def test_should_show_score_entry_on_tour_me_for_group_and_private_scorers(
    app, command_harness, monkeypatch
):
    from urllib.parse import unquote
    from nonebot.adapters.onebot.v11 import Adapter, Bot, Message, PrivateMessageEvent
    from src.plugins.tournament.commands.handlers import tour_command

    # Arrange: both admin (1001, has SUBMIT_SCORE) and regular player (2002, no SUBMIT_SCORE) join & pick g1
    views = _capture(monkeypatch)
    await _dispatch(app, "/tour join star-cup", 90, user_id=1001)
    await _dispatch(app, "/tour pick star-cup g1", 91, user_id=1001)
    await _dispatch(app, "/tour join star-cup", 92, user_id=2002)
    await _dispatch(app, "/tour pick star-cup g1", 93, user_id=2002)

    parts = await command_harness.runtime.participants.list_participants(
        command_harness.admin, command_harness.tournament_id
    )
    admin_pid = next(item.participant_id for item in parts if item.user_id == "1001")
    player_pid = next(item.participant_id for item in parts if item.user_id == "2002")

    async def send_private_me(user_id: int, msg_id: int):
        async with app.test_matcher(tour_command) as ctx:
            bot = ctx.create_bot(
                base=Bot, adapter=ctx.create_adapter(base=Adapter), self_id="10000"
            )
            event = PrivateMessageEvent(
                time=1,
                self_id=10000,
                post_type="message",
                sub_type="friend",
                user_id=user_id,
                message_type="private",
                message_id=msg_id,
                message=Message("/tour me star-cup"),
                raw_message="/tour me star-cup",
                font=0,
                sender={"user_id": user_id, "nickname": f"user{user_id}"},
            )
            ctx.receive_event(bot, event)

    # Act 1: Group /tour me for regular player -> shows score entry so referees in group can one-click score
    await _dispatch(app, "/tour me star-cup", 94, user_id=2002)
    group_player_view = views[-1]

    # Act 2: Private /tour me for regular player -> hides score entry (no SUBMIT_SCORE permission)
    await send_private_me(2002, 95)
    private_player_view = views[-1]

    # Act 3: Private /tour me for admin -> shows score entry (has SUBMIT_SCORE permission)
    await send_private_me(1001, 96)
    private_admin_view = views[-1]

    # Assert
    assert f"/tour score star-cup {player_pid} g1" in unquote(group_player_view.markdown)
    assert f"/tour score star-cup {player_pid}" in group_player_view.plain_text
    assert "/tour score" not in unquote(private_player_view.markdown)
    assert "/tour score" not in private_player_view.plain_text
    assert f"/tour score star-cup {admin_pid} g1" in unquote(private_admin_view.markdown)
    assert f"/tour score star-cup {admin_pid}" in private_admin_view.plain_text


async def test_should_match_enum_input_case_insensitively_when_scoring(
    app, command_harness, monkeypatch
):
    # Arrange: game with named difficulty enum mapped to pt
    scoring = ScoringSpec(
        components=[
            ScoreComponentSpec(
                key="diff_pt",
                label="难度底分",
                kind="lookup",
                source_field="difficulty",
                mapping={"Basic": 1.0, "Adv": 2.0, "Exp": 3.0, "Master": 4.0},
            ),
            ScoreComponentSpec(
                key="score_pt",
                label="分数底分",
                kind="range_table",
                source_field="score",
                rules=[
                    RangeRuleSpec(min=100.5, value=2.0),
                    RangeRuleSpec(min=0, value=0.0),
                ],
            ),
        ],
        tie_metrics={"score": "score"},
    )
    rule = RuleSpec(
        games=[
            GameSpec(
                game_id="mai",
                name="maimai DX",
                input_fields=[
                    InputFieldSpec(
                        key="difficulty",
                        label="难度",
                        field_type="enum",
                        options=["Basic", "Adv", "Exp", "Master"],
                    ),
                    InputFieldSpec(key="score", label="达成率", field_type="number"),
                ],
                scoring=scoring,
            )
        ],
        tracks=[TrackSpec(track_id="default", name="默认赛道")],
        stages=[
            StageSpec(
                stage_id="qual",
                name="预选",
                order=1,
                status="active",
                game_selection=GameSelectionSpec(min_games=1, max_games=1),
                submission_policy=SubmissionPolicySpec(
                    quota_mode="unlimited",
                    quota_scope="participant_total",
                ),
                track_pools={"default": {"mai": [TaskSpec(task_id="eq2", title="eq2")]}},
            )
        ],
    )
    event = await command_harness.runtime.tournaments.create_tournament(
        command_harness.admin,
        slug="enum-cup",
        name="枚举杯",
        rule_spec=rule,
    )
    await command_harness.runtime.tournaments.update_meta(
        command_harness.admin,
        event.id,
        expected_version=event.rule_version,
        status="active",
    )
    participant = await command_harness.runtime.participants.register_participant(
        command_harness.admin,
        event.id,
        display_name="枚举选手",
        user_id="2005",
    )
    await command_harness.runtime.participants.set_stage_selection(
        command_harness.admin,
        event.id,
        "qual",
        participant_id=participant.id,
        selected_games=["mai"],
    )
    views = _capture(monkeypatch)

    # Act: submit lowercase "master" for option "Master"
    await _dispatch(
        app,
        f"/tour score enum-cup {participant.id} mai eq2 master 100.6666",
        101,
    )

    # Assert: accepted and normalized to "Master" (4 + 2 = 6)
    assert "单曲总分：6" in views[0].plain_text
    assert "diff_pt 4" in views[0].plain_text


async def test_tour_rank_shows_per_game_scores_unsubmitted_games_and_cutoff_score(
    app, command_harness, monkeypatch
):
    from src.plugins.tournament.domain import CutoffSpec

    # Arrange: 3-game pick-3 tournament with cutoff top 2
    base = _rule()
    g1 = base.games[0].model_copy(update={"game_id": "chuni", "name": "中二"})
    g2 = base.games[0].model_copy(update={"game_id": "sdvx", "name": "SDVX"})
    g3 = base.games[0].model_copy(update={"game_id": "iidx", "name": "IIDX"})
    tri_rule = base.model_copy(
        update={
            "games": [g1, g2, g3],
            "stages": [
                StageSpec(
                    stage_id="qual",
                    name="预选",
                    order=1,
                    status="active",
                    game_selection=GameSelectionSpec(min_games=3, max_games=3),
                    submission_policy=SubmissionPolicySpec(
                        quota_mode="unlimited",
                        quota_scope="participant_total",
                    ),
                    track_pools={
                        "default": {
                            "chuni": [TaskSpec(task_id="c1", title="中二曲")],
                            "sdvx": [TaskSpec(task_id="s1", title="SDVX曲")],
                            "iidx": [TaskSpec(task_id="i1", title="IIDX曲")],
                        }
                    },
                )
            ],
            "leaderboards": [
                LeaderboardSpec(
                    leaderboard_id="individual",
                    title="个人总榜",
                    subject="participant",
                    stage_ids=["qual"],
                    sort_keys=[SortKeySpec(field="total_points", order="desc")],
                    cutoff=CutoffSpec(rank=2, label="晋级线"),
                )
            ],
        }
    )
    event = await command_harness.runtime.tournaments.create_tournament(
        command_harness.admin,
        slug="tri-cup",
        name="铁人三项2027",
        rule_spec=tri_rule,
    )
    await command_harness.runtime.tournaments.update_meta(
        command_harness.admin,
        event.id,
        expected_version=event.rule_version,
        status="active",
    )
    p1 = await command_harness.runtime.participants.register_participant(
        command_harness.admin, event.id, display_name="雪里屋里", user_id="3001"
    )
    p2 = await command_harness.runtime.participants.register_participant(
        command_harness.admin, event.id, display_name="秤秤秤砣子", user_id="3002"
    )
    for pid in (p1.id, p2.id):
        await command_harness.runtime.participants.set_stage_selection(
            command_harness.admin,
            event.id,
            "qual",
            participant_id=pid,
            selected_games=["chuni", "sdvx", "iidx"],
        )
    views = _capture(monkeypatch)

    # Act: p1 uploads chuni (4+1=5) & sdvx (3+1=4), leaves iidx unsubmitted; p2 uploads sdvx (2+1=3) only
    await _dispatch(app, f"/tour score tri-cup {p1.id} chuni c1 4 100", 110)
    await _dispatch(app, f"/tour score tri-cup {p1.id} sdvx s1 3 100", 111)
    await _dispatch(app, f"/tour score tri-cup {p2.id} sdvx s1 2 100", 112)
    await _dispatch(app, "/tour rank tri-cup", 113)

    # Assert
    rank_view = views[-1]
    assert "铁人三项2027 · 个人总榜" in rank_view.plain_text
    assert "1. 雪里屋里 — 总分9" in rank_view.plain_text
    assert "[中二5  SDVX4  IIDX 未上传]" in rank_view.plain_text
    assert "2. 秤秤秤砣子 — 总分3" in rank_view.plain_text
    assert "[中二 未上传  SDVX3  IIDX 未上传]" in rank_view.plain_text
    assert "晋级线：前2名（目前第2名3分）" in rank_view.plain_text

    # Act 2: When Playwright image rendering succeeds, /tour rank attaches PNG + action buttons,
    # while --text skips image rendering.
    from src.plugins.tournament.commands import handlers

    render_calls: list[str] = []

    async def fake_render_image(ev, rl, bd, rws):
        render_calls.append(bd.leaderboard_id)
        return b"\x89PNG\r\n\x1a\nboard-img"

    monkeypatch.setattr(handlers, "render_leaderboard_image", fake_render_image)
    await _dispatch(app, "/tour rank tri-cup", 114)
    await _dispatch(app, "/tour rank tri-cup --text", 115)

    assert render_calls == ["individual"]
    assert views[-2].image == b"\x89PNG\r\n\x1a\nboard-img"
    assert "刷新榜单" in views[-2].markdown or "%E5%88%B7%E6%96%B0%E6%A6%9C%E5%8D%95" in views[-2].markdown
    assert views[-1].image is None
    assert "1. **雪里屋里**" in views[-1].markdown


async def test_should_not_leak_draft_or_other_group_tournament_on_no_arg_rank_and_me_in_group(
    app, command_harness, monkeypatch
):
    from nonebot.adapters.onebot.v11 import Adapter, Bot, GroupMessageEvent, Message
    from src.plugins.tournament.commands.handlers import tour_command

    # Arrange: restrict seeded tournament to group 777 so unrelated group 456 must never see it
    seeded = await command_harness.runtime.tournaments.get_tournament(
        command_harness.admin, tournament_id=command_harness.tournament_id
    )
    await command_harness.runtime.tournaments.update_meta(
        command_harness.admin,
        seeded.id,
        expected_version=seeded.rule_version,
        visibility_mode="groups",
        allowed_group_ids=["777"],
    )
    p = await command_harness.runtime.participants.register_participant(
        command_harness.admin, seeded.id, display_name="群777选手", user_id="1001"
    )
    await command_harness.runtime.participants.set_stage_selection(
        command_harness.admin,
        seeded.id,
        "qual",
        participant_id=p.id,
        selected_games=["g1"],
    )
    await command_harness.runtime.scoring.submit_score(
        command_harness.admin,
        seeded.id,
        "qual",
        p.id,
        "g1",
        "t1",
        {"difficulty": "4", "score": 100},
    )
    views = _capture(monkeypatch)

    async def send_in_group(text: str, group_id: int, msg_id: int):
        async with app.test_matcher(tour_command) as ctx:
            bot = ctx.create_bot(
                base=Bot, adapter=ctx.create_adapter(base=Adapter), self_id="10000"
            )
            event = GroupMessageEvent(
                time=1,
                self_id=10000,
                post_type="message",
                sub_type="normal",
                user_id=1001,
                message_type="group",
                message_id=msg_id,
                message=Message(text),
                raw_message=text,
                font=0,
                sender={"user_id": 1001, "nickname": "admin"},
                group_id=group_id,
            )
            ctx.receive_event(bot, event)

    # Act: admin runs no-arg /tour rank and /tour me in unrelated group 456
    await send_in_group("/tour rank", 456, 120)
    rank_reply = views[-1].plain_text
    await send_in_group("/tour me", 456, 121)
    me_reply = views[-1].plain_text

    # Assert: neither leaks the group-777 tournament into group 456
    assert "群777选手" not in rank_reply
    assert "星空杯" not in rank_reply
    assert "群777选手" not in me_reply
    assert "星空杯" not in me_reply


async def test_should_reject_at_all_and_resolve_official_qq_mentions_in_register_and_bind(
    app, command_harness, monkeypatch
):
    from nonebot.adapters.onebot.v11 import (
        Adapter as OneBotAdapter,
        Bot as OneBotBot,
        GroupMessageEvent,
        Message as OneBotMessage,
        MessageSegment as OneBotSegment,
    )
    from nonebot.adapters.qq import (
        Adapter as QQAdapter,
        Bot as QQBot,
        GroupAtMessageCreateEvent,
        Message as QQMessage,
        MessageSegment as QQSegment,
    )
    from nonebot.adapters.qq.models import GroupMemberAuthor
    from src.plugins.tournament.commands.handlers import tour_command

    seeded = await command_harness.runtime.tournaments.get_tournament(
        command_harness.admin, tournament_id=command_harness.tournament_id
    )
    p = await command_harness.runtime.participants.register_participant(
        command_harness.admin, seeded.id, display_name="待绑选手"
    )
    views = _capture(monkeypatch)

    # Act 1: OneBot /tour bind with @all must be rejected (never bind user_id="all")
    async with app.test_matcher(tour_command) as ctx:
        bot = ctx.create_bot(
            base=OneBotBot, adapter=ctx.create_adapter(base=OneBotAdapter), self_id="10000"
        )
        msg = OneBotMessage(f"/tour bind star-cup {p.id} ") + OneBotSegment.at("all")
        ev = GroupMessageEvent(
            time=1,
            self_id=10000,
            post_type="message",
            sub_type="normal",
            user_id=1001,
            message_type="group",
            message_id=201,
            message=msg,
            raw_message=str(msg),
            font=0,
            sender={"user_id": 1001, "nickname": "admin"},
            group_id=123456,
        )
        ctx.receive_event(bot, ev)
    assert "全体成员" in views[-1].plain_text

    # Act 2: Official QQ bind with "@Alice" text + trailing MentionUser(alice_openid) binds openid, not "Alice"
    from types import SimpleNamespace

    monkeypatch.setattr("src.plugins.tournament.commands.handlers.store_ready", lambda: False)
    await command_harness.runtime.tournaments.upsert_member(
        command_harness.admin,
        seeded.id,
        target_user_id="qq_su_openid",
        role_preset="co_admin",
    )
    alice_openid = "ALICE_OPENID_123456"
    bob_openid = "BOB_OPENID_654321"

    async def send_qq(msg: QQMessage, msg_id: str):
        async with app.test_matcher(tour_command) as ctx:
            bot = ctx.create_bot(
                base=QQBot,
                adapter=ctx.create_adapter(base=QQAdapter),
                self_id="qq-app-1",
                bot_info=SimpleNamespace(id="qq-app-1", token="t", secret="s"),
            )
            bot._self_info = SimpleNamespace(id="qq-bot-id", username="Bot")
            ev = GroupAtMessageCreateEvent.model_construct(
                id=msg_id,
                content=str(msg),
                timestamp="2026-12-30T00:00:00+08:00",
                author=GroupMemberAuthor.model_construct(
                    id="qq_su_openid", member_openid="qq_su_openid"
                ),
                group_openid="group-open-1",
                _message=msg,
            )
            ctx.receive_event(bot, ev)

    await send_qq(
        QQMessage(f"/tour bind star-cup {p.id} @Alice") + QQSegment.mention_user(alice_openid),
        "qq-bind-1",
    )
    assert alice_openid in views[-1].plain_text
    assert "绑定到 Alice" not in views[-1].plain_text

    # Act 3: Official QQ register with trailing MentionUser(bob_openid) binds bob_openid cleanly
    await send_qq(
        QQMessage("/tour register star-cup 线下B @Bob default") + QQSegment.mention_user(bob_openid),
        "qq-reg-1",
    )
    assert bob_openid in views[-1].plain_text


async def test_should_support_space_names_in_pick_unpick_rank_and_preserve_actor_platform(
    app, command_harness, monkeypatch
):
    from types import SimpleNamespace

    from src.plugins.tournament.commands.handlers import _dispatch as dispatch_tour
    from src.plugins.tournament.commands.handlers import _Token
    from src.plugins.tournament.service.permissions import ActorContext
    from src.plugins.tournament.storage.repository import TournamentRepository

    # Arrange: tournament with space-containing game name and leaderboard title
    base = _rule()
    g1 = base.games[0].model_copy(update={"name": "maimai DX"})
    g2 = base.games[0].model_copy(update={"game_id": "g2", "name": "SOUND VOLTEX"})
    lb = base.leaderboards[0].model_copy(update={"title": "个人 总榜"})
    space_rule = base.model_copy(
        update={
            "games": [g1, g2],
            "stages": [
                base.stages[0].model_copy(
                    update={
                        "game_selection": GameSelectionSpec(min_games=1, max_games=2),
                        "track_pools": {
                            "default": {
                                "g1": base.stages[0].track_pools["default"]["g1"],
                                "g2": [TaskSpec(task_id="t1", title="SDVX曲")],
                            }
                        },
                    }
                )
            ],
            "leaderboards": [lb],
        }
    )
    ev = await command_harness.runtime.tournaments.create_tournament(
        command_harness.admin, slug="space-cup", name="空格名赛", rule_spec=space_rule
    )
    await command_harness.runtime.tournaments.update_meta(
        command_harness.admin, ev.id, expected_version=ev.rule_version, status="active"
    )
    views = _capture(monkeypatch)

    # Act 1: join, pick, unpick with space-containing game names, and rank with space-containing title
    await _dispatch(app, "/tour join space-cup", 41)
    await _dispatch(app, "/tour pick space-cup maimai DX", 41)
    pick_reply = views[-1].plain_text
    await _dispatch(app, "/tour unpick space-cup maimai DX", 41)
    unpick_reply = views[-1].plain_text
    await _dispatch(app, "/tour rank space-cup 个人 总榜 --text", 41)
    rank_reply = views[-1].plain_text

    # Assert 1
    assert "maimai DX" in pick_reply and "已加入" in pick_reply
    assert "已移除：maimai DX" in unpick_reply
    assert "个人 总榜" in rank_reply

    # Act 2: non-QQ actor running /tour register & /tour bind preserves actor.platform
    discord_admin = ActorContext(
        user_id="dc-admin-1", platform="discord", is_superuser=True
    )
    fake_ctx = SimpleNamespace(
        adapter="discord", user_id="dc-admin-1", group_id=None, user_name="dc-admin"
    )
    await dispatch_tour(
        command_harness.runtime,
        None,
        SimpleNamespace(),
        fake_ctx,
        discord_admin,
        [_Token(part) for part in ("register", "space-cup", "DC选手", "998877665544332211")],
    )
    await dispatch_tour(
        command_harness.runtime,
        None,
        SimpleNamespace(),
        fake_ctx,
        discord_admin,
        [_Token(part) for part in ("bind", "space-cup", "DC选手", "998877665544332222")],
    )
    async with command_harness.runtime.session_factory() as session:
        parts = await TournamentRepository(session).list_participants(ev.id)
    dc_part = next(p for p in parts if p.display_name == "DC选手")
    assert dc_part.platform == "discord"
    assert dc_part.user_id == "998877665544332222"





