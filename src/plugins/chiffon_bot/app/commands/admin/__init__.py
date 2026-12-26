"""Global admin commands for chiffon_bot."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from nonebot.adapters import Bot, Event, Message
from nonebot.adapters.qq import C2CMessageCreateEvent, GroupMessageCreateEvent
from nonebot.params import CommandArg

from src.command_syntax import bare_command_matcher
from src.plugin_adapters.context import BOT_ADMIN
from src.plugin_routing import register_feature
from src.plugins.platform_adapter import send_rendered
from src.qq_markdown import HelpItem, render_help_markdown

from ....integrations.lxns.client import lxns_client
from ....infra.html_render import _clear_background_cache
from ....shared.game.registry import iter_domain_adapters
from ....shared.search.embedding_cache import embedding_status
from ....shared.search.search_audit import (
    alias_candidate_from_row,
    get_search_history_row,
    import_alias_candidates,
    list_alias_candidates,
)


def _search_help(*, official: bool = False) -> str:
    if official:
        return (
            "官方私聊只开放只读搜索诊断。\n"
            "/admin.search pending [数量]\n"
            "/admin.search show <编号>\n"
            "/admin.search embedding status"
        )
    return (
        "搜索审核命令：\n"
        "/admin.search pending [数量]\n"
        "/admin.search show <编号>\n"
        "/admin.search submit <旧搜索记录编号>（转为新版待审请求）\n"
        "新版审核：/admin.alias pending；/admin.alias show <请求ID>\n"
        "/admin.search export accepted [数量]\n"
        "/admin.search import <JSONL路径>\n"
        "/admin.search embedding status\n"
        "/admin.search embedding rebuild <game>"
    )


def _search_help_markdown(*, official: bool = False, group: bool = False) -> str:
    if official:
        return render_help_markdown(
            "搜索诊断命令（只读）",
            [
                HelpItem("/admin.search pending", "查看待审核搜索候选", auto_send=True),
                HelpItem("/admin.search show ", "查看搜索记录详情", label="/admin.search show <编号>"),
                HelpItem("/admin.search embedding status", "查看 Embedding 缓存状态", auto_send=True),
            ],
            group=group,
            intro="官方私聊只开放只读搜索诊断。",
        )
    return render_help_markdown(
        "搜索审核与诊断命令",
        [
            HelpItem("/admin.search pending", "查看待审核搜索候选", auto_send=True),
            HelpItem("/admin.search show ", "查看搜索记录详情", label="/admin.search show <编号>"),
            HelpItem("/admin.search submit ", "将旧搜索记录转为新版待审请求", label="/admin.search submit <编号>"),
            HelpItem("/admin.alias pending", "查看新版别名待审队列", auto_send=True),
            HelpItem("/admin.alias show ", "查看别名请求详情", label="/admin.alias show <请求ID>"),
            HelpItem("/admin.search export accepted", "导出已通过搜索候选", auto_send=True),
            HelpItem("/admin.search import ", "导入 JSONL 候选文件", label="/admin.search import <JSONL路径>"),
            HelpItem("/admin.search embedding status", "查看 Embedding 缓存状态", auto_send=True),
            HelpItem("/admin.search embedding rebuild ", "重建指定游戏 Embedding 缓存", label="/admin.search embedding rebuild <game>"),
        ],
        group=group,
    )


def _parse_limit(value: str | None, default: int = 10) -> int:
    if not value:
        return default
    try:
        return max(1, min(int(value), 50))
    except ValueError:
        return default


def _format_candidate(candidate: dict, index: int | None = None) -> str:
    prefix = f"{index}. " if index is not None else ""
    evidence = candidate.get("evidence") or {}
    score = evidence.get("top_score")
    if score is None:
        score = evidence.get("musicbrainz_score")
    match_type = evidence.get("top_match_type") or candidate.get("source")
    return (
        f"{prefix}#{candidate.get('line')} {candidate.get('game')} "
        f"{candidate.get('alias')!r} -> [{candidate.get('song_id')}] "
        f"{candidate.get('title')} "
        f"score={score} "
        f"type={match_type} "
        f"status={candidate.get('status')}"
    )


def _format_history_row(row: dict, *, local_details: bool = True) -> str:
    candidate = alias_candidate_from_row(row)
    lines = [
        f"#{row.get('_line')} {row.get('game')}",
        f"top=[{row.get('top_song_id')}] score={row.get('top_score')} type={row.get('top_match_type')}",
    ]
    if local_details:
        lines[0] += f" query={row.get('query')!r}"
        lines.append(f"trace={row.get('trace_id')}")
    if candidate:
        lines.append(_format_candidate(candidate))
    results = row.get("results") or []
    if results:
        lines.append("结果：")
        lines.extend(
            f"{item.get('rank')}. [{item.get('song_id')}] {item.get('title')} "
            f"score={item.get('score')} type={item.get('match_type')}"
            for item in results[:5]
        )
    return "\n".join(lines)


def _format_embedding_status(*, local_details: bool = True) -> str:
    status = embedding_status()
    songs = status["songs"] or {}
    song_text = "，".join(f"{game}: {count}" for game, count in songs.items()) or "无"
    models = "，".join(status["models"]) or "无"
    lines = ["Embedding 缓存状态："]
    if local_details:
        lines.append(f"path={status['path']}")
    lines.extend((f"exists={status['exists']}", f"songs={song_text}", f"models={models}"))
    return "\n".join(lines)


def register_admin_commands(admin_group) -> None:
    """Register cross-domain admin commands."""

    help_cmd = admin_group.command("help", force_whitespace=True, permission=BOT_ADMIN)
    bare_cmd = bare_command_matcher("admin", permission=BOT_ADMIN)
    register_feature(help_cmd, "management", stateless=True)
    register_feature(bare_cmd, "management", stateless=True)

    async def _send_admin_help(bot: Bot, event: Event):
        plain = (
            "[admin] 管理员帮助\n"
            "刷新曲库：/admin.update | /admin.update status\n"
            "清理图片缓存：/admin.clean\n"
            "搜索诊断：/admin.search pending | /admin.search embedding status\n"
            "别名审核：/admin.alias pending | /admin.alias sync <游戏>\n"
        )
        markdown = render_help_markdown(
            "管理员命令帮助",
            [
                HelpItem("/admin.update", "后台刷新音游曲库", auto_send=True),
                HelpItem("/admin.update status", "查看曲库同步状态", auto_send=True),
                HelpItem("/admin.clean", "清理图片与模板缓存", auto_send=True),
                HelpItem("/admin.search pending", "查看待审核搜索候选", auto_send=True),
                HelpItem("/admin.search embedding status", "查看 Embedding 缓存状态", auto_send=True),
                HelpItem("/admin.alias pending", "查看待审别名队列", auto_send=True),
                HelpItem("/admin.alias sync ", "同步指定音游曲库", label="/admin.alias sync <游戏>"),
            ],
            group=isinstance(event, GroupMessageCreateEvent),
        )
        await send_rendered(bot, event, plain_text=plain, markdown=markdown)

    @help_cmd.handle()
    async def _help(bot: Bot, event: Event):
        await _send_admin_help(bot, event)
        await help_cmd.finish()

    @bare_cmd.handle()
    async def _bare_help(bot: Bot, event: Event):
        await _send_admin_help(bot, event)
        await bare_cmd.finish()

    update_cmd = admin_group.command("update", force_whitespace=True, permission=BOT_ADMIN)
    register_feature(update_cmd, "management", stateless=True)

    @update_cmd.handle()
    async def _update(event: Event, args: Message = CommandArg()):
        catalog = lxns_client.catalog
        action = args.extract_plain_text().strip().lower()
        if action == "status":
            await update_cmd.finish(catalog.refresh_status())
        if action:
            await update_cmd.finish("用法：/admin.update 或 /admin.update status")
        if isinstance(event, C2CMessageCreateEvent):
            message = "已受理曲库刷新。" if catalog.start_background_refresh() else "曲库同步进行中。"
            await update_cmd.finish(message + " 可用 /admin.update status 查询结果。")

        try:
            _is_updated, message = await catalog.refresh_song_data(manual=True)
            await update_cmd.send(message)
            message = await catalog.wait_for_refresh() or "后台同步任务未找到"
        except Exception as e:
            message = f"更新失败: {e}"
        await update_cmd.finish(message)

    clean_cmd = admin_group.command("clean", force_whitespace=True, permission=BOT_ADMIN)
    register_feature(clean_cmd, "management", stateless=True)

    @clean_cmd.handle()
    async def _clean():
        adapters = iter_domain_adapters()
        for adapter in adapters:
            adapter.clear_image_cache()
            _clear_background_cache(Path.cwd() / 'data/chiffon_bot/template' / adapter.game_code)

        names = "、".join(adapter.display_name for adapter in adapters) or "无"
        await clean_cmd.finish(f"已清除以下 domain 的图片缓存：{names}")

    search_cmd = admin_group.command("search", force_whitespace=True, permission=BOT_ADMIN)
    register_feature(search_cmd, "management", stateless=True)

    @search_cmd.handle()
    async def _search(bot: Bot, event: Event, args: Message = CommandArg()):
        official = isinstance(event, C2CMessageCreateEvent)
        official_any = isinstance(event, (C2CMessageCreateEvent, GroupMessageCreateEvent))
        group = isinstance(event, GroupMessageCreateEvent)

        async def _finish_search_help(*, readonly: bool):
            plain = _search_help(official=readonly)
            if official_any:
                await send_rendered(
                    bot,
                    event,
                    plain_text=plain,
                    markdown=_search_help_markdown(official=readonly, group=group),
                )
                await search_cmd.finish()
            await search_cmd.finish(plain)

        text = args.extract_plain_text().strip()
        parts = text.split()
        if not parts:
            await _finish_search_help(readonly=official)

        action = parts[0].lower()
        if official and not (
            action in {"pending", "show"}
            or (action == "embedding" and [part.lower() for part in parts[1:]] in ([], ["status"]))
        ):
            await _finish_search_help(readonly=True)
        try:
            if action == "pending":
                limit = _parse_limit(parts[1] if len(parts) > 1 else None)
                candidates = await asyncio.to_thread(list_alias_candidates, status="pending", limit=limit)
                if not candidates:
                    await search_cmd.finish("暂无待审核搜索候选。")
                lines = ["待审核搜索候选："]
                lines.extend(_format_candidate(candidate, idx) for idx, candidate in enumerate(candidates, start=1))
                await search_cmd.finish("\n".join(lines))

            if action == "show" and len(parts) >= 2:
                row = await asyncio.to_thread(get_search_history_row, int(parts[1]))
                if row is None:
                    await search_cmd.finish(f"未找到搜索记录 #{parts[1]}")
                await search_cmd.finish(_format_history_row(row, local_details=not official))

            if action in {"accept", "reject"} and len(parts) >= 2:
                await search_cmd.finish("旧 JSONL 审核入口已停用。使用 /admin.search submit <旧编号> 转为新版请求，再由另一位审核员 /admin.alias 审核。")

            if action == "submit" and len(parts) == 2:
                from ..alias import _submit
                from arcade_helper.aliases.models import AliasError
                row = get_search_history_row(int(parts[1]))
                candidate = alias_candidate_from_row(row) if row else None
                if candidate is None:
                    await search_cmd.finish("未找到该搜索候选")
                try:
                    game = str(candidate['game']).lower()
                    if game not in {"maimai", "chunithm"}:
                        raise ValueError("通用游戏旧枚举 ID 不能直接绑定；请 /arcade.alias add 按当前歌曲 ID 重新提交")
                    song_id = int(candidate['song_id'])
                    song = await lxns_client.catalog.get_song_by_id(game, song_id)
                    if song is None or song.title != candidate['title']:
                        raise ValueError("旧候选 ID/标题与当前曲库不一致，请按明确的当前歌曲 ID 重新提交")
                    internal_id = await lxns_client.catalog.internal_song_id(game, song_id)
                    actor = await lxns_client.alias_actor(bot, event)
                    result = await _submit(bot, event, actor, "ADD_ALIAS", {
                        "game_song_id": internal_id, "text": candidate['alias'], "scope": "game_song", "origin_game": game,
                    }, reason=f"旧搜索候选记录 #{parts[1]}")
                except (ValueError, AliasError) as exc:
                    result = f"提交失败：{exc}"
                await search_cmd.finish(result)

            if action == "export":
                status = parts[1].lower() if len(parts) > 1 else "accepted"
                if status not in {"pending", "accepted", "rejected", "all"}:
                    await search_cmd.finish("export 状态只能是 pending / accepted / rejected / all")
                limit = _parse_limit(parts[2] if len(parts) > 2 else None, default=20)
                candidates = list_alias_candidates(status=status, limit=limit)
                if not candidates:
                    await search_cmd.finish(f"暂无 {status} 搜索候选。")
                payload = [
                    {
                        key: value
                        for key, value in candidate.items()
                        if key != "line"
                    }
                    for candidate in candidates
                ]
                text = "\n".join(json.dumps(item, ensure_ascii=False, sort_keys=True) for item in payload)
                await search_cmd.finish(text)

            if action == "import":
                source = text.partition(" ")[2].strip().strip('"')
                if not source:
                    await search_cmd.finish("请输入 JSONL 路径，例如：/admin.search import docs/ai/mb-candidates.jsonl")
                source_path = Path(source)
                if not source_path.exists():
                    await search_cmd.finish(f"JSONL 文件不存在：{source_path}")
                count = import_alias_candidates(source_path)
                await search_cmd.finish(f"已导入 {count} 条 pending 搜索候选。")

            if action == "embedding":
                sub_action = parts[1].lower() if len(parts) > 1 else "status"
                if sub_action == "status":
                    await search_cmd.finish(await asyncio.to_thread(_format_embedding_status, local_details=not official))
                if sub_action == "rebuild" and len(parts) >= 3:
                    try:
                        result = await lxns_client.catalog.rebuild_search_embeddings(parts[2])
                    except Exception as exc:
                        await search_cmd.finish(f"embedding rebuild 失败：{exc}")
                    await search_cmd.finish(
                        f"已重建 {result['game']} embedding 缓存："
                        f"{result['songs']} 首，model={result['model']}，path={result['path']}"
                    )
                await search_cmd.finish("用法：/admin.search embedding status 或 /admin.search embedding rebuild <game>")
        except ValueError as exc:
            await search_cmd.finish(str(exc))

        await _finish_search_help(readonly=official)
