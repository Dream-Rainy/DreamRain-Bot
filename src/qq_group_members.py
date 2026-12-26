"""Passive Official QQ group member observation for bots without group-admin APIs."""
from __future__ import annotations

import time
from typing import Iterable

from nonebot import logger, require

require("nonebot_plugin_orm")
from nonebot_plugin_orm import Model
from sqlalchemy import BigInteger, Boolean, Index, String, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column


OBSERVED_MEMBER_TTL_SECONDS = 30 * 86400
_WRITE_THROTTLE_SECONDS = 300
_MAX_THROTTLE_CACHE = 8192
_QQ_PERMISSION_DENIED_CODES = frozenset(
    {11253, 11254, 11260, 11281, 11282, 304003, 50002}
)

# (app_id, group_openid, member_openid) -> (written_ts, nickname)
_recent_writes: dict[tuple[str, str, str], tuple[int, str | None]] = {}
# (app_id, group_openid) -> (expires_monotonic, {"group_name": str, "member_count": int | None} | None)
_group_info_cache: dict[tuple[str, str], tuple[float, dict[str, object] | None]] = {}
_GROUP_INFO_TTL_SECONDS = 300.0
_GROUP_INFO_NEGATIVE_TTL_SECONDS = 60.0


class ObservedGroupMember(Model):
    __tablename__ = "bot_qq_observed_member"
    __bind_key__ = "priconne"
    __table_args__ = (
        Index(
            "ix_bot_qq_observed_member_group_present",
            "app_id",
            "group_openid",
            "present",
        ),
    )

    app_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    group_openid: Mapped[str] = mapped_column(String(128), primary_key=True)
    member_openid: Mapped[str] = mapped_column(String(128), primary_key=True)
    present: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    nickname: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_seen_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at: Mapped[int] = mapped_column(BigInteger, nullable=False)


TABLES = (ObservedGroupMember.__table__,)


def clear_cache() -> None:
    _recent_writes.clear()
    _group_info_cache.clear()


def is_qq_group_api_unavailable(exc: BaseException) -> bool:
    """Return True only when QQ Open Platform denies or does not expose group-admin APIs."""
    from nonebot.adapters.qq.exception import (
        ActionFailed,
        ApiNotAvailable,
        UnauthorizedException,
    )

    if isinstance(exc, (ApiNotAvailable, UnauthorizedException)):
        return True
    if isinstance(exc, ActionFailed):
        if exc.status_code in {401, 403, 405, 501}:
            return True
        if exc.code in _QQ_PERMISSION_DENIED_CODES:
            return True
    return False


async def record_observed_member(
    app_id: str,
    group_openid: str,
    member_openid: str,
    *,
    present: bool = True,
    nickname: str | None = None,
    now: int | None = None,
    force: bool = False,
) -> None:
    app = str(app_id or "").strip()
    group = str(group_openid or "").strip()
    member = str(member_openid or "").strip()
    if not app or not group or not member:
        return

    ts = int(time.time() if now is None else now)
    clean_nick = str(nickname).strip()[:128] if nickname and str(nickname).strip() else None
    cache_key = (app, group, member)

    if present and not force:
        cached = _recent_writes.get(cache_key)
        if cached is not None:
            last_ts, last_nick = cached
            if ts - last_ts < _WRITE_THROTTLE_SECONDS and (
                clean_nick is None or clean_nick == last_nick
            ):
                return

    from src.plugins.platform_adapter import identity

    try:
        async with identity.get_session() as db, db.begin():
            row = await db.get(ObservedGroupMember, (app, group, member))
            if row is None:
                try:
                    async with db.begin_nested():
                        db.add(
                            ObservedGroupMember(
                                app_id=app,
                                group_openid=group,
                                member_openid=member,
                                present=present,
                                nickname=clean_nick,
                                last_seen_at=ts,
                                updated_at=ts,
                            )
                        )
                        await db.flush()
                except IntegrityError:
                    row = await db.get(ObservedGroupMember, (app, group, member))
            if row is not None:
                row.present = present
                if clean_nick is not None:
                    row.nickname = clean_nick
                if present:
                    row.last_seen_at = max(int(row.last_seen_at or 0), ts)
                row.updated_at = ts
    except (SQLAlchemyError, RuntimeError) as exc:
        logger.debug(f"ObservedGroupMember write skipped: {type(exc).__name__}")
        return

    if not present:
        _recent_writes.pop(cache_key, None)
    else:
        if len(_recent_writes) >= _MAX_THROTTLE_CACHE:
            _recent_writes.clear()
        prev_nick = _recent_writes.get(cache_key, (0, None))[1]
        _recent_writes[cache_key] = (ts, clean_nick if clean_nick is not None else prev_nick)


