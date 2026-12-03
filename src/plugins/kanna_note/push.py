"""Shanghai calendar jobs shared by OneBot and official QQ workers."""
from datetime import datetime
import time

from nonebot import logger

from src.platform_identity import active
from src.plugins.platform_adapter import delivery, identity
from src.plugins.platform_adapter.message import coerce_message
from src.plugins.platform_adapter.sender import PushDisabled, PushUnavailable, group_address, group_destination
from src.plugins.priconne.orm.models import CalendarSubscription
from . import handle, subscriptions
from .base import ServerType
from .util import format_remaining

SHANGHAI = handle.SHANGHAI
DAILY = "calendar.daily"
EXPIRY = "calendar.expiry"


async def daily_tick():
    now = int(time.time())
    local = datetime.fromtimestamp(now, SHANGHAI)
    end = now - local.second + 60
    for room, _ in await subscriptions.subscribed_groups(hour=local.hour, minute=local.minute):
        async with identity.get_session() as db, db.begin():
            room = await active(db, room, "group")
            config = await db.get(CalendarSubscription, room)
            if config is None or (config.hour, config.minute) != (local.hour, local.minute):
                continue
            for server in config.servers:
                await delivery.enqueue(db, room, DAILY, f"{local.date()}/{server}", {"server": server}, now, end)
    await deliver_pending(DAILY)


async def check_expiring_events():
    now = int(time.time())
    cache = {}
    for room, servers in await subscriptions.subscribed_groups():
        for server in servers:
            if server not in cache:
                try:
                    cache[server] = await handle.get_expiring_events(type_=server)
                except Exception:
                    logger.exception(f"读取 {server} 到期活动失败")
                    cache[server] = []
        async with identity.get_session() as db, db.begin():
            room = await active(db, room, "group")
            config = await db.get(CalendarSubscription, room)
            if config is None or not config.expire_remind:
                continue
            for server in config.servers:
                for event in cache.get(server, ()):
                    key = f"{server}/{event.source}/{event.expires_at}"
                    payload = dict(server=server, name=event.name, end_time=event.end_time)
                    await delivery.enqueue(db, room, EXPIRY, key, payload, now, event.expires_at)
    await deliver_pending(EXPIRY)


async def _destination(db, room):
    address = await group_address(db, room)
    return await group_destination(address, feature="calendar")


def _eligible(row, config, now):
    if config is None or row.payload["server"] not in config.servers:
        return False
    if row.source == EXPIRY:
        return config.expire_remind
    local = datetime.fromtimestamp(now, SHANGHAI)
    return (config.hour, config.minute) == (local.hour, local.minute)


def _expiry_message(rows, now):
    lines = ["以下活动将在1小时内结束："]
    for row in rows:
        data = row.payload
        lines.append(f"[{ServerType.get(data['server']).name}] {data['name']}\n"
                     f"结束时间: {data['end_time']}\n剩余: {format_remaining(row.expires_at - now)}")
    return "\n".join(lines)


async def _claim(room, source, ids, destination, outcome):
    from src.plugins.permission_admin.store import is_allowed

    async with identity.get_session() as db, db.begin():
        if await active(db, room, "group") != room:
            return [], None
        # Recheck the live route after rendering and the official bot_state request.
        current = await _destination(db, room)
        if current.bot is not destination.bot or current.address != destination.address:
            return [], None
        config = await db.get(CalendarSubscription, room)
        allowed = await is_allowed(db, "kanna_note", group=room)
        now = int(time.time())
        query = (delivery.due(source, now).filter_by(target_uuid=room)
                 .where(delivery.Delivery.id.in_(ids)).order_by(delivery.Delivery.id))
        rows = []
        for row in await db.scalars(query):
            if allowed and _eligible(row, config, now) and outcome != "blocked":
                rows.append(row)
            else:
                row.ready_at = None
        if not rows:
            return [], None
        attempts = await delivery.claim(db, rows, destination.sender, now, outcome)
        message = _expiry_message(rows, now) if source == EXPIRY else None
        return attempts, message


async def _deliver(room, source, batch):
    message = None
    try:
        async with identity.get_session() as db:
            destination = await _destination(db, room)
        outcome = await destination.proactive_state()
        if source == DAILY and outcome == "send":
            try:
                rendered = await handle.get_schedule(type_=batch[0].payload["server"])
                message = coerce_message(rendered)
            except Exception:
                logger.exception(f"生成日程图失败 group={room}")
                outcome = "retry"
        ids, summary = await _claim(room, source, [row.id for row in batch], destination, outcome)
    except (PushUnavailable, PushDisabled):
        return
    if not ids:
        return
    outcome, message_id = await destination.send_with_receipt(summary if source == EXPIRY else message)
    if outcome == "uncertain":
        logger.warning(f"日程推送回执待核对 group={room} attempts={ids}")
    else:
        await delivery.settle(room, ids, outcome, message_id, int(time.time()))


async def deliver_pending(source=None):
    for kind in (source,) if source else (DAILY, EXPIRY):
        for room in await delivery.due_groups(kind, int(time.time())):
            async with identity.get_session() as db:
                query = delivery.due(kind, int(time.time())).filter_by(target_uuid=room).order_by(delivery.Delivery.id)
                rows = (await db.scalars(query)).all()
            batches = [[row] for row in rows] if kind == DAILY else [rows]
            for batch in batches:
                if batch:
                    try:
                        await _deliver(room, kind, batch)
                    except Exception:
                        logger.exception(f"处理日程推送失败 group={room} source={kind}")
