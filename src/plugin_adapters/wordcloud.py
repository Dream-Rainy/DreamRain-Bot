"""Read chatrecorder in-place, bounded by verified room and the selected input source."""
import json
from dataclasses import dataclass
from datetime import datetime, timezone

from nonebot.adapters import Bot
from nonebot.adapters.qq import GroupMessageCreateEvent
from sqlalchemy import select
from src.platform_identity import ProviderAlias, ProviderKey, active
from src.qq_identity import OfficialIdentity
from src.request_timing import timed_stage
from .context import GroupEvent
from src.plugins.platform_adapter import identity
from .storage import CloudSchedule, CloudSource, subject_keys


@dataclass(frozen=True)
class Window:
    provider: str
    bot: str | None
    address: str
    start: datetime
    stop: datetime


def utc(value):
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _latest_source(room):
    return select(CloudSource).filter_by(room=room).order_by(CloudSource.since.desc(), CloudSource.id.desc()).limit(1)


async def source_needs_recording(bot: Bot, event: GroupEvent) -> bool:
    """Check the persisted source before requesting the speaker's UUID or write permissions."""
    if isinstance(event, GroupMessageCreateEvent):
        key = ProviderKey.official(OfficialIdentity.from_event(bot, event), "group")
    else:
        key = ProviderKey.onebot("group", str(event.group_id))
    room = select(ProviderAlias.subject).filter_by(
        kind=key.kind, provider=key.provider, scope=key.scope, external=key.external,
    ).scalar_subquery()
    with timed_stage("wordcloud_source", event=event):
        async with identity.get_session() as db:
            last = await db.scalar(_latest_source(room))
            return last is None or (last.provider, last.bot, last.address) != (key.provider, bot.self_id, key.external)


async def observe_source(db, room, provider, bot, address, when):
    room = await active(db, room, "group")
    last = await db.scalar(_latest_source(room))
    if last and ((last.provider, last.bot, last.address) == (provider, bot, address) or utc(when) < last.since):
        return
    db.add(CloudSource(room=room, since=utc(when), provider=provider, bot=bot, address=address))


async def source_windows(db, room, start, stop):
    _, aliases = await subject_keys(db, room, "group")
    room = await active(db, room, "group", lock=False)
    previous = next((("onebot", None, a.external) for a in aliases if a.provider == "onebot"), None)
    if previous is None:
        previous = next((("qq", json.loads(a.scope)[0], a.external) for a in aliases if a.provider == "qq"), None)
    rows = await db.scalars(select(CloudSource).filter_by(room=room).where(CloudSource.since < utc(stop))
                            .order_by(CloudSource.since, CloudSource.id))
    windows = []
    cursor = start
    for row in rows:
        boundary = row.since.replace(tzinfo=timezone.utc)
        source = (row.provider, row.bot, row.address)
        if source == previous:
            continue
        if previous and boundary > cursor:
            windows.append(Window(*previous, cursor, boundary))
        cursor, previous = max(cursor, boundary), source
    if previous and cursor < stop:
        windows.append(Window(*previous, cursor, stop))
    return windows


def users_in_window(aliases, window):
    return [a.external for a in aliases if (a.provider == "onebot" and window.provider == "onebot") or
            (a.provider == "qq" and window.provider == "qq" and json.loads(a.scope) == [window.bot, "group", window.address])]


async def messages(room, owner, start, stop):
    from nonebot_plugin_chatrecorder import MessageRecord
    from nonebot_plugin_orm import get_session
    from nonebot_plugin_uninfo.orm import BotModel, SceneModel, SessionModel, UserModel
    from nonebot_plugin_wordcloud.config import plugin_config

    async with identity.get_session() as db:
        windows = await source_windows(db, room, start, stop)
        aliases = (await subject_keys(db, owner, "user"))[1] if owner else []
        excluded_aliases = []
        for key in plugin_config.wordcloud_exclude_user_ids:
            uid = await db.scalar(select(ProviderAlias.subject).filter_by(kind="user", provider="onebot", scope="", external=key))
            if uid:
                excluded_aliases.extend((await subject_keys(db, uid, "user"))[1])
    texts = []
    async with get_session() as db:
        for window in windows:
            base = (select(MessageRecord.plain_text, MessageRecord.message_id, BotModel.self_id)
                    .join(SessionModel, SessionModel.id == MessageRecord.session_persist_id)
                    .join(BotModel, BotModel.id == SessionModel.bot_persist_id)
                    .join(SceneModel, SceneModel.id == SessionModel.scene_persist_id)
                    .join(UserModel, UserModel.id == SessionModel.user_persist_id)
                    .where(MessageRecord.type == "message", SceneModel.scene_type == 1, SceneModel.scene_id == window.address,
                           BotModel.adapter == ("QQ" if window.provider == "qq" else "OneBot V11"),
                           MessageRecord.time >= utc(window.start), MessageRecord.time < utc(window.stop)))
            if window.bot:
                base = base.where(BotModel.self_id == window.bot)
            if owner:
                base = base.where(UserModel.user_id.in_(users_in_window(aliases, window)))
            excludes = set(plugin_config.wordcloud_exclude_user_ids) | set(users_in_window(excluded_aliases, window))
            if excludes:
                base = base.where(UserModel.user_id.not_in(excludes))
            # Old OneBot sessions may contain copies from several accounts in the same group.
            seen = set()
            for text, mid, _ in await db.execute(base.order_by(MessageRecord.time, MessageRecord.id)):
                if mid not in seen:
                    texts.append(text)
                    seen.add(mid)
    return texts


