"""搜索结果消息构建工具。

提供两个辅助函数，供 maimai 和 chunithm 的 song_info handler 共用，
消除两处几乎相同的"找不到/多模糊结果列表/命中后提示"逻辑。
"""

from __future__ import annotations

from arcade_helper.search import SongQueryResult

from ..bot_response import BotResponse, CommandChoice, CommandChoices


def _song_key(result: SongQueryResult) -> str:
    namespace = "catalog" if getattr(result.song_data, "catalog_only", False) else "id"
    return f"{namespace}:{result.song_id}"


def _song_label(result: SongQueryResult, show_artist: bool = True) -> str:
    artist = result.song_data.artist.strip() if result.song_data.artist else ""
    return f"{result.title}  {artist}" if show_artist and artist else result.title


def _result_label(r: SongQueryResult, *, show_artist: bool = True) -> str:
    return f"[{_song_key(r).removeprefix('id:')}] {_song_label(r, show_artist)}"


def build_fuzzy_list_message(
    results: list[SongQueryResult],
    message_id: int | str | None,
    not_found_text: str = "未找到该乐曲",
    *,
    song_command: tuple[str, str] | None = None,
) -> BotResponse | None:
    """根据查询结果决定是否提前返回消息。

    - 结果为空 → 返回"未找到"消息。
    - 多个完全匹配或多个模糊结果 → 返回候选列表（附曲师）。
    - 其他情况（可继续渲染）→ 返回 None。
    """
    if not results:
        return BotResponse(text=not_found_text, reply_to=message_id)

    perfect = [r for r in results if r.match_type.value.startswith("exact_")]

    if len(perfect) > 1 or (len(perfect) == 0 and len(results) > 1):
        lines = ["找到多个结果，请使用明确的歌曲 ID 查询：\n"]
        choices = []
        for result in results[:5]:
            key = _song_key(result)
            song_id = key.removeprefix("id:")
            label = _song_label(result)
            score = f"({result.match_score:.0f}%)"
            lines.append(f"[{song_id}] {label} {score}")
            if song_command:
                choices.append(CommandChoice(key, result.title, label, f"[{song_id}] {score}"))
        footer = f"...还有 {len(results) - 5} 个结果" if len(results) > 5 else ""
        if footer:
            lines.append(footer)
        return BotResponse(text="\n".join(lines), reply_to=message_id,
                           choices=CommandChoices(*song_command, tuple(choices), footer) if song_command else None)

    return None


def build_match_hint_text(
    perfect: list[SongQueryResult],
    fuzzy: list[SongQueryResult],
) -> str | None:
    """构建渲染图之后追加的提示文本。

    - 多个完全匹配：列出其余项（附曲师，便于同标题多曲区分）。
    - 唯一完全匹配但存在模糊结果：简短提示其他近似结果。
    - 其他情况：返回 None。
    """
    if len(perfect) > 1:
        lines = [f"找到 {len(perfect)} 个完全匹配，已显示权重最高的结果，其他匹配："]
        for r in perfect[1:]:
            lines.append(_result_label(r))
        return "\n".join(lines)

    if len(perfect) == 1 and fuzzy:
        other = "、".join(_result_label(r, show_artist=False) for r in fuzzy[:3])
        return f"其他近似结果：{other}"

    return None
