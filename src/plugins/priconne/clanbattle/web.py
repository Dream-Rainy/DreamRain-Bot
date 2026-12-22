"""Clan battle management adapter; all group privileges are checked on the bot."""
from pathlib import Path

from fastapi import HTTPException
from nonebot import get_bot, require
from time import perf_counter

require("src.plugins.management")
from src.plugins.management import portal
from src.plugins.management.portal import Module, context_allowed, member_has_capability, request_scope
from src.qq_identity import OfficialIdentity, group_by_number, group_for, native_group
from src.platform_identity import IdentityConflict, ProviderKey
from src.plugins.platform_adapter import identity
from src.plugins.management.session import group_identifier
from src.plugins.platform_adapter.legacy import OfficialGroupMembers
from .service import battle_group, query_report, push_settings, update_push_settings, freshness
from .service import people_data, change_member_link, remove_registration, record_rows, record_view, record_detail, change_record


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
        is_super_or_manage = portal.sessions.admin(member) or await member_has_capability(
            member,
            "clanbattle.manage",
        )
        can_view_any = is_super_or_manage or await member_has_capability(
            member,
            "clanbattle.view",
        )
        if proof is not None:
            bot, admin = proof
            if write and not admin:
                raise HTTPException(403, "仅群管理员可修改设置")
            return proof
        bot = get_bot(member.bot_id)
        if member.adapter == "qq":
            if isinstance(group_id, int):
                route = await group_by_number(group_id)
                if not route or route.app_id != member.bot_id:
                    raise HTTPException(403, "该群尚未关联此官方 Bot")
                room = route.group_openid
            else:
                scope_key = ProviderKey.official_group_scope(member.bot_id)
                async with identity.get_session() as db:
                    room = await identity.provider_address(db, group_id, "group", "qq", scope_key)
                if not room:
                    raise HTTPException(403, "该群尚未关联此官方 Bot")
                route = await group_for(OfficialIdentity(member.bot_id, "", room))
            if route and route.effective_delivery != "qq":
                raise HTTPException(403, "当前群尚未向此官方 Bot 开放")
            await bot.get_group_bot_state(group_id=room)
            lookup = OfficialGroupMembers(bot, group_openid=room)
            async with identity.get_session() as db, db.begin():
                user = await member.current_subject(db) if member.subject else member.legacy_qq
            if not user:
                if can_view_any:
                    admin = is_super_or_manage
                    if write and not admin:
                        raise HTTPException(403, "仅群管理员可修改设置")
                    if scope is not None:
                        scope["groups"][key] = (lookup, admin)
                    return lookup, admin
                raise HTTPException(403, "请先核验好友和群成员身份")
            try:
                current = await lookup.get_group_member_info(group_id=group_id, user_id=user)
            except ValueError:
                if not can_view_any:
                    raise
                admin = is_super_or_manage
                if write and not admin:
                    raise HTTPException(403, "仅群管理员可修改设置")
                if scope is not None:
                    scope["groups"][key] = (lookup, admin)
                return lookup, admin
            admin = current["role"] in {"admin", "owner"} or is_super_or_manage
            if write and not admin:
                raise HTTPException(403, "仅群管理员可修改设置")
            if scope is not None:
                scope["groups"][key] = (lookup, admin)
            return lookup, admin
        if not isinstance(group_id, int):
            async with identity.get_session() as db:
                number = await identity.provider_address(db, group_id, "group", "onebot", "")
            if not number:
                raise HTTPException(403, "该群尚未关联此 OneBot")
            group_id = int(number)
        # Check the bot's membership even for superusers; never trust a supplied group id.
        if scope is not None:
            scope["auth_calls"] += 1
        await bot.get_group_member_info(group_id=group_id, user_id=int(bot.self_id), no_cache=True)
        if is_super_or_manage:
            if scope is not None:
                scope["groups"][key] = (bot, True)
            return bot, True
        if can_view_any:
            if write:
                raise HTTPException(403, "仅群管理员可修改设置")
            if scope is not None:
                scope["groups"][key] = (bot, False)
            return bot, False
        if scope is not None:
            scope["auth_calls"] += 1
        role = await bot.get_group_member_info(group_id=group_id, user_id=int(member.platform_id), no_cache=True)
        if str(role.get("user_id")) != member.platform_id:
            raise ValueError("Unknown group member")
        admin = role.get("role") in {"owner", "admin"}
        if scope is not None:
            scope["groups"][key] = (bot, admin)
        if write and not admin:
            raise HTTPException(403, "仅群管理员可修改设置")
        return bot, admin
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
    if member.group_id is not None:
        try:
            _, admin = await group_access(member, member.group_id)
        except HTTPException:
            return []
        return [
            {
                "id": str(member.group_id),
                "label": str(member.group_id),
                "editable": bool(admin),
            }
        ]
    groups = []
    for group_id in discover_clanbattle_groups():
        try:
            _, admin = await group_access(member, group_id)
        except HTTPException:
            continue
        groups.append(
            {
                "id": str(group_id),
                "label": str(group_id),
                "editable": bool(admin),
            }
        )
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
    try:
        group_id = group_identifier(raw)
    except ValueError:
        raise HTTPException(422, "请输入有效群号或群 UUID")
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
        else:
            settings = await push_settings(group_id)
        return {"settings": settings, "editable": admin}
    # 群号只在通过协议侧成员与权限核验后才转换为业务身份。
    group_number = group_id
    if member.adapter == "onebot" and isinstance(group_id, str):
        async with identity.get_session() as db:
            group_number = int(await identity.provider_address(db, group_id, "group", "onebot", ""))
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
        return await change_member_link(bot, group_id, body[field], body["uid"], actor=actor,
                    admin=admin, expected=body["expected"], period_id=body["period_id"], group_number=group_number)
    if path == "queues/delete":
        _body(body, {"period_id", "expected", "kind", "id"})
        if type(body["id"]) is not int or body["id"] <= 0 or body["kind"] not in {"apply", "tree", "subscribe"}:
            raise HTTPException(422, "登记格式不正确")
        return await remove_registration(group_id, body["period_id"], body["kind"], body["id"], body["expected"], actor=actor)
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


def register():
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
