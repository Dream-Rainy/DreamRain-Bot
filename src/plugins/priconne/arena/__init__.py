import asyncio
import re

import httpx
from PIL import Image, ImageDraw
from nonebot import get_driver, logger, on_message
from nonebot.adapters import Bot, Event
from nonebot.rule import Rule

from src.command_syntax import command_start
from src.plugin_routing import register_feature
from src.plugins.platform_adapter.context import get_platform, get_reply_message, is_group_event
from src.plugins.platform_adapter.identity import dispatch_subjects
from src.plugins.platform_adapter.legacy import command_text
from src.plugins.platform_adapter.sender import send_to_event
from src.qq_official import is_qq_command_event

from .. import chara
from ..compat import Message, MessageSegment, Service, priv
from ..compat.util import get_font, pic2b64
from .qq_context_requests import SCREENSHOT_TIMEOUT, has_requests, pop_request, remember_request

sv_help = """
bjjc + 五人防守阵容，查本群已录入的 B 服进攻胜利战报。
可以同发或引用防守截图，也可以先发 bjjc 再补图。
主动挑战的对战履历详情可和「记一下」同发，也可引用战报后发「记一下」。
防守战报用「记一下 右攻」。
竞技场预热状态：查看头像字典预热状态。
竞技场预热头像：管理员手动触发头像预热与重建字典。
""".strip()

sv = Service("pcr-arena", help_=sv_help)
_icon_warmup_started = False
_QUERY_ALIASES = ("怎么拆", "怎么解", "怎么打", "如何拆", "如何解", "如何打", "jjc查询")
_QUERY_PREFIXES = ("bjjc", *_QUERY_ALIASES, *("b" + word for word in _QUERY_ALIASES),
                   *("B" + word for word in _QUERY_ALIASES))
_HOMEWORK_COMMAND = re.compile(r"记一下(?:\s+(左攻|右攻))?")
_IMAGE_ERRORS = (httpx.HTTPError, OSError, ValueError, Image.DecompressionBombError)


def _image_url(message):
    for segment in message or ():
        if segment.type == "image" and (url := segment.data.get("url")):
            return url.replace("&amp;", "&").split(",file_size=", 1)[0]
    return None


def _attached_or_quoted_image(event: Event):
    return _image_url(event.get_message()) or _image_url(get_reply_message(event))


async def _request_key(bot: Bot, event: Event):
    subjects = await dispatch_subjects(bot, event)
    return bot.adapter.get_name(), bot.self_id, subjects.group, subjects.user


async def _render_homework(winners: list[tuple[int, ...]]) -> Image.Image:
    icon_size, gap = 64, 5
    picture = Image.new("RGBA", (5 * icon_size + 100, len(winners) * (icon_size + gap) - gap), "white")
    draw = ImageDraw.Draw(picture)
    font = get_font(16)
    for row, team in enumerate(winners):
        y = row * (icon_size + gap)
        for col, unit in enumerate(team):
            icon = await chara.fromid(unit).render_icon(icon_size)
            picture.paste(icon, (col * icon_size, y), icon)
        draw.text((5 * icon_size + 10, y + 22), "本群录入", fill="black", font=font)
    return picture


async def _send_homework(bot: Bot, event: Event, defenses):
    from .arena import find_homework

    room = (await dispatch_subjects(bot, event)).group
    message = Message()
    for defense in dict.fromkeys(tuple(sorted(team)) for team in defenses):
        if message:
            message += MessageSegment.text("\n")
        names = " ".join(chara.fromid(unit).name for unit in defense)
        message += MessageSegment.text(f"防守方【{names}】\n")
        winners = await find_homework(room, defense)
        if not winners:
            message += MessageSegment.text("本群暂无匹配的进攻胜利战报。")
            continue
        message += MessageSegment.text("本群录入 · 进攻胜利\n")
        message += MessageSegment.image(pic2b64(await _render_homework(winners)))
    await send_to_event(bot, event, message)