async def mark_group_members_absent(
    app_id: str,
    group_openid: str,
    *,
    now: int | None = None,
) -> None:
    app = str(app_id or "").strip()
    group = str(group_openid or "").strip()
    if not app or not group:
        return

    ts = int(time.time() if now is None else now)
    for key in [k for k in _recent_writes if k[0] == app and k[1] == group]:
        _recent_writes.pop(key, None)

    from src.plugins.platform_adapter import identity

    try:
        async with identity.get_session() as db, db.begin():
            await db.execute(
                update(ObservedGroupMember)
                .where(
                    ObservedGroupMember.app_id == app,
                    ObservedGroupMember.group_openid == group,
                )
                .values(present=False, updated_at=ts)
            )
    except (SQLAlchemyError, RuntimeError) as exc:
        logger.debug(f"ObservedGroupMember group clear skipped: {type(exc).__name__}")


async def is_observed_group_member(
    app_id: str,
    group_openid: str,
    member_openid: str,
    *,
    ttl_seconds: int = OBSERVED_MEMBER_TTL_SECONDS,
    now: int | None = None,
) -> bool:
    if ttl_seconds <= 0:
        return False
    app = str(app_id or "").strip()
    group = str(group_openid or "").strip()
    member = str(member_openid or "").strip()
    if not app or not group or not member:
        return False

    from src.qq_identity import OfficialIdentity, group_for, store_ready

    if store_ready():
        try:
            route = await group_for(OfficialIdentity(app, "", group))
            if route is not None and route.official_present is False:
                return False
        except Exception:
            pass

    from src.plugins.platform_adapter import identity

    ts = int(time.time() if now is None else now)
    try:
        async with identity.get_session() as db:
            row = await db.get(ObservedGroupMember, (app, group, member))
    except (SQLAlchemyError, RuntimeError):
        return False

    if row is None or not row.present:
        return False
    return (ts - int(row.last_seen_at)) <= ttl_seconds


async def observed_member_nicknames(
    app_id: str,
    group_openid: str,
    member_openids: Iterable[str],
) -> dict[str, str]:
    app = str(app_id or "").strip()
    group = str(group_openid or "").strip()
    targets = sorted({str(m).strip() for m in member_openids if str(m or "").strip()})
    if not app or not group or not targets:
        return {}

    from src.plugins.platform_adapter import identity

    try:
        async with identity.get_session() as db:
            rows = (
                await db.execute(
                    select(
                        ObservedGroupMember.member_openid,
                        ObservedGroupMember.nickname,
                    ).where(
                        ObservedGroupMember.app_id == app,
                        ObservedGroupMember.group_openid == group,
                        ObservedGroupMember.present.is_(True),
                        ObservedGroupMember.member_openid.in_(targets),
                        ObservedGroupMember.nickname.is_not(None),
                    )
                )
            ).all()
    except (SQLAlchemyError, RuntimeError):
        return {}

    return {
        str(openid): str(nick)
        for openid, nick in rows
        if nick and str(nick).strip()
    }


async def list_observed_group_members(
    app_id: str,
    group_openid: str,
    *,
    ttl_seconds: int = OBSERVED_MEMBER_TTL_SECONDS,
    now: int | None = None,
) -> list[str]:
    if ttl_seconds <= 0:
        return []
    app = str(app_id or "").strip()
    group = str(group_openid or "").strip()
    if not app or not group:
        return []

    from src.qq_identity import OfficialIdentity, group_for, store_ready

    if store_ready():
        try:
            route = await group_for(OfficialIdentity(app, "", group))
            if route is not None and route.official_present is False:
                return []
        except Exception:
            pass

    from src.plugins.platform_adapter import identity

    cutoff = int(time.time() if now is None else now) - ttl_seconds
    try:
        async with identity.get_session() as db:
            rows = (
                await db.scalars(
                    select(ObservedGroupMember.member_openid).where(
                        ObservedGroupMember.app_id == app,
                        ObservedGroupMember.group_openid == group,
                        ObservedGroupMember.present.is_(True),
                        ObservedGroupMember.last_seen_at >= cutoff,
                    )
                )
            ).all()
    except (SQLAlchemyError, RuntimeError):
        return []
    return sorted({str(item) for item in rows if item})


