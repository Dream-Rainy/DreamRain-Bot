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
    image: bytes | None = None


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


def _format_components(components: dict[str, float], labels: dict[str, str]) -> str:
    return "，".join(
        f"{labels.get(key, key)} {value:g}" for key, value in components.items()
    )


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
        "/tour pick <赛事> [游戏...] [--stage=<阶段>] — 逐个选报或查看参赛游戏",
        "/tour unpick <赛事> <游戏...> [--stage=<阶段>] — 移出已选参赛游戏",
        "/tour team create|join|leave|info ... — 队伍操作",
        "/tour me [赛事] [阶段] — 查看自己的成绩与剩余更新次数",
        "/tour rank [赛事] [榜单] — 查看榜单与晋级线",
        "/tour register <赛事> <昵称> [@|QQ|-] [赛道] — 工作人员建档",
        "/tour bind <赛事> <选手> <@|QQ> — 工作人员绑定身份",
        "/tour score <赛事> [选手] [游戏] [课题] [成绩...] [--stage=<阶段>] — 交互式或快捷录分",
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
            HelpItem("/tour pick ", "逐个选报或查看参赛游戏", label="/tour pick <赛事> [游戏...]"),
            HelpItem("/tour unpick ", "移出已选参赛游戏", label="/tour unpick <赛事> <游戏...>"),
            HelpItem("/tour team ", "队伍操作（create/join/leave/info）", label="/tour team ..."),
            HelpItem("/tour me", "查看自己的成绩与剩余更新次数", auto_send=True),
            HelpItem("/tour rank", "查看榜单与晋级线", auto_send=True),
            HelpItem("/tour register ", "工作人员建档", label="/tour register <赛事> <昵称>"),
            HelpItem("/tour bind ", "工作人员绑定身份", label="/tour bind <赛事> <选手> <@|QQ>"),
            HelpItem("/tour score ", "交互式或快捷录分", label="/tour score <赛事> [选手] [游戏] [课题] ..."),
            HelpItem("/tour sync ", "外置拉分预览或执行", label="/tour sync <赛事> [阶段] [--dry-run]"),
        ],
        group=group,
    )
    return RenderedView("\n".join(plain_lines), markdown)


