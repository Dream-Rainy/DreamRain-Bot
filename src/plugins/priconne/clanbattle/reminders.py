"""Consume battle facts transactionally and deliver each group reminder on its selected provider."""
import time
from collections import defaultdict

from nonebot import logger
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.adapters.qq import Bot as QQBot, Message as QQMessage, MessageSegment as QQSegment
from sqlalchemy import and_, func, or_, select, union_all, update

from src.platform_identity import ProviderAlias, ProviderKey, active, serialize_sqlite
from src.qq_identity import UserBinding
from src.plugins.platform_adapter.sender import PushDisabled, PushUnavailable, group_address, group_destination
from ..orm.models import Apply, BattleReminder, Subscribe, Tree
from ..util.tools import lap2stage
from . import ownership, sql

MICROS = 1_000_000
SNAPSHOT_SECONDS = 120
MAX_ATTEMPTS = 3
RETRY_SECONDS = 30


async def _broadcast_enabled(group_key):
    from . import _load_push_settings
    settings = await _load_push_settings(refresh=True)
    return settings.get(str(group_key), {}).get("broadcast", True)


async def observe(group, period, top, observed_us):
    """Consume only revisions visible at the start of the poll or before the server's kill."""
    from src.plugins.platform_adapter.identity import verified_group
    from .service import monitor_group
    now = time.time()
    observed = observed_us // MICROS
    if top["clan_battle_id"] != period.id or not period.active(now) or not period.active(observed) or observed > now:
        return None
    bosses = {int(b["order_num"]): (int(b["lap_num"]), b["current_hp"]) for b in top["boss_info"]}
    clan_lap = top["lap_num"]
    kills = defaultdict(list)
    for hit in top["damage_history"]:
        if hit["kill"] and period.start <= hit["create_time"] <= now:
            kills[int(hit["order_num"])].append((hit["create_time"], int(hit["lap_num"])))
    for facts in kills.values():
        facts.sort()
    broadcast = not kills or await _broadcast_enabled(await monitor_group(group))
    queued = False
    async with sql.get_session() as db, db.begin():
        if ownership.is_onebot_number(group):
            room = await verified_group(db, number=str(group))
        else:
            room = await active(db, group, "group")
        profile = await db.get(ownership.BattleProfile, room)
        if profile is None or profile.config.get("clan_battle_id") != period.id or not period.active(time.time()):
            return None
        # A faster poll may already have seen this boss defeated. Kill history is immutable.
        if observed_us <= profile.last_boss_poll_us:
            bosses = {}
        else:
            profile.last_boss_poll_us = observed_us
        arrivals = {
            boss: lap for boss, (lap, hp) in bosses.items()
            if hp > 0 and lap - clan_lap < 2 and lap2stage(lap) == lap2stage(clan_lap)
            and now - observed < SNAPSHOT_SECONDS
        }
        passed = [
            and_(BattleReminder.boss == boss, BattleReminder.lap < lap if hp > 0 else BattleReminder.lap <= lap)
            for boss, (lap, hp) in bosses.items()
        ]

        queries = {}
        if arrivals:
            eligible = [and_(Subscribe.boss == boss, Subscribe.lap <= lap) for boss, lap in arrivals.items()]
            queries[Subscribe] = select(Subscribe).where(Subscribe.group_uuid == room,
                Subscribe.changed_at_us <= observed_us, or_(*eligible))
        for model in (Tree, Apply):
            if kills:
                eligible = [and_(model.boss == boss, model.time < facts[-1][0],
                                 model.changed_at_us < facts[-1][0] * MICROS) for boss, facts in kills.items()]
                queries[model] = select(model).where(model.group_uuid == room, model.time >= period.start, or_(*eligible))
        # Identity merges lock subjects before queue rows. Reread rows after acquiring those same locks.
        if queries:
            users = await db.scalars(union_all(*(q.with_only_columns(m.user_uuid) for m, q in queries.items())))
            for user in sorted(set(users)):
                await active(db, user, "user")
        if passed:
            await db.execute(update(BattleReminder).where(
                BattleReminder.group_uuid == room, BattleReminder.period_id == period.id,
                BattleReminder.kind == "subscribe", BattleReminder.state == "pending",
                BattleReminder.triggered_us <= observed_us, or_(*passed),
            ).values(state="expired"))

        for model, query in queries.items():
            for row in await db.scalars(query.order_by(model.id).with_for_update()):
                await db.delete(row)
                if model is Apply:
                    continue
                if model is Subscribe:
                    kind, lap, triggered = "subscribe", arrivals[row.boss], observed_us
                    expires = min(period.end, observed + SNAPSHOT_SECONDS)
                else:
                    timestamp, lap = next((stamp, lap) for stamp, lap in kills[row.boss]
                                          if row.time < stamp and row.changed_at_us < stamp * MICROS)
                    kind, triggered, expires = "tree", timestamp * MICROS, period.end
                state = "blocked" if kind == "tree" and not broadcast else "pending"
                db.add(BattleReminder(
                    group_uuid=room, user_uuid=row.user_uuid, period_id=period.id, kind=kind, boss=row.boss,
                    lap=lap, source_id=row.id, source_updated_us=row.changed_at_us, triggered_us=triggered,
                    expires_at=expires, state=state,
                ))
                queued |= state == "pending"
    return room if queued else None