async def import_schedules():
    from nonebot_plugin_orm import get_session
    from nonebot_plugin_saa import TargetQQGroup, TargetQQGroupOpenId
    from src.qq_identity import OfficialIdentity, native_group
    from nonebot_plugin_wordcloud.model import Schedule

    async with get_session() as old:
        rows = list(await old.scalars(select(Schedule).order_by(Schedule.id)))
    async with identity.get_session() as db, db.begin():
        for row in rows:
            target = row.saa_target
            if isinstance(target, TargetQQGroup):
                room = await identity.verified_group(db, number=str(target.group_id))
            elif isinstance(target, TargetQQGroupOpenId):
                who = OfficialIdentity(target.bot_id, "", target.group_openid)
                await native_group(who)
                room = await identity.verified_group(db, who=who)
            else:
                continue
            if await db.get(CloudSchedule, room) is None:
                db.add(CloudSchedule(room=room, enabled=True, utc_time=row.time))


async def subscription(room, action, at=None):
    from nonebot_plugin_wordcloud.config import plugin_config
    from nonebot_plugin_wordcloud.utils import time_astimezone

    async with identity.get_session() as db, db.begin():
        room = await active(db, room, "group")
        row = await db.get(CloudSchedule, room)
        if action == "开启" or action == "关闭":
            value = time_astimezone(at, timezone.utc).replace(tzinfo=None) if at else None
            row = await db.merge(CloudSchedule(room=room, enabled=action == "开启", utc_time=value))
        if row and row.enabled:
            return (time_astimezone(row.utc_time.replace(tzinfo=timezone.utc))
                    if row.utc_time else plugin_config.wordcloud_default_schedule_time)
        return None


async def daily_clouds():
    import asyncio
    from nonebot.log import logger
    from nonebot_plugin_wordcloud.config import plugin_config
    from nonebot_plugin_wordcloud.data_source import get_wordcloud
    from nonebot_plugin_wordcloud.utils import get_datetime_now_with_timezone, time_astimezone
    from .push import push_once

    now = get_datetime_now_with_timezone()
    instant = now.astimezone(timezone.utc)
    default = time_astimezone(plugin_config.wordcloud_default_schedule_time, timezone.utc)
    async with identity.get_session() as db:
        targets = [(r.room, r.utc_time or default) for r in await db.scalars(select(CloudSchedule).filter_by(enabled=True))]
    async def send(room, at):
        await asyncio.sleep(max(0, at.second - instant.second))
        stop = get_datetime_now_with_timezone()
        start = stop.replace(hour=0, minute=0, second=0, microsecond=0)
        records = await messages(room, None, start, stop)
        image = await get_wordcloud(records, await mask_key(room))
        await push_once(room, "wordcloud", str(start.date()), image or "今天没有足够的数据生成词云")
    tasks = [send(room, at) for room, at in targets if (at.hour, at.minute) == (instant.hour, instant.minute)]
    for result in await asyncio.gather(*tasks, return_exceptions=True):
        if isinstance(result, BaseException):
            logger.error(f"定时词云发送失败：{result!r}")


async def mask_key(room):
    from nonebot_plugin_wordcloud.config import plugin_config
    async with identity.get_session() as db:
        uuids, aliases = await subject_keys(db, room, "group")
    keys = uuids + [f"qq_group-group_id={a.external}" for a in aliases if a.provider == "onebot"]
    return next((key for key in keys if plugin_config.get_mask_path(key).is_file()), uuids[0])
