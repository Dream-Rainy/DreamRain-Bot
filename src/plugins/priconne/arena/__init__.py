"""Collect arena battle screenshots and find wins in the current group's records."""

import asyncio
import re

import httpx
from nonebot import get_driver, logger, on_message
from nonebot.adapters import Bot, Event
from nonebot.rule import Rule
from nonebot.typing import T_State
from PIL import Image, ImageDraw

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
from .followup import SCREENSHOT_TIMEOUT, conversation, waiting_for_screenshot


_LOOKUP = re.compile(r"(bjjc|[bB]?(?:怎么[拆解打]|如何[拆解打]|jjc查询))(.*)", re.S)
_RECORD = re.compile(r"记一下(?:\s+(左攻|右攻))?")
_IMAGE_ERRORS = (httpx.HTTPError, OSError, ValueError, Image.DecompressionBombError)
_RESULT_TEXT = {"win": "进攻胜利", "loss": "进攻失败", "unknown": "胜负未确认"}
_HELP = (
    "bjjc 五人防守阵容，查本群录入的 B 服进攻胜利战报。\n"
    "也可直接附图或引用防守截图，或先发 bjjc 再补图。\n"
    "附图或引用对战履历详情后发「记一下」，右侧进攻时用「记一下 右攻」。\n"
    "发送「竞技场预热状态」查看缓存，群管理员可发送「竞技场预热头像」刷新。"
)
sv = Service("pcr-arena", help_=_HELP)


def _picture(message) -> str | None:
    for segment in message or ():
        if segment.type != "image":
            continue
        url = segment.data.get("url")
        if url:
            return url.split(",file_size=", 1)[0].replace("&amp;", "&")
    return None


def _names(units, separator=" "):
    return separator.join(chara.fromid(unit).name for unit in units)


async def _win_image(teams: list[tuple[int, ...]]) -> Image.Image:
    size = 64
    row_spacing = size + 5
    image = Image.new("RGBA", (size * 5 + 100, row_spacing * len(teams) - 5), "white")
    draw = ImageDraw.Draw(image)
    font = get_font(16)
    for row, units in enumerate(teams):
        lineup = await chara.gen_team_pic([chara.fromid(unit) for unit in units], size)
        top = row * row_spacing
        image.paste(lineup, (0, top))
        draw.text((size * 5 + 10, top + 22), "本群录入", font=font, fill="black")
    return image


async def _reply_with_wins(bot: Bot, event: Event, defenses: list[tuple[int, ...]]) -> None:
    from .arena import find_homework

    room = (await dispatch_subjects(bot, event)).group
    reply = Message()
    for defense in dict.fromkeys(tuple(sorted(team)) for team in defenses):
        if reply:
            reply += MessageSegment.text("\n")
        title = f"防守方【{_names(defense)}】\n"
        teams = await find_homework(room, defense)
        if teams:
            reply += MessageSegment.text(title + "本群录入 · 进攻胜利\n")
            reply += MessageSegment.image(pic2b64(await _win_image(teams)))
        else:
            reply += MessageSegment.text(title + "本群暂无匹配的进攻胜利战报。")
    await send_to_event(bot, event, reply)


async def _lookup_photo(bot: Bot, event: Event, url: str) -> None:
    from .screenshot import download_battle_image, recognize_defenses

    try:
        image = await download_battle_image(url)
        defenses = await asyncio.to_thread(recognize_defenses, image)
    except _IMAGE_ERRORS:
        await send_to_event(bot, event, "图片下载或解析失败，请重试。")
        return
    if not defenses:
        await send_to_event(bot, event, "未识别到完整的五人防守阵容，请发清晰截图。")
        return
    await _reply_with_wins(bot, event, defenses)


async def _lookup_rule(bot: Bot, event: Event, state: T_State) -> bool:
    if not is_group_event(event):
        return False
    lookup = _LOOKUP.fullmatch(command_text(event, normalize_onebot=True))
    if lookup is None:
        return False
    quoted = _picture(get_reply_message(event))
    if get_platform(bot, event) == "qq" and not is_qq_command_event(event, bot.config.command_start):
        # A quote may reference another member, even when the command is addressed to the bot.
        if quoted is None or command_start(event.get_plaintext().strip(), bot.config.command_start) is None:
            return False
    state["arena_lookup"] = (lookup[1], lookup[2].strip(), _picture(event.get_message()) or quoted)
    return True


homework_lookup = on_message(rule=Rule(_lookup_rule), priority=5, block=False)
register_feature(homework_lookup, "arena", native=True, passive=True, stateless=True, command_match=_LOOKUP.fullmatch)


@homework_lookup.handle()
async def query_homework(bot: Bot, event: Event, state: T_State) -> None:
    command, names, url = state["arena_lookup"]
    if url is not None:
        await _lookup_photo(bot, event, url)
        return
    if not names:
        if command == "bjjc" or command.startswith(("b", "B")):
            waiting_for_screenshot[await conversation(bot, event)] = True
            await send_to_event(bot, event, f"已收到查作业（B服）请求，请在 {SCREENSHOT_TIMEOUT} 秒内发送防守队伍截图")
        else:
            await send_to_event(bot, event, _HELP)
        return

    units, unknown = chara.roster.parse_team(re.sub(r"[?？，,_]", "", names))
    if unknown:
        _, suggestion, score = chara.guess_id(unknown)
        if units or score >= 50:
            hint = f" 您说的有{score}%可能是{suggestion}" if score >= 50 else ""
            await send_to_event(bot, event, f'无法识别"{unknown}"{hint}')
        return
    if len(units) != 5 or len(set(units)) != 5 or any(chara.is_npc(unit) for unit in units):
        await send_to_event(bot, event, "本群查作业需要五个不同且已实装的防守角色。")
        return
    await _reply_with_wins(bot, event, [tuple(units)])


