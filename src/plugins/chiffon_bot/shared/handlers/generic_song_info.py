"""通用歌曲信息查询 Handler — 基于 DomainAdapter 消除 maimai/chunithm 重复代码。"""

from __future__ import annotations

import traceback
from base64 import b64encode
from io import BytesIO

from PIL import Image

from nonebot import logger

from ..bot_response import BotResponse
from ..game.adapter import DomainAdapter
from ..search.catalog_search import search_song_with_audit
from ..search.result_message import build_fuzzy_list_message, build_match_hint_text
from .song_text import format_song_text_detail, load_song_jacket_bytes


def _jacket_image_uri(jacket: bytes | None) -> str:
    if not jacket:
        return ""
    try:
        with Image.open(BytesIO(jacket)) as image:
            mime = Image.MIME[image.format]
    except (OSError, KeyError, ValueError):
        logger.warning("中二曲卡封面格式无法识别，将显示无封面曲卡。")
        return ""
    return f"data:{mime};base64,{b64encode(jacket).decode('ascii')}"


async def generic_song_info(
    song_query: str | int,
    user_id: str,
    message_id: int | str | None,
    adapter: DomainAdapter,
    *,
    song_command: str | None = None,
) -> BotResponse:
    """通用歌曲信息查询：搜索 → 拉取收藏 → 渲染 → 返回消息。"""
    gc = adapter.game_code
    logger.debug(f"[{gc}] 查询乐曲: query={song_query!r}")

    results = await search_song_with_audit(song_query, game_code=gc)

    not_found = f"未找到该 {adapter.display_name} 乐曲"
    selection = (adapter.command_prefix, song_command) if song_command else None
    early_exit = build_fuzzy_list_message(results, message_id, not_found_text=not_found, song_command=selection)
    if early_exit:
        return early_exit

    perfect = [r for r in results if r.match_type.value.startswith("exact_")]
    fuzzy = [r for r in results if not r.match_type.value.startswith("exact_")]

    result = perfect[0] if perfect else results[0]
    song_id = result.song_id
    song_data = result.song_data

    logger.info(f"[{gc}] 命中乐曲: [{song_id}] {result.title}")

    hint = build_match_hint_text(perfect, fuzzy)
    catalog_only = getattr(song_data, "catalog_only", False)
    jacket = None
    if catalog_only:
        sites = []
        name = song_data.image_name
        if name and not name.startswith(("http://", "https://", "jacket/")):
            from ...integrations.lxns.client import lxns_client
            try:
                sites = await lxns_client.data.catalog.arcade_songs.sites()
            except Exception as error:
                logger.debug(f"[{gc}] 获取上游封面地址失败: {error}")
        jacket = await load_song_jacket_bytes(gc, result, arcade_sites=sites)
        if gc != "chunithm":
            return BotResponse(text="\n".join(format_song_text_detail(gc, result)), image=jacket,
                               reply_to=message_id, suffix=hint)
        song_data = song_data.model_copy(update={"image_name": _jacket_image_uri(jacket)})
    else:
        collections = await adapter.fetch_collections(song_id)
        if collections:
            song_data.collections = collections  # type: ignore[attr-defined]

    try:
        img = await adapter.render_song_image(song_data)
        return BotResponse(image=img, reply_to=message_id, suffix=hint)
    except Exception as e:
        traceback.print_exc()
        logger.error(f"[{gc}] 渲染乐曲信息图片失败: {e}")
        image = jacket if catalog_only else await load_song_jacket_bytes(gc, result)
        text = "图片渲染失败，已改用文本结果。\n\n" + "\n".join(format_song_text_detail(gc, result))
        return BotResponse(text=text, image=image, reply_to=message_id, suffix=hint)
