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
    row_list: list[LeaderboardRow],
) -> str | None:
    cutoff = leaderboard_spec.cutoff
    if cutoff is None:
        return None
    if len(row_list) >= cutoff.rank:
        cutoff_score = row_list[cutoff.rank - 1].total_points
        return f"{cutoff.label}：前{cutoff.rank}名（目前第{cutoff.rank}名{cutoff_score:g}分）"
    if row_list:
        last_row = row_list[-1]
        return (
            f"{cutoff.label}：前{cutoff.rank}名"
            f"（目前不足{cutoff.rank}人，当前第{last_row.rank}名{last_row.total_points:g}分）"
        )
    return f"{cutoff.label}：前{cutoff.rank}名（暂无成绩）"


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
    game_names = {game.game_id: game.name for game in rule.games}
    cutoff = leaderboard_spec.cutoff

    track_label = ""
    if leaderboard_spec.track_id:
        try:
            track_label = rule.get_track(leaderboard_spec.track_id).name
        except KeyError:
            track_label = leaderboard_spec.track_id

    rendered_rows: list[dict[str, Any]] = []
    for idx, row in enumerate(row_list):
        ordered_games = list(row.selected_games) or list(row.game_points)
        game_items = []
        for gid in ordered_games:
            gname = game_names.get(gid, gid)
            if gid in row.game_points:
                game_items.append(
                    {"name": gname, "score": f"{row.game_points[gid]:g}", "uploaded": True}
                )
            else:
                game_items.append(
                    {"name": gname, "score": "未上传", "uploaded": False}
                )
        is_last = idx == len(row_list) - 1
        rendered_rows.append(
            {
                "rank": row.rank,
                "display_name": row.display_name,
                "total_points": f"{row.total_points:g}",
                "member_count": len(row.member_ids) if row.member_ids else 0,
                "above_cutoff": bool(row.above_cutoff),
                "games": game_items,
                "show_cutoff_after": (
                    cutoff is not None and row.rank == cutoff.rank and not is_last
                ),
            }
        )

    return {
        "event_name": str(getattr(event, "name", "")),
        "board_title": leaderboard_spec.title,
        "subject_label": "团队榜" if leaderboard_spec.subject == "team" else "个人榜",
        "track_label": track_label,
        "total_participants": len(row_list),
        "generated_at": _now_label(getattr(event, "timezone", None)),
        "rows": rendered_rows,
        "cutoff_label": cutoff.label if cutoff is not None else "",
        "cutoff_rank": cutoff.rank if cutoff is not None else 0,
        "cutoff_summary": _format_cutoff_summary(leaderboard_spec, row_list),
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
                "base_url": _TEMPLATE_DIR.resolve().as_uri(),
            },
        )
    except Exception as exc:
        logger.warning(f"tournament: 榜单图片渲染失败，已回退文本/Markdown: {exc}")
        return None
