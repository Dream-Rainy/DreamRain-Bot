"""Personal game accounts and fenced ownership of a clan battle collection session."""
import asyncio
import json
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from nonebot import logger
from sqlalchemy import delete, func, select, update

from src.platform_identity import ProviderAlias, active, serialize_sqlite
from src.plugins.platform_adapter import identity
from .credentials import CredentialKeyError, PASSWORD_ENCRYPTED_FIELD, decrypt_password, encrypt_password
from src.game_account_models import GameCredential, GameMonitor, ImportedCredential, LoginChallenge


LEASE_SECONDS = 90


@dataclass(frozen=True)
class Lease:
    room: str
    owner: str
    ref: str
    token: str
    period: int
    sender: str | None
    announce_start: bool = False


def _seal(data):
    payload = dict(data)
    if password := payload.pop("password", None):
        payload[PASSWORD_ENCRYPTED_FIELD] = encrypt_password(password)
    if access_key := payload.pop("access_key", None):
        payload["access_key_encrypted"] = encrypt_password(access_key)
    return payload


async def _save_account(db, owner, data, uid, *, replace, first):
    row = await db.scalar(select(GameCredential).filter_by(owner=owner, uid=uid))
    if row is None:
        preferred = first and not await db.scalar(select(GameCredential.ref).filter_by(owner=owner).limit(1))
        row = GameCredential(ref=str(uuid4()), owner=owner, uid=uid, preferred=preferred,
                             name=data.get("user_name") or "", payload=_seal(data))
        db.add(row)
        await db.flush()
    elif replace:
        row.payload = _seal(data)
        row.name = data.get("user_name") or row.name
    return row.ref


async def bind(owner, data, uid, access_key):
    async with identity.get_session() as db, db.begin():
        owner = await active(db, owner, "user")
        return await _save_account(db, owner, {**data, "uid": str(uid), "access_key": access_key},
                                   str(uid), replace=True, first=True)


async def choices(owner):
    async with identity.get_session() as db, db.begin():
        owner = await active(db, owner, "user", lock=False)
        return (await db.execute(select(GameCredential.ref, GameCredential.uid, GameCredential.name, GameCredential.preferred)
                                 .filter_by(owner=owner).order_by(GameCredential.uid))).all()


async def select_default(owner, ref):
    async with identity.get_session() as db, db.begin():
        owner = await active(db, owner, "user")
        row = await db.get(GameCredential, ref)
        if not row or row.owner != owner:
            raise ValueError("只能选择自己的会战账号。")
        await db.execute(update(GameCredential).where(GameCredential.owner == owner).values(preferred=False))
        row.preferred = True


async def login_data(ref):
    async with identity.get_session() as db:
        data = dict((await db.get_one(GameCredential, ref)).payload)
    if token := data.pop("access_key_encrypted", None):
        data["access_key"] = decrypt_password(token)
    return data


async def refresh(ref, uid, access_key, name, *, lease=None):
    async with identity.get_session() as db, db.begin():
        await serialize_sqlite(db)
        if lease:
            current = await db.get(GameMonitor, lease.room, with_for_update=True)
            if not current or current.token != lease.token or current.deadline <= time.time() or current.credential != ref:
                raise ValueError("监控领取已失效。")
        row = await db.get_one(GameCredential, ref, with_for_update=True)
        if row.uid != str(uid) and not row.uid.startswith("login:"):
            raise ValueError("登录返回的游戏账号与监控凭据不一致。")
        row.uid = str(uid)
        row.name = name or row.name
        row.payload = {**row.payload, "uid": str(uid), "access_key_encrypted": encrypt_password(access_key)}


def _new_monitor(room):
    return GameMonitor(room=room, wanted=False, reason="", deadline=0, snapshot={})


