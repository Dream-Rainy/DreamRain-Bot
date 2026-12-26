"""Clan battle management adapter; all group privileges are checked on the bot."""
import asyncio
import json
import re
from pathlib import Path

from fastapi import HTTPException
from nonebot import get_bot, get_bots, require
from sqlalchemy import select
from time import perf_counter

require("src.plugins.management")
from src.plugins.management import portal
from src.plugins.management.portal import Module, context_allowed, member_has_capability, request_scope
from src.qq_identity import OfficialIdentity, group_by_number, group_for, native_group, store_ready
from src.platform_identity import IdentityConflict, ProviderAlias, ProviderKey, active
from src.plugins.platform_adapter import identity
from src.plugins.management.session import group_identifier
from src.plugins.platform_adapter.legacy import OfficialGroupMembers
from .service import battle_group, query_report, push_settings, update_push_settings, freshness
from .service import people_data, change_member_link, remove_registration, record_rows, record_view, record_detail, change_record

_OPENID_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")


def _group_value(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str):
        try:
            return group_identifier(value)
        except ValueError:
            return None
    return None


async def _resolve_group_identifier(member, raw: str) -> int | str:
    text = str(raw or "").strip()
    if not text:
        raise HTTPException(422, "请输入有效群号、群 UUID 或官方群 OpenID")
    try:
        return group_identifier(text)
    except ValueError:
        pass

    explicit_app: str | None = None
    openid = text
    if text.startswith("qq:"):
        parts = text.split(":", 2)
        if len(parts) != 3 or not parts[1] or not parts[2] or any(p.strip() != p for p in parts):
            raise HTTPException(422, "官方群格式应为 qq:<AppID>:<group_openid>")
        explicit_app, openid = parts[1], parts[2]
        if member.adapter == "qq" and explicit_app != member.bot_id:
            raise HTTPException(403, "该群尚未关联此官方 Bot")

    if not _OPENID_RE.fullmatch(openid):
        raise HTTPException(422, "请输入有效群号、群 UUID 或官方群 OpenID")

    target_app = explicit_app or (member.bot_id if member.adapter == "qq" else None)
    try:
        async with identity.get_session() as db:
            rows = (
                await db.execute(
                    select(ProviderAlias.subject, ProviderAlias.scope).where(
                        ProviderAlias.kind == "group",
                        ProviderAlias.provider == "qq",
                        ProviderAlias.external == openid,
                    )
                )
            ).all()
            if target_app:
                matched = [
                    subject
                    for subject, scope in rows
                    if identity._scope_app(scope) == target_app
                ]
            else:
                apps = {
                    identity._scope_app(scope)
                    for _, scope in rows
                    if identity._scope_app(scope)
                }
                if len(apps) > 1:
                    raise HTTPException(
                        422,
                        "该 group_openid 对应多个应用，请改用群 UUID 或 qq:<AppID>:<group_openid>",
                    )
                matched = [subject for subject, _ in rows]
            if matched:
                return await active(db, matched[0], "group")
    except HTTPException:
        raise
    except Exception:
        pass

    if store_ready() and target_app:
        try:
            route = await group_for(OfficialIdentity(target_app, "", openid))
            if route and route.legacy_group and str(route.legacy_group).isdecimal():
                return int(route.legacy_group)
        except Exception:
            pass

    raise HTTPException(403, "该群尚未关联此官方 Bot")


