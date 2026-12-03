"""Database-owned B-server profile requests, fenced account leases and ranking observations."""
import json
from dataclasses import dataclass
from datetime import timezone
from uuid import uuid4

from sqlalchemy import delete, func, select

from src.plugins.platform_adapter import identity
from src.plugins.priconne.credentials import decrypt_password, encrypt_password
from src.plugins.priconne.orm.arena import ArenaControl, Entry, Player, ProfileRequest, QueryAccount, RankChange, Subscriber
from .notifications import stage, stage_verification
from .subscriptions import control, game_day, login_window_at

LEASE_SECONDS = 24
RESULT_SECONDS = 300
LIVE = ("queued", "running", "waiting")


async def _now(db, supplied):
    if supplied is not None:
        return supplied
    connection = await db.connection(bind_arguments={"mapper": ArenaControl})
    # PostgreSQL CURRENT_TIMESTAMP is fixed before the queue lock is acquired.
    clock = func.clock_timestamp() if connection.dialect.name == "postgresql" else func.current_timestamp()
    stamp = await connection.scalar(select(clock))
    return int((stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).timestamp())


@dataclass(frozen=True)
class Ticket:
    account: str
    worker: str
    session: str
    token: str
    request_id: int
    uid: int


@dataclass(frozen=True)
class Change:
    kind: int
    old: int
    new: int


async def _submit(db, uid, priority, now, interval=None):
    row = await db.scalar(select(ProfileRequest).filter_by(uid=uid).where(ProfileRequest.state.in_(LIVE)))
    if row:
        row.priority = min(row.priority, priority)
        if interval is not None:
            row.interval = interval
    else:
        row = ProfileRequest(uid=uid, priority=priority, state="queued", created_at=now, interval=interval)
        db.add(row)
        await db.flush()
    return row.id


async def submit(uid, priority, *, now=None):
    async with identity.get_session() as db, db.begin():
        await control(db)
        return await _submit(db, uid, priority, await _now(db, now))


def _clear(account):
    account.request_id = account.token = None
    account.challenge_code = account.challenge_data = account.solution = None


async def _release(db, account, now):
    if account.request_id is not None:
        row = await db.get(ProfileRequest, account.request_id)
        if row.state in LIVE:
            if now - row.created_at > RESULT_SECONDS:
                row.state, row.finished_at = "timeout", now
            else:
                row.state = "queued"
    _clear(account)
    account.expires = 0


async def claim(key, worker, *, now=None):
    async with identity.get_session() as db, db.begin():
        await control(db)
        now = await _now(db, now)
        for old in await db.scalars(select(QueryAccount).where(QueryAccount.expires <= now, QueryAccount.request_id.is_not(None))):
            await _release(db, old, now)
        account = await db.get(QueryAccount, key)
        if account is None:
            account = QueryAccount(key=key, worker=worker, session_key=uuid4().hex, expires=0)
            db.add(account)
        if account.expires > now and account.worker != worker:
            return None
        if account.expires <= now:
            account.worker, account.session_key = worker, uuid4().hex
        if account.request_id is not None:
            return None  # Only the running task may renew this lease.
        if account.expires <= now + LEASE_SECONDS // 2:
            account.expires = now + LEASE_SECONDS
        if account.pause_reason:
            return None
        row = await db.scalar(select(ProfileRequest).filter_by(state="queued").order_by(ProfileRequest.priority, ProfileRequest.id).limit(1))
        if row is None:
            return None
        if now - row.created_at > RESULT_SECONDS:
            row.state, row.finished_at = "timeout", now
            return None
        row.state = "running"
        account.request_id, account.token = row.id, uuid4().hex
        return Ticket(key, worker, account.session_key, account.token, row.id, row.uid)


async def _owned(db, ticket, now):
    return await db.scalar(select(QueryAccount).filter_by(key=ticket.account, worker=ticket.worker, token=ticket.token,
                           request_id=ticket.request_id).where(QueryAccount.expires > now))