async def _import_account(path):
    number = path.stem
    async with identity.get_session() as db, db.begin():
        owner = await identity.verified_user(db, number=number)
        if await db.get(ImportedCredential, number):
            return
        records = json.loads(await asyncio.to_thread(path.read_text, encoding="utf-8"))
        if not isinstance(records, list) or not records:
            raise ValueError("旧会战凭据文件缺少账号列表。")
        prior = await db.scalar(select(GameCredential).filter_by(owner=owner, preferred=True))
        for i, data in enumerate(records):
            if not isinstance(data, dict) or not (data.get("uid") or data.get("account")):
                raise ValueError("旧会战凭据缺少游戏账号标识。")
            uid = str(data.get("uid") or "login:" + data["account"])
            await _save_account(db, owner, data, uid, replace=False, first=i == 0)
            if i == 0 and prior and prior.uid != uid:
                prior.preferred = False
        db.add(ImportedCredential(number=number))


async def import_legacy(directory: Path, registry, period_id):
    for path in sorted(directory.glob("*.json")):
        if not path.stem.isascii() or not path.stem.isdecimal():
            continue
        try:
            await _import_account(path)
        except (CredentialKeyError, OSError, ValueError) as exc:
            logger.warning(f"旧会战凭据尚未导入，文件={path.name}，原因={type(exc).__name__}")
    for number, info in registry.items():
        async with identity.get_session() as db, db.begin():
            room = await identity.verified_group(db, number=str(number))
            row = await db.get(GameMonitor, room, with_for_update=True)
            if row is not None and row.reason != "缺少个人游戏凭据。":
                continue
            if row is None:
                row = _new_monitor(room)
                row.snapshot = info.get("snapshot") or {}
                row.summary = info.get("summary")
                row.period = row.snapshot.get("clan_battle_id") or period_id
                row.sender = str(info["self_id"]) if info.get("self_id") else None
                db.add(row)
            if not info.get("qq_id"):
                row.reason = "只有历史快照，缺少监控人。"
                continue
            row.owner = await identity.verified_user(db, number=str(info["qq_id"]))
            row.credential = await db.scalar(select(GameCredential.ref).filter_by(owner=row.owner, preferred=True))
            row.wanted = bool(row.credential)
            row.reason = "" if row.wanted else "缺少个人游戏凭据。"


async def configure(room, owner, period, sender, *, claim_worker=False):
    async with identity.get_session() as db, db.begin():
        room = await active(db, room, "group")
        owner = await active(db, owner, "user")
        ref = await db.scalar(select(GameCredential.ref).filter_by(owner=owner, preferred=True))
        if ref is None:
            raise ValueError(
                "请本人前往管理后台「个人工具 → 公主连结会战」或私聊发送【绑定账号 账号 密码】绑定账号，已有多个账号时请先选择默认账号。"
            )
        row = await db.get(GameMonitor, room, with_for_update=True)
        if row is None:
            row = _new_monitor(room)
            db.add(row)
        new_start = not row.wanted or row.period != period
        if not new_start and row.credential != ref:
            raise ValueError("本期已有监控，请监控人或管理员先取消。")
        if row.owner and row.owner != owner and row.snapshot and "monitor_owner_uuid" not in row.snapshot:
            row.snapshot = {**row.snapshot, "monitor_owner_uuid": row.owner}
        if row.period != period:
            row.token, row.deadline = None, 0
        row.wanted, row.owner, row.credential, row.period, row.sender = True, owner, ref, period, str(sender)
        if not row.token:
            row.reason = ""
        if claim_worker:
            # Claim before committing the request so background recovery cannot take its notification.
            await db.flush()
            return await _claim(db, room, period, int(time.time()), announce_start=new_start)


async def monitor_for(room):
    async with identity.get_session() as db, db.begin():
        if str(room).isdecimal():
            room = await db.scalar(select(ProviderAlias.subject).filter_by(
                kind="group", provider="onebot", scope="", external=str(room)))
            if not room:
                return None
        room = await active(db, room, "group", lock=False)
        row = await db.get(GameMonitor, room)
        if row:
            db.expunge(row)
        return row


async def broadcast_targets(period, *, summary=False):
    """Keep the original numeric report directory for groups that have a OneBot alias."""
    if summary:
        sender = GameMonitor.summary["self_id"].as_string()
        due = GameMonitor.summary["period_id"].as_integer() == period
    else:
        sender = GameMonitor.sender
        due = GameMonitor.wanted.is_(True) & (GameMonitor.period == period)
    query = (select(GameMonitor.room, ProviderAlias.external, sender)
             .outerjoin(ProviderAlias, (ProviderAlias.subject == GameMonitor.room) & (ProviderAlias.kind == "group")
                        & (ProviderAlias.provider == "onebot") & (ProviderAlias.scope == ""))
             .where(due))
    async with identity.get_session() as db:
        return {int(number) if number else room: bot_id for room, number, bot_id in await db.execute(query)}