def _md(value: object) -> str:
    from src.qq_markdown import markdown_text

    return markdown_text(str(value))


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
            f"- **{_md(event.name)}** `{event.slug}` · ID {event.id} · {_status(event.status)}"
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
    task_metadata: dict[str | tuple[str, str, str], TaskCatalogMetadata] | None = None,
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
            f"## {_md(event.name)} · {_md(game.name)} 课题曲",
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
                    markdown_lines.append(f"#### {_md(stage.name)} / {_md(game.name)}")
                else:
                    plain_lines.append(
                        f"[{stage.stage_id}/{track_label}] {game.name}:"
                    )
                    markdown_lines.append(
                        f"#### {_md(stage.name)} / {_md(track_label)} / {_md(game.name)}"
                    )
                for task in tasks:
                    meta = meta_by_task.get(
                        (stage.stage_id, track_id, task.task_id)
                    ) or meta_by_task.get(task.task_id)
                    title = task.title or (meta.title if meta else task.task_id)
                    subtitle = _merge_task_subtitle(
                        task.subtitle, meta.chart_label if meta else None
                    )
                    raw_artist = meta.artist if meta and meta.artist else ""
                    artist = (
                        ""
                        if raw_artist
                        and subtitle
                        and raw_artist.casefold() in subtitle.casefold()
                        else raw_artist
                    )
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

                    md_line = f"- **{_md(title)}**"
                    if subtitle:
                        md_line += f" · {_md(subtitle)}"
                    if artist:
                        md_line += f" · {_md(artist)}"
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
                f"/tour pick {event.slug} {game.game_id}"
                + (f" --stage={stage_id}" if stage_id is not None else ""),
                f"选报 {game.name}",
                group=group,
                auto_send=True,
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
        f"## {_md(event.name)}",
        f"`{event.slug}` · {_status(event.status)} · 时区 {_md(event.timezone)}",
    ]
    if event.description:
        plain_lines.append(f"介绍：{event.description}")
        markdown_lines.extend(["", _md(event.description)])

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
            md_games_note = f"（允许：{'、'.join(_md(n) for n in allowed_names)}）"
        else:
            games_note = ""
            md_games_note = ""
        plain_lines.append(f"- {track.name}（{track.track_id}）{games_note}")
        md_track = f"- **{_md(track.name)}** `{track.track_id}`{md_games_note}"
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
            f"- **{_md(stage.name)}** `{stage.stage_id}` · {stage.status} · "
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
            f"/tour pick {event.slug}"
            + (f" --stage={stage_id}" if stage_id is not None else ""),
            "选报游戏",
            group=group,
            auto_send=True,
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
    can_submit_score: bool = False,
    stage_option: str | None = None,
    group: bool = True,
) -> RenderedView:
    from src.qq_markdown import markdown_command_action

    try:
        stage_spec = rule.get_stage(detail.stage_id)
    except KeyError:
        stage_spec = None

    total = summary.total_points if summary is not None else sum(
        score.total_points for score in detail.scores if score.status == "active"
    )
    policy = stage_spec.submission_policy if stage_spec is not None else None
    if remaining_updates is not None:
        quota_text = f"剩余更新次数：{remaining_updates}"
    elif (
        policy is not None
        and policy.quota_mode != "unlimited"
        and policy.quota_scope != "participant_total"
        and policy.max_count is not None
    ):
        scope_label = "每游戏" if policy.quota_scope == "per_game" else "每课题"
        quota_text = f"更新配额：{scope_label}最多 {policy.max_count} 次"
    else:
        quota_text = "剩余更新次数：不限"
    if used_updates is not None:
        quota_text += f"（已用 {used_updates}）"

    stage_flag = f" --stage={stage_option}" if stage_option else ""
    show_score_entry = can_submit_score or group
    hide_track = _hide_default_track(rule, detail.track_id)
    track_label = _track_label(rule, detail.track_id)

    plain_lines = [
        f"{event.name} · {detail.display_name} · 阶段 {detail.stage_id}",
        (
            f"总分：{total:g}"
            if hide_track
            else f"赛道：{track_label} · 总分：{total:g}"
        ),
        quota_text,
    ]
    markdown_lines = [
        f"## {_md(event.name)} · {_md(detail.display_name)}",
        (
            f"阶段 `{detail.stage_id}` · 总分 **{total:g}**"
            if hide_track
            else f"阶段 `{detail.stage_id}` · 赛道 **{_md(track_label)}** · 总分 **{total:g}**"
        ),
        quota_text,
        "",
    ]

    scores_by_game: dict[str, list[Any]] = {}
    for score in detail.scores:
        scores_by_game.setdefault(score.game_id, []).append(score)

    if not detail.selected_games:
        plain_lines.append("尚未选报游戏")
        markdown_lines.append("尚未选报游戏")
    else:
        for game_id in detail.selected_games:
            try:
                game = rule.get_game(game_id)
                game_name = game.name
                game_weight = game.weight
            except KeyError:
                game_name = game_id
                game_weight = 1.0
            active_scores = [
                score
                for score in scores_by_game.get(game_id, [])
                if score.status == "active"
            ]
            game_summary = (
                summary.game_scores.get(game_id) if summary is not None else None
            )
            if game_summary is not None and game_summary.task_count > 0:
                weight = (
                    game_weight
                    if stage_spec is not None
                    and stage_spec.game_aggregation.mode == "weighted_sum"
                    else 1.0
                )
                game_total = game_summary.total_points * weight
                game_count = game_summary.task_count
                status_text = f"{game_total:g}分（{game_count}首）"
            elif active_scores:
                game_total = sum(score.total_points for score in active_scores)
                game_count = len(active_scores)
                status_text = f"{game_total:g}分（{game_count}首）"
            else:
                status_text = "未上传"

            plain_lines.append(f"- {game_name}：{status_text}")
            md_line = f"- **{_md(game_name)}**：{status_text}"
            if show_score_entry:
                md_line += " · " + markdown_command_action(
                    f"/tour score {event.slug} {detail.participant_id} {game_id}{stage_flag}",
                    "录入成绩",
                    group=group,
                    auto_send=True,
                )
            markdown_lines.append(md_line)

    quick_actions: list[str] = []
    if show_score_entry:
        score_cmd = f"/tour score {event.slug} {detail.participant_id}{stage_flag}"
        plain_lines.append(f"录入成绩：{score_cmd}")
        quick_actions.append(
            markdown_command_action(
                score_cmd, "录入成绩", group=group, auto_send=True
            )
        )
    quick_actions.extend(
        [
            markdown_command_action(
                f"/tour pick {event.slug}{stage_flag}",
                "选报游戏",
                group=group,
                auto_send=True,
            ),
            markdown_command_action(
                f"/tour info {event.slug}",
                "赛事详情",
                group=group,
                auto_send=True,
            ),
            markdown_command_action(
                f"/tour rank {event.slug}",
                "查看榜单",
                group=group,
                auto_send=True,
            ),
        ]
    )
    markdown_lines.extend(["", "### 快捷操作", " · ".join(quick_actions)])
    return RenderedView("\n".join(plain_lines), "\n".join(markdown_lines))


