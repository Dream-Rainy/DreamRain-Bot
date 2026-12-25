"""Pure tournament view rendering for plain text and QQ Markdown."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Iterable

if TYPE_CHECKING:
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


def render_help(*, group: bool = True) -> RenderedView:
    from src.qq_markdown import HelpItem, render_help_markdown

    plain_lines = [
        "赛事系统指令：",
        "/tour list — 查看可见赛事",
        "/tour info <赛事> [阶段] — 查看规则、阶段与课题曲",
        "/tour join <赛事> [赛道] — 自主报名",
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
            HelpItem("/tour info ", "查看规则、阶段与课题曲", label="/tour info <赛事> [阶段]"),
            HelpItem("/tour join ", "自主报名", label="/tour join <赛事> [赛道]"),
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


def render_tournament_list(events: Iterable[TournamentEvent]) -> RenderedView:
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
    return RenderedView("\n".join(plain_lines), "\n".join(markdown_lines))


def render_tournament_info(
    event: TournamentEvent,
    rule: RuleSpec,
    *,
    stage_id: str | None = None,
) -> RenderedView:
    stages = [rule.get_stage(stage_id)] if stage_id is not None else rule.stages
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
        plain_lines.append(
            f"- {stage.stage_id} {stage.name} [{stage.status}] "
            f"选 {selection.min_games}~{selection.max_games} 个游戏，更新：{quota}"
        )
        markdown_lines.append(
            f"- **{stage.name}** `{stage.stage_id}` · {stage.status} · "
            f"选 {selection.min_games}~{selection.max_games} 个游戏 · 更新：{quota}"
        )

    plain_lines.append("课题曲：")
    markdown_lines.extend(["", "### 课题曲"])
    for stage in stages:
        for track_id, game_pools in stage.track_pools.items():
            for game_id, tasks in game_pools.items():
                game_name = rule.get_game(game_id).name
                plain_lines.append(f"[{stage.stage_id}/{track_id}] {game_name}:")
                markdown_lines.append(
                    f"#### {stage.name} / {track_id} / {game_name}"
                )
                for task in tasks:
                    title = _task_name(task)
                    detail = title
                    if task.subtitle:
                        detail = f"{title}（{task.subtitle}）"
                    plain_lines.append(f"  - {detail}")
                    if task.jacket_url:
                        plain_lines.append(f"    封面：{task.jacket_url}")
                        markdown_lines.append(
                            f"- [{title}]({task.jacket_url})"
                            f" ![封面]({task.jacket_url})"
                            + (f" · {task.subtitle}" if task.subtitle else "")
                        )
                    else:
                        markdown_lines.append(
                            f"- {title}"
                            + (f" · {task.subtitle}" if task.subtitle else "")
                        )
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

    plain_lines = [
        f"{event.name} · {detail.display_name} · 阶段 {detail.stage_id}",
        f"赛道：{detail.track_id} · 总分：{total:g}",
        f"已选游戏：{', '.join(detail.selected_games) or '未选择'}",
        quota_text,
    ]
    markdown_lines = [
        f"## {event.name} · {detail.display_name}",
        f"阶段 `{detail.stage_id}` · 赛道 `{detail.track_id}` · 总分 **{total:g}**",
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