async def ready_groups(period, now):
    async with identity.get_session() as db:
        return list(await db.scalars(select(GameMonitor.room).where(GameMonitor.wanted.is_(True),
                    GameMonitor.credential.is_not(None), GameMonitor.period == period, GameMonitor.deadline <= now)))


async def claim(room, period, *, now=None):
    now = int(time.time()) if now is None else now
    async with identity.get_session() as db, db.begin():
        return await _claim(db, room, period, now)


async def _claim(db, room, period, now, *, announce_start=False):
    token = str(uuid4())
    row = (await db.execute(update(GameMonitor).where(
        GameMonitor.room == room, GameMonitor.wanted.is_(True), GameMonitor.credential.is_not(None),
        GameMonitor.period == period, GameMonitor.deadline <= now,
    ).values(token=token, deadline=now + LEASE_SECONDS, reason="正在恢复监控。").returning(
        GameMonitor.owner, GameMonitor.credential, GameMonitor.sender))).one_or_none()
    return Lease(room, row.owner, row.credential, token, period, row.sender, announce_start) if row else None


async def _with_lease(lease, values, now):
    async with identity.get_session() as db, db.begin():
        changed = await db.execute(update(GameMonitor).where(
            GameMonitor.room == lease.room, GameMonitor.token == lease.token, GameMonitor.wanted.is_(True),
            GameMonitor.period == lease.period, GameMonitor.deadline > now).values(**values))
        return changed.rowcount == 1


async def renew(lease):
    now = int(time.time())
    return await _with_lease(lease, {"deadline": now + LEASE_SECONDS}, now)


async def checkpoint(lease, snapshot, *, now=None, summary=None):
    values = {"snapshot": snapshot, "reason": ""}
    if summary:
        values["summary"] = summary
    return await _with_lease(lease, values, int(time.time()) if now is None else now)


async def release(lease):
    now = int(time.time())
    return await _with_lease(lease, {"token": None, "deadline": 0, "reason": "等待恢复监控。"}, now)


async def mark(lease, reason, *, stop=False, retry=False):
    now = int(time.time())
    values = {"reason": reason}
    if stop or retry:
        values.update(wanted=not stop, token=None, deadline=now + 60 if retry else 0)
    return await _with_lease(lease, values, now)


async def cancel(room, actor, *, admin):
    async with identity.get_session() as db, db.begin():
        room = await active(db, room, "group")
        actor = await active(db, actor, "user")
        row = await db.get(GameMonitor, room, with_for_update=True)
        if row is None:
            raise ValueError("本群未曾开过出刀监控。")
        if not admin and row.owner != actor:
            raise ValueError("只有监控人或群管理员可以取消。")
        row.wanted, row.token, row.deadline, row.reason = False, None, 0, "监控已取消。"


def _unrestored(now):
    return GameMonitor.wanted.is_(True), GameMonitor.deadline <= now


def _unrestored_scope(now):
    return select(
        GameMonitor.room, GameMonitor.period, GameMonitor.sender, GameMonitor.token, GameMonitor.deadline,
    ).where(*_unrestored(now)).order_by(GameMonitor.room)


async def preview_unrestored(now):
    async with identity.get_session() as db:
        return tuple(tuple(row) for row in await db.execute(_unrestored_scope(now)))


async def stop_unrestored(now, *, expected=None):
    async with identity.get_session() as db, db.begin():
        conditions = _unrestored(now)
        if expected is not None:
            await serialize_sqlite(db)
            current = tuple(tuple(row) for row in await db.execute(_unrestored_scope(now).with_for_update()))
            if current != expected:
                raise ValueError("过期监控范围已变化，请重新预览。")
            conditions += (GameMonitor.room.in_([row[0] for row in current]),)
        stopped = await db.execute(update(GameMonitor).where(
            *conditions,
        ).values(wanted=False, token=None, deadline=0, reason="监控未恢复，已由管理员停止。")
          .returning(GameMonitor.room, GameMonitor.sender))
        return stopped.all()