async def _message(db, destination, users, kind, boss):
    official = isinstance(destination.bot, QQBot)
    if official:
        scope = ProviderKey.official_user_scope(destination.bot.self_id, destination.address)
        message, segment = QQMessage(), QQSegment
    else:
        scope = ""
        message, segment = Message(), MessageSegment
    alias = ProviderAlias
    addresses = dict((await db.execute(select(alias.subject, alias.external).where(
        alias.kind == "user", alias.provider == ("qq" if official else "onebot"), alias.scope == scope,
        alias.subject.in_(users)))).all())
    if official and (missing := users - addresses.keys()):
        # Verified QQ bindings can predate the UUID migration and the member's first official command.
        numbers = dict((await db.execute(select(alias.external, alias.subject).where(alias.kind == "user",
            alias.provider == "onebot", alias.scope == "", alias.subject.in_(missing)))).all())
        if numbers:
            for number, openid in await UserBinding.filter(app_id=destination.bot.self_id,
                    room=destination.address, qq__in=list(numbers)).values_list("qq", "openid"):
                addresses[numbers[number]] = openid
    title = f"你们预约的{boss}王出现了" if kind == "subscribe" else f"{boss}王已击破，以下成员自动下树"
    message.append(segment.text(title))
    for address in sorted(set(addresses.values())):
        message.append(segment.text(" "))
        message.append(segment.mention_user(address) if official else segment.at(address))
    if missing_count := len(users - addresses.keys()):
        message.append(segment.text(f" · {missing_count}名群成员"))
    return message


def _retry(row, now):
    due = now + RETRY_SECONDS * row.attempts
    if row.attempts >= MAX_ATTEMPTS or due >= row.expires_at:
        row.state = "failed"
    else:
        row.state, row.retry_at = "pending", due