def _extract_group_info_fields(raw: object) -> dict[str, object] | None:
    if raw is None:
        return None
    if isinstance(raw, dict):
        name = str(raw.get("group_name") or raw.get("name") or "").strip()
        member_num = raw.get("group_member_num")
    else:
        name = str(
            getattr(raw, "group_name", None) or getattr(raw, "name", None) or ""
        ).strip()
        member_num = getattr(raw, "group_member_num", None)
    count = (
        int(member_num)
        if isinstance(member_num, int) and not isinstance(member_num, bool) and member_num >= 0
        else None
    )
    if not name and count is None:
        return None
    return {"group_name": name, "member_count": count}


async def fetch_qq_group_info(
    qq_bot,
    group_openid: str,
    *,
    ttl_seconds: float = _GROUP_INFO_TTL_SECONDS,
) -> dict[str, object] | None:
    """Fetch Official QQ group name & member count via GET /v2/groups/{group_openid}/info."""
    room = str(group_openid or "").strip()
    if qq_bot is None or not room:
        return None
    app_id = str(getattr(qq_bot, "self_id", "") or "")
    cache_key = (app_id, room)
    now_mono = time.monotonic()
    cached = _group_info_cache.get(cache_key)
    if cached is not None and cached[0] > now_mono:
        return dict(cached[1]) if cached[1] is not None else None

    from pydantic import ValidationError

    parsed: dict[str, object] | None = None
    try:
        if hasattr(qq_bot, "get_group_info"):
            raw = await qq_bot.get_group_info(group_id=room)
            parsed = _extract_group_info_fields(raw)
    except ValidationError:
        # nonebot-adapter-qq's GroupInfoReturn marks optional fields as required;
        # fall back to calling the raw v2 endpoint directly.
        try:
            from nonebot.drivers import Request

            adapter = getattr(qq_bot, "adapter", None)
            request_fn = getattr(qq_bot, "_request", None)
            if adapter is not None and callable(request_fn):
                url = adapter.get_api_base().joinpath("v2", "groups", room, "info")
                raw = await request_fn(Request("GET", url))
                parsed = _extract_group_info_fields(raw)
        except Exception as exc:
            logger.debug(f"Raw QQ group info request failed for {room}: {type(exc).__name__}")
            parsed = None
    except Exception as exc:
        logger.debug(f"QQ get_group_info failed for {room}: {type(exc).__name__}")
        parsed = None

    if len(_group_info_cache) >= _MAX_THROTTLE_CACHE:
        _group_info_cache.clear()
    ttl = ttl_seconds if parsed is not None else _GROUP_INFO_NEGATIVE_TTL_SECONDS
    _group_info_cache[cache_key] = (now_mono + max(1.0, ttl), parsed)
    return dict(parsed) if parsed is not None else None


async def list_observed_user_nicknames() -> dict[tuple[str, str], str]:
    """Return latest non-empty observed nicknames keyed by (app_id, member_openid)."""
    from src.plugins.platform_adapter import identity

    try:
        async with identity.get_session() as db:
            rows = (
                await db.execute(
                    select(
                        ObservedGroupMember.app_id,
                        ObservedGroupMember.member_openid,
                        ObservedGroupMember.nickname,
                        ObservedGroupMember.updated_at,
                    )
                    .where(
                        ObservedGroupMember.nickname.is_not(None),
                        ObservedGroupMember.nickname != "",
                    )
                    .order_by(ObservedGroupMember.updated_at.asc())
                )
            ).all()
    except (SQLAlchemyError, RuntimeError):
        return {}
    result: dict[tuple[str, str], str] = {}
    for app_id, member_openid, nickname, _ in rows:
        clean = str(nickname or "").strip()
        if clean:
            result[(str(app_id), str(member_openid))] = clean
    return result


async def list_observed_groups(app_id: str | None = None) -> list[tuple[str, str]]:
    from src.plugins.platform_adapter import identity

    try:
        async with identity.get_session() as db:
            stmt = (
                select(
                    ObservedGroupMember.app_id,
                    ObservedGroupMember.group_openid,
                )
                .where(ObservedGroupMember.present.is_(True))
                .distinct()
            )
            if app_id:
                stmt = stmt.where(ObservedGroupMember.app_id == str(app_id))
            rows = (await db.execute(stmt)).all()
    except (SQLAlchemyError, RuntimeError):
        return []
    return [(str(app), str(group)) for app, group in rows]