async def _followup_rule(event: Event, state: T_State) -> bool:
    if not waiting_for_screenshot or not is_group_event(event):
        return False
    url = _picture(event.get_message())
    if url is None:
        return False
    text = command_text(event, normalize_onebot=True)
    if _LOOKUP.fullmatch(text) or _RECORD.fullmatch(text):
        return False
    state["arena_followup_url"] = url
    return True


homework_image = on_message(rule=Rule(_followup_rule), priority=5, block=False)
register_feature(homework_image, "arena", native=True, passive=True, stateless=True)


@homework_image.handle()
async def query_homework_image(bot: Bot, event: Event, state: T_State) -> None:
    if waiting_for_screenshot.pop(await conversation(bot, event), False):
        await _lookup_photo(bot, event, state["arena_followup_url"])


async def _record_rule(bot: Bot, event: Event, state: T_State) -> bool:
    if not is_group_event(event):
        return False
    record = _RECORD.fullmatch(command_text(event, normalize_onebot=True))
    if record is None:
        return False
    if not event.is_tome() and command_start(event.get_plaintext().strip(), bot.config.command_start) is None:
        return False
    state["arena_right_attacks"] = record[1] == "右攻"
    return True


homework_command = on_message(rule=Rule(_record_rule), priority=5, block=False)
register_feature(homework_command, "arena", native=True, passive=True, command_match=_RECORD.fullmatch)


@homework_command.handle()
async def record_homework(bot: Bot, event: Event, state: T_State) -> None:
    from .arena import save_homework
    from .screenshot import download_battle_image, recognize_battle

    url = _picture(event.get_message()) or _picture(get_reply_message(event))
    if url is None:
        await send_to_event(bot, event, "请引用战报后发「记一下」，或把「记一下」和图片放在同一条消息里。")
        return
    try:
        image = await download_battle_image(url)
        battles = await asyncio.to_thread(recognize_battle, image, right_attacks=state["arena_right_attacks"])
    except _IMAGE_ERRORS:
        await send_to_event(bot, event, "战报图片下载或读取失败，请直接附图重试。")
        return
    if not battles:
        await send_to_event(bot, event, "未识别到完整的攻防阵容，请发含双方各五个头像的对战履历详情。")
        return

    room = (await dispatch_subjects(bot, event)).group
    count = await save_homework(room, battles)
    summary = [f"已录入 {count} 场（B服）。" if count else "这些阵容已在本群作业库。"]
    for battle in battles:
        summary.extend((_RESULT_TEXT[battle.result],
                        f"进攻：{_names(battle.attack, '、')}",
                        f"防守：{_names(battle.defense, '、')}"))
    await send_to_event(bot, event, "\n".join(summary))


_warmup_lock = asyncio.Lock()
_startup_warmup: asyncio.Task | None = None


async def _warmup(force: bool = False):
    async with _warmup_lock:
        return await chara.warmup_icons(force=force)


async def _warmup_on_startup() -> None:
    try:
        result = await _warmup()
    except Exception:
        logger.opt(exception=True).error("Arena icon warmup failed")
        return
    if result.get("skipped"):
        logger.info("Arena icon warmup skipped: already completed")
        return
    state = result["state"]
    logger.info(f"Arena icon warmup done: success={state['success_count']} fail={state['fail_count']}")


@get_driver().on_startup
async def start_arena_warmup() -> None:
    global _startup_warmup
    _startup_warmup = asyncio.create_task(_warmup_on_startup())


@get_driver().on_shutdown
async def stop_arena_warmup() -> None:
    global _startup_warmup
    if _startup_warmup is not None:
        _startup_warmup.cancel()
        await asyncio.gather(_startup_warmup, return_exceptions=True)
        _startup_warmup = None


@sv.on_fullmatch("竞技场预热状态", feature="arena", stateless=True)
async def arena_warmup_status(bot, event) -> None:
    state = chara.get_icon_warmup_state()
    if not state:
        await bot.send(event, "未找到预热状态，尚未执行过预热。")
        return
    rows = [
        "竞技场头像预热状态：",
        f"completed: {state.get('completed')}",
        f"completed_at: {state.get('completed_at', '-')}",
        f"unit_count: {state.get('unit_count', 0)}",
        f"stars: {state.get('stars', [])}",
        f"attempted: {state.get('attempted', 0)}",
        f"success: {state.get('success_count', 0)}",
        f"failed: {state.get('fail_count', 0)}",
    ]
    await bot.send(event, "\n".join(rows))


@sv.on_fullmatch("竞技场预热头像", feature="arena", stateless=True)
async def arena_warmup_manual(bot, event) -> None:
    if not priv.check_priv(event, priv.ADMIN):
        await bot.send(event, "权限不足")
        return
    await bot.send(event, "开始预热竞技场头像并刷新识别索引，请稍等。")
    state = (await _warmup(force=True))["state"]
    await bot.send(event, (
        f"预热完成：\nattempted: {state['attempted']}\n"
        f"success: {state['success_count']}\nfailed: {state['fail_count']}"
    ))
