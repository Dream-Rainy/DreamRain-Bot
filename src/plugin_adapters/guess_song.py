"""Provider-facing boundaries for the pinned maimai guessing engine."""
import asyncio
import base64
from collections import defaultdict
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Annotated
from urllib.parse import unquote

from nonebot.adapters import Bot
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageEvent, MessageSegment
from nonebot.adapters.qq import C2CMessageCreateEvent, GroupMessageCreateEvent, Bot as QQBot, Message as QQMessage, MessageSegment as QQSegment
from nonebot.matcher import Matcher, current_bot, current_event
from nonebot.params import Depends
from pydantic import ConfigDict
from pydantic.dataclasses import dataclass
from nonebot_plugin_apscheduler import scheduler
from sqlalchemy import delete, select

from src.platform_identity import ProviderKey, active
from src.plugins.platform_adapter import identity
from .context import GroupEvent, enable_push_address
from .fortune import read_rules
from .push import push_once
from .storage import GuessScore, GuessSettings, ranking, score, subject_keys

DEFAULT_OPTIONS = {"gauss": 10, "cut": 0.5, "shuffle": 0.1, "gray": 0.8, "transpose": False}


def today():
    return datetime.now(scheduler.timezone).date()


@dataclass(config=ConfigDict(arbitrary_types_allowed=True))
class RoundContext:
    group_id: str
    user_id: str
    original: GroupEvent

    def get_plaintext(self):
        return self.original.get_plaintext()


async def round_context(bot: Bot, event: GroupEvent):
    subjects = await identity.dispatch_subjects(bot, event)
    return RoundContext(subjects.group, subjects.user, event)


GameEvent = Annotated[RoundContext, Depends(round_context)]


async def round_in_progress(bot: Bot, event: GroupEvent):
    from nonebot_plugin_guess_song.libraries.music_model import gameplay_list
    if not gameplay_list:
        return False
    context = await round_context(bot, event)
    return context.group_id in gameplay_list


def clip_folder(room, params):
    # Filters are user text. Only the digest enters the local output path.
    return f"{room}_{sha256(chr(0).join(params).encode()).hexdigest()[:20]}"


async def options(db, room, legacy_file):
    keys, aliases = await subject_keys(db, room, "group")
    number = next((a.external for a in aliases if a.provider == "onebot"), None)
    legacy = read_rules(legacy_file).get(number, {}) if number else {}
    row = await db.get(GuessSettings, keys[0])
    return ({**DEFAULT_OPTIONS, **legacy.get("config", {}), **(row.options if row else {})},
            {**legacy.get("game_enable", {}), **(row.enabled if row else {})})


async def read_options(room):
    from nonebot_plugin_guess_song.config import game_data_path
    async with identity.get_session() as db:
        return await options(db, room, game_data_path)


async def game_disabled(room, mode):
    _, enabled = await read_options(room)
    return not enabled.get(mode, True)


async def configure(room, *, enabled=None, options=None):
    async with identity.get_session() as db, db.begin():
        room = await active(db, room, "group")
        row = await db.get(GuessSettings, room)
        if not row:
            row = GuessSettings(room=room, options={}, enabled={})
            db.add(row)
        row.options = {**row.options, **(options or {})}
        row.enabled = {**row.enabled, **(enabled or {})}


async def record_success(user_id, group_id, game_type):
    event = current_event.get()
    await enable_push_address(current_bot.get(), event)
    if isinstance(event, GroupMessageEvent):
        label = event.sender.card or event.sender.nickname
    else:
        label = getattr(event.author, "member_nickname", None) or getattr(event.author, "username", None)
    async with identity.get_session() as db, db.begin():
        await score(db, group_id, user_id, game_type, today(), label or f"玩家 {user_id[:8]}")


async def mention(bot, event, owner):
    if isinstance(bot, QQBot):
        provider = "qq"
        scope = ProviderKey.official_user_scope(bot.self_id, event.group_openid)
    else:
        provider, scope = "onebot", ""
    async with identity.get_session() as db:
        external = await identity.provider_address(db, owner, "user", provider, scope)
    if not external:
        return QQSegment.text("群成员") if isinstance(bot, QQBot) else MessageSegment.text("群成员")
    return QQSegment.mention_user(external) if isinstance(bot, QQBot) else MessageSegment.at(external)