async def _claim(fact, destination, outcome):
    """Commit an uncertain receipt before the POST. Only a confirmed rejection may reopen it."""
    from src.plugins.permission_admin.store import is_allowed
    room, period_id, kind, boss, lap = fact
    async with sql.get_session() as db, db.begin():
        if await active(db, room, "group") != room:
            return None
        bound = (await ownership.group_config(db, room)).get("clan_battle_id") == period_id
        allowed = bound and await is_allowed(db, "priconne", group=room)
        key = dict(group_uuid=room, period_id=period_id, kind=kind, boss=boss, lap=lap)
        now = int(time.time())
        rows = (await db.scalars(select(BattleReminder).filter_by(**key, state="pending")
                    .where(BattleReminder.retry_at <= now).order_by(BattleReminder.id).with_for_update())).all()
        if not rows:
            return None
        # A merge may bring two formerly distinct queues together after one was already posted.
        covered = dict((await db.execute(select(BattleReminder.user_uuid, func.max(BattleReminder.triggered_us))
                       .filter_by(**key).where(BattleReminder.state.in_(("sent", "uncertain")))
                       .group_by(BattleReminder.user_uuid))).all())
        claimed, users = [], set()
        for row in rows:
            if not bound or now >= row.expires_at:
                row.state = "expired"
            elif not allowed or outcome == "blocked":
                row.state = "blocked"
            elif row.user_uuid in covered and (kind == "tree" or row.source_updated_us <= covered[row.user_uuid]):
                row.state = "covered"
            else:
                row.attempts += 1
                row.attempted_at = now
                row.sender = destination.sender
                if outcome == "retry":
                    _retry(row, now)
                elif outcome == "failed":
                    row.state = "failed"
                else:
                    row.state = "uncertain"
                    claimed.append(row.id)
                    users.add(row.user_uuid)
        if claimed:
            return claimed, await _message(db, destination, users, kind, boss)
    return None


async def _settle(ids, outcome, message_id):
    async with sql.get_session() as db, db.begin():
        await serialize_sqlite(db)
        rows = await db.scalars(select(BattleReminder).where(BattleReminder.id.in_(ids),
                                BattleReminder.state == "uncertain").order_by(BattleReminder.id).with_for_update())
        for row in rows:
            if outcome == "retry":
                _retry(row, int(time.time()))
            else:
                row.state = outcome
                row.message_id = message_id


async def _destination(room, preferred):
    from . import run_group
    async with sql.get_session() as db:
        address = await group_address(db, room)
    legacy = getattr(address, "legacy_group", address)
    if preferred is None and legacy is not None:
        preferred = run_group.get(int(legacy), {}).get("self_id")
    return await group_destination(address, preferred=preferred, feature="clanbattle")


async def _deliver(fact, preferred):
    room, _, kind, _, _ = fact
    outcome = "send"
    try:
        destination = await _destination(room, preferred)
        if isinstance(destination.bot, QQBot):
            outcome = await destination.proactive_state()
            # The group may have switched providers while the state request was in flight.
            current = await _destination(room, preferred)
            if current.bot is not destination.bot or current.address != destination.address:
                return
        if kind == "tree":
            legacy = destination.route.legacy_group if destination.route else destination.address
            if not await _broadcast_enabled(legacy or room):
                outcome = "blocked"
    except PushUnavailable:
        return  # A worker connected to the selected bot can still claim the notice.
    except PushDisabled:
        await _claim(fact, None, "blocked")
        return
    claimed = await _claim(fact, destination, outcome)
    if not claimed:
        return
    ids, message = claimed
    outcome, message_id = await destination.send_with_receipt(message)
    if outcome == "uncertain":
        logger.warning(f"会战提醒回执待核对 group={room} ids={ids}")
    else:
        await _settle(ids, outcome, message_id)


async def deliver_pending(*, group=None, preferred=None):
    now = int(time.time())
    conditions = [BattleReminder.state == "pending"]
    if group is not None:
        conditions.append(BattleReminder.group_uuid == group)
    async with sql.get_session() as db, db.begin():
        await db.execute(update(BattleReminder).where(*conditions, BattleReminder.expires_at <= now).values(state="expired"))
        facts = (await db.execute(select(BattleReminder.group_uuid, BattleReminder.period_id, BattleReminder.kind,
                                BattleReminder.boss, BattleReminder.lap).distinct()
                    .where(*conditions, BattleReminder.retry_at <= now))).all()
    for fact in facts:
        try:
            await _deliver(fact, preferred)
        except Exception as error:
            logger.opt(exception=error).warning(f"会战提醒处理失败 group={fact.group_uuid}, boss={fact.boss}")
