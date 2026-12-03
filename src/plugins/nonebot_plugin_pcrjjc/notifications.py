"""Stage arena changes with their observations, then deliver once per verified destination."""
from collections import defaultdict
from datetime import datetime
import time

from nonebot import get_bots, get_driver, logger
from nonebot.exception import ActionFailed, ApiNotAvailable, NetworkError
from nonebot.adapters.onebot.v11 import Bot as OneBot, Message, MessageSegment
from nonebot.adapters.qq import Bot as QQBot, Message as QQMessage, MessageSegment as QQSegment
from sqlalchemy import select

from src import qq_identity as proof
from src.platform_identity import ProviderAlias, ProviderKey, active, resolve, serialize_sqlite
from src.plugins.permission_admin.store import is_allowed
from src.plugins.platform_adapter import delivery, identity
from src.plugins.platform_adapter.sender import (
    PrivateDestination, PushDisabled, PushUnavailable, check_push_protocol, connected_onebots,
    group_address, group_destination,
)
from src.plugins.priconne.orm.arena import ArenaControl, Entry, GroupRiseMute, PendingChange, ProfileRequest, QueryAccount, Subscriber
from .config import config
from .subscriptions import SHANGHAI, login_window_at

SOURCE = "arena.change"
VERIFICATION_SOURCE = "arena.verification"
VERIFICATION_PREFIX = "verify/"
VERIFICATION_TEXT = "竞技场查询账号需要人工验证。请在此私聊发送 /validatex。"
VALID_SECONDS = 300
PLUGIN = "nonebot_plugin_pcrjjc"


def eligible(notice, kind, old, new, *, level_one_open):
    if kind == 3:
        level = notice % 10
        return level != 0 and (level != 1 or level_one_open)
    place = 10000 if kind == 1 else 1000
    return notice // place % 10 != 0 and (new > old or notice // 100 % 10 != 0)


def _is_rise(kind, old, new):
    return kind in (1, 2) and new < old


def _login_is_in_window(override, login_at, now):
    window = login_window_at(override, now)
    return window.contains(login_at) and window.contains(now)