async def send_game_message(bot, event, value, **kwargs):
    if isinstance(value, str):
        parts = [MessageSegment.text(value)]
    elif isinstance(value, MessageSegment):
        parts = [value]
    else:
        parts = value
    official = isinstance(bot, QQBot)
    out = QQMessage() if official else Message()
    for part in parts:
        if part.type == "at":
            out.append(await mention(bot, event, str(part.data["qq"])))
        elif not official:
            out.append(part)
        elif part.type == "text":
            out.append(QQSegment.text(part.data["text"]))
        elif part.type in {"image", "record", "video"}:
            file = str(part.data["file"])
            if file.startswith("base64://"):
                data = base64.b64decode(file[9:], validate=True)
            elif file.startswith("file://"):
                data = await asyncio.to_thread(Path(unquote(file.removeprefix("file://"))).read_bytes)
            else:
                raise ValueError("猜歌素材需要本地生成的文件")
            segment = {"image": QQSegment.file_image, "record": QQSegment.file_audio, "video": QQSegment.file_video}[part.type]
            out.append(segment(data))
        else:
            raise ValueError(f"无法发送猜歌消息段 {part.type}")
    if not official:
        return await bot.send(event, out, **kwargs)
    if all(part.type not in {"file_audio", "file_video"} for part in out):
        return await bot.send(event, out, **kwargs)
    # Audio and video still need individual rich-media messages.
    batch = QQMessage()
    has_media = False
    result = None
    for segment in out:
        media = segment.type.startswith("file_")
        if media and has_media:
            result = await bot.send(event, batch)
            batch, has_media = QQMessage(), False
        batch.append(segment)
        has_media |= media
    if batch:
        result = await bot.send(event, batch)
    return result


@dataclass(config=ConfigDict(arbitrary_types_allowed=True))
class RoundReply:
    bot: Bot
    event: MessageEvent | C2CMessageCreateEvent | GroupMessageCreateEvent
    matcher: Matcher

    async def send(self, message, **kwargs):
        return await send_game_message(self.bot, self.event, message, **kwargs)

    async def finish(self, message=None, **kwargs):
        if message is not None:
            await self.send(message, **kwargs)
        await self.matcher.finish()


async def round_reply(bot: Bot, event: MessageEvent | C2CMessageCreateEvent | GroupMessageCreateEvent, matcher: Matcher):
    return RoundReply(bot, event, matcher)


GameReply = Annotated[RoundReply, Depends(round_reply)]


async def rank_text(room, day, totals=False):
    from nonebot_plugin_guess_song.config import game_config, point_per_credit_dict
    from nonebot_plugin_guess_song.libraries.music_model import game_alias_map
    async with identity.get_session() as db:
        rows = await ranking(db, room, day)
    by_mode = defaultdict(list)
    summary = {}
    for row in rows:
        by_mode[row.mode].append(row)
        _, hits, points = summary.get(row.owner, (row.name, 0, 0))
        summary[row.owner] = row.name, hits + row.hits, points + row.hits // point_per_credit_dict[row.mode]
    lines = []
    for mode, players in by_mode.items():
        lines.append(f"{game_alias_map.get(mode, mode)} 今日前三")
        lines.extend(f"{i}. {r.name}　{r.hits} 题" for i, r in enumerate(players[:3], 1))
    if totals and rows:
        lines.append("今日猜歌总记录")
        for name, hits, points in sorted(summary.values(), key=lambda p: (p[2], p[1]), reverse=True):
            lines.append(f"{name}　{hits} 题" + (f"　{points} 分" if game_config.everyday_is_add_credits else ""))
    return "\n".join(lines)


async def push_ranks(slot):
    from nonebot_plugin_guess_song.config import game_config
    day = today()
    async with identity.get_session() as db:
        rooms = list(await db.scalars(select(GuessScore.room).where(GuessScore.day == day).distinct()))
    for room in rooms:
        text = await rank_text(room, day, totals=slot == "23:57" and game_config.everyday_is_add_credits)
        if text:
            await push_once(room, "guess_song", f"{day}/{slot}", text)


async def clear_old_scores():
    async with identity.get_session() as db, db.begin():
        await db.execute(delete(GuessScore).where(GuessScore.day < today()))