def render_pick_panel(
    event: TournamentEvent,
    rule: RuleSpec,
    stage: Any,
    *,
    track_id: str,
    selected_games: tuple[str, ...],
    selection_locked: bool = False,
    notice: str | None = None,
    stage_option: str | None = None,
    group: bool = True,
) -> RenderedView:
    from src.qq_markdown import markdown_command_action

    selection = stage.game_selection
    stage_flag = f" --stage={stage_option}" if stage_option else ""
    selected_set = set(selected_games)
    selected_names = [
        rule.get_game(gid).name if any(g.game_id == gid for g in rule.games) else gid
        for gid in selected_games
    ]
    target_text = (
        f"{selection.min_games}"
        if selection.min_games == selection.max_games
        else f"{selection.min_games}~{selection.max_games}"
    )
    progress = f"{len(selected_games)}/{target_text}"
    remaining = max(0, selection.min_games - len(selected_games))
    can_edit = not selection_locked or selection.allow_change_after_submit

    try:
        track = rule.get_track(track_id)
    except KeyError:
        track = None
    pool_games = stage.track_pools.get(track_id, {})
    eligible_games = [
        game
        for game in rule.games
        if game.game_id in pool_games
        and (
            track is None
            or track.allowed_game_ids is None
            or game.game_id in track.allowed_game_ids
        )
    ]

    plain_lines: list[str] = []
    markdown_lines: list[str] = [f"## {_md(event.name)} · {_md(stage.name)} 选报游戏"]
    if notice:
        plain_lines.append(notice)
        markdown_lines.append(_md(notice))

    plain_lines.append(
        f"阶段 {stage.stage_id} 已选游戏：{', '.join(selected_names) or '未选择'}（{progress}）"
    )
    markdown_lines.append(
        f"当前进度：**{progress}** · 已选：{', '.join(_md(n) for n in selected_names) or '未选择'}"
    )

    if remaining > 0:
        hint = f"还需再选 {remaining} 个游戏，选满后才可提交成绩并加入排行榜。"
    else:
        hint = "已选满最低要求，可以提交成绩并参与排行榜。"
    if selection_locked and not selection.allow_change_after_submit:
        hint = "本阶段选报已锁定，如需调整请联系赛事工作人员。"
    plain_lines.append(hint)
    markdown_lines.append(hint)

    if can_edit:
        available = [g for g in eligible_games if g.game_id not in selected_set]
        if available and len(selected_games) < selection.max_games:
            plain_lines.append("可继续选报：")
            markdown_lines.extend(["", "### 点击添加参赛游戏"])
            add_buttons = []
            for game in available:
                cmd = f"/tour pick {event.slug} {game.game_id}{stage_flag}"
                plain_lines.append(f"- {game.name}（{game.game_id}）— {cmd}")
                add_buttons.append(
                    markdown_command_action(
                        cmd, f"+ {game.name}", group=group, auto_send=True
                    )
                )
            markdown_lines.append(" · ".join(add_buttons))

        if selected_games:
            markdown_lines.extend(["", "### 调整已选"])
            remove_buttons = []
            for gid in selected_games:
                gname = (
                    rule.get_game(gid).name
                    if any(g.game_id == gid for g in rule.games)
                    else gid
                )
                remove_buttons.append(
                    markdown_command_action(
                        f"/tour unpick {event.slug} {gid}{stage_flag}",
                        f"移除 {gname}",
                        group=group,
                        auto_send=True,
                    )
                )
            remove_buttons.append(
                markdown_command_action(
                    f"/tour pick {event.slug} clear{stage_flag}",
                    "清空已选",
                    group=group,
                    auto_send=True,
                )
            )
            markdown_lines.append(" · ".join(remove_buttons))

    markdown_lines.extend(
        [
            "",
            "### 快捷操作",
            " · ".join(
                [
                    markdown_command_action(
                        f"/tour info {event.slug}",
                        "赛事详情",
                        group=group,
                        auto_send=True,
                    ),
                    markdown_command_action(
                        f"/tour me {event.slug}",
                        "我的进度",
                        group=group,
                        auto_send=True,
                    ),
                ]
            ),
        ]
    )
    return RenderedView("\n".join(plain_lines), "\n".join(markdown_lines))


