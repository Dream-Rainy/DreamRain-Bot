"""Pure tournament view rendering for plain text and QQ Markdown."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Iterable

if TYPE_CHECKING:
    from ..catalog_bridge import TaskCatalogMetadata
    from ..domain import (
        LeaderboardRow,
        LeaderboardSpec,
        ParticipantStageSummary,
        RuleSpec,
        TaskSpec,
    )
    from ..providers.contracts import SyncRunSummary
    from ..service import ScoreSubmissionResult
    from ..service.participant_service import ParticipantStageDetail
    from ..storage.models import TournamentEvent


@dataclass(frozen=True)
class RenderedView:
    plain_text: str
    markdown: str


_STATUS_LABELS = {
    "draft": "草稿",
    "registration": "报名中",
    "active": "进行中",
    "frozen": "已冻结",
    "archived": "已归档",
}

_ACTION_LABELS = {
    "create": "首次录入",
    "update": "更新成绩",
    "override": "强制修改",
}


def _status(value: str) -> str:
    return _STATUS_LABELS.get(value, value)


def _task_name(task: TaskSpec) -> str:
    return task.title or task.task_id


def _task_parts(rule: RuleSpec, game_id: str, task: TaskSpec) -> list[tuple[str, str]]:
    game = rule.get_game(game_id)
    scoring = task.scoring_override or game.scoring
    return [(component.key, component.label) for component in scoring.components]


def _format_components(components: dict[str, float], labels: dict[str, str]) -> str:
    return "，".join(
        f"{labels.get(key, key)} {value:g}" for key, value in components.items()
    )


def _format_payload(payload: dict[str, Any]) -> str:
    return "，".join(f"{key}={value}" for key, value in payload.items())


def _format_game_count(min_games: int, max_games: int) -> str:
    if min_games == max_games:
        return f"选 {min_games} 个游戏"
    return f"选 {min_games}~{max_games} 个游戏"


def _track_label(rule: RuleSpec, track_id: str) -> str:
    try:
        return rule.get_track(track_id).name
    except KeyError:
        return track_id


def _hide_default_track(rule: RuleSpec, track_id: str) -> bool:
    return len(rule.tracks) == 1 and track_id == "default"


def _is_open_self_register(
    event: TournamentEvent, rule: RuleSpec | None = None
) -> bool:
    if event.status not in {"registration", "active"}:
        return False
    if rule is not None:
        return bool(rule.participation.self_register)
    raw = getattr(event, "rule_spec", None)
    if isinstance(raw, dict):
        participation = raw.get("participation")
        if isinstance(participation, dict):
            return bool(participation.get("self_register", True))
        return True
    participation = getattr(raw, "participation", None)
    if participation is not None:
        return bool(getattr(participation, "self_register", True))
    return True


def render_help(*, group: bool = True) -> RenderedView:
    from src.qq_markdown import HelpItem, render_help_markdown

    plain_lines = [
        "赛事系统指令：",
        "/tour list — 查看可见赛事",
        "/tour info <赛事> [阶段] [游戏] — 查看规则、赛道与指定游戏课题曲",
        "/tour join <赛事> [赛道] — 自主报名",
        "/tour leave <赛事> — 退出赛事",
        "/tour track <赛事> <赛道> [--stage=<阶段>] — 切换赛道",
        "/tour pick <赛事> <游戏...> [--stage=<阶段>] — 选择参赛游戏",
        "/tour team create|join|leave|info ... — 队伍操作",
        "/tour me [赛事] [阶段] — 查看自己的成绩与剩余更新次数",
        "/tour rank [赛事] [榜单] — 查看榜单与晋级线",
        "/tour register <赛事> <昵称> [@|QQ|-] [赛道] — 工作人员建档",
        "/tour bind <赛事> <选手> <@|QQ> — 工作人员绑定身份",
        "/tour score <赛事> <选手> <游戏> <课题> key=value... [--stage=<阶段>] — 录入成绩",
        "/tour sync <赛事> [阶段] [--dry-run] — 外置拉分预览或执行",
    ]
    markdown = render_help_markdown(
        "赛事系统指令",
        [
            HelpItem("/tour list", "查看可见赛事", auto_send=True),
            HelpItem("/tour info ", "查看规则、赛道与指定游戏课题曲", label="/tour info <赛事> [阶段] [游戏]"),
            HelpItem("/tour join ", "自主报名", label="/tour join <赛事> [赛道]"),
            HelpItem("/tour leave ", "退出赛事", label="/tour leave <赛事>"),
            HelpItem("/tour track ", "切换赛道", label="/tour track <赛事> <赛道>"),
            HelpItem("/tour pick ", "选择参赛游戏", label="/tour pick <赛事> <游戏...>"),
            HelpItem("/tour team ", "队伍操作（create/join/leave/info）", label="/tour team ..."),
            HelpItem("/tour me", "查看自己的成绩与剩余更新次数", auto_send=True),
            HelpItem("/tour rank", "查看榜单与晋级线", auto_send=True),
            HelpItem("/tour register ", "工作人员建档", label="/tour register <赛事> <昵称>"),
            HelpItem("/tour bind ", "工作人员绑定身份", label="/tour bind <赛事> <选手> <@|QQ>"),
            HelpItem("/tour score ", "录入成绩", label="/tour score <赛事> <选手> <游戏> <课题> ..."),
            HelpItem("/tour sync ", "外置拉分预览或执行", label="/tour sync <赛事> [阶段] [--dry-run]"),
        ],
        group=group,
    )
    return RenderedView("\n".join(plain_lines), markdown)


def render_tournament_list(
    events: Iterable[TournamentEvent], *, group: bool = True
) -> RenderedView:
    from src.qq_markdown import markdown_command_action

    rows = list(events)
    if not rows:
        return RenderedView("当前没有可见赛事。", "当前没有可见赛事。")
    plain_lines = ["可见赛事："]
    markdown_lines = ["## 可见赛事"]
    for event in rows:
        plain_lines.append(
            f"[{event.id}] {event.name}（{event.slug}，{_status(event.status)}）"
        )
        markdown_lines.append(
            f"- **{event.name}** `{event.slug}` · ID {event.id} · {_status(event.status)}"
        )
        actions = [
            markdown_command_action(
                f"/tour info {event.slug}", "详情", group=group, auto_send=True
            )
        ]
        if _is_open_self_register(event):
            actions.append(
                markdown_command_action(
                    f"/tour join {event.slug}", "报名加入", group=group, auto_send=True
                )
            )
            actions.append(
                markdown_command_action(
                    f"/tour leave {event.slug}", "退出赛事", group=group, auto_send=True
                )
            )
        actions.append(
            markdown_command_action(
                f"/tour me {event.slug}", "我的进度", group=group, auto_send=True
            )
        )
        actions.append(
            markdown_command_action(
                f"/tour rank {event.slug}", "查看榜单", group=group, auto_send=True
            )
        )
        markdown_lines.append("  " + " · ".join(actions))
    return RenderedView("\n".join(plain_lines), "\n".join(markdown_lines))


def _merge_task_subtitle(
    raw_subtitle: str | None, chart_label: str | None
) -> str:
    sub = (raw_subtitle or "").strip()
    chart = (chart_label or "").strip()
    if sub and chart:
        if chart.lower() in sub.lower():
            return sub
        if sub.lower() in chart.lower():
            return chart
        return f"{sub} · {chart}"
    return sub or chart


def render_tournament_info(
    event: TournamentEvent,
    rule: RuleSpec,
    *,
    stage_id: str | None = None,
    game_id: str | None = None,
    task_metadata: dict[str, TaskCatalogMetadata] | None = None,
    group: bool = True,
) -> RenderedView:
    from src.qq_markdown import markdown_command_action

    stages = [rule.get_stage(stage_id)] if stage_id is not None else rule.stages
    can_join = _is_open_self_register(event, rule)

    if game_id is not None:
        game = rule.get_game(game_id)
        stage_suffix = f" · 阶段 {stage_id}" if stage_id is not None else ""
        plain_lines = [
            f"{event.name} · {game.name} 课题曲（{event.slug}{stage_suffix}）",
        ]
        markdown_lines = [
            f"## {event.name} · {game.name} 课题曲",
            f"`{event.slug}` · {_status(event.status)}"
            + (f" · 阶段 `{stage_id}`" if stage_id is not None else ""),
            "",
        ]
        meta_by_task = task_metadata or {}
        found_any = False
        for stage in stages:
            for track_id, game_pools in stage.track_pools.items():
                tasks = game_pools.get(game_id)
                if not tasks:
                    continue
                found_any = True
                hide_track = _hide_default_track(rule, track_id)
                track_label = _track_label(rule, track_id)
                if hide_track:
                    plain_lines.append(f"[{stage.stage_id}] {game.name}:")
                    markdown_lines.append(f"#### {stage.name} / {game.name}")
                else:
                    plain_lines.append(
                        f"[{stage.stage_id}/{track_label}] {game.name}:"
                    )
                    markdown_lines.append(
                        f"#### {stage.name} / {track_label} / {game.name}"
                    )
                for task in tasks:
                    meta = meta_by_task.get(task.task_id)
                    title = task.title or (meta.title if meta else task.task_id)
                    subtitle = _merge_task_subtitle(
                        task.subtitle, meta.chart_label if meta else None
                    )
                    artist = meta.artist if meta and meta.artist else ""
                    jacket_url = task.jacket_url or (meta.jacket_url if meta else None)
                    lookup_cmd = meta.lookup_command if meta and meta.lookup_command else None

                    plain_extras = [part for part in (subtitle, artist) if part]
                    plain_detail = (
                        f"{title}（{' / '.join(plain_extras)}）"
                        if plain_extras
                        else title
                    )
                    plain_lines.append(f"  - {plain_detail}")
                    if jacket_url:
                        plain_lines.append(f"    封面：{jacket_url}")
                    if lookup_cmd:
                        plain_lines.append(f"    查曲：{lookup_cmd}")

                    if jacket_url:
                        md_line = f"- [{title}]({jacket_url}) ![封面]({jacket_url})"
                    else:
                        md_line = f"- **{title}**"
                    if subtitle:
                        md_line += f" · {subtitle}"
                    if artist:
                        md_line += f" · {artist}"
                    if lookup_cmd:
                        md_line += " · " + markdown_command_action(
                            lookup_cmd, "查曲", group=group, auto_send=True
                        )
                    markdown_lines.append(md_line)

        if not found_any:
            plain_lines.append("该游戏当前阶段暂未配置课题曲。")
            markdown_lines.append("该游戏当前阶段暂未配置课题曲。")

        back_cmd = (
            f"/tour info {event.slug} {stage_id}"
            if stage_id is not None
            else f"/tour info {event.slug}"
        )
        quick_actions = [
            markdown_command_action(
                back_cmd, "返回赛事详情", group=group, auto_send=True
            ),
            markdown_command_action(
                f"/tour pick {event.slug} {game.game_id}",
                f"选报 {game.name}",
                group=group,
                auto_send=False,
            ),
            markdown_command_action(
                f"/tour me {event.slug}", "我的进度", group=group, auto_send=True
            ),
            markdown_command_action(
                f"/tour rank {event.slug}", "查看榜单", group=group, auto_send=True
            ),
        ]
        markdown_lines.extend(["", "### 快捷操作", " · ".join(quick_actions)])
        return RenderedView("\n".join(plain_lines), "\n".join(markdown_lines))

    multi_track = len(rule.tracks) > 1
    plain_lines = [
        f"{event.name}（{event.slug}，{_status(event.status)}）",
        f"时区：{event.timezone}",
    ]
    markdown_lines = [
        f"## {event.name}",
        f"`{event.slug}` · {_status(event.status)} · 时区 {event.timezone}",
    ]
    if event.description:
        plain_lines.append(f"介绍：{event.description}")
        markdown_lines.extend(["", event.description])

    plain_lines.append("赛道：")
    markdown_lines.extend(["", "### 赛道"])
    for track in rule.tracks:
        if track.allowed_game_ids is not None:
            allowed_names: list[str] = []
            for gid in track.allowed_game_ids:
                try:
                    allowed_names.append(rule.get_game(gid).name)
                except KeyError:
                    allowed_names.append(gid)
            games_note = f"（允许：{'、'.join(allowed_names)}）"
        else:
            games_note = ""
        plain_lines.append(f"- {track.name}（{track.track_id}）{games_note}")
        md_track = f"- **{track.name}** `{track.track_id}`{games_note}"
        if can_join:
            track_actions = [
                markdown_command_action(
                    f"/tour join {event.slug} {track.track_id}",
                    "报名此赛道",
                    group=group,
                    auto_send=True,
                )
            ]
            if multi_track:
                track_actions.append(
                    markdown_command_action(
                        f"/tour track {event.slug} {track.track_id}",
                        "切换此赛道",
                        group=group,
                        auto_send=True,
                    )
                )
            md_track += " · " + " · ".join(track_actions)
        markdown_lines.append(md_track)

    plain_lines.append("阶段：")
    markdown_lines.extend(["", "### 阶段"])
    for stage in stages:
        selection = stage.game_selection
        policy = stage.submission_policy
        quota = (
            "不限次数"
            if policy.quota_mode == "unlimited"
            else f"最多 {policy.max_count} 次（{policy.quota_mode}）"
        )
        pick_text = _format_game_count(selection.min_games, selection.max_games)
        plain_lines.append(
            f"- {stage.stage_id} {stage.name} [{stage.status}] "
            f"{pick_text}，更新：{quota}"
        )
        markdown_lines.append(
            f"- **{stage.name}** `{stage.stage_id}` · {stage.status} · "
            f"{pick_text} · 更新：{quota}"
        )

    plain_lines.append("参赛游戏（点击或发送指令查看对应课题曲）：")
    markdown_lines.extend(["", "### 参赛游戏与课题曲（点击展开）"])
    for game in rule.games:
        task_count = sum(
            len(game_pools.get(game.game_id, []))
            for stage in stages
            for game_pools in stage.track_pools.values()
        )
        cmd = (
            f"/tour info {event.slug} {stage_id} {game.game_id}"
            if stage_id is not None
            else f"/tour info {event.slug} {game.game_id}"
        )
        plain_lines.append(
            f"- {game.name}（{game.game_id}，{task_count} 首课题曲）— {cmd}"
        )
        markdown_lines.append(
            "- "
            + markdown_command_action(
                cmd,
                f"{game.name}（{task_count} 首课题曲）",
                group=group,
                auto_send=True,
            )
        )

    quick_actions = []
    if can_join:
        quick_actions.append(
            markdown_command_action(
                f"/tour join {event.slug}", "报名加入", group=group, auto_send=True
            )
        )
        quick_actions.append(
            markdown_command_action(
                f"/tour leave {event.slug}", "退出赛事", group=group, auto_send=True
            )
        )
    quick_actions.append(
        markdown_command_action(
            f"/tour pick {event.slug} ", "选报游戏", group=group, auto_send=False
        )
    )
    quick_actions.append(
        markdown_command_action(
            f"/tour me {event.slug}", "我的进度", group=group, auto_send=True
        )
    )
    quick_actions.append(
        markdown_command_action(
            f"/tour rank {event.slug}", "查看榜单", group=group, auto_send=True
        )
    )
    markdown_lines.extend(["", "### 快捷操作", " · ".join(quick_actions)])
    return RenderedView("\n".join(plain_lines), "\n".join(markdown_lines))


def render_participant_me(
    event: TournamentEvent,
    rule: RuleSpec,
    detail: ParticipantStageDetail,
    *,
    summary: ParticipantStageSummary | None = None,
    used_updates: int | None = None,
    remaining_updates: int | None = None,
) -> RenderedView:
    total = summary.total_points if summary is not None else sum(
        score.total_points for score in detail.scores if score.status == "active"
    )
    if remaining_updates is None:
        quota_text = "剩余更新次数：不限"
    else:
        quota_text = f"剩余更新次数：{remaining_updates}"
    if used_updates is not None:
        quota_text += f"（已用 {used_updates}）"

    track_label = _track_label(rule, detail.track_id)
    plain_lines = [
        f"{event.name} · {detail.display_name} · 阶段 {detail.stage_id}",
        f"赛道：{track_label} · 总分：{total:g}",
        f"已选游戏：{', '.join(detail.selected_games) or '未选择'}",
        quota_text,
    ]
    markdown_lines = [
        f"## {event.name} · {detail.display_name}",
        f"阶段 `{detail.stage_id}` · 赛道 **{track_label}** · 总分 **{total:g}**",
        f"已选游戏：{', '.join(detail.selected_games) or '未选择'}",
        quota_text,
        "",
    ]

    scores_by_game: dict[str, list[Any]] = {}
    for score in detail.scores:
        scores_by_game.setdefault(score.game_id, []).append(score)
    for game_id in detail.selected_games:
        game = rule.get_game(game_id)
        plain_lines.append(f"{game.name}：")
        markdown_lines.append(f"### {game.name}")
        game_scores = scores_by_game.get(game_id, [])
        if not game_scores:
            plain_lines.append("  - 暂无成绩")
            markdown_lines.append("- 暂无成绩")
            continue
        for score in game_scores:
            try:
                task = rule.get_task(
                    detail.stage_id, detail.track_id, game_id, score.task_id
                )
                labels = dict(_task_parts(rule, game_id, task))
                title = _task_name(task)
            except KeyError:
                labels = {}
                title = score.task_id
            plain_lines.append(
                f"  - {title}：原始 {_format_payload(score.raw_payload)}；"
                f"{_format_components(score.computed_components, labels)}；"
                f"单曲 {score.total_points:g}"
            )
            markdown_lines.append(
                f"- **{title}**：`{_format_payload(score.raw_payload)}` · "
                f"{_format_components(score.computed_components, labels)} · "
                f"单曲 **{score.total_points:g}**"
            )
            if score.status != "active":
                plain_lines[-1] += f"（{score.status}）"
                markdown_lines[-1] += f"（{score.status}）"
    return RenderedView("\n".join(plain_lines), "\n".join(markdown_lines))


def render_leaderboard(
    event: TournamentEvent,
    leaderboard_spec: LeaderboardSpec,
    rows: Iterable[LeaderboardRow],
) -> RenderedView:
    row_list = list(rows)
    subject = "团队" if leaderboard_spec.subject == "team" else "个人"
    plain_lines = [f"{event.name} · {leaderboard_spec.title}（{subject}榜）"]
    markdown_lines = [
        f"## {event.name} · {leaderboard_spec.title}",
        f"{subject}榜",
        "",
    ]
    cutoff = leaderboard_spec.cutoff
    if not row_list:
        plain_lines.append("暂无排名。")
        markdown_lines.append("暂无排名。")
    for row in row_list:
        tie = "，".join(f"{key}={value:g}" for key, value in row.tie_sum.items())
        suffix = f"（{tie}）" if tie else ""
        team_suffix = f" · {len(row.member_ids)} 人" if row.member_ids else ""
        plain_lines.append(
            f"{row.rank}. {row.display_name} — {row.total_points:g}{suffix}{team_suffix}"
        )
        markdown_lines.append(
            f"{row.rank}. **{row.display_name}** — {row.total_points:g}"
            f"{suffix}{team_suffix}"
        )
        if cutoff is not None and row.rank == cutoff.rank:
            plain_lines.append(f"--- {cutoff.label} ---")
            markdown_lines.append(f"\n--- **{cutoff.label}** ---\n")
    if cutoff is not None:
        plain_lines.append(f"晋级线：第 {cutoff.rank} 名")
        markdown_lines.append(f"晋级线：第 {cutoff.rank} 名")
    return RenderedView("\n".join(plain_lines), "\n".join(markdown_lines))


def render_score_receipt(
    event: TournamentEvent,
    participant_name: str,
    game_name: str,
    task_name: str,
    result: ScoreSubmissionResult,
) -> RenderedView:
    action = _ACTION_LABELS.get(result.action, result.action)
    components = _format_components(result.computed.components, {})
    if result.remaining_quota_after is None:
        remaining = "不限"
    else:
        remaining = str(result.remaining_quota_after)
    quota_note = "是" if result.counts_toward_quota else "否"

    plain_lines = [
        f"{event.name} · 录分回执（{action}）",
        f"{participant_name} / {game_name} / {task_name}",
        f"换算底分：{components}",
        f"单曲总分：{result.total_points:g}（变化 {result.delta_points:+g}）",
        f"本次计入更新次数：{quota_note} · 剩余更新次数：{remaining}",
    ]
    markdown_lines = [
        f"## 录分回执 · {action}",
        f"{event.name} · {participant_name} / {game_name} / {task_name}",
        f"- 换算底分：{components}",
        f"- 单曲总分：**{result.total_points:g}**（变化 {result.delta_points:+g}）",
        f"- 本次计入更新次数：{quota_note} · 剩余更新次数：{remaining}",
    ]
    return RenderedView("\n".join(plain_lines), "\n".join(markdown_lines))


def render_sync_summary(event: TournamentEvent, summary: SyncRunSummary) -> RenderedView:
    mode = "Dry-run 预览" if summary.dry_run else "实际同步"
    plain_lines = [
        f"{event.name} · 阶段 {summary.stage_id} · {mode}",
        f"应用 {summary.total_applied} 条，跳过 {summary.total_skipped} 条",
    ]
    markdown_lines = [
        f"## {event.name} · {mode}",
        f"阶段 `{summary.stage_id}` · 应用 **{summary.total_applied}** 条 · "
        f"跳过 **{summary.total_skipped}** 条",
    ]
    for game in summary.games:
        plain_lines.append(
            f"- {game.game_id}: {game.status}，拉取 {game.fetched_count}，"
            f"应用 {game.applied_count}，跳过 {game.skipped_count}"
            + (f"，错误：{game.error}" if game.error else "")
        )
        markdown_lines.append(
            f"- `{game.game_id}` · {game.status} · 拉取 {game.fetched_count} · "
            f"应用 {game.applied_count} · 跳过 {game.skipped_count}"
            + (f" · 错误：{game.error}" if game.error else "")
        )
        for decision in game.decisions:
            plain_lines.append(
                f"  - 选手 {decision.participant_id} / {decision.task_id}: "
                f"{decision.outcome}"
                + (f"（{decision.reason}）" if decision.reason else "")
            )
            markdown_lines.append(
                f"  - 选手 {decision.participant_id} / `{decision.task_id}`: "
                f"{decision.outcome}"
                + (f"（{decision.reason}）" if decision.reason else "")
            )
    if not summary.games:
        plain_lines.append("没有可同步的游戏策略。")
        markdown_lines.append("没有可同步的游戏策略。")
    return RenderedView("\n".join(plain_lines), "\n".join(markdown_lines))