async def export_monitors():
    async with identity.get_session() as db:
        return {row.room: {"owner": row.owner, "wanted": row.wanted, "period": row.period,
                           "reason": row.reason, "snapshot": row.snapshot, "summary": row.summary}
                for row in await db.scalars(select(GameMonitor))}


async def open_challenge(owner, scope, attempt, url, *, ttl):
    now = int(time.time())
    token = secrets.token_hex(8)
    async with identity.get_session() as db, db.begin():
        owner = await active(db, owner, "user")
        await db.execute(delete(LoginChallenge).where(LoginChallenge.expires <= now))
        db.add(LoginChallenge(token=token, owner=owner, scope=scope, attempt=attempt, url=url, expires=now+ttl))
    return token


def _pending_challenge_conditions(scope, now):
    return (
        LoginChallenge.scope == scope,
        LoginChallenge.expires > now,
        LoginChallenge.answer.is_(None),
    )


async def pending_challenges(owner, scope):
    async with identity.get_session() as db, db.begin():
        owner = await active(db, owner, "user", lock=False)
        now = int(time.time())
        rows = await db.execute(
            select(LoginChallenge.token, LoginChallenge.url, LoginChallenge.expires)
            .filter_by(owner=owner).where(*_pending_challenge_conditions(scope, now))
        )
        return [(token, url, expires - now) for token, url, expires in rows]


async def _resolve_active_owners(db, owner, *, lock: bool = True) -> list[str]:
    raw_owners = [owner] if isinstance(owner, str) else list(owner)
    resolved: list[str] = []
    for item in raw_owners:
        if not item:
            continue
        canonical = await active(db, item, "user", lock=lock)
        if canonical not in resolved:
            resolved.append(canonical)
    return resolved


async def pending_challenges_for_owner(owner):
    async with identity.get_session() as db, db.begin():
        owners = await _resolve_active_owners(db, owner, lock=False)
        if not owners:
            return []
        now = int(time.time())
        rows = await db.execute(
            select(
                LoginChallenge.token,
                LoginChallenge.url,
                LoginChallenge.expires,
                LoginChallenge.scope,
            )
            .where(
                LoginChallenge.owner.in_(owners),
                LoginChallenge.expires > now,
                LoginChallenge.answer.is_(None),
            )
            .order_by(LoginChallenge.expires.asc())
        )
        return [(token, url, max(0, expires - now), scope) for token, url, expires, scope in rows]


async def count_pending_challenges(scope) -> int:
    async with identity.get_session() as db:
        result = await db.execute(
            select(func.count(LoginChallenge.token)).where(*_pending_challenge_conditions(scope, int(time.time())))
        )
        return result.scalar_one()


async def answer_challenge(owner, scope, token, answer):
    if not answer.strip():
        raise ValueError("验证码不能为空。")
    async with identity.get_session() as db, db.begin():
        owners = await _resolve_active_owners(db, owner, lock=True)
        if not owners:
            raise ValueError("本会话没有对应的待处理验证码。")
        conditions = [
            LoginChallenge.owner.in_(owners),
            LoginChallenge.token == token,
            LoginChallenge.expires > int(time.time()),
            LoginChallenge.answer.is_(None),
        ]
        if scope is not None:
            conditions.append(LoginChallenge.scope == scope)
        result = await db.execute(
            update(LoginChallenge).where(*conditions).values(answer=answer.strip())
        )
        if not result.rowcount:
            raise ValueError("本会话没有对应的待处理验证码。")


async def challenge_answer(token, attempt):
    async with identity.get_session() as db, db.begin():
        return await db.scalar(delete(LoginChallenge).where(
            LoginChallenge.token == token, LoginChallenge.attempt == attempt, LoginChallenge.expires > int(time.time()),
            LoginChallenge.answer.is_not(None)).returning(LoginChallenge.answer))


async def close_challenge(token, attempt):
    async with identity.get_session() as db, db.begin():
        await db.execute(delete(LoginChallenge).filter_by(token=token, attempt=attempt))