def _describe_input_field(field: Any) -> str:
    label = getattr(field, "label", None) or field.key
    if field.field_type == "enum":
        opts = "/".join(field.options or [])
        return f"{label} `{field.key}`（可选：{opts}）"
    bounds: list[str] = []
    if field.min_value is not None:
        bounds.append(f"≥{field.min_value:g}")
    if field.max_value is not None:
        bounds.append(f"≤{field.max_value:g}")
    bound_text = f"，{' 且 '.join(bounds)}" if bounds else ""
    type_name = {
        "integer": "整数",
        "number": "数值",
        "boolean": "布尔 true/false",
    }.get(field.field_type, field.field_type)
    return f"{label} `{field.key}`（{type_name}{bound_text}）"


def render_score_guide(
    event: TournamentEvent,
    rule: RuleSpec,
    stage: Any,
    *,
    participants: list[Any] | None = None,
    participant: Any | None = None,
    entry: Any | None = None,
    game: Any | None = None,
    task: Any | None = None,
    fields: list[Any] | None = None,
    stage_option: str | None = None,
    group: bool = True,
) -> RenderedView:
    from src.qq_markdown import markdown_command_action

    stage_flag = f" --stage={stage_option}" if stage_option else ""

    if participant is None:
        rows = list(participants or [])
        plain_lines = [f"{event.name} · {stage.name} 录分引导（请选择选手）："]
        md_lines = [
            f"## {_md(event.name)} · 录分引导",
            f"阶段 `{stage.stage_id}` · 点击选手进入下一步：",
            "",
        ]
        if not rows:
            plain_lines.append("当前暂无有效参赛选手。")
            md_lines.append("当前暂无有效参赛选手。")
        for item in rows[:20]:
            cmd = f"/tour score {event.slug} {item.id}{stage_flag}"
            plain_lines.append(f"- #{item.id} {item.display_name} — {cmd}")
            md_lines.append(
                "- "
                + markdown_command_action(
                    cmd, f"#{item.id} {item.display_name}", group=group, auto_send=True
                )
            )
        if len(rows) > 20:
            note = f"仅展示前 20 位选手（共 {len(rows)} 位），也可直接输入 `/tour score {event.slug} <选手ID/昵称/@选手>`。"
            plain_lines.append(note)
            md_lines.append(note)
        return RenderedView("\n".join(plain_lines), "\n".join(md_lines))

    selected_games = list(getattr(entry, "selected_games", None) or [])
    min_games = stage.game_selection.min_games

    if game is None:
        plain_lines = [
            f"{event.name} · 录分引导 · #{participant.id} {participant.display_name}",
            f"阶段 {stage.stage_id} 已选游戏（{len(selected_games)}/{min_games}）：",
        ]
        md_lines = [
            f"## 录分引导 · #{participant.id} {_md(participant.display_name)}",
            f"{_md(event.name)} · 阶段 `{stage.stage_id}` · 已选 **{len(selected_games)}/{min_games}** 个游戏",
            "",
        ]
        if len(selected_games) < min_games:
            warn = f"该选手尚未选满 {min_games} 个游戏，普通录分需先选满。"
            plain_lines.append(warn)
            md_lines.append(f"> {warn}")
        if not selected_games:
            plain_lines.append("尚未选报任何游戏。")
            md_lines.append("尚未选报任何游戏。")
        for gid in selected_games:
            try:
                g_name = rule.get_game(gid).name
            except KeyError:
                g_name = gid
            cmd = f"/tour score {event.slug} {participant.id} {gid}{stage_flag}"
            plain_lines.append(f"- {g_name}（{gid}）— {cmd}")
            md_lines.append(
                "- "
                + markdown_command_action(
                    cmd, f"{g_name}（{gid}）", group=group, auto_send=True
                )
            )
        return RenderedView("\n".join(plain_lines), "\n".join(md_lines))

    if task is None:
        tasks = stage.track_pools.get(entry.track_id, {}).get(game.game_id, [])
        plain_lines = [
            f"{event.name} · 录分引导 · #{participant.id} {participant.display_name} / {game.name}",
            "请选择课题曲并填写成绩（支持直接按顺序填值或 key=value）：",
        ]
        md_lines = [
            f"## 录分引导 · {_md(participant.display_name)} / {_md(game.name)}",
            "点击课题曲即可在输入框预填录分命令，补上成绩值后发送：",
            "",
        ]
        if len(selected_games) < min_games:
            warn = f"提示：该选手当前仅选报 {len(selected_games)}/{min_games} 个游戏，需选满 {min_games} 个游戏后才可提交普通成绩。"
            plain_lines.append(warn)
            md_lines.append(f"> {warn}")
        field_order = " ".join(
            f"<{f.label or f.key}>" for f in game.input_fields
        )
        plain_lines.append(f"默认字段顺序：{field_order}")
        md_lines.append(f"字段顺序：`{field_order}`")
        for f in game.input_fields:
            md_lines.append(f"- {_describe_input_field(f)}")
        md_lines.append("")
        for item in tasks:
            title = _task_name(item)
            sub = f"（{item.subtitle}）" if item.subtitle else ""
            prefix = f"/tour score {event.slug} {participant.id} {game.game_id} {item.task_id}{stage_flag} "
            plain_lines.append(f"- {title}{sub} — {prefix}{field_order}")
            md_lines.append(
                "- "
                + markdown_command_action(
                    prefix, f"录入 {title}{sub}", group=group, auto_send=False
                )
            )
        return RenderedView("\n".join(plain_lines), "\n".join(md_lines))

    task_fields = list(fields or [])
    title = _task_name(task)
    field_order = " ".join(f"<{f.label or f.key}>" for f in task_fields)
    prefix = f"/tour score {event.slug} {participant.id} {game.game_id} {task.task_id}{stage_flag} "
    plain_lines = [
        f"{event.name} · 录入 {participant.display_name} / {game.name} / {title}",
        f"请补全成绩参数（按顺序或 key=value）：{prefix}{field_order}",
    ]
    md_lines = [
        f"## 录入成绩 · {_md(title)}",
        f"{_md(participant.display_name)} / {_md(game.name)}",
        "",
        "所需字段：",
    ]
    for f in task_fields:
        desc = _describe_input_field(f)
        plain_lines.append(f"- {desc}")
        md_lines.append(f"- {_md(desc)}")
    md_lines.extend(
        [
            "",
            markdown_command_action(
                prefix, f"点击预填：{prefix}...", group=group, auto_send=False
            ),
        ]
    )
    return RenderedView("\n".join(plain_lines), "\n".join(md_lines))