async def load_login_credentials(ticket, *, now=None) -> tuple[str, str] | None:
    async with identity.get_session() as db:
        account = await _owned(db, ticket, await _now(db, now))
        if account is None or account.login_credentials_encrypted is None:
            return None
        saved = json.loads(decrypt_password(account.login_credentials_encrypted))
    if not isinstance(saved, list) or len(saved) != 2 or not all(isinstance(item, str) and item for item in saved):
        raise ValueError("竞技场保存的登录凭据格式无效")
    return saved[0], saved[1]


async def save_login_credentials(ticket, credentials: tuple[str, str] | None, *, now=None) -> bool:
    encrypted = encrypt_password(json.dumps(credentials)) if credentials is not None else None
    async with identity.get_session() as db, db.begin():
        await control(db)
        account = await _owned(db, ticket, await _now(db, now))
        if account is None:
            return False
        account.login_credentials_encrypted = encrypted
        return True


async def heartbeat(ticket):
    async with identity.get_session() as db, db.begin():
        await control(db)
        now = await _now(db, None)
        account = await _owned(db, ticket, now)
        if account:
            account.expires = now + LEASE_SECONDS
        return account is not None


async def release(worker):
    async with identity.get_session() as db, db.begin():
        await control(db)
        now = await _now(db, None)
        for account in await db.scalars(select(QueryAccount).filter_by(worker=worker)):
            await _release(db, account, now)


async def _observe(db, row, info, now, login_window_override):
    player = await db.get(Player, row.uid)
    day = game_day(now)
    if player is None:
        db.add(Player(uid=row.uid, profile=info, version=1, game_day=day, rises=[0, 0], observed_at=now))
        return []
    rises = list(player.rises) if player.game_day == day else [0, 0]
    changes = []
    for kind, field in enumerate(("arena_rank", "grand_arena_rank", "last_login_time"), 1):
        old, new = player.profile[field], info[field]
        if old == new:
            continue
        changes.append(Change(kind, old, new))
        if kind < 3:
            db.add(RankChange(uid=row.uid, version=player.version+1, kind=kind, observed_at=now, old=old, new=new))
            rises[kind-1] += int(new < old)
    player.version += 1
    player.profile, player.rises, player.game_day = info, rises, day
    player.observed_at = now
    if changes:
        await stage(db, player, changes, now, login_window_override)
    return changes


async def finish(ticket, profile=None, *, state="ok", pause=False, duration=None, now=None):
    async with identity.get_session() as db, db.begin():
        queue = await control(db)
        now = await _now(db, now)
        account = await _owned(db, ticket, now)
        if account is None:
            return None
        row = await db.get(ProfileRequest, ticket.request_id)
        changes = await _observe(db, row, profile, now, queue.login_window_override) if state == "ok" else []
        if duration is not None and row.interval is not None and queue.average_seconds is not None:
            queue.average_seconds = queue.average_seconds * 0.8 + max(duration, 0.1) * 0.2
        row.state, row.result, row.finished_at = state, profile, now
        _clear(account)
        account.pause_reason = state if pause else None
        if account.pause_reason == "verification":
            await stage_verification(db, ticket, now)
        return changes


async def result(request_id):
    async with identity.get_session() as db:
        row = await db.get(ProfileRequest, request_id)
        if row is None:
            return "timeout", None
        return ("verification" if row.state == "waiting" else row.state), row.result


async def challenge(ticket, fields, *, now=None):
    async with identity.get_session() as db, db.begin():
        await control(db)
        now = await _now(db, now)
        account = await _owned(db, ticket, now)
        if account is None:
            return None
        account.challenge_code = uuid4().hex
        account.challenge_data = fields
        account.solution = None
        row = await db.get(ProfileRequest, ticket.request_id)
        row.state = "waiting"
        await stage_verification(db, ticket, now)
        return account.challenge_code