def _read_clan_name(group_ids: list[int | str]) -> str:
    from src.plugins.priconne import clanbattle

    clan_path = getattr(clanbattle, "clan_path", None)
    if not clan_path:
        return ""
    root = Path(clan_path)
    seen: set[str] = set()
    for gid in group_ids:
        key = str(gid)
        if not key or key in seen:
            continue
        seen.add(key)
        cfg_file = root / key / "clanbattle.json"
        if not cfg_file.is_file():
            continue
        try:
            payload = json.loads(cfg_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(payload, dict):
            name = str(payload.get("clan_name") or "").strip()
            if name:
                return name
    return ""


async def _read_clan_name_db(group_ids: list[int | str]) -> str:
    tokens = [str(gid).strip() for gid in group_ids if str(gid or "").strip()]
    if not tokens:
        return ""
    try:
        from .ownership import BattleProfile

        async with identity.get_session() as db:
            subjects: set[str] = set()
            for token in tokens:
                if not token.isdecimal():
                    subjects.add(token)
            alias_subjects = (
                await db.scalars(
                    select(ProviderAlias.subject).where(
                        ProviderAlias.kind == "group",
                        ProviderAlias.external.in_(tokens),
                    )
                )
            ).all()
            subjects.update(str(s) for s in alias_subjects if s)
            if not subjects:
                return ""
            configs = (
                await db.scalars(
                    select(BattleProfile.config).where(
                        BattleProfile.owner.in_(sorted(subjects))
                    )
                )
            ).all()
            for payload in configs:
                if isinstance(payload, dict):
                    name = str(payload.get("clan_name") or "").strip()
                    if name:
                        return name
    except Exception:
        return ""
    return ""


async def _onebot_group_names(member) -> dict[str, str]:
    """Batch-fetch OneBot group names via get_group_list() once per groups request."""
    names: dict[str, str] = {}
    bots = [b for b in _all_bots() if _is_onebot_bot(b)]
    if member.adapter == "onebot" and member.bot_id:
        try:
            primary = get_bot(member.bot_id)
            if primary not in bots:
                bots.insert(0, primary)
        except Exception:
            pass
    for bot in bots:
        if not hasattr(bot, "get_group_list"):
            continue
        try:
            raw_groups = await asyncio.wait_for(bot.get_group_list(), timeout=3.0)
        except Exception:
            continue
        for item in raw_groups or ():
            if not isinstance(item, dict) or item.get("group_id") is None:
                continue
            name = str(item.get("group_name") or "").strip()
            if name:
                names.setdefault(str(item["group_id"]), name)
    return names


async def _fetch_group_name(
    bot,
    group_id: int | str,
    *,
    onebot_names: dict[str, str] | None = None,
    legacy_group: str | None = None,
) -> str:
    if onebot_names:
        for key in (legacy_group, str(group_id)):
            if key and onebot_names.get(str(key)):
                return onebot_names[str(key)]

    if isinstance(bot, OfficialGroupMembers):
        real_bot = getattr(bot, "bot", None)
        room = getattr(bot, "group_openid", None)
        if real_bot is not None and room:
            from src.qq_group_members import fetch_qq_group_info

            ginfo = await fetch_qq_group_info(real_bot, str(room))
            name = str(ginfo.get("group_name") or "").strip() if ginfo else ""
            if name:
                return name
        # Cross-adapter fallback: if bound to a OneBot numeric group, query online OneBot info.
        if legacy_group and str(legacy_group).isdecimal():
            int_legacy = int(legacy_group)
            for onebot in _all_bots():
                if not _is_onebot_bot(onebot) or not hasattr(onebot, "get_group_info"):
                    continue
                try:
                    info = await onebot.get_group_info(group_id=int_legacy)
                    if isinstance(info, dict):
                        name = str(info.get("group_name") or "").strip()
                        if name:
                            return name
                except Exception:
                    continue
        return ""

    if not hasattr(bot, "get_group_info"):
        return ""
    int_gid = group_id if isinstance(group_id, int) else None
    if int_gid is None and isinstance(group_id, str) and group_id.isdecimal():
        int_gid = int(group_id)
    if int_gid is None and legacy_group and str(legacy_group).isdecimal():
        int_gid = int(legacy_group)
    if int_gid is None:
        return ""
    try:
        info = await bot.get_group_info(group_id=int_gid)
    except Exception:
        return ""
    if isinstance(info, dict):
        return str(info.get("group_name") or "").strip()
    return ""


async def _build_group_entry(
    member,
    bot,
    group_id: int | str,
    admin: bool,
    *,
    group_openid: str | None = None,
    legacy_group: str | None = None,
    onebot_names: dict[str, str] | None = None,
) -> dict:
    room = group_openid or (
        getattr(bot, "group_openid", None)
        if isinstance(bot, OfficialGroupMembers)
        else None
    )
    extra_keys: list[int | str] = [group_id]
    if legacy_group:
        extra_keys.append(legacy_group)
    clan_name = _read_clan_name(extra_keys) or await _read_clan_name_db(extra_keys)
    group_name = await _fetch_group_name(
        bot,
        legacy_group or group_id,
        onebot_names=onebot_names,
        legacy_group=legacy_group,
    )

    # Prefer actual group name first (matching Permissions & Tournament selectors).
    if group_name and clan_name and clan_name != group_name:
        label = f"{group_name} · {clan_name}"
    elif group_name:
        label = group_name
    elif clan_name:
        label = clan_name
    elif room:
        label = f"QQ 群 {legacy_group}" if legacy_group else f"官方群 {room[:8]}…"
    else:
        label = str(group_id)

    entry: dict = {
        "id": str(group_id),
        "label": label,
        "editable": bool(admin),
    }
    if group_name:
        entry["name"] = group_name
    if clan_name:
        entry["clan_name"] = clan_name
    if room:
        entry["group_openid"] = str(room)
        entry["adapter"] = "qq"
    if legacy_group and str(legacy_group) != str(group_id):
        entry["legacy_group"] = str(legacy_group)
    return entry


def discover_clanbattle_groups() -> list[int | str]:
    from src.plugins.priconne import clanbattle

    groups: set[int | str] = set()
    for values in (clanbattle.run_group, clanbattle.clanbattle_info):
        if not isinstance(values, dict):
            continue
        for value in values.keys():
            normalized = _group_value(value)
            if normalized is not None:
                groups.add(normalized)
    clan_path = getattr(clanbattle, "clan_path", None)
    if clan_path:
        try:
            root = Path(clan_path)
            for child in root.iterdir():
                if child.is_dir() and (child / "clanbattle.json").is_file():
                    normalized = _group_value(child.name)
                    if normalized is not None:
                        groups.add(normalized)
        except OSError:
            pass
    push_settings = getattr(clanbattle, "_push_settings", None)
    if isinstance(push_settings, dict):
        for value in push_settings:
            normalized = _group_value(value)
            if normalized is not None:
                groups.add(normalized)
    return sorted(groups, key=lambda value: (0, value) if isinstance(value, int) else (1, value))


async def _discover_db_clanbattle_groups() -> list[tuple[int | str, str | None, str | None]]:
    """Discover groups with persisted GameMonitor or BattleProfile rows in the DB."""
    rooms: set[str] = set()
    try:
        from src.game_account_models import GameMonitor
        from .ownership import BattleProfile

        async with identity.get_session() as db:
            for model, col in ((GameMonitor, GameMonitor.room), (BattleProfile, BattleProfile.owner)):
                try:
                    found = (await db.scalars(select(col))).all()
                    rooms.update(str(item) for item in found if item)
                except Exception:
                    continue
            if not rooms:
                return []
            canonical: set[str] = set()
            for room in sorted(rooms):
                try:
                    canonical.add(await active(db, room, "group", lock=False))
                except Exception:
                    canonical.add(room)
            rows = (
                await db.execute(
                    select(
                        ProviderAlias.subject,
                        ProviderAlias.provider,
                        ProviderAlias.external,
                    ).where(
                        ProviderAlias.kind == "group",
                        ProviderAlias.subject.in_(sorted(canonical)),
                    )
                )
            ).all()
    except Exception:
        return []

    aliases: dict[str, list[tuple[str, str]]] = {}
    for subject, provider, external in rows:
        aliases.setdefault(str(subject), []).append((provider, str(external)))

    results: list[tuple[int | str, str | None, str | None]] = []
    for room in sorted(canonical):
        onebot_gid: int | None = None
        qq_openid: str | None = None
        for provider, external in aliases.get(room, ()):
            if provider == "onebot" and external.isdecimal():
                onebot_gid = int(external)
            elif provider == "qq" and qq_openid is None:
                qq_openid = external
        target: int | str = room if qq_openid else (onebot_gid if onebot_gid is not None else room)
        results.append((target, qq_openid, str(onebot_gid) if onebot_gid is not None else None))
    return results


class _OfflineBot:
    """Read/local-only placeholder when OneBot is offline for an authorized known clanbattle group."""

    def __init__(self, self_id: str = "offline"):
        self.self_id = str(self_id or "offline")

    async def get_group_member_info(self, **kwargs):
        raise RuntimeError("OneBot offline")


def _all_bots() -> list:
    try:
        return list(get_bots().values())
    except Exception:
        return []


def _is_onebot_bot(bot) -> bool:
    try:
        from nonebot.adapters.onebot.v11 import Bot as OneBot

        return isinstance(bot, OneBot)
    except Exception:
        return False


def _is_qq_bot(bot) -> bool:
    try:
        from nonebot.adapters.qq import Bot as QQBot

        return isinstance(bot, QQBot)
    except Exception:
        return False


async def _clanbattle_capability_groups() -> tuple[dict[str, set[str]], list[tuple[int | str, str | None, str | None]]]:
    """Return (group_key -> granted clanbattle caps, candidate tuples) from DB & memory."""
    from src.plugins.permission_admin import store
    from src.plugins.permission_admin.core import get_permission_manager

    caps_by_group: dict[str, set[str]] = {}
    candidates: list[tuple[int | str, str | None, str | None]] = []
    seen_ids: set[str] = set()

    manager = get_permission_manager()
    for cap, gids in manager.list_group_capabilities().items():
        if cap not in {"clanbattle.view", "clanbattle.manage"}:
            continue
        for gid in gids:
            key = str(gid)
            caps_by_group.setdefault(key, set()).add(cap)
            if key not in seen_ids:
                seen_ids.add(key)
                candidates.append((int(gid), None, key))

    db_rooms: dict[str, set[str]] = {}
    try:
        async with identity.get_session() as db:
            db_caps = await store.list_group_capabilities(db)
            for cap in ("clanbattle.view", "clanbattle.manage"):
                for room in db_caps.get(cap, ()):
                    db_rooms.setdefault(str(room), set()).add(cap)
            if db_rooms:
                rows = (
                    await db.execute(
                        select(
                            ProviderAlias.subject,
                            ProviderAlias.provider,
                            ProviderAlias.scope,
                            ProviderAlias.external,
                        ).where(
                            ProviderAlias.kind == "group",
                            ProviderAlias.subject.in_(sorted(db_rooms)),
                        )
                    )
                ).all()
            else:
                rows = ()
    except Exception:
        rows = ()

    aliases_by_room: dict[str, list[tuple[str, str, str]]] = {}
    for subject, provider, scope, external in rows:
        aliases_by_room.setdefault(str(subject), []).append(
            (provider, scope, str(external))
        )

    for room, caps in db_rooms.items():
        caps_by_group.setdefault(room, set()).update(caps)
        onebot_gid: int | None = None
        qq_openid: str | None = None
        for provider, _, external in aliases_by_room.get(room, ()):
            if provider == "onebot" and external.isdecimal():
                onebot_gid = int(external)
            elif provider == "qq" and qq_openid is None:
                qq_openid = external
        if onebot_gid is not None:
            caps_by_group.setdefault(str(onebot_gid), set()).update(caps)
        if qq_openid:
            caps_by_group.setdefault(qq_openid, set()).update(caps)

        # Prefer numeric group id for pure OneBot groups; canonical UUID for Official QQ groups.
        target_gid: int | str = room if qq_openid else (onebot_gid if onebot_gid is not None else room)
        target_key = str(target_gid)
        if target_key not in seen_ids:
            seen_ids.add(target_key)
            candidates.append(
                (target_gid, qq_openid, str(onebot_gid) if onebot_gid is not None else None)
            )
    return caps_by_group, candidates


async def _resolve_group_transports(
    group_id: int | str,
    preferred_app: str | None = None,
) -> tuple[int | None, str | None, str | None]:
    """Return (onebot_gid, qq_app_id, qq_group_openid) for group_id without mutating DB."""
    onebot_gid: int | None = group_id if isinstance(group_id, int) else None
    qq_app: str | None = None
    qq_room: str | None = None

    if isinstance(group_id, int) and store_ready():
        try:
            route = await group_by_number(group_id)
            if route and (not preferred_app or route.app_id == preferred_app):
                qq_app = str(route.app_id)
                qq_room = str(route.group_openid)
        except Exception:
            pass

    try:
        async with identity.get_session() as db:
            if isinstance(group_id, int):
                subject = await db.scalar(
                    select(ProviderAlias.subject).where(
                        ProviderAlias.kind == "group",
                        ProviderAlias.provider == "onebot",
                        ProviderAlias.scope == "",
                        ProviderAlias.external == str(group_id),
                    )
                )
            else:
                subject = group_id
            if subject:
                rows = (
                    await db.execute(
                        select(
                            ProviderAlias.provider,
                            ProviderAlias.scope,
                            ProviderAlias.external,
                        ).where(
                            ProviderAlias.kind == "group",
                            ProviderAlias.subject == subject,
                        )
                    )
                ).all()
                for provider, scope, external in rows:
                    if provider == "onebot" and onebot_gid is None and str(external).isdecimal():
                        onebot_gid = int(external)
                    elif provider == "qq":
                        parsed_app = identity._scope_app(scope)
                        if preferred_app and parsed_app == preferred_app:
                            qq_app = parsed_app
                            qq_room = str(external)
                        elif qq_room is None and parsed_app:
                            qq_app = parsed_app
                            qq_room = str(external)
    except Exception:
        pass

    if onebot_gid is None and qq_app and qq_room and store_ready():
        try:
            route = await group_for(OfficialIdentity(qq_app, "", qq_room))
            if route and route.legacy_group and str(route.legacy_group).isdecimal():
                onebot_gid = int(route.legacy_group)
        except Exception:
            pass
    return onebot_gid, qq_app, qq_room


async def _resolve_member_qq(member) -> str | None:
    if member.adapter == "onebot" and str(member.platform_id).isdecimal():
        return str(member.platform_id)
    if member.legacy_qq and str(member.legacy_qq).isdecimal():
        return str(member.legacy_qq)
    if member.subject:
        try:
            async with identity.get_session() as db:
                number = await identity.provider_address(db, member.subject, "user", "onebot", "")
                if number and str(number).isdecimal():
                    return str(number)
        except Exception:
            pass
    return None


async def _resolve_member_openid(member, app_id: str) -> str | None:
    if member.adapter == "qq" and str(member.bot_id) == str(app_id) and member.platform_id:
        return str(member.platform_id)
    if member.subject:
        try:
            async with identity.get_session() as db:
                rows = (
                    await db.execute(
                        select(ProviderAlias.scope, ProviderAlias.external).where(
                            ProviderAlias.kind == "user",
                            ProviderAlias.provider == "qq",
                            ProviderAlias.subject == member.subject,
                        )
                    )
                ).all()
                for scope, external in rows:
                    if identity._scope_app(scope) == str(app_id):
                        return str(external)
        except Exception:
            pass
    return None


async def _is_known_clanbattle_group(
    group_id: int | str, *, onebot_gid: int | None = None
) -> bool:
    discovered = {str(gid) for gid in discover_clanbattle_groups()}
    for gid, openid, legacy in await _discover_db_clanbattle_groups():
        discovered.add(str(gid))
        if openid:
            discovered.add(openid)
        if legacy:
            discovered.add(legacy)
    if str(group_id) in discovered or (onebot_gid is not None and str(onebot_gid) in discovered):
        return True
    caps_by_group, _ = await _clanbattle_capability_groups()
    if str(group_id) in caps_by_group or (onebot_gid is not None and str(onebot_gid) in caps_by_group):
        return True
    return False


async def _verify_onebot_access(
    onebot,
    member,
    int_gid: int,
    *,
    is_super_or_manage: bool,
    can_view_any: bool,
    group_has_manage: bool,
    write: bool,
    scope,
) -> tuple[object, bool]:
    # Check the bot's membership even for superusers; never trust a supplied group id.
    if scope is not None:
        scope["auth_calls"] += 1
    await onebot.get_group_member_info(group_id=int_gid, user_id=int(onebot.self_id), no_cache=True)
    if is_super_or_manage:
        return onebot, True
    if can_view_any and not group_has_manage:
        if write:
            raise HTTPException(403, "仅群管理员可修改设置")
        return onebot, False
    user_qq = await _resolve_member_qq(member)
    if user_qq:
        if scope is not None:
            scope["auth_calls"] += 1
        try:
            role = await onebot.get_group_member_info(
                group_id=int_gid, user_id=int(user_qq), no_cache=True
            )
            if str(role.get("user_id")) == user_qq:
                admin = role.get("role") in {"owner", "admin"} or group_has_manage
                if write and not admin:
                    raise HTTPException(403, "仅群管理员可修改设置")
                return onebot, admin
        except HTTPException:
            raise
        except Exception:
            pass
    if can_view_any:
        if write:
            raise HTTPException(403, "仅群管理员可修改设置")
        return onebot, False
    raise HTTPException(403, "没有该群的会战访问权限")


async def _verify_qq_access(
    qq_bot,
    member,
    group_id: int | str,
    app_id: str,
    room: str,
    *,
    is_super_or_manage: bool,
    can_view_any: bool,
    group_has_manage: bool,
    write: bool,
) -> tuple[object, bool]:
    from nonebot.adapters.qq.exception import ActionFailed as QQActionFailed
    from src.qq_group_members import (
        is_observed_group_member,
        is_qq_group_api_unavailable,
    )

    route = await group_for(OfficialIdentity(app_id, "", room)) if store_ready() else None
    if route and route.effective_delivery != "qq":
        raise HTTPException(403, "当前群尚未向此官方 Bot 开放")
    try:
        await qq_bot.get_group_bot_state(group_id=room)
    except Exception as exc:
        bot_state_unavailable = is_qq_group_api_unavailable(exc) or (
            isinstance(exc, QQActionFailed) and exc.status_code == 404
        )
        if not bot_state_unavailable or (
            route is not None and route.official_present is False
        ):
            raise
    lookup = OfficialGroupMembers(qq_bot, group_openid=room)
    async with identity.get_session() as db, db.begin():
        user = await member.current_subject(db) if member.subject else member.legacy_qq
    openid = await _resolve_member_openid(member, app_id)
    if not user and not openid:
        if can_view_any:
            admin = is_super_or_manage
            if write and not admin:
                raise HTTPException(403, "仅群管理员可修改设置")
            return lookup, admin
        raise HTTPException(403, "请先核验好友和群成员身份")
    current = None
    if user:
        try:
            current = await lookup.get_group_member_info(group_id=group_id, user_id=user)
        except Exception as exc:
            if not isinstance(exc, ValueError) and not is_qq_group_api_unavailable(exc):
                raise
            current = None
    if current is None and openid:
        # Same official app shares one personal openid across C2C and groups.
        try:
            profile = await qq_bot.get_group_member(
                group_openid=room,
                member_openid=openid,
            )
            if (
                getattr(profile, "member_openid", None) == openid
                and not getattr(profile, "bot", False)
            ):
                current = {
                    "user_id": user or openid,
                    "role": getattr(profile, "member_role", None),
                }
        except Exception as exc:
            if is_qq_group_api_unavailable(exc) and await is_observed_group_member(
                app_id, room, openid
            ):
                # Passive observation grants read-only member identity, never admin write access.
                current = {"user_id": user or openid, "role": "member"}
            else:
                current = None
    if current is None:
        if not can_view_any:
            raise HTTPException(403, "没有该群的会战访问权限")
        admin = is_super_or_manage
        if write and not admin:
            raise HTTPException(403, "仅群管理员可修改设置")
        return lookup, admin
    admin = current["role"] in {"admin", "owner"} or is_super_or_manage or group_has_manage
    if write and not admin:
        raise HTTPException(403, "仅群管理员可修改设置")
    return lookup, admin


async def group_access(member, group_id, *, write=False):
    if member.adapter not in {"onebot", "qq"} or not group_id:
        raise HTTPException(403, "没有该群的会战访问权限")
    scope = request_scope.get()
    if scope is not None and not scope["active"]:
        scope = None
    key = (member.key, member.bot_id, group_id)
    proof = scope["groups"].get(key) if scope is not None else None
    started = perf_counter()
    try:
        if not await context_allowed("management", member, group_id):
            raise HTTPException(403, "该群的管理后台已禁用")
        if not await context_allowed("priconne", member, group_id):
            raise HTTPException(403, "没有该群的会战访问权限")
        # User-level global capabilities apply across all clanbattle groups;
        # group-level clanbattle.* grants only apply to the granted group itself.
        is_super_or_manage = portal.sessions.admin(member) or await member_has_capability(
            member,
            "clanbattle.manage",
            include_groups=False,
        )
        can_view_any = is_super_or_manage or await member_has_capability(
            member,
            "clanbattle.view",
            include_groups=False,
        )
        if proof is not None:
            bot, admin = proof
            if write and not admin:
                raise HTTPException(403, "仅群管理员可修改设置")
            return proof

        preferred_app = member.bot_id if member.adapter == "qq" else None
        onebot_gid, qq_app, qq_room = await _resolve_group_transports(
            group_id, preferred_app=preferred_app
        )
        caps_by_group, _ = await _clanbattle_capability_groups()
        group_caps = set(caps_by_group.get(str(group_id), ()))
        if onebot_gid is not None:
            group_caps.update(caps_by_group.get(str(onebot_gid), ()))
        if qq_room:
            group_caps.update(caps_by_group.get(qq_room, ()))
        group_has_manage = "clanbattle.manage" in group_caps

        result: tuple[object, bool] | None = None

        # 1. Native Official QQ path when member is on QQ and group is bound to this QQ app.
        if member.adapter == "qq" and qq_room and qq_app == member.bot_id:
            qq_route = (
                await group_for(OfficialIdentity(qq_app, "", qq_room))
                if store_ready()
                else None
            )
            if not (qq_route and qq_route.effective_delivery != "qq" and onebot_gid is not None):
                qq_bot = get_bot(member.bot_id)
                result = await _verify_qq_access(
                    qq_bot,
                    member,
                    group_id,
                    qq_app,
                    qq_room,
                    is_super_or_manage=is_super_or_manage,
                    can_view_any=can_view_any,
                    group_has_manage=group_has_manage,
                    write=write,
                )
        # 2. Native OneBot path when member is on OneBot and group has a OneBot number.
        if result is None:
            if member.adapter == "onebot" and onebot_gid is not None:
                try:
                    onebot = get_bot(member.bot_id)
                except Exception:
                    onebot = None
                if onebot is not None:
                    result = await _verify_onebot_access(
                        onebot,
                        member,
                        onebot_gid,
                        is_super_or_manage=is_super_or_manage,
                        can_view_any=can_view_any,
                        group_has_manage=group_has_manage,
                        write=write,
                        scope=scope,
                    )
                elif can_view_any and await _is_known_clanbattle_group(group_id, onebot_gid=onebot_gid):
                    admin = is_super_or_manage
                    if write and not admin:
                        raise HTTPException(403, "仅群管理员可修改设置")
                    result = (_OfflineBot(member.bot_id), admin)
                else:
                    raise HTTPException(403, "当前无在线 OneBot，无法核验群成员身份")
            # 3. Cross-adapter: OneBot group accessed by an Official QQ user.
            elif onebot_gid is not None:
                onebot = next((b for b in _all_bots() if _is_onebot_bot(b)), None)
                if onebot is not None:
                    result = await _verify_onebot_access(
                        onebot,
                        member,
                        onebot_gid,
                        is_super_or_manage=is_super_or_manage,
                        can_view_any=can_view_any,
                        group_has_manage=group_has_manage,
                        write=write,
                        scope=scope,
                    )
                elif can_view_any and await _is_known_clanbattle_group(group_id, onebot_gid=onebot_gid):
                    admin = is_super_or_manage
                    if write and not admin:
                        raise HTTPException(403, "仅群管理员可修改设置")
                    result = (_OfflineBot(member.bot_id), admin)
                else:
                    raise HTTPException(403, "当前无在线 OneBot，无法核验群成员身份")
            # 4. Cross-adapter: Official QQ-only group accessed by a OneBot user (or another QQ app).
            elif qq_room and qq_app:
                qq_bot = next(
                    (b for b in _all_bots() if _is_qq_bot(b) and str(b.self_id) == str(qq_app)),
                    None,
                )
                if qq_bot is None:
                    raise HTTPException(403, "该群尚未关联在线官方 Bot")
                result = await _verify_qq_access(
                    qq_bot,
                    member,
                    group_id,
                    qq_app,
                    qq_room,
                    is_super_or_manage=is_super_or_manage,
                    can_view_any=can_view_any,
                    group_has_manage=group_has_manage,
                    write=write,
                )
            else:
                raise HTTPException(403, "该群尚未关联此 Bot")

        if scope is not None and result is not None:
            scope["groups"][key] = result
        return result
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(403, "无法核验群成员身份，请稍后重试")
    finally:
        if scope is not None:
            scope["auth_seconds"] += perf_counter()-started


async def accessible_groups(member) -> list[dict]:
    if member.adapter not in {"onebot", "qq"}:
        return []
    onebot_names = await _onebot_group_names(member)
    if member.group_id is not None:
        try:
            bot, admin = await group_access(member, member.group_id)
        except HTTPException:
            return []
        legacy = str(member.group_id) if isinstance(member.group_id, int) else None
        if legacy is None and isinstance(member.group_id, str):
            onebot_gid, _, _ = await _resolve_group_transports(member.group_id)
            if onebot_gid is not None:
                legacy = str(onebot_gid)
        return [
            await _build_group_entry(
                member,
                bot,
                member.group_id,
                admin,
                legacy_group=legacy,
                onebot_names=onebot_names,
            )
        ]

    # Only include actual clanbattle groups (existing clanbattle data/config/DB or explicit clanbattle.* grants).
    candidates: list[tuple[int | str, str | None, str | None]] = [
        (gid, None, str(gid) if isinstance(gid, int) else None)
        for gid in discover_clanbattle_groups()
    ]
    existing_ids = {str(gid) for gid, _, _ in candidates}
    for gid, openid, legacy in await _discover_db_clanbattle_groups():
        if str(gid) in existing_ids or (legacy and legacy in existing_ids):
            continue
        existing_ids.add(str(gid))
        if legacy:
            existing_ids.add(legacy)
        candidates.append((gid, openid, legacy))
    _, cap_candidates = await _clanbattle_capability_groups()
    for gid, openid, legacy in cap_candidates:
        if str(gid) in existing_ids or (legacy and legacy in existing_ids):
            continue
        existing_ids.add(str(gid))
        if legacy:
            existing_ids.add(legacy)
        candidates.append((gid, openid, legacy))

    sem = asyncio.Semaphore(5)

    async def _probe_candidate(
        group_id: int | str,
        group_openid: str | None,
        legacy_group: str | None,
    ):
        async with sem:
            try:
                bot, admin = await group_access(member, group_id)
            except HTTPException:
                return None
            onebot_gid, _, resolved_room = await _resolve_group_transports(
                group_id,
                preferred_app=member.bot_id if member.adapter == "qq" else None,
            )
            room = group_openid or resolved_room or (
                getattr(bot, "group_openid", None)
                if isinstance(bot, OfficialGroupMembers)
                else None
            )
            resolved_legacy = legacy_group or (str(onebot_gid) if onebot_gid is not None else None)
            entry = await _build_group_entry(
                member,
                bot,
                group_id,
                admin,
                group_openid=room,
                legacy_group=resolved_legacy,
                onebot_names=onebot_names,
            )
            return group_id, room, resolved_legacy, entry

    probed = await asyncio.gather(
        *(_probe_candidate(gid, openid, legacy) for gid, openid, legacy in candidates)
    )
    groups: list[dict] = []
    seen_keys: set[str] = set()
    for item in probed:
        if item is None:
            continue
        group_id, room, resolved_legacy, entry = item
        dedup_tokens = {f"id:{group_id}"}
        if room:
            dedup_tokens.add(f"qq:{room}")
        if resolved_legacy:
            dedup_tokens.add(f"legacy:{resolved_legacy}")
        if dedup_tokens & seen_keys:
            continue
        seen_keys.update(dedup_tokens)
        groups.append(entry)
    return groups


async def authorize(member):
    if member.adapter not in {"onebot", "qq"}:
        return False
    if member.group_id is not None:
        try:
            await group_access(member, member.group_id)
            return True
        except HTTPException:
            return False
    if portal.sessions.admin(member) or await member_has_capability(
        member,
        "clanbattle.manage",
        "clanbattle.view",
    ):
        return True
    return bool(await accessible_groups(member))


def wire_data(value):
    """Preserve ids and raw damage integers beyond JavaScript's exact integer range."""
    if type(value) is int and abs(value) > 2**53-1:
        return str(value)
    if isinstance(value, dict):
        return {str(k): wire_data(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [wire_data(v) for v in value]
    return value


async def dispatch(member, method, path, query, body):
    parts = path.split("/")
    record_route = (len(parts) in (2, 3) and parts[0] == "records" and parts[1].isascii() and parts[1].isdigit()
                    and (len(parts) == 2 or parts[2] in {"preview", "save"}))
    if path not in {"groups", "status", "daily", "members", "ranges", "queues", "carryover", "settings", "people", "people/link", "queues/delete", "records"} and not record_route:
        raise HTTPException(404, "接口不存在")
    if set(query) - {"group", "offset", "limit", "q", "state", "pcrid", "day", "boss", "kind"}:
        raise HTTPException(422, "查询参数不正确")
    if path == "groups":
        if method != "GET":
            raise HTTPException(405, "操作方式不正确")
        return {"groups": await accessible_groups(member)}
    raw = query.get("group", str(member.group_id or ""))
    group_id = await _resolve_group_identifier(member, raw)
    if member.group_id is not None and group_id != member.group_id:
        raise HTTPException(403, "该链接仅授权指定群，请重新创建链接")
    write_paths = {"settings", "people/link", "queues/delete"}
    action = parts[2] if record_route and len(parts) == 3 else None
    if (method != "GET" and (method != "POST" or (path not in write_paths and action is None))
            or method == "GET" and (path in {"people/link", "queues/delete"} or action is not None)):
        raise HTTPException(405, "此接口仅支持查询")
    bot, admin = await group_access(member, group_id, write=method == "POST" and path != "people/link")
    offset, limit = int(query.get("offset", 0)), int(query.get("limit", 30))
    if not 0 <= offset <= 10000 or not 1 <= limit <= 50 or len(query.get("q", "")) > 100:
        raise HTTPException(422, "分页或搜索范围不正确")
    actor = member.business_id
    if member.subject:
        async with identity.get_session() as db, db.begin():
            actor = await member.current_subject(db)
    if path == "settings":
        if method == "POST":
            if set(body or {}) != {"expected", "changes"} or not isinstance(body["expected"], dict) or not isinstance(body["changes"], dict):
                raise HTTPException(422, "设置格式不正确")
            if set(body["expected"]) != {"broadcast", "rankline"} or any(type(v) is not bool for v in body["expected"].values()):
                raise HTTPException(422, "设置格式不正确")
            if isinstance(bot, OfficialGroupMembers):
                await native_group(OfficialIdentity(bot.self_id, "", bot.group_openid))
            settings = await update_push_settings(group_id, bot.self_id, body["changes"], expected=body["expected"], actor=actor)
            _schedule_clanbattle_snapshot(group_id)
        else:
            settings = await push_settings(group_id)
        return {"settings": settings, "editable": admin}
    # 群号只在通过协议侧成员与权限核验后才转换为业务身份。
    raw_group_id = group_id
    group_number = group_id
    if not isinstance(bot, OfficialGroupMembers) and isinstance(group_id, str):
        async with identity.get_session() as db:
            number = await identity.provider_address(db, group_id, "group", "onebot", "")
            if number and str(number).isdecimal():
                group_number = int(number)
    try:
        group_id = await battle_group(group_id)
    except IdentityConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    if path == "people/link":
        field = "user_uuid" if isinstance(body, dict) and "user_uuid" in body else "qq"
        _body(body, {"period_id", "expected", field, "uid"})
        if not isinstance(body[field], str) or not 1 <= len(body[field]) <= 128 or (body["uid"] is not None and (not isinstance(body["uid"], str) or not body["uid"].isascii() or not body["uid"].isdigit())):
            raise HTTPException(422, "身份登记格式不正确")
        try:
            target = group_identifier(body[field])
        except ValueError:
            raise HTTPException(422, "用户标识格式不正确")
        if (field == "qq") != isinstance(target, int):
            raise HTTPException(422, "请使用与标识对应的 QQ 号或用户 UUID 字段")
        result = await change_member_link(bot, group_id, body[field], body["uid"], actor=actor,
                    admin=admin, expected=body["expected"], period_id=body["period_id"], group_number=group_number)
        _schedule_clanbattle_snapshot(raw_group_id)
        return result
    if path == "queues/delete":
        _body(body, {"period_id", "expected", "kind", "id"})
        if type(body["id"]) is not int or body["id"] <= 0 or body["kind"] not in {"apply", "tree", "subscribe"}:
            raise HTTPException(422, "登记格式不正确")
        result = await remove_registration(group_id, body["period_id"], body["kind"], body["id"], body["expected"], actor=actor)
        _schedule_clanbattle_snapshot(raw_group_id)
        return result
    if record_route:
        record_id = int(parts[1])
        if action is None:
            return wire_data({**await record_detail(group_id, record_id), "editable": admin})
        fields = {"period_id", "flag", "source_id", "reason"} | ({"expected"} if action == "save" else set())
        _body(body, fields)
        if (body["flag"] not in {"full", "tail", "comp", "auto"} or not isinstance(body["reason"], str)
                or not 1 <= len(body["reason"].strip()) <= 200
                or body["source_id"] is not None and (type(body["source_id"]) is not int or body["source_id"] <= 0)):
            raise HTTPException(422, "请检查刀型、来源与修正原因")
        result = await change_record(group_id, record_id, {"full": 0, "tail": 1, "comp": .5, "auto": None}[body["flag"]],
                    body["source_id"], body["reason"], actor=actor, expected=body.get("expected"),
                    period_id=body["period_id"], commit=action == "save")
        if action == "save":
            _schedule_clanbattle_snapshot(raw_group_id)
        return wire_data(result)
    if path == "people":
        data = await people_data(group_id, bot, group_number)
        needle, state = query.get("q", "").casefold(), query.get("state", "")
        if state not in {"", "unbound", "invalid", "conflict", "pending", "queue"}:
            raise HTTPException(422, "成员状态不正确")
        rows = [row for row in data["items"] if (not needle or needle in " ".join([row["name"], row["display_name"], row["pcrid"], *row["qq"], *row["user_uuids"]]).casefold())
                and (not state or state == row["state"] or state == "pending" and row["pending"] or state == "queue" and row["registrations"])]
        return wire_data({**data, "items": rows[offset:offset+limit], "total": len(rows), "editable": admin,
                          "actor": actor, "has_more": len(rows) > offset+limit})
    if path == "records":
        from .sql import game_day_start
        from .settlement import facts, uncertain
        period, rows = await record_rows(group_id)
        day, boss, kind, needle = query.get("day", ""), query.get("boss", ""), query.get("kind", ""), query.get("q", "").casefold()
        if day not in {"", "1", "2", "3", "4", "5"} or boss not in {"", "1", "2", "3", "4", "5"} or kind not in {"", "full", "tail", "comp", "pending", "manual"}:
            raise HTTPException(422, "筛选格式不正确")
        rows = [row for row in rows if (not day or (game_day_start(row["time"]) - period.start)//86400 + 1 == int(day))
                and (not boss or str(row["boss"]) == boss) and (not query.get("pcrid") or str(row["pcrid"]) == query["pcrid"])
                and (not needle or needle in f"{row['name']} {row['pcrid']} {row['id']}".casefold())
                and (not kind or kind == "pending" and uncertain(row) or kind == "manual" and "manual_flag" in facts(row)
                     or kind in {"full", "tail", "comp"} and row["flag"] == {"full":0, "tail":1, "comp":.5}[kind])]
        rows.sort(key=lambda r: (r["time"], r["id"]), reverse=True)
        return wire_data(dict(items=[record_view(r) for r in rows[offset:offset+limit]], total=len(rows),
                         period_id=period.id, editable=admin, has_more=len(rows)>offset+limit, freshness=freshness(period)))
    data = await query_report(bot, group_id, path, group_number=group_number)
    if isinstance(data, str):
        data = dict(title="会战报表", metadata="", cards=[], sections=[], note=data)
    cache_info = data.pop("freshness", None)
    items = data.pop("items", None)
    totals = []
    if "sections" in data:
        sections = []
        for title, columns, rows, widths in data["sections"]:
            # Hints are bounded and should remain visible when paging member rows.
            totals.append(len(rows))
            sections.append([title, columns, rows if title == "提示" else rows[offset:offset+limit], widths])
        data = {**data, "sections": sections}
    if "columns" in data:
        columns = []
        for column in data["columns"]:
            groups = []
            for group in column["groups"]:
                totals.append(len(group["members"]))
                groups.append({**group, "members": group["members"][offset:offset+limit]})
            columns.append({**column, "groups": groups})
        data = {**data, "columns": columns}
    return {**({"items": wire_data(items[offset:offset+limit])} if items is not None else {}),
            "report": wire_data(data), "offset": offset, "limit": limit,
            "has_more": any(total > offset+limit for total in totals), "editable": admin, "freshness": cache_info}


_CLANBATTLE_SNAPSHOT_REPORTS = ("status", "daily", "members", "ranges", "queues", "carryover")


def _schedule_clanbattle_snapshot(group_id: int | str | None, *, delay: float = 0.5) -> None:
    try:
        from src.plugins.management import schedule_snapshot_sync

        schedule_snapshot_sync(
            "clanbattle",
            str(group_id) if group_id is not None else None,
            delay=delay,
        )
    except Exception:
        pass


async def _snapshot_group_targets(scope: str | None) -> list[int | str]:
    if scope is not None and str(scope).strip():
        try:
            return [group_identifier(str(scope).strip())]
        except ValueError:
            return [str(scope).strip()]
    targets: list[int | str] = []
    seen: set[str] = set()
    try:
        for gid in discover_clanbattle_groups():
            key = str(gid)
            if key and key not in seen:
                seen.add(key)
                targets.append(gid)
    except Exception:
        pass
    try:
        for gid, _, legacy in await _discover_db_clanbattle_groups():
            key = str(gid)
            if not key or key in seen or (legacy and legacy in seen):
                continue
            seen.add(key)
            if legacy:
                seen.add(legacy)
            targets.append(gid)
    except Exception:
        pass
    try:
        _, cap_candidates = await _clanbattle_capability_groups()
        for gid, _, legacy in cap_candidates:
            key = str(gid)
            if not key or key in seen or (legacy and legacy in seen):
                continue
            seen.add(key)
            if legacy:
                seen.add(legacy)
            targets.append(gid)
    except Exception:
        pass
    return targets


async def build_snapshots(scope: str | None = None) -> list[dict]:
    items: list[dict] = []
    targets = await _snapshot_group_targets(scope)
    if not targets:
        return items
    onebots = [b for b in _all_bots() if _is_onebot_bot(b)]
    fallback_bot = onebots[0] if onebots else None

    for raw_gid in targets:
        try:
            onebot_gid, qq_app, qq_room = await _resolve_group_transports(raw_gid)
        except Exception:
            onebot_gid, qq_app, qq_room = None, None, None
        bot_for_group = fallback_bot
        group_number: int | str = onebot_gid if onebot_gid is not None else raw_gid
        if qq_room:
            qq_bots = [b for b in _all_bots() if _is_qq_bot(b)]
            selected_qq = next(
                (b for b in qq_bots if qq_app and str(b.self_id) == str(qq_app)),
                qq_bots[0] if qq_bots else None,
            )
            if selected_qq is not None:
                bot_for_group = OfficialGroupMembers(selected_qq, group_openid=qq_room)

        resolved_battle_gid: int | str | None = None
        try:
            resolved_battle_gid = await battle_group(raw_gid)
        except Exception:
            resolved_battle_gid = None

        resource_ids = list(
            dict.fromkeys(
                key
                for key in (
                    str(raw_gid),
                    str(resolved_battle_gid) if resolved_battle_gid is not None else "",
                    str(onebot_gid) if onebot_gid is not None else "",
                )
                if key
            )
        )

        try:
            settings = await push_settings(raw_gid)
            for rid in resource_ids:
                items.append(
                    {
                        "module": "clanbattle",
                        "resource_key": f"settings:{rid}",
                        "payload": {"settings": settings},
                    }
                )
        except Exception:
            pass

        if resolved_battle_gid is None:
            continue

        async def _build_report(report_kind: str):
            try:
                data = await query_report(
                    bot_for_group,
                    resolved_battle_gid,
                    report_kind,
                    group_number=group_number,
                )
            except Exception:
                return None
            if isinstance(data, str):
                data = dict(title="会战报表", metadata="", cards=[], sections=[], note=data)
            cache_info = data.pop("freshness", None)
            raw_items = data.pop("items", None)
            payload = {
                "report": wire_data(data),
                "freshness": cache_info,
            }
            if raw_items is not None:
                payload["items"] = wire_data(raw_items)
            return report_kind, payload

        for built in await asyncio.gather(
            *(_build_report(report_kind) for report_kind in _CLANBATTLE_SNAPSHOT_REPORTS)
        ):
            if built is None:
                continue
            report_kind, payload = built
            for rid in resource_ids:
                items.append(
                    {
                        "module": "clanbattle",
                        "resource_key": f"{report_kind}:{rid}",
                        "payload": payload,
                    }
                )
    return items


def register():
    from src.plugins.management import snapshot_sync

    snapshot_sync.register_provider("clanbattle", build_snapshots)
    if "clanbattle" in portal.modules:
        return
    portal.register(
        Module(
            "clanbattle",
            "公会战",
            "priconne",
            dispatch,
            authorize,
            groups_provider=accessible_groups,
        )
    )


def _body(body, fields):
    if (not isinstance(body, dict) or set(body) != fields or type(body.get("period_id")) is not int or body["period_id"] <= 0
            or "expected" in fields and (not isinstance(body["expected"], str) or len(body["expected"]) != 64)):
        raise HTTPException(422, "提交格式不正确，请刷新重试")
