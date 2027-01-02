"""Playwright HTML-to-image rendering for tournament leaderboards."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from nonebot import logger

from ..domain import LeaderboardRow, LeaderboardSpec, RuleSpec

template_to_pic: Any = None

_TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "templates"
_FONT_DIR = (
    Path(__file__).resolve().parents[2]
    / "chiffon_bot/shared/render_templates/fonts"
)


def _font_uri(filename: str) -> str:
    path = _FONT_DIR / filename
    return path.resolve().as_uri() if path.is_file() else ""


def _format_cutoff_summary(
    leaderboard_spec: LeaderboardSpec,
    completed_rows: list[LeaderboardRow],
) -> str | None:
    cutoff = leaderboard_spec.cutoff
    if cutoff is None:
        return None
    if len(completed_rows) >= cutoff.rank:
        cutoff_score = completed_rows[cutoff.rank - 1].total_points
        return f"{cutoff.label}：前{cutoff.rank}名（目前第{cutoff.rank}名{cutoff_score:g}分）"
    if completed_rows:
        last_row = completed_rows[-1]
        return (
            f"{cutoff.label}：前{cutoff.rank}名"
            f"（目前不足{cutoff.rank}人，当前第{last_row.rank}名{last_row.total_points:g}分）"
        )
    return f"{cutoff.label}：前{cutoff.rank}名（暂无完赛成绩）"


_COMPLETION_LABELS = {
    "all_selected_games": "需所选游戏全部传分方可晋级",
    "all_tasks": "需所选全部课题曲传完方可晋级",
}


def _now_label(timezone_name: str | None) -> str:
    try:
        tz = ZoneInfo(timezone_name or "Asia/Shanghai")
    except Exception:
        tz = ZoneInfo("Asia/Shanghai")
    return datetime.now(tz).strftime("%Y-%m-%d %H:%M")


def build_leaderboard_template_context(
    event: Any,
    rule: RuleSpec,
    leaderboard_spec: LeaderboardSpec,
    rows: Iterable[LeaderboardRow],
) -> dict[str, Any]:
    row_list = list(rows)
    completed_source = [row for row in row_list if row.is_complete]
    game_names = {game.game_id: game.name for game in rule.games}
    cutoff = leaderboard_spec.cutoff

    track_label = ""
    if leaderboard_spec.track_id:
        try:
            track_label = rule.get_track(leaderboard_spec.track_id).name
        except KeyError:
            track_label = leaderboard_spec.track_id

    cutoff_score: float | None = (
        completed_source[cutoff.rank - 1].total_points
        if cutoff is not None and len(completed_source) >= cutoff.rank
        else None
    )

    rendered_rows: list[dict[str, Any]] = []
    qualified_rows: list[dict[str, Any]] = []
    chasing_rows: list[dict[str, Any]] = []
    incomplete_rows: list[dict[str, Any]] = []
    completed_count = len(completed_source)
    completed_seen = 0

    for row in row_list:
        ordered_games = list(row.selected_games) or list(row.game_points)
        game_items = []
        uploaded_count = 0
        for gid in ordered_games:
            gname = game_names.get(gid, gid)
            if gid in row.game_points:
                uploaded_count += 1
                game_items.append(
                    {"name": gname, "score": f"{row.game_points[gid]:g}", "uploaded": True}
                )
            else:
                game_items.append(
                    {"name": gname, "score": "未上传", "uploaded": False}
                )

        if row.is_complete:
            completed_seen += 1
            is_last_completed = completed_seen == completed_count
            cutoff_gap: str | None = None
            if cutoff is not None and cutoff_score is not None and row.rank > cutoff.rank:
                diff = row.total_points - cutoff_score
                cutoff_gap = "同分" if abs(diff) < 1e-9 else f"{diff:+g}"
            show_cutoff_after = (
                cutoff is not None and row.rank == cutoff.rank and not is_last_completed
            )
        else:
            cutoff_gap = None
            show_cutoff_after = False

        item = {
            "rank": row.rank,
            "display_name": row.display_name,
            "total_points": f"{row.total_points:g}",
            "member_count": len(row.member_ids) if row.member_ids else 0,
            "above_cutoff": bool(row.above_cutoff),
            "is_complete": bool(row.is_complete),
            "games": game_items,
            "uploaded_count": uploaded_count,
            "selected_count": len(ordered_games),
            "cutoff_gap": cutoff_gap,
            "show_cutoff_after": show_cutoff_after,
        }
        rendered_rows.append(item)
        if not row.is_complete:
            incomplete_rows.append(item)
        elif cutoff is not None and row.rank > cutoff.rank:
            chasing_rows.append(item)
        else:
            qualified_rows.append(item)

    return {
        "event_name": str(getattr(event, "name", "")),
        "event_slug": str(getattr(event, "slug", "")),
        "board_title": leaderboard_spec.title,
        "subject_label": "团队榜" if leaderboard_spec.subject == "team" else "个人榜",
        "track_label": track_label,
        "completion_label": _COMPLETION_LABELS.get(
            leaderboard_spec.completion_requirement, ""
        ),
        "total_participants": len(row_list),
        "completed_participants": completed_count,
        "generated_at": _now_label(getattr(event, "timezone", None)),
        "rows": rendered_rows,
        "qualified_rows": qualified_rows,
        "chasing_rows": chasing_rows,
        "incomplete_rows": incomplete_rows,
        "cutoff_label": cutoff.label if cutoff is not None else "",
        "cutoff_rank": cutoff.rank if cutoff is not None else 0,
        "cutoff_score": f"{cutoff_score:g}" if cutoff_score is not None else None,
        "cutoff_summary": _format_cutoff_summary(leaderboard_spec, completed_source),
        "font_inter_uri": _font_uri("Inter-VariableFont_opsz,wght.ttf"),
        "font_cjk_uri": _font_uri("SourceHanSansCN-VF.ttf"),
        "font_jp_uri": _font_uri("NotoSansJP-VariableFont_wght.ttf"),
    }


async def render_leaderboard_image(
    event: Any,
    rule: RuleSpec,
    leaderboard_spec: LeaderboardSpec,
    rows: Iterable[LeaderboardRow],
) -> bytes | None:
    """Render the tournament leaderboard card to PNG bytes via Playwright.

    Returns ``None`` on rendering failures so callers can fall back to text/Markdown.
    """
    context = build_leaderboard_template_context(event, rule, leaderboard_spec, rows)
    renderer = template_to_pic
    if renderer is None:
        from src.plugins.chiffon_bot.infra.html_render import (
            template_to_pic as _default_template_to_pic,
        )

        renderer = _default_template_to_pic
    try:
        return await renderer(
            template_path=str(_TEMPLATE_DIR),
            template_name="leaderboard.html",
            templates=context,
            type="png",
            device_scale_factor=2,
            full_page=True,
            screenshot_timeout=15_000,
            pages={
                "viewport": {"width": 760, "height": 400},
                "base_url": _FONT_DIR.resolve().as_uri(),
            },
        )
    except Exception as exc:
        logger.warning(f"tournament: 榜单图片渲染失败，已回退文本/Markdown: {exc}")
        return None