async def pending_checks():
    async with identity.get_session() as db:
        now = await _now(db, None)
        rows = await db.scalars(select(QueryAccount).where(QueryAccount.pause_reason.is_not(None) |
                              ((QueryAccount.expires > now) & QueryAccount.challenge_code.is_not(None))))
        return [(r.key, r.request_id, r.challenge_code, r.challenge_data) for r in rows]


async def answer(code, solution, *, now=None):
    async with identity.get_session() as db, db.begin():
        await control(db)
        account = await db.scalar(select(QueryAccount).filter_by(challenge_code=code)
                                  .where(QueryAccount.expires > await _now(db, now), QueryAccount.solution.is_(None)))
        if account is None:
            return False
        account.solution = solution
        return True


async def take_answer(ticket, *, now=None):
    async with identity.get_session() as db, db.begin():
        await control(db)
        account = await _owned(db, ticket, await _now(db, now))
        if account is None:
            raise ValueError("验证任务已过期")
        if account.solution is not None:
            value = account.solution
            account.solution = account.challenge_code = account.challenge_data = None
            row = await db.get(ProfileRequest, ticket.request_id)
            row.state = "running"
            return value


async def resume(key):
    async with identity.get_session() as db, db.begin():
        await control(db)
        row = await db.get(QueryAccount, key)
        if row and row.pause_reason:
            row.pause_reason, row.expires = None, 0
            return True
        return False


async def availability():
    async with identity.get_session() as db:
        now = await _now(db, None)
        rows = list(await db.scalars(select(QueryAccount).where(QueryAccount.expires > now)))
        if any(not a.pause_reason and not a.challenge_code for a in rows):
            return "ready"
        if any(a.challenge_code or a.pause_reason == "verification" for a in rows):
            return "verification"
        return "auth" if rows else "unavailable"


async def schedule(refresh, notice_cd, account_count, *, now=None):
    """Admit each UID once across schedulers. Keep the earliest interval requested by its subscribers."""
    async with identity.get_session() as db, db.begin():
        queue = await control(db)
        now = await _now(db, now)
        level_one_open = login_window_at(queue.login_window_override, now).contains(now)
        await db.execute(delete(ProfileRequest).where(ProfileRequest.finished_at < now-RESULT_SECONDS))
        rows = await db.scalars(select(Entry).join(Subscriber, Entry.owner == Subscriber.user_uuid).where(Subscriber.enabled.is_(True)))
        intervals = {}
        for item in rows:
            if item.paused:
                continue
            if item.notice // 1000:
                interval = refresh
            else:
                level = item.notice % 10
                if not level or (level == 1 and not level_one_open):
                    continue
                interval = 60 if level == 3 else max(60, notice_cd * 60)
            intervals[item.uid] = min(intervals.get(item.uid, interval), interval)
        if not intervals:
            return
        observed = dict((await db.execute(select(Player.uid, Player.observed_at).where(Player.uid.in_(intervals)))).all())
        last = dict((await db.execute(select(ProfileRequest.uid, func.max(ProfileRequest.finished_at))
                    .where(ProfileRequest.uid.in_(intervals), ProfileRequest.interval.is_not(None))
                    .group_by(ProfileRequest.uid))).all())
        pending = set(await db.scalars(select(ProfileRequest.uid).where(ProfileRequest.state.in_(LIVE))))
        # Bound queued background work as well as actual per-account concurrency.
        if queue.average_seconds is None:
            queue.average_seconds = refresh
        capacity = int(refresh / max(queue.average_seconds, 0.1) * account_count * 0.8)
        slots = max(0, min(account_count * 3, capacity + account_count) - len(pending))
        due = {uid: max(observed.get(uid, 0), last.get(uid) or 0) + interval for uid, interval in intervals.items()}
        for when, uid in sorted((at, uid) for uid, at in due.items()):
            if when > now:
                break
            if uid in pending:
                await _submit(db, uid, 10, now, intervals[uid])
            elif slots:
                await _submit(db, uid, 10, now, intervals[uid])
                slots -= 1
