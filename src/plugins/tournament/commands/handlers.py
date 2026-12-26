"""QQ command group for the tournament system."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import re
from typing import Any

from nonebot import get_driver, on_command
from nonebot.adapters import Bot, Event, Message
from nonebot.adapters.qq import GroupMessageCreateEvent
from nonebot.adapters.qq.event import Event as QQEvent
from nonebot.params import CommandArg
from nonebot_plugin_orm import get_session
from sqlalchemy.ext.asyncio import AsyncSession

from src.plugin_routing import register_feature
from src.plugins.permission_admin.core import PermissionManager, get_permission_manager
from src.plugins.platform_adapter import PlatformContext, identity, send_rendered
from src.qq_identity import OfficialIdentity, legacy_user, official_superuser, store_ready

from ..domain import (
    InvalidStateError,
    ParticipantError,
    ParticipantStageSummary,
    RuleSpec,
    ScoreRecordInput,
    ScoreValidationError,
    StageEntryInfo,
    StageSpec,
    TournamentError,
    compute_participant_stage_summary,
)
from ..service import (
    ActorContext,
    ParticipantService,
    PermissionService,
    ScoringService,
    SyncService,
    TournamentPerm,
    TournamentService,
)
from ..storage.models import TournamentEvent, TournamentParticipant
from ..storage.repository import TournamentRepository
from .formatter import (
    RenderedView,
    render_help,
    render_leaderboard,
    render_participant_me,
    render_pick_panel,
    render_score_guide,
    render_score_receipt,
    render_sync_summary,
    render_tournament_info,
    render_tournament_list,
)

SessionFactory = Callable[[], AsyncSession]


@dataclass(frozen=True)
class TourRuntime:
    session_factory: SessionFactory
    permission_service: PermissionService
    tournaments: TournamentService
    participants: ParticipantService
    scoring: ScoringService
    sync: SyncService

    @classmethod
    def create(
        cls,
        *,
        session_factory: SessionFactory | None = None,
        permission_manager_getter: Callable[[], PermissionManager] | None = None,
    ) -> TourRuntime:
        factory = session_factory or get_session
        permissions = PermissionService(
            permission_manager_getter or get_permission_manager
        )
        scoring = ScoringService(factory, permissions)
        return cls(
            session_factory=factory,
            permission_service=permissions,
            tournaments=TournamentService(factory, permissions),
            participants=ParticipantService(factory, permissions),
            scoring=scoring,
            sync=SyncService(factory, permissions, scoring),
        )


_runtime: TourRuntime | None = None


def configure_runtime(runtime: TourRuntime) -> None:
    global _runtime
    _runtime = runtime


def reset_runtime() -> None:
    global _runtime
    _runtime = None


def get_runtime() -> TourRuntime:
    global _runtime
    if _runtime is None:
        _runtime = TourRuntime.create()
    return _runtime


tour_command = on_command("tour", aliases={"赛事"}, priority=5, block=True)
register_feature(tour_command, "tournament", native=True)


@dataclass(frozen=True)
class _Token:
    text: str
    mention: str | None = None


_SUBCOMMAND_ALIASES = {
    "帮助": "help",
    "列表": "list",
    "详情": "info",
    "报名": "join",
    "quit": "leave",
    "withdraw": "leave",
    "退出": "leave",
    "退赛": "leave",
    "赛道": "track",
    "换赛道": "track",
    "选游戏": "pick",
    "退选": "unpick",
    "取消选游戏": "unpick",
    "队伍": "team",
    "我的": "me",
    "榜单": "rank",
    "建档": "register",
    "绑定": "bind",
    "录分": "score",
    "同步": "sync",
}


def _notify_tournament_changed(tournament_id: int) -> None:
    try:
        from src.plugins.management import schedule_snapshot_sync

        schedule_snapshot_sync("tournament", str(tournament_id), delay=0.5)
    except Exception:
        pass


def _track_display_name(rule: RuleSpec, track_id: str) -> str:
    try:
        return rule.get_track(track_id).name
    except KeyError:
        return track_id


def _platform_name(context: PlatformContext) -> str:
    name = context.platform
    if "onebot" in name or name.startswith("qq"):
        return "qq"
    return name or "qq"


async def _actor(bot: Any, event: Any, context: PlatformContext) -> ActorContext:
    if context.user_id is None:
        raise InvalidStateError("无法识别用户身份")
    keys = getattr(event, "_dreamrain_legacy_keys", None)
    user_id = str(keys.qq) if keys and keys.qq else str(context.user_id)
    group_id = (
        str(keys.group)
        if keys and keys.group
        else (str(context.group_id) if context.group_id is not None else None)
    )
    if isinstance(event, QQEvent):
        is_superuser = official_superuser(bot, event)
    else:
        superusers = {
            str(uid)
            for uid in getattr(
                getattr(bot, "config", None),
                "superusers",
                get_driver().config.superusers,
            )
        }
        adapter_name = context.platform.split(maxsplit=1)[0] if context.platform else ""
        is_superuser = user_id in superusers or (
            bool(adapter_name) and f"{adapter_name}:{user_id}" in superusers
        )
    subjects: tuple[str, ...] = ()
    group_subject: str | None = None
    aliases: tuple[str, ...] = ()
    if store_ready() or isinstance(event, QQEvent):
        try:
            event_subjects = await identity.dispatch_subjects(bot, event)
            group_subject = event_subjects.group
            async with identity.get_session() as db:
                subjects = await identity.same_user_subjects(
                    db,
                    event_subjects.user,
                    app_id=str(bot.self_id) if isinstance(event, QQEvent) else None,
                    openid=str(context.user_id) if isinstance(event, QQEvent) else None,
                )
                aliases = await identity.user_aliases(db, subjects)
        except Exception:
            pass
    group_aliases = tuple(
        dict.fromkeys(
            gid
            for gid in (
                str(keys.group) if keys and keys.group else None,
                str(context.group_id) if context.group_id is not None else None,
                group_subject,
            )
            if gid
        )
    )
    return ActorContext(
        user_id=user_id,
        platform=_platform_name(context),
        is_superuser=is_superuser,
        group_id=group_id,
        subjects=subjects,
        group_subject=group_subject,
        aliases=aliases,
        group_aliases=group_aliases,
    )


def _tokens(message: Message) -> list[_Token]:
    tokens: list[_Token] = []
    for segment in message:
        segment_type = getattr(segment, "type", None)
        data = getattr(segment, "data", None) or {}
        if segment_type in {"at", "mention_user"}:
            user_id = data.get("qq") or data.get("user_id")
            if user_id is not None:
                tokens.append(_Token(str(user_id), mention=str(user_id)))
            continue
        text = data.get("text", "") if segment_type == "text" else str(segment)
        tokens.extend(_Token(part) for part in str(text).split() if part)
    return tokens


def _display_name(event: Any, context: PlatformContext) -> str:
    sender = getattr(event, "sender", None)
    nickname = getattr(sender, "nickname", None)
    if nickname:
        return str(nickname)
    author = getattr(event, "author", None)
    member_nickname = getattr(author, "member_nickname", None)
    if member_nickname:
        return str(member_nickname)
    return f"选手{context.user_id}"


def _resolve_stage(rule: RuleSpec, stage_id: str | None) -> StageSpec:
    if stage_id is not None:
        try:
            return rule.get_stage(stage_id)
        except KeyError as exc:
            raise InvalidStateError(f"阶段不存在: {stage_id}") from exc
    for stage in rule.stages:
        if stage.status == "active":
            return stage
    return rule.stages[0]


async def _resolve_tournament(
    runtime: TourRuntime, actor: ActorContext, reference: str
) -> TournamentEvent:
    for event in await runtime.tournaments.list_visible_tournaments(actor):
        if (
            str(event.id) == reference
            or event.slug == reference
            or event.name == reference
        ):
            return event
    raise InvalidStateError(f"赛事不存在或无权查看: {reference}")


async def _require_perm(
    runtime: TourRuntime,
    actor: ActorContext,
    tournament_id: int,
    perm: TournamentPerm,
) -> None:
    async with runtime.session_factory() as session:
        await runtime.permission_service.require_tournament_perm(
            session, actor, tournament_id, perm
        )


async def _list_participants(
    runtime: TourRuntime, tournament_id: int
) -> list[TournamentParticipant]:
    async with runtime.session_factory() as session:
        return await TournamentRepository(session).list_participants(tournament_id)


async def _resolve_participant(
    runtime: TourRuntime, tournament_id: int, reference: str
) -> TournamentParticipant:
    participants = await _list_participants(runtime, tournament_id)
    if reference.isdigit():
        for participant in participants:
            if participant.id == int(reference):
                return participant
    matches = [
        participant
        for participant in participants
        if participant.display_name == reference
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ParticipantError("昵称对应多个选手，请改用选手 ID")
    raise ParticipantError(f"选手不存在: {reference}")


def _try_resolve_stage(rule: RuleSpec, reference: str) -> StageSpec | None:
    for stage in rule.stages:
        if stage.stage_id == reference or stage.name == reference:
            return stage
    return None


def _try_resolve_game(rule: RuleSpec, reference: str) -> Any | None:
    for game in rule.games:
        if game.game_id == reference or game.name == reference:
            return game
    return None


def _resolve_game(rule: RuleSpec, reference: str) -> Any:
    game = _try_resolve_game(rule, reference)
    if game is not None:
        return game
    raise InvalidStateError(f"游戏不存在: {reference}")


def _resolve_task(
    rule: RuleSpec, stage: StageSpec, track_id: str, game_id: str, reference: str
) -> Any:
    for task in stage.track_pools.get(track_id, {}).get(game_id, []):
        if task.task_id == reference or task.title == reference:
            return task
    raise InvalidStateError(f"课题不存在: {reference}")


_USER_TARGET_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _mention_target(token: _Token) -> str | None:
    if token.mention is not None:
        return token.mention
    text = token.text
    if text in {"-", "无", "offline"}:
        return None
    if text.startswith("@"):
        text = text[1:]
    if not _USER_TARGET_RE.fullmatch(text):
        raise InvalidStateError(f"用户标识无效: {token.text}")
    return text


def _is_register_user_token(token: _Token, known_tracks: set[str], remaining_count: int) -> bool:
    if token.mention is not None or token.text.startswith("@") or token.text.isdigit():
        return True
    if token.text in known_tracks:
        return False
    if remaining_count >= 2:
        return True
    return len(token.text) >= 16 and bool(_USER_TARGET_RE.fullmatch(token.text))


async def _resolve_mention_target(bot: Any, event: Any, token: _Token) -> str | None:
    target = _mention_target(token)
    if (
        target is not None
        and token.mention is not None
        and isinstance(event, GroupMessageCreateEvent)
        and store_ready()
    ):
        bound = await legacy_user(
            OfficialIdentity(str(bot.self_id), token.mention, event.group_openid)
        )
        if bound:
            return str(bound)
    return target


def _parse_payload_value(field: Any, text: str) -> Any:
    if field.field_type == "enum":
        if text not in (field.options or []):
            raise ScoreValidationError(
                f"字段 {field.key} 必须是 {', '.join(field.options or [])} 之一"
            )
        return text
    if field.field_type == "integer":
        try:
            return int(text)
        except ValueError as exc:
            raise ScoreValidationError(f"字段 {field.key} 必须是整数") from exc
    if field.field_type == "number":
        try:
            return int(text) if text.isdigit() else float(text)
        except ValueError as exc:
            raise ScoreValidationError(f"字段 {field.key} 必须是数值") from exc
    lowered = text.lower()
    if lowered in {"true", "1", "yes", "on"}:
        return True
    if lowered in {"false", "0", "no", "off"}:
        return False
    raise ScoreValidationError(f"字段 {field.key} 必须是布尔值")


def _parse_payload(tokens: list[_Token], fields: list[Any]) -> dict[str, Any]:
    fields_by_key = {field.key: field for field in fields}
    fields_by_label = {
        field.label.strip(): field
        for field in fields
        if getattr(field, "label", None) and field.label.strip()
    }
    payload: dict[str, Any] = {}
    positional_idx = 0
    seen_named = False
    for token in tokens:
        if "=" not in token.text:
            if seen_named:
                raise ScoreValidationError(
                    f"位置参数不能放在 key=value 之后: {token.text}"
                )
            if positional_idx >= len(fields):
                raise ScoreValidationError(f"成绩参数过多: {token.text}")
            field = fields[positional_idx]
            positional_idx += 1
            if field.key in payload:
                raise ScoreValidationError(f"输入字段重复: {field.key}")
            payload[field.key] = _parse_payload_value(field, token.text)
            continue
        seen_named = True
        raw_key, value = token.text.split("=", 1)
        field = fields_by_key.get(raw_key) or fields_by_label.get(raw_key)
        if field is None:
            raise ScoreValidationError(f"未知输入字段: {raw_key}")
        if field.key in payload:
            raise ScoreValidationError(f"输入字段重复: {field.key}")
        payload[field.key] = _parse_payload_value(field, value)
    return payload


def _pop_stage_option(tokens: list[_Token]) -> tuple[list[_Token], str | None]:
    stage_id: str | None = None
    remaining: list[_Token] = []
    for token in tokens:
        if token.text.startswith("--stage="):
            if stage_id is not None:
                raise InvalidStateError("--stage 只能指定一次")
            stage_id = token.text.split("=", 1)[1]
            if not stage_id:
                raise InvalidStateError("--stage 不能为空")
            continue
        remaining.append(token)
    return remaining, stage_id


async def _reply(bot: Any, event: Any, view: RenderedView) -> None:
    await send_rendered(
        bot,
        event,
        plain_text=view.plain_text,
        markdown=view.markdown,
    )
    await tour_command.finish()


async def _handle_team(
    runtime: TourRuntime,
    actor: ActorContext,
    tokens: list[_Token],
) -> RenderedView:
    if len(tokens) < 2:
        raise InvalidStateError(
            "用法：/tour team create|join|leave|info <赛事> ..."
        )
    action = tokens[0].text.lower()
    tournament = await _resolve_tournament(runtime, actor, tokens[1].text)

    if action == "create":
        if len(tokens) < 3:
            raise InvalidStateError("用法：/tour team create <赛事> <队名>")
        name = " ".join(token.text for token in tokens[2:])
        team = await runtime.participants.self_create_team(
            actor, tournament.id, code=name[:64], name=name
        )
        return RenderedView(
            f"已创建队伍 {team.name}（ID {team.id}）",
            f"已创建队伍 **{team.name}**（ID {team.id}）",
        )

    if action == "join":
        if len(tokens) < 3:
            raise InvalidStateError("用法：/tour team join <赛事> <队伍ID或队名>")
        reference = " ".join(token.text for token in tokens[2:])
        async with runtime.session_factory() as session:
            teams = await TournamentRepository(session).list_teams(tournament.id)
        team = next(
            (
                item
                for item in teams
                if str(item.id) == reference or item.name == reference
            ),
            None,
        )
        if team is None:
            raise ParticipantError(f"队伍不存在: {reference}")
        await runtime.participants.self_join_team(actor, tournament.id, team.id)
        return RenderedView(
            f"已加入队伍 {team.name}（ID {team.id}）",
            f"已加入队伍 **{team.name}**（ID {team.id}）",
        )

    if action == "leave":
        participant = await runtime.participants.self_leave_team(
            actor, tournament.id
        )
        return RenderedView(
            f"{participant.display_name} 已退出队伍",
            f"**{participant.display_name}** 已退出队伍",
        )

    if action == "info":
        async with runtime.session_factory() as session:
            repo = TournamentRepository(session)
            participant = await repo.get_participant_by_identity(
                tournament.id, actor.platform, actor.identity_ids
            )
            if participant is None:
                raise ParticipantError("尚未报名该赛事")
            team_id = participant.team_id
            if len(tokens) >= 3:
                reference = " ".join(token.text for token in tokens[2:])
                team = next(
                    (
                        item
                        for item in await repo.list_teams(tournament.id)
                        if str(item.id) == reference or item.name == reference
                    ),
                    None,
                )
                if team is None:
                    raise ParticipantError(f"队伍不存在: {reference}")
                team_id = team.id
            if team_id is None:
                return RenderedView("当前未加入队伍。", "当前未加入队伍。")
            team = await repo.get_team(team_id)
            members = [
                item.display_name
                for item in await repo.list_participants(tournament.id)
                if item.team_id == team_id
            ]
        return RenderedView(
            f"队伍：{team.name}（{team.code}，ID {team.id}）\n"
            f"成员（{len(members)}）：{', '.join(members)}",
            f"### 队伍 {team.name}\n`{team.code}` · ID {team.id}\n\n"
            f"成员（{len(members)}）：{', '.join(members)}",
        )

    raise InvalidStateError(f"未知队伍操作: {action}")


async def _handle_me(
    runtime: TourRuntime,
    actor: ActorContext,
    tournament_reference: str | None,
    stage_id: str | None,
) -> RenderedView:
    if tournament_reference is not None:
        tournament = await _resolve_tournament(runtime, actor, tournament_reference)
        async with runtime.session_factory() as session:
            participant = await TournamentRepository(
                session
            ).get_participant_by_identity(
                tournament.id, actor.platform, actor.identity_ids
            )
        if participant is None:
            raise ParticipantError("尚未报名该赛事")
    else:
        tournament = None
        participant = None
        for candidate in await runtime.tournaments.list_visible_tournaments(actor):
            async with runtime.session_factory() as session:
                found = await TournamentRepository(
                    session
                ).get_participant_by_identity(
                    candidate.id, actor.platform, actor.identity_ids
                )
            if found is not None:
                tournament, participant = candidate, found
                break
        if tournament is None or participant is None:
            raise ParticipantError("尚未报名任何赛事")

    rule = RuleSpec.model_validate(tournament.rule_spec)
    stage = _resolve_stage(rule, stage_id)
    detail = await runtime.participants.get_participant_stage_detail(
        actor, tournament.id, stage.stage_id, participant.id
    )
    entry = StageEntryInfo(
        participant_id=str(detail.participant_id),
        stage_id=detail.stage_id,
        selected_game_ids=detail.selected_games,
        track_id=detail.track_id,
        locked=detail.selection_locked,
    )
    records = [
        ScoreRecordInput(
            participant_id=str(detail.participant_id),
            stage_id=detail.stage_id,
            game_id=score.game_id,
            task_id=score.task_id,
            raw_payload=score.raw_payload,
            achieved_at=score.achieved_at,
            track_id=detail.track_id,
            is_voided=score.status != "active",
        )
        for score in detail.scores
    ]
    summary: ParticipantStageSummary = compute_participant_stage_summary(
        rule, detail.stage_id, entry, records
    )
    async with runtime.session_factory() as session:
        used_updates = await TournamentRepository(session).count_quota_logs(
            tournament.id, stage.stage_id, participant.id
        )
    policy = stage.submission_policy
    remaining_updates = (
        None
        if policy.quota_mode == "unlimited" or policy.max_count is None
        else max(0, policy.max_count - used_updates)
    )
    return render_participant_me(
        tournament,
        rule,
        detail,
        summary=summary,
        used_updates=used_updates,
        remaining_updates=remaining_updates,
    )


async def _handle_rank(
    runtime: TourRuntime,
    actor: ActorContext,
    tokens: list[_Token],
) -> RenderedView:
    if tokens:
        tournament = await _resolve_tournament(runtime, actor, tokens[0].text)
    else:
        tournament = None
        for candidate in await runtime.tournaments.list_visible_tournaments(actor):
            rule = RuleSpec.model_validate(candidate.rule_spec)
            if rule.leaderboards:
                tournament = candidate
                break
        if tournament is None:
            raise InvalidStateError("当前没有可查看的赛事榜单")
    rule = RuleSpec.model_validate(tournament.rule_spec)
    if not rule.leaderboards:
        raise InvalidStateError("该赛事没有配置榜单")
    reference = tokens[1].text if len(tokens) > 1 else rule.leaderboards[0].leaderboard_id
    board = next(
        (
            item
            for item in rule.leaderboards
            if item.leaderboard_id == reference or item.title == reference
        ),
        None,
    )
    if board is None:
        raise InvalidStateError(f"榜单不存在: {reference}")
    rows = await runtime.tournaments.get_leaderboard(
        actor, tournament.id, board.leaderboard_id
    )
    return render_leaderboard(tournament, board, rows)


async def _dispatch(
    runtime: TourRuntime,
    bot: Any,
    event: Any,
    context: PlatformContext,
    actor: ActorContext,
    tokens: list[_Token],
) -> RenderedView:
    if not tokens:
        return render_help(group=actor.group_id is not None)
    subcommand = _SUBCOMMAND_ALIASES.get(
        tokens[0].text.lower(), tokens[0].text.lower()
    )
    rest = tokens[1:]

    if subcommand in {"help", "h"}:
        return render_help(group=actor.group_id is not None)

    if subcommand == "list":
        return render_tournament_list(
            await runtime.tournaments.list_visible_tournaments(
                actor, enforce_group_scope=actor.is_group_context
            ),
            group=actor.group_id is not None,
        )

    if subcommand == "info":
        rest, stage_option = _pop_stage_option(rest)
        if not rest:
            raise InvalidStateError("用法：/tour info <赛事> [阶段] [游戏]")
        tournament = await _resolve_tournament(runtime, actor, rest[0].text)
        rule = RuleSpec.model_validate(tournament.rule_spec)
        extra = rest[1:]
        stage_id: str | None = stage_option
        game_id: str | None = None
        if len(extra) == 1:
            if stage_id is not None:
                game_id = _resolve_game(rule, extra[0].text).game_id
            else:
                matched_stage = _try_resolve_stage(rule, extra[0].text)
                if matched_stage is not None:
                    stage_id = matched_stage.stage_id
                else:
                    matched_game = _try_resolve_game(rule, extra[0].text)
                    if matched_game is None:
                        raise InvalidStateError(f"未找到阶段或游戏: {extra[0].text}")
                    game_id = matched_game.game_id
        elif len(extra) == 2:
            if stage_id is not None:
                raise InvalidStateError("info 参数过多")
            matched_stage = _try_resolve_stage(rule, extra[0].text)
            if matched_stage is None:
                raise InvalidStateError(f"阶段不存在: {extra[0].text}")
            stage_id = matched_stage.stage_id
            game_id = _resolve_game(rule, extra[1].text).game_id
        elif len(extra) > 2:
            raise InvalidStateError("info 参数过多")

        if stage_id is not None:
            _resolve_stage(rule, stage_id)

        task_metadata = None
        if game_id is not None:
            from .. import catalog_bridge

            selected_stages = (
                [rule.get_stage(stage_id)] if stage_id is not None else rule.stages
            )
            game_tasks = [
                task
                for stage in selected_stages
                for game_pools in stage.track_pools.values()
                for task in game_pools.get(game_id, [])
            ]
            task_metadata = await catalog_bridge.resolve_task_catalog_metadata(
                game_tasks
            )

        return render_tournament_info(
            tournament,
            rule,
            stage_id=stage_id,
            game_id=game_id,
            task_metadata=task_metadata,
            group=actor.group_id is not None,
        )

    if subcommand == "join":
        if not rest:
            raise InvalidStateError("用法：/tour join <赛事> [赛道]")
        tournament = await _resolve_tournament(runtime, actor, rest[0].text)
        track_id = rest[1].text if len(rest) > 1 else None
        participant = await runtime.participants.self_register(
            actor,
            tournament.id,
            display_name=_display_name(event, context),
            track_id=track_id,
        )
        _notify_tournament_changed(tournament.id)
        rule = RuleSpec.model_validate(tournament.rule_spec)
        track_name = _track_display_name(rule, participant.default_track_id)
        track_suffix = (
            ""
            if len(rule.tracks) == 1 and participant.default_track_id == "default"
            else f"，赛道：{track_name}"
        )
        return RenderedView(
            f"报名成功：{participant.display_name}（选手 ID {participant.id}{track_suffix}）",
            f"报名成功：**{participant.display_name}**（选手 ID {participant.id}{track_suffix}）",
        )

    if subcommand == "leave":
        if not rest:
            raise InvalidStateError("用法：/tour leave <赛事>")
        tournament = await _resolve_tournament(runtime, actor, rest[0].text)
        participant = await runtime.participants.self_withdraw(
            actor, tournament.id
        )
        _notify_tournament_changed(tournament.id)
        return RenderedView(
            f"已退出赛事 {tournament.name}：{participant.display_name}",
            f"已退出赛事 **{tournament.name}**：**{participant.display_name}**",
        )

    if subcommand == "track":
        rest, stage_option = _pop_stage_option(rest)
        if len(rest) < 2:
            raise InvalidStateError("用法：/tour track <赛事> <赛道> [--stage=<阶段>]")
        tournament = await _resolve_tournament(runtime, actor, rest[0].text)
        rule = RuleSpec.model_validate(tournament.rule_spec)
        if stage_option is not None:
            _resolve_stage(rule, stage_option)
        participant = await runtime.participants.self_switch_track(
            actor,
            tournament.id,
            rest[1].text,
            stage_id=stage_option,
        )
        _notify_tournament_changed(tournament.id)
        track_name = _track_display_name(rule, participant.default_track_id)
        stage_note = f"（阶段 {stage_option}）" if stage_option else ""
        return RenderedView(
            f"已切换赛道为 {track_name}{stage_note}",
            f"已切换赛道为 **{track_name}**{stage_note}",
        )

    if subcommand == "pick":
        rest, stage_option = _pop_stage_option(rest)
        if not rest:
            raise InvalidStateError(
                "用法：/tour pick <赛事> [游戏...] [--stage=<阶段>]"
            )
        tournament = await _resolve_tournament(runtime, actor, rest[0].text)
        rule = RuleSpec.model_validate(tournament.rule_spec)
        stage = _resolve_stage(rule, stage_option)
        game_tokens = rest[1:]
        is_group = actor.group_id is not None

        if not game_tokens:
            async with runtime.session_factory() as session:
                repo = TournamentRepository(session)
                participant = await repo.get_participant_by_identity(
                    tournament.id, actor.platform, actor.identity_ids
                )
                if participant is None:
                    raise ParticipantError("尚未报名该赛事")
                entry = await repo.get_stage_entry(
                    tournament.id, stage.stage_id, participant.id
                )
            track_id = (
                entry.track_id if entry is not None else participant.default_track_id
            )
            selected = tuple(entry.selected_games or ()) if entry is not None else ()
            locked = entry.selection_locked if entry is not None else False
            return render_pick_panel(
                tournament,
                rule,
                stage,
                track_id=track_id,
                selected_games=selected,
                selection_locked=locked,
                stage_option=stage_option,
                group=is_group,
            )

        if len(game_tokens) == 1 and game_tokens[0].text.lower() in {
            "clear",
            "reset",
            "清空",
        }:
            selection = await runtime.participants.modify_stage_selection(
                actor,
                tournament.id,
                stage.stage_id,
                clear=True,
            )
            _notify_tournament_changed(tournament.id)
            return render_pick_panel(
                tournament,
                rule,
                stage,
                track_id=selection.track_id,
                selected_games=selection.selected_games,
                selection_locked=selection.selection_locked,
                notice="已清空本阶段已选游戏",
                stage_option=stage_option,
                group=is_group,
            )

        if all(token.text.startswith("-") and len(token.text) > 1 for token in game_tokens):
            games = [_resolve_game(rule, token.text[1:]) for token in game_tokens]
            selection = await runtime.participants.modify_stage_selection(
                actor,
                tournament.id,
                stage.stage_id,
                remove_games=[game.game_id for game in games],
            )
            _notify_tournament_changed(tournament.id)
            names = [game.name for game in games]
            return render_pick_panel(
                tournament,
                rule,
                stage,
                track_id=selection.track_id,
                selected_games=selection.selected_games,
                selection_locked=selection.selection_locked,
                notice=f"已移除：{', '.join(names)}",
                stage_option=stage_option,
                group=is_group,
            )

        games = [_resolve_game(rule, token.text) for token in game_tokens]
        names = [game.name for game in games]
        replace_all = (
            stage.game_selection.max_games == 1
            or (
                len(games) > 1
                and len(games) >= stage.game_selection.min_games
            )
        )
        if replace_all:
            selection = await runtime.participants.set_stage_selection(
                actor,
                tournament.id,
                stage.stage_id,
                selected_games=[game.game_id for game in games],
            )
            notice = f"已设定本阶段参赛游戏：{', '.join(names)}"
        else:
            selection = await runtime.participants.modify_stage_selection(
                actor,
                tournament.id,
                stage.stage_id,
                add_games=[game.game_id for game in games],
            )
            notice = f"已加入：{', '.join(names)}"
        _notify_tournament_changed(tournament.id)
        return render_pick_panel(
            tournament,
            rule,
            stage,
            track_id=selection.track_id,
            selected_games=selection.selected_games,
            selection_locked=selection.selection_locked,
            notice=notice,
            stage_option=stage_option,
            group=is_group,
        )

    if subcommand == "unpick":
        rest, stage_option = _pop_stage_option(rest)
        if len(rest) < 2:
            raise InvalidStateError(
                "用法：/tour unpick <赛事> <游戏...> [--stage=<阶段>]"
            )
        tournament = await _resolve_tournament(runtime, actor, rest[0].text)
        rule = RuleSpec.model_validate(tournament.rule_spec)
        stage = _resolve_stage(rule, stage_option)
        games = [_resolve_game(rule, token.text) for token in rest[1:]]
        selection = await runtime.participants.modify_stage_selection(
            actor,
            tournament.id,
            stage.stage_id,
            remove_games=[game.game_id for game in games],
        )
        _notify_tournament_changed(tournament.id)
        names = [game.name for game in games]
        return render_pick_panel(
            tournament,
            rule,
            stage,
            track_id=selection.track_id,
            selected_games=selection.selected_games,
            selection_locked=selection.selection_locked,
            notice=f"已移除：{', '.join(names)}",
            stage_option=stage_option,
            group=actor.group_id is not None,
        )

    if subcommand == "team":
        return await _handle_team(runtime, actor, rest)

    if subcommand == "me":
        tournament_reference = rest[0].text if rest else None
        stage_id = rest[1].text if len(rest) > 1 else None
        return await _handle_me(runtime, actor, tournament_reference, stage_id)

    if subcommand == "rank":
        return await _handle_rank(runtime, actor, rest)

    if subcommand == "register":
        if len(rest) < 2:
            raise InvalidStateError(
                "用法：/tour register <赛事> <昵称> [@|QQ/OpenID/UUID|-] [赛道]"
            )
        tournament = await _resolve_tournament(runtime, actor, rest[0].text)
        known_tracks = {
            value
            for track in RuleSpec.model_validate(tournament.rule_spec).tracks
            for value in (track.track_id, track.name)
        }
        display_name = rest[1].text
        remaining = rest[2:]
        user_id: str | None = None
        if remaining and remaining[0].text in {"-", "无", "offline"}:
            remaining.pop(0)
        elif remaining and _is_register_user_token(remaining[0], known_tracks, len(remaining)):
            user_id = await _resolve_mention_target(bot, event, remaining.pop(0))
        track_id = remaining[0].text if remaining else None
        if len(remaining) > 1:
            raise InvalidStateError("register 参数过多")
        participant = await runtime.participants.register_participant(
            actor,
            tournament.id,
            display_name=display_name,
            user_id=user_id,
            track_id=track_id,
        )
        if participant.user_id:
            binding = (
                f"已绑定 QQ {participant.user_id}"
                if participant.user_id.isdigit()
                else f"已绑定 {participant.user_id}"
            )
        else:
            binding = "未绑定 QQ"
        return RenderedView(
            f"已创建选手 {participant.display_name}（ID {participant.id}，{binding}）",
            f"已创建选手 **{participant.display_name}**（ID {participant.id}，{binding}）",
        )

    if subcommand == "bind":
        if len(rest) < 3:
            raise InvalidStateError("用法：/tour bind <赛事> <选手ID或昵称> <@|QQ/OpenID/UUID>")
        tournament = await _resolve_tournament(runtime, actor, rest[0].text)
        await _require_perm(
            runtime, actor, tournament.id, TournamentPerm.MANAGE_PARTICIPANTS
        )
        participant = await _resolve_participant(
            runtime, tournament.id, rest[1].text
        )
        user_id = await _resolve_mention_target(bot, event, rest[2])
        if user_id is None:
            raise InvalidStateError("必须提供要绑定的用户标识")
        bound = await runtime.participants.bind_participant_identity(
            actor, tournament.id, participant.id, user_id=user_id
        )
        prefix = "QQ " if bound.user_id and bound.user_id.isdigit() else ""
        return RenderedView(
            f"已将 {bound.display_name}（ID {bound.id}）绑定到 {prefix}{bound.user_id}",
            f"已将 **{bound.display_name}**（ID {bound.id}）绑定到 {prefix}`{bound.user_id}`",
        )

    if subcommand == "score":
        rest, stage_option = _pop_stage_option(rest)
        if not rest:
            raise InvalidStateError(
                "用法：/tour score <赛事> [选手] [游戏] [课题] [成绩...] [--stage=<阶段>]"
            )
        tournament = await _resolve_tournament(runtime, actor, rest[0].text)
        await _require_perm(runtime, actor, tournament.id, TournamentPerm.SUBMIT_SCORE)
        rule = RuleSpec.model_validate(tournament.rule_spec)
        stage = _resolve_stage(rule, stage_option)
        is_group = actor.group_id is not None

        if len(rest) == 1:
            participants = [
                item
                for item in await _list_participants(runtime, tournament.id)
                if item.status == "active"
            ]
            return render_score_guide(
                tournament,
                rule,
                stage,
                participants=participants,
                stage_option=stage_option,
                group=is_group,
            )

        participant = await _resolve_participant(runtime, tournament.id, rest[1].text)
        async with runtime.session_factory() as session:
            entry = await TournamentRepository(session).get_stage_entry(
                tournament.id, stage.stage_id, participant.id
            )
        if entry is None:
            raise ParticipantError("选手尚未进入该阶段")

        if len(rest) == 2:
            return render_score_guide(
                tournament,
                rule,
                stage,
                participant=participant,
                entry=entry,
                stage_option=stage_option,
                group=is_group,
            )

        game = _resolve_game(rule, rest[2].text)
        if len(rest) == 3:
            return render_score_guide(
                tournament,
                rule,
                stage,
                participant=participant,
                entry=entry,
                game=game,
                stage_option=stage_option,
                group=is_group,
            )

        task = _resolve_task(
            rule, stage, entry.track_id, game.game_id, rest[3].text
        )
        fields = (
            task.input_fields_override
            if task.input_fields_override is not None
            else game.input_fields
        )
        if len(rest) == 4:
            return render_score_guide(
                tournament,
                rule,
                stage,
                participant=participant,
                entry=entry,
                game=game,
                task=task,
                fields=fields,
                stage_option=stage_option,
                group=is_group,
            )

        payload = _parse_payload(rest[4:], fields)
        result = await runtime.scoring.submit_score(
            actor,
            tournament.id,
            stage.stage_id,
            participant.id,
            game.game_id,
            task.task_id,
            payload,
        )
        _notify_tournament_changed(tournament.id)
        return render_score_receipt(
            tournament,
            participant.display_name,
            game.name,
            task.title or task.task_id,
            result,
        )

    if subcommand == "sync":
        if not rest:
            raise InvalidStateError("用法：/tour sync <赛事> [阶段] [--dry-run]")
        dry_run = any(token.text == "--dry-run" for token in rest)
        filtered = [token for token in rest if token.text != "--dry-run"]
        if not filtered:
            raise InvalidStateError("用法：/tour sync <赛事> [阶段] [--dry-run]")
        tournament = await _resolve_tournament(runtime, actor, filtered[0].text)
        rule = RuleSpec.model_validate(tournament.rule_spec)
        stage = _resolve_stage(
            rule, filtered[1].text if len(filtered) > 1 else None
        )
        if len(filtered) > 2:
            raise InvalidStateError("sync 参数过多")
        if dry_run:
            summary = await runtime.sync.preview_sync(
                actor, tournament.id, stage.stage_id
            )
        else:
            summary = await runtime.sync.apply_sync(
                actor, tournament.id, stage.stage_id
            )
        return render_sync_summary(tournament, summary)

    raise InvalidStateError(f"未知子命令: {subcommand}")


@tour_command.handle()
async def handle_tour(
    bot: Bot, event: Event, args: Message = CommandArg()
) -> None:
    context = PlatformContext.from_event(event, bot)
    try:
        actor = await _actor(bot, event, context)
        view = await _dispatch(
            get_runtime(), bot, event, context, actor, _tokens(args)
        )
    except TournamentError as exc:
        view = RenderedView(
            f"赛事操作失败：{exc.message}",
            f"**赛事操作失败**：{exc.message}",
        )
    await _reply(bot, event, view)