async def _query_image(bot: Bot, event: Event, url: str):
    from .screenshot import download_battle_image, recognize_defenses

    try:
        content = await download_battle_image(url)
        defenses = await asyncio.to_thread(recognize_defenses, content)
    except _IMAGE_ERRORS:
        await send_to_event(bot, event, "图片下载或解析失败，请重试。")
        return
    if not defenses:
        await send_to_event(bot, event, "未识别到完整的五人防守阵容，请发清晰截图。")
        return
    await _send_homework(bot, event, defenses)


async def _is_homework_lookup(bot: Bot, event: Event) -> bool:
    if not is_group_event(event) or not command_text(event, normalize_onebot=True).startswith(_QUERY_PREFIXES):
        return False
    starts = bot.config.command_start
    if get_platform(bot, event) != "qq" or is_qq_command_event(event, starts):
        return True
    # QQ prefixes quoted replies with a mention of the quoted author.
    return (_image_url(get_reply_message(event)) is not None
            and command_start(event.get_plaintext().strip(), starts) is not None)


homework_lookup = on_message(rule=Rule(_is_homework_lookup), priority=5, block=False)
register_feature(homework_lookup, "arena", native=True, passive=True, stateless=True,
                 command_match=lambda text: text.startswith(_QUERY_PREFIXES))


@homework_lookup.handle()
async def query_homework(bot: Bot, event: Event):
    if url := _attached_or_quoted_image(event):
        await _query_image(bot, event, url)
        return
    command = command_text(event, normalize_onebot=True)
    prefix = next(prefix for prefix in _QUERY_PREFIXES if command.startswith(prefix))
    text = command[len(prefix):].strip()
    if not text:
        if prefix in _QUERY_ALIASES:
            await send_to_event(bot, event, sv.help_)
            return
        remember_request(await _request_key(bot, event))
        await send_to_event(bot, event, f"已收到查作业（B服）请求，请在 {SCREENSHOT_TIMEOUT} 秒内发送防守队伍截图")
        return

    defense, unknown = chara.roster.parse_team(re.sub(r"[?？，,_]", "", text))
    if unknown:
        _, name, score = chara.guess_id(unknown)
        if score < 50 and not defense:
            return
        message = f'无法识别"{unknown}"'
        if score >= 50:
            message += f" 您说的有{score}%可能是{name}"
        await send_to_event(bot, event, message)
        return
    if len(defense) != 5 or len(set(defense)) != 5 or any(chara.is_npc(unit) for unit in defense):
        await send_to_event(bot, event, "本群查作业需要五个不同且已实装的防守角色。")
        return
    await _send_homework(bot, event, [defense])


def _has_pending_image(event: Event):
    if not is_group_event(event) or not has_requests():
        return False
    command = command_text(event, normalize_onebot=True)
    return (not command.startswith(_QUERY_PREFIXES) and not _HOMEWORK_COMMAND.fullmatch(command)
            and bool(_image_url(event.get_message())))


homework_image = on_message(rule=Rule(_has_pending_image), priority=5, block=False)
register_feature(homework_image, "arena", native=True, passive=True, stateless=True)


@homework_image.handle()
async def query_homework_image(bot: Bot, event: Event):
    if pop_request(await _request_key(bot, event)):
        await _query_image(bot, event, _image_url(event.get_message()))


async def _is_homework_command(event: Event) -> bool:
    if not is_group_event(event):
        return False
    if not getattr(event, "to_me", False) and command_start(
        event.get_plaintext().strip(), get_driver().config.command_start
    ) is None:
        return False
    return _HOMEWORK_COMMAND.fullmatch(command_text(event, normalize_onebot=True)) is not None


homework_command = on_message(rule=Rule(_is_homework_command), priority=5, block=False)
# QQ may keep the quote's auto-mention in the raw content. Match the normalized message.
register_feature(homework_command, "arena", native=True, passive=True, command_match=_HOMEWORK_COMMAND.fullmatch)