def render_leaderboard_actions_markdown(
    event: TournamentEvent,
    leaderboard_spec: LeaderboardSpec,
    *,
    group: bool = True,
) -> str:
    from src.qq_markdown import markdown_command_action

    quick_actions = [
        markdown_command_action(
            f"/tour rank {event.slug} {leaderboard_spec.leaderboard_id}",
            "刷新榜单",
            group=group,
            auto_send=True,
        ),
        markdown_command_action(
            f"/tour me {event.slug}",
            "我的进度",
            group=group,
            auto_send=True,
        ),
        markdown_command_action(
            f"/tour info {event.slug}",
            "赛事详情",
            group=group,
            auto_send=True,
        ),
    ]
    return " · ".join(quick_actions)


def render_leaderboard(
    event: TournamentEvent,
    leaderboard_spec: LeaderboardSpec,
    rows: Iterable[LeaderboardRow],
    *,
    rule: RuleSpec | None = None,
    group: bool = True,
) -> RenderedView:
    row_list = list(rows)
    subject = "团队" if leaderboard_spec.subject == "team" else "个人"
    game_names: dict[str, str] = (
        {game.game_id: game.name for game in rule.games} if rule is not None else {}
    )
    plain_lines = [
        f"{event.name} · {leaderboard_spec.title}",
        f"{subject}榜",
    ]
    markdown_lines = [
        f"## {_md(event.name)} · {_md(leaderboard_spec.title)}",
        f"{subject}榜",
        "",
    ]
    cutoff = leaderboard_spec.cutoff
    completed_rows = [row for row in row_list if row.is_complete]
    incomplete_rows = [row for row in row_list if not row.is_complete]

    if not row_list:
        plain_lines.append("暂无排名。")
        markdown_lines.append("暂无排名。")

    def _format_games(row: LeaderboardRow, *, escape_md: bool = False) -> str | None:
        ordered_games = list(row.selected_games) or list(row.game_points)
        if not ordered_games:
            return None
        game_parts: list[str] = []
        for gid in ordered_games:
            gname = game_names.get(gid, gid)
            if escape_md:
                gname = _md(gname)
            if gid in row.game_points:
                game_parts.append(f"{gname}{row.game_points[gid]:g}")
            else:
                game_parts.append(f"{gname} 未上传")
        return f"[{'  '.join(game_parts)}]"

    for idx, row in enumerate(completed_rows):
        team_suffix = f" · {len(row.member_ids)} 人" if row.member_ids else ""
        plain_lines.append(
            f"{row.rank}. {row.display_name} — 总分{row.total_points:g}{team_suffix}"
        )
        markdown_lines.append(
            f"{row.rank}. **{_md(row.display_name)}** — 总分 **{row.total_points:g}**{team_suffix}"
        )
        breakdown = _format_games(row)
        if breakdown:
            plain_lines.append(breakdown)
            markdown_lines.append(_format_games(row, escape_md=True) or breakdown)

        is_last = idx == len(completed_rows) - 1
        if cutoff is not None and row.rank == cutoff.rank and not is_last:
            plain_lines.extend(["", f"--- {cutoff.label} ---", ""])
            markdown_lines.extend(["", f"--- **{_md(cutoff.label)}** ---", ""])
        elif not is_last:
            plain_lines.append("")
            markdown_lines.append("")

    if cutoff is not None:
        if len(completed_rows) >= cutoff.rank:
            cutoff_score = completed_rows[cutoff.rank - 1].total_points
            cutoff_text = (
                f"{cutoff.label}：前{cutoff.rank}名（目前第{cutoff.rank}名{cutoff_score:g}分）"
            )
        elif completed_rows:
            last_row = completed_rows[-1]
            cutoff_text = (
                f"{cutoff.label}：前{cutoff.rank}名"
                f"（目前不足{cutoff.rank}人，当前第{last_row.rank}名{last_row.total_points:g}分）"
            )
        else:
            cutoff_text = f"{cutoff.label}：前{cutoff.rank}名（暂无完赛成绩）"
        plain_lines.extend(["", cutoff_text])
        markdown_lines.extend(["", f"**{_md(cutoff_text)}**"])

    if incomplete_rows:
        plain_lines.extend(["", "【未完赛 · 暂不计入晋级】"])
        markdown_lines.extend(["", "### 未完赛（暂不计入晋级）"])
        for idx, row in enumerate(incomplete_rows):
            team_suffix = f" · {len(row.member_ids)} 人" if row.member_ids else ""
            plain_lines.append(
                f"— {row.display_name} — 总分{row.total_points:g}{team_suffix}"
            )
            markdown_lines.append(
                f"- **{_md(row.display_name)}** — 总分 **{row.total_points:g}**{team_suffix}（未完赛）"
            )
            breakdown = _format_games(row)
            if breakdown:
                plain_lines.append(breakdown)
                markdown_lines.append(_format_games(row, escape_md=True) or breakdown)
            if idx < len(incomplete_rows) - 1:
                plain_lines.append("")
                markdown_lines.append("")

    markdown_lines.extend(
        [
            "",
            "### 快捷操作",
            render_leaderboard_actions_markdown(event, leaderboard_spec, group=group),
        ]
    )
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
        f"{_md(event.name)} · {_md(participant_name)} / {_md(game_name)} / {_md(task_name)}",
        f"- 换算底分：{_md(components)}",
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
        f"## {_md(event.name)} · {mode}",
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
            + (f" · 错误：{_md(game.error)}" if game.error else "")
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
                + (f"（{_md(decision.reason)}）" if decision.reason else "")
            )
    if not summary.games:
        plain_lines.append("没有可同步的游戏策略。")
        markdown_lines.append("没有可同步的游戏策略。")
    return RenderedView("\n".join(plain_lines), "\n".join(markdown_lines))