async def stage(db, player, changes, now, login_window_override):
    """Same transaction as the winning profile read. Capture only subscribers entitled at observation."""
    rows = (await db.execute(select(Subscriber, Entry, GroupRiseMute.group_uuid)
            .join(Entry, Entry.owner == Subscriber.user_uuid)
            .outerjoin(GroupRiseMute, GroupRiseMute.group_uuid == Subscriber.group_uuid)
            .where(Subscriber.enabled.is_(True), Entry.uid == player.uid).order_by(Entry.id)
            .with_for_update(of=Entry))).all()
    for change in changes:
        audience = []
        is_rise = _is_rise(change.kind, change.old, change.new)
        level_one_open = change.kind == 3 and _login_is_in_window(login_window_override, change.new, now)
        for sub, item, muted_group in rows:
            if is_rise and muted_group is not None and not sub.private:
                continue
            if item.paused or not eligible(item.notice, change.kind, change.old, change.new, level_one_open=level_one_open):
                continue
            if change.kind == 3:
                baseline = item.login_baseline if item.login_baseline is not None else change.old
                cooldown = 60 if item.notice % 10 == 3 else config.notice_cd_min * 60
                if change.new - baseline < cooldown:
                    item.login_baseline = baseline
                    continue
                item.login_baseline = change.new
            audience.append(dict(owner=sub.user_uuid, group=None if sub.private else sub.group_uuid,
                                 mention=bool(item.notice // 10 % 10)))
        if audience:
            data = dict(uid=player.uid, version=player.version, kind=change.kind, old=change.old,
                        new=change.new, recipients=audience)
            db.add(PendingChange(event_key=f"cn/{player.uid}/{player.version}/{change.kind}", observed_at=now, payload=data))


async def stage_verification(db, ticket, now):
    if not get_driver().config.superusers:
        return
    event = VERIFICATION_PREFIX + ticket.token
    if await db.scalar(select(PendingChange.id).filter_by(event_key=event)):
        return
    if await db.scalar(select(delivery.Delivery.id).filter_by(source=VERIFICATION_SOURCE, event_key=event)):
        return
    db.add(PendingChange(
        event_key=event, observed_at=now,
        # Legacy workers safely discard candidates without rank recipients after a rollback.
        payload=dict(account=ticket.account, session=ticket.session, attempt=ticket.token, request=ticket.request_id,
                     recipients=[]),
    ))


def _verification_admins():
    destinations = []
    for bot in get_bots().values():
        if isinstance(bot, QQBot):
            protocol = "qq"
            prefix = f"qq:{bot.self_id}:"
            addresses = [entry[len(prefix):] for entry in bot.config.superusers
                         if entry.startswith(prefix) and len(entry) > len(prefix)]
        elif isinstance(bot, OneBot):
            protocol = "onebot.v11"
            addresses = [entry for entry in bot.config.superusers if entry.isdecimal()]
        else:
            continue
        try:
            check_push_protocol("arena", protocol)
        except PushDisabled:
            continue
        destinations.extend(PrivateDestination(bot, address) for address in addresses)
    return sorted(destinations, key=lambda item: (not isinstance(item.bot, QQBot), item.bot.self_id, item.address))


async def _verification_status(db, payload, now):
    account = await db.get(QueryAccount, payload["account"])
    if account is None or account.session_key != payload["session"]:
        return "closed"
    if account.pause_reason == "verification":
        request = await db.get(ProfileRequest, payload["request"])
        return "ready" if request is not None and request.state == "verification" else "closed"
    if account.expires <= now or account.token != payload["attempt"] or account.request_id != payload["request"]:
        return "closed"
    return "ready" if account.challenge_code and account.solution is None else "waiting"


async def _prepare_verification(key):
    try:
        dest, _ = await _preflight(_verification_admins())
    except PushUnavailable:
        dest = None
    async with identity.get_session() as db, db.begin():
        await serialize_sqlite(db)
        change = await db.get(PendingChange, key, with_for_update=True)
        if change is None:
            return
        now = int(time.time())
        expires = change.observed_at + VALID_SECONDS
        status = await _verification_status(db, change.payload, now)
        if expires <= now or status == "closed":
            await db.delete(change)
        elif status == "ready" and dest is not None:
            if isinstance(dest.bot, QQBot):
                who = proof.OfficialIdentity(dest.bot.self_id, dest.address)
                admin_key = ProviderKey.official(who, "user")
            else:
                admin_key = ProviderKey.onebot("user", dest.address)
            target = await resolve(db, admin_key)
            payload = dict(change.payload, sender=dest.sender, recipient=dest.address)
            await delivery.enqueue(db, target, VERIFICATION_SOURCE, change.event_key, payload, now, expires, kind="user")
            await db.delete(change)


async def prepare_pending():
    async with identity.get_session() as db:
        entries = (await db.execute(
            select(PendingChange.id, PendingChange.event_key).order_by(
                PendingChange.event_key.startswith(VERIFICATION_PREFIX).desc(), PendingChange.id
            ).limit(100)
        )).all()
    for key, event in entries:
        if event.startswith(VERIFICATION_PREFIX):
            await _prepare_verification(key)
            continue
        async with identity.get_session() as db, db.begin():
            await serialize_sqlite(db)
            change = await db.get(PendingChange, key, with_for_update=True)
            if change is None:
                continue
            expires = change.observed_at + VALID_SECONDS
            if expires > time.time():
                groups = defaultdict(dict)
                for member in change.payload["recipients"]:
                    target = ("group", member["group"]) if member["group"] else ("user", member["owner"])
                    groups[target][member["owner"]] = member["mention"]
                targets = defaultdict(dict)
                for (kind, original), audience in sorted(groups.items()):
                    target = await active(db, original, kind)
                    targets[kind, target].update(audience)
                data = {k: v for k, v in change.payload.items() if k != "recipients"}
                for (kind, target), audience in targets.items():
                    await delivery.enqueue(db, target, SOURCE, change.event_key, dict(data, audience=audience),
                                           change.observed_at, expires, kind=kind)
            await db.delete(change)


async def _alias(db, user, provider, scope):
    return await db.scalar(select(ProviderAlias.external).filter_by(kind="user", subject=user, provider=provider, scope=scope))


async def _private_address(db, user):
    sub = await db.get(Subscriber, user)
    if sub is None or not sub.private or not sub.enabled:
        raise PushDisabled("本人已取消私聊推送。")
    if sub.private_app:
        check_push_protocol("arena", "qq")
        address = await _alias(db, user, "qq", ProviderKey.official_user_scope(sub.private_app, None))
        bot = get_bots().get(sub.private_app)
        if not address or not isinstance(bot, QQBot):
            raise PushUnavailable("所选应用缺少已核验的好友地址或 Bot 当前离线。")
        return [PrivateDestination(bot, address)]
    check_push_protocol("arena", "onebot.v11")
    number = await _alias(db, user, "onebot", "")
    choices = [PrivateDestination(bot, number) for bot in sorted(connected_onebots(), key=lambda b: b.self_id)] if number else []
    if not choices:
        raise PushUnavailable("缺少可用的 OneBot 好友投递端。")
    return choices


async def _destinations(db, target, kind, verification=None):
    if verification is not None:
        for dest in _verification_admins():
            if dest.sender == verification["sender"] and dest.address == verification["recipient"]:
                return [dest]
        raise PushUnavailable("超管验证提醒的私聊入口暂不可用。")
    if kind == "user":
        return await _private_address(db, target)
    return [await group_destination(await group_address(db, target), feature="arena")]


async def _preflight(destinations):
    unavailable = False
    for dest in destinations:
        if not isinstance(dest, PrivateDestination):
            return dest, await dest.proactive_state()
        if isinstance(dest.bot, QQBot):
            return dest, "send"  # C2C reports the user's proactive permission in the POST result.
        try:
            friends = await dest.bot.get_friend_list()
        except (ActionFailed, ApiNotAvailable, NetworkError, OSError):
            unavailable = True
            continue
        if any(str(friend["user_id"]) == dest.address for friend in friends):
            return dest, "send"
    if unavailable:
        raise PushUnavailable("暂时无法核实 OneBot 好友关系。")
    raise PushUnavailable("所选 OneBot 与订阅人没有好友关系。")


async def _message(db, row, dest, now):
    data = row.payload
    level_one_open = False
    if data["kind"] == 3:
        settings = await db.get(ArenaControl, 1)
        override = settings.login_window_override if settings is not None else None
        level_one_open = _login_is_in_window(override, data["new"], now)
    room = row.target_uuid if row.target_kind == "group" else None
    if room and _is_rise(data["kind"], data["old"], data["new"]) and await db.get(GroupRiseMute, room):
        return None
    owners = {}
    for original, mention in data["audience"].items():
        owner = await active(db, original, "user", lock=False)
        owners[owner] = owners.get(owner, False) or mention
    query = (select(Subscriber, Entry).join(Entry, Entry.owner == Subscriber.user_uuid)
             .where(Subscriber.user_uuid.in_(owners), Subscriber.enabled.is_(True), Entry.uid == data["uid"])
             .order_by(Entry.id))
    names, mentions = [], []
    for sub, item in await db.execute(query):
        if sub.private != (room is None) or (room and sub.group_uuid != room):
            continue
        if item.paused or item.since_version >= data["version"] or not eligible(
            item.notice, data["kind"], data["old"], data["new"], level_one_open=level_one_open,
        ):
            continue
        if not await is_allowed(db, PLUGIN, user=sub.user_uuid, group=room):
            continue
        names.append(item.name)
        if room and owners[sub.user_uuid] and item.notice // 10 % 10:
            number = await _alias(db, sub.user_uuid, "onebot", "")
            member = number
            if isinstance(dest.bot, QQBot):
                scope = ProviderKey.official_user_scope(dest.bot.self_id, dest.address)
                member = await _alias(db, sub.user_uuid, "qq", scope)
                if member is None and number:
                    member = await proof.member_for_qq(number, dest.route)
            if member:
                mentions.append(member)
    if not names:
        return None
    old, new = data["old"], data["new"]
    if data["kind"] == 3:
        line = f"上线了！[{datetime.fromtimestamp(new, SHANGHAI):%H:%M}]"
    else:
        label = "jjc" if data["kind"] == 1 else "pjjc"
        line = f"{label}: {old}->{new} [{'▲' if new < old else '▽'}{abs(new-old)}]"
    text = "、".join(dict.fromkeys(names)) + "\n" + line
    if isinstance(dest.bot, QQBot):
        return QQMessage([QQSegment.text(text), *(QQSegment.mention_user(m) for m in dict.fromkeys(mentions))])
    return Message([MessageSegment.text(text), *(MessageSegment.at(m) for m in dict.fromkeys(mentions))])


async def _deliver(key, target, kind, source=SOURCE):
    try:
        async with identity.get_session() as db:
            verification = None
            if source == VERIFICATION_SOURCE:
                row = await db.get(delivery.Delivery, key)
                if row is None:
                    return
                verification = row.payload
            options = await _destinations(db, target, kind, verification)
        dest, outcome = await _preflight(options)
    except (PushUnavailable, PushDisabled):
        return
    async with identity.get_session() as db, db.begin():
        if await active(db, target, kind) != target:
            return
        now = int(time.time())
        row = await db.scalar(delivery.due(source, now, kind=kind).filter_by(id=key, target_uuid=target).with_for_update())
        if row is None:
            return
        try:
            verification = row.payload if source == VERIFICATION_SOURCE else None
            choices = await _destinations(db, target, kind, verification)
        except PushUnavailable:
            return
        except PushDisabled:
            row.ready_at = None
            return
        if not any(c.bot is dest.bot and c.address == dest.address for c in choices):
            return
        if verification is not None:
            status = await _verification_status(db, verification, now)
            if status == "waiting":
                return
            message = None
            if status == "ready":
                message = QQMessage(VERIFICATION_TEXT) if isinstance(dest.bot, QQBot) else Message(VERIFICATION_TEXT)
        else:
            message = await _message(db, row, dest, now)
        if message is None:
            row.ready_at = None
            return
        attempts = await delivery.claim(db, [row], dest.sender, now, outcome)
    if not attempts:
        return
    state, ack = await dest.send_with_receipt(message)
    if state == "uncertain":
        logger.warning(f"竞技场推送回执待核对 delivery={key} sender={dest.sender}")
    else:
        await delivery.settle(target, attempts, state, ack, int(time.time()), kind=kind)


async def deliver_pending():
    await prepare_pending()
    rows = []
    async with identity.get_session() as db:
        d = delivery.Delivery
        for source in (VERIFICATION_SOURCE, SOURCE):
            due = await db.execute(delivery.due(source, int(time.time()), kind=None)
                .with_only_columns(d.id, d.target_uuid, d.target_kind).order_by(d.id))
            rows.extend((source, key, target, kind) for key, target, kind in due)
    for source, key, target, kind in rows:
        try:
            await _deliver(key, target, kind, source)
        except Exception:
            logger.exception(f"处理竞技场投递失败 delivery={key}")


async def private_status(user):
    async with identity.get_session() as db:
        try:
            choices = await _private_address(db, user)
        except (PushUnavailable, PushDisabled) as exc:
            return str(exc)
        d, attempt = delivery.Delivery, delivery.DeliveryAttempt
        last = await db.scalar(select(attempt.state).join(d, d.id == attempt.delivery_id)
                    .where(d.source == SOURCE, d.target_kind == "user", d.target_uuid == user,
                           attempt.sender.in_([c.sender for c in choices])).order_by(attempt.id.desc()).limit(1))
    try:
        await _preflight(choices)
    except PushUnavailable as exc:
        return str(exc)
    if last in ("blocked", "failed"):
        return "最近一次私聊被平台拒绝，请核对好友关系和允许主动消息开关。"
    if last == "uncertain":
        return "最近一次私聊回执待核对。"
    return None