@homework_command.handle()
async def record_homework(bot: Bot, event: Event):
    from .arena import save_homework
    from .screenshot import download_battle_image, recognize_battle

    image_url = _attached_or_quoted_image(event)
    if not image_url:
        await send_to_event(bot, event, "请引用战报后发「记一下」，或把「记一下」和图片放在同一条消息里。")
        return

    command = _HOMEWORK_COMMAND.fullmatch(command_text(event, normalize_onebot=True))
    assert command is not None
    try:
        content = await download_battle_image(image_url)
        records = await asyncio.to_thread(recognize_battle, content, right_attacks=command.group(1) == "右攻")
    except _IMAGE_ERRORS:
        await send_to_event(bot, event, "战报图片下载或读取失败，请直接附图重试。")
        return
    if not records:
        await send_to_event(bot, event, "未识别到完整的攻防阵容，请发含双方各五个头像的对战履历详情。")
        return

    room = (await dispatch_subjects(bot, event)).group
    added = await save_homework(room, records)
    lines = [f"已录入 {added} 场（B服）。" if added else "这些阵容已在本群作业库。"]
    for battle in records:
        label = {"win": "进攻胜利", "loss": "进攻失败", "unknown": "胜负未确认"}[battle.result]
        attack = "、".join(chara.fromid(unit).name for unit in battle.attack)
        defense = "、".join(chara.fromid(unit).name for unit in battle.defense)
        lines.append(f"{label}\n进攻：{attack}\n防守：{defense}")
    await send_to_event(bot, event, "\n".join(lines))


async def _run_icon_warmup(force: bool) -> dict:
    return await chara.warmup_icons(
        force=force,
        stars=(1, 3, 6),
        concurrency=16,
        rebuild_arena_dic=True,
    )


@get_driver().on_startup
async def _arena_icon_warmup_startup() -> None:
    global _icon_warmup_started
    if _icon_warmup_started:
        return
    _icon_warmup_started = True

    async def _task():
        try:
            result = await _run_icon_warmup(force=False)
            if result.get("skipped"):
                logger.info("Arena icon warmup skipped: already completed")
            else:
                state = result.get("state", {})
                logger.info(
                    f"Arena icon warmup done: success={state.get('success_count', 0)} "
                    f"fail={state.get('fail_count', 0)}"
                )
        except Exception as e:
            logger.error(f"Arena icon warmup failed: {e}")

    asyncio.create_task(_task())


@sv.on_fullmatch("竞技场预热状态", feature="arena", stateless=True)
async def arena_warmup_status(bot, ev):
    state = chara.get_icon_warmup_state()
    if not state:
        await bot.send(ev, "未找到预热状态，尚未执行过预热。")
        return
    await bot.send(
        ev,
        "竞技场头像预热状态：\n"
        f"completed: {state.get('completed')}\n"
        f"completed_at: {state.get('completed_at', '-')}\n"
        f"unit_count: {state.get('unit_count', 0)}\n"
        f"stars: {state.get('stars', [])}\n"
        f"attempted: {state.get('attempted', 0)}\n"
        f"success: {state.get('success_count', 0)}\n"
        f"failed: {state.get('fail_count', 0)}",
    )


@sv.on_fullmatch("竞技场预热头像", feature="arena", stateless=True)
async def arena_warmup_manual(bot, ev):
    if not priv.check_priv(ev, priv.ADMIN):
        await bot.send(ev, "权限不足")
        return
    await bot.send(ev, "开始预热竞技场头像并重建识别字典，请稍等...")
    result = await _run_icon_warmup(force=True)
    state = result.get("state", {})
    await bot.send(
        ev,
        "预热完成：\n"
        f"attempted: {state.get('attempted', 0)}\n"
        f"success: {state.get('success_count', 0)}\n"
        f"failed: {state.get('fail_count', 0)}",
    )