async def list_observed_member_groups(
    app_id: str,
    member_openid: str,
    *,
    ttl_seconds: int = OBSERVED_MEMBER_TTL_SECONDS,
    now: int | None = None,
) -> list[str]:
    if ttl_seconds <= 0:
        return []
    app = str(app_id or "").strip()
    member = str(member_openid or "").strip()
    if not app or not member:
        return []

    from src.plugins.platform_adapter import identity

    cutoff = int(time.time() if now is None else now) - ttl_seconds
    try:
        async with identity.get_session() as db:
            rows = (
                await db.scalars(
                    select(ObservedGroupMember.group_openid).where(
                        ObservedGroupMember.app_id == app,
                        ObservedGroupMember.member_openid == member,
                        ObservedGroupMember.present.is_(True),
                        ObservedGroupMember.last_seen_at >= cutoff,
                    )
                )
            ).all()
    except (SQLAlchemyError, RuntimeError):
        return []
    return sorted({str(item) for item in rows if item})


def _extract_group_info_fields(raw: object) -> dict[str, object] | None:
    if raw is None:
        return None
    if isinstance(raw, dict):
        name = str(raw.get("group_name") or raw.get("name") or "").strip()
        member_num = raw.get("group_member_num")
    else:
        name = str(
            getattr(raw, "group_name", None) or getattr(raw, "name", None) or ""
        ).strip()
        member_num = getattr(raw, "group_member_num", None)
    count = (
        int(member_num)
        if isinstance(member_num, int) and not isinstance(member_num, bool) and member_num >= 0
        else None
    )
    if not name and count is None:
        return None
    return {"group_name": name, "member_count": count}


async def fetch_qq_group_info(
    qq_bot,
    group_openid: str,
    *,
    ttl_seconds: float = _GROUP_INFO_TTL_SECONDS,
) -> dict[str, object] | None:
    """Fetch Official QQ group name & member count via GET /v2/groups/{group_openid}/info."""
    room = str(group_openid or "").strip()
    if qq_bot is None or not room:
        return None
    app_id = str(getattr(qq_bot, "self_id", "") or "")
    cache_key = (app_id, room)
    now_mono = time.monotonic()
    cached = _group_info_cache.get(cache_key)
    if cached is not None and cached[0] > now_mono:
        return dict(cached[1]) if cached[1] is not None else None

    from pydantic import ValidationError

    parsed: dict[str, object] | None = None
    try:
        if hasattr(qq_bot, "get_group_info"):
            raw = await qq_bot.get_group_info(group_id=room)
            parsed = _extract_group_info_fields(raw)
    except ValidationError:
        # nonebot-adapter-qq's GroupInfoReturn marks optional fields as required;
        # fall back to calling the raw v2 endpoint directly.
        try:
            from nonebot.drivers import Request

            adapter = getattr(qq_bot, "adapter", None)
            request_fn = getattr(qq_bot, "_request", None)
            if adapter is not None and callable(request_fn):
                url = adapter.get_api_base().joinpath("v2", "groups", room, "info")
                raw = await request_fn(Request("GET", url))
                parsed = _extract_group_info_fields(raw)
        except Exception as exc:
            logger.debug(f"Raw QQ group info request failed for {room}: {type(exc).__name__}")
            parsed = None
    except Exception as exc:
        logger.debug(f"QQ get_group_info failed for {room}: {type(exc).__name__}")
        parsed = None

    if len(_group_info_cache) >= _MAX_THROTTLE_CACHE:
        _group_info_cache.clear()
    ttl = ttl_seconds if parsed is not None else _GROUP_INFO_NEGATIVE_TTL_SECONDS
    _group_info_cache[cache_key] = (now_mono + max(1.0, ttl), parsed)
    return dict(parsed) if parsed is not None else None


async def list_observed_user_nicknames() -> dict[tuple[str, str], str]:
    """Return latest non-empty observed nicknames keyed by (app_id, member_openid)."""
    from src.plugins.platform_adapter import identity

    try:
        async with identity.get_session() as db:
            rows = (
                await db.execute(
                    select(
                        ObservedGroupMember.app_id,
                        ObservedGroupMember.member_openid,
                        ObservedGroupMember.nickname,
                        ObservedGroupMember.updated_at,
                    )
                    .where(
                        ObservedGroupMember.nickname.is_not(None),
                        ObservedGroupMember.nickname != "",
                    )
                    .order_by(ObservedGroupMember.updated_at.asc())
                )
            ).all()
    except (SQLAlchemyError, RuntimeError):
        return {}
    result: dict[tuple[str, str], str] = {}
    for app_id, member_openid, nickname, _ in rows:
        clean = str(nickname or "").strip()
        if clean:
            result[(str(app_id), str(member_openid))] = clean
    return result
