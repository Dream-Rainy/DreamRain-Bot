"""Superuser-only management module for bot permission administration."""
from __future__ import annotations

from typing import Any

from fastapi import HTTPException
from nonebot import logger
from sqlalchemy import select

from src.platform_identity import ProviderAlias
from src.plugins.platform_adapter import identity
from src.qq_identity import number, store_ready

from .portal import Module

CAPABILITY_CATALOG = (
    {
        "id": "aliases.submit",
        "module": "aliases",
        "label": "别名审批 · 检索与提交",
        "description": "可进入别名页，搜索曲库、提交别名申请并管理自己的申请",
    },
    {
        "id": "aliases.review",
        "module": "aliases",
        "label": "别名审批 · 审核队列",
        "description": "额外解锁「审核队列」子页，可通过或拒绝他人的别名申请",
    },
    {
        "id": "aliases.manage",
        "module": "aliases",
        "label": "别名审批 · 曲库与映射管理",
        "description": "额外解锁「作品关系与来源映射」子页及撤回/替换/屏蔽别名操作",
    },
    {
        "id": "clanbattle.view",
        "module": "clanbattle",
        "label": "公会战 · 只读查看",
        "description": "可查看公会战出刀面板、伤害分布、Boss 进度与记录",
    },
    {
        "id": "clanbattle.manage",
        "module": "clanbattle",
        "label": "公会战 · 管理与修正",
        "description": "可修改群播报设置、管理成员关联、清理队列与纠正出刀",
    },
    {
        "id": "tournament.view",
        "module": "tournament",
        "label": "赛事管理 · 只读查看",
        "description": "可进入赛事页查看赛事总览、规则曲库与实时榜单",
    },
    {
        "id": "tournament.admin",
        "module": "tournament",
        "label": "赛事管理 · 创建与全局管理",
        "description": "可创建新赛事并管理全部赛事子页面（单场赛内权限仍可细分）",
    },
)

KNOWN_CAPABILITIES = tuple(item["id"] for item in CAPABILITY_CATALOG)


async def authorize(member) -> bool:
    from src.plugins.management import portal

    return portal.sessions.admin(member)


def _capability(value: Any) -> str:
    from src.plugins.permission_admin import store

    if not isinstance(value, str):
        raise HTTPException(422, "能力名称不能为空")
    try:
        return store._capability(value)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _plugin_id(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 255
        or any(character.isspace() for character in value)
    ):
        raise HTTPException(422, "插件标识不正确")
    return value


def _target(value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 512:
        raise HTTPException(422, "目标标识不正确")
    return value.strip()


def _boolean(value: Any) -> bool:
    if type(value) is not bool:
        raise HTTPException(422, "状态参数不正确")
    return value


def _memory_target(value: Any, kind: str) -> dict[str, Any]:
    visible = str(value)
    return {
        "id": visible,
        "subject_uuid": None,
        "legacy_qq": visible if kind == "user" else None,
    }


def _database_targets(
    subjects: list[str],
    kind: str,
    aliases: dict[str, list[tuple[str, str, str, str]]],
) -> list[dict[str, Any]]:
    targets: list[dict[str, Any]] = []
    by_dedup_key: dict[str, tuple[int, int]] = {}
    for subject in subjects:
        entries = aliases.get(subject, [])
        onebot = next(
            (
                external
                for entry_kind, provider, _, external in entries
                if entry_kind == kind and provider == "onebot"
            ),
            None,
        )
        qq_entries = [
            (scope, external)
            for entry_kind, provider, scope, external in entries
            if entry_kind == kind and provider == "qq"
        ]
        qq = qq_entries[0][1] if qq_entries else None
        is_c2c = any('"c2c"' in scope for scope, _ in qq_entries)
        qq_app = identity._scope_app(qq_entries[0][0]) if qq_entries else None
        priority = (2 if onebot else 0) + (1 if is_c2c else 0)
        entry = {
            "id": onebot or qq or subject,
            "subject_uuid": subject,
            "legacy_qq": onebot if kind == "user" else None,
        }
        if kind == "user" and (onebot or qq):
            dedup_key = (
                f"onebot:{onebot}"
                if onebot
                else f"qq:{qq_app or ''}:{qq}"
            )
            existing = by_dedup_key.get(dedup_key)
            if existing is not None:
                idx, prev_priority = existing
                if priority > prev_priority:
                    targets[idx] = entry
                    by_dedup_key[dedup_key] = (idx, priority)
                continue
            by_dedup_key[dedup_key] = (len(targets), priority)
        targets.append(entry)
    return targets


def _merge_targets(
    stored: list[dict[str, Any]],
    memory: list[int],
    kind: str,
) -> list[dict[str, Any]]:
    targets = list(stored)
    seen = set()
    for target in targets:
        seen.update(
            value
            for value in (
                target.get("id"),
                target.get("subject_uuid"),
                target.get("legacy_qq"),
            )
            if value
        )
    for value in memory:
        visible = str(value)
        if visible in seen:
            continue
        targets.append(_memory_target(value, kind))
        seen.add(visible)
    return targets


async def _load_database_state():
    from src.plugins.permission_admin import store

    if not store_ready():
        return {}, {}, {}, {}, {}
    async with identity.get_session() as db, db.begin():
        snapshot = await store.snapshot(db)
        capabilities = await store.list_capabilities(db)
        group_capabilities = await store.list_group_capabilities(db)
        subjects: set[str] = set()
        subjects.update(snapshot.get("global", {}).get("blacklist", []))
        subjects.update(snapshot.get("global", {}).get("whitelist", []))
        for entry in snapshot.get("plugins", {}).values():
            subjects.update(entry.get("blocked_groups", []))
            subjects.update(entry.get("blocked_users", []))
        for owners in capabilities.values():
            subjects.update(owners)
        for rooms in group_capabilities.values():
            subjects.update(rooms)
        aliases: dict[str, list[tuple[str, str, str, str]]] = {}
        if subjects:
            rows = (
                await db.execute(
                    select(
                        ProviderAlias.subject,
                        ProviderAlias.kind,
                        ProviderAlias.provider,
                        ProviderAlias.scope,
                        ProviderAlias.external,
                    ).where(ProviderAlias.subject.in_(subjects))
                )
            ).all()
            for subject, kind, provider, scope, external in rows:
                aliases.setdefault(subject, []).append(
                    (kind, provider, scope, external)
                )
    return snapshot, capabilities, group_capabilities, aliases, snapshot.get("plugins", {})


async def _list_bot_groups() -> list[dict[str, Any]]:
    import asyncio
    import nonebot
    from nonebot.adapters.onebot.v11 import Bot as OneBot
    from nonebot.adapters.qq import Bot as QQBot

    groups: dict[str, dict[str, Any]] = {}
    bots = list(nonebot.get_bots().values())

    # 1. Real-time OneBot group list via get_group_list() with bounded timeout.
    for bot in bots:
        if not isinstance(bot, OneBot):
            continue
        try:
            raw_groups = await asyncio.wait_for(bot.get_group_list(), timeout=3.0)
        except Exception as exc:
            logger.debug(f"OneBot get_group_list failed: {type(exc).__name__}")
            continue
        for item in raw_groups or ():
            if not isinstance(item, dict) or item.get("group_id") is None:
                continue
            gid = str(item["group_id"])
            name = str(item.get("group_name") or "").strip()
            groups[f"onebot:{gid}"] = {
                "id": gid,
                "name": name or f"QQ 群 {gid}",
                "adapter": "onebot",
                "bot_id": str(bot.self_id),
                "member_count": item.get("member_count"),
                "group_openid": None,
                "legacy_group": gid,
            }

    # 2. Known Official QQ groups from GroupBinding, identity ProviderAlias & passive sightings.
    qq_bots = {str(b.self_id): b for b in bots if isinstance(b, QQBot)}
    known_qq: dict[tuple[str, str], dict[str, Any]] = {}
    removed_qq: set[tuple[str, str]] = set()
    try:
        from src.qq_identity import GroupBinding, store_ready as qq_store_ready

        if qq_store_ready():
            for row in await GroupBinding.all():
                key = (str(row.app_id), str(row.group_openid))
                if row.official_present is False:
                    removed_qq.add(key)
                    continue
                known_qq[key] = {
                    "app_id": str(row.app_id),
                    "group_openid": str(row.group_openid),
                    "legacy_group": str(row.legacy_group) if row.legacy_group else None,
                    "subject_uuid": None,
                }
    except Exception as exc:
        logger.debug(f"GroupBinding list failed: {type(exc).__name__}")

    try:
        from src.qq_group_members import list_observed_groups

        for app_id, group_openid in await list_observed_groups():
            key = (app_id, group_openid)
            if key in removed_qq:
                continue
            known_qq.setdefault(
                key,
                {
                    "app_id": app_id,
                    "group_openid": group_openid,
                    "legacy_group": None,
                    "subject_uuid": None,
                },
            )
    except Exception as exc:
        logger.debug(f"ObservedGroupMember group list failed: {type(exc).__name__}")

    if store_ready():
        try:
            async with identity.get_session() as db:
                alias_rows = (
                    await db.execute(
                        select(
                            ProviderAlias.subject,
                            ProviderAlias.provider,
                            ProviderAlias.scope,
                            ProviderAlias.external,
                        ).where(ProviderAlias.kind == "group")
                    )
                ).all()
            onebot_by_subj = {
                subj: str(ext)
                for subj, prov, _, ext in alias_rows
                if prov == "onebot"
            }
            subj_by_onebot = {
                str(ext): subj
                for subj, prov, _, ext in alias_rows
                if prov == "onebot"
            }
            for gid_str, subj in subj_by_onebot.items():
                existing_ob = groups.get(f"onebot:{gid_str}")
                if existing_ob is not None and not existing_ob.get("subject_uuid"):
                    existing_ob["subject_uuid"] = subj
            for subj, prov, scope_json, ext in alias_rows:
                if prov != "qq":
                    continue
                app_id = identity._scope_app(scope_json) or ""
                key = (app_id, str(ext))
                entry = known_qq.setdefault(
                    key,
                    {
                        "app_id": app_id,
                        "group_openid": str(ext),
                        "legacy_group": onebot_by_subj.get(subj),
                        "subject_uuid": subj,
                    },
                )
                entry["subject_uuid"] = entry.get("subject_uuid") or subj
                if not entry.get("legacy_group") and subj in onebot_by_subj:
                    entry["legacy_group"] = onebot_by_subj[subj]
        except Exception as exc:
            logger.debug(f"ProviderAlias group list failed: {type(exc).__name__}")

    from src.qq_group_members import fetch_qq_group_info

    pending_qq: list[tuple[str, str, dict[str, Any]]] = []
    for (app_id, group_openid), info in known_qq.items():
        legacy = info.get("legacy_group")
        existing = groups.get(f"onebot:{legacy}") if legacy else None
        if existing is not None:
            existing["group_openid"] = group_openid
            if info.get("subject_uuid"):
                existing["subject_uuid"] = info["subject_uuid"]
            continue
        pending_qq.append((app_id, group_openid, info))

    if pending_qq:
        sem = asyncio.Semaphore(5)

        async def _resolve_qq_group(
            app_id: str, group_openid: str, info: dict[str, Any]
        ) -> tuple[str, dict[str, Any]]:
            name = ""
            member_count = None
            bot = qq_bots.get(app_id)
            if bot is not None:
                async with sem:
                    ginfo = await fetch_qq_group_info(bot, group_openid)
                if ginfo is not None:
                    name = str(ginfo.get("group_name") or "").strip()
                    member_count = ginfo.get("member_count")
            legacy = info.get("legacy_group")
            target_id = legacy or group_openid
            return (
                f"qq:{app_id}:{group_openid}",
                {
                    "id": target_id,
                    "name": name or (f"QQ 群 {legacy}" if legacy else f"官方群 {group_openid[:10]}…"),
                    "adapter": "qq",
                    "bot_id": app_id or None,
                    "member_count": member_count,
                    "group_openid": group_openid,
                    "legacy_group": legacy,
                    "subject_uuid": info.get("subject_uuid"),
                },
            )

        for key, entry in await asyncio.gather(
            *(_resolve_qq_group(app_id, group_openid, info) for app_id, group_openid, info in pending_qq)
        ):
            groups[key] = entry

    return sorted(
        groups.values(),
        key=lambda g: (0 if g["adapter"] == "onebot" else 1, g["name"], g["id"]),
    )


async def _overview(bot_groups: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    from src.plugins.permission_admin.core import get_permission_manager

    manager = get_permission_manager()
    snapshot, capabilities, group_capabilities, aliases, stored_plugins = (
        await _load_database_state()
    )
    if bot_groups is None:
        bot_groups = await _list_bot_groups()
    group_names: dict[str, str] = {}
    for g in bot_groups:
        for k in (g.get("id"), g.get("group_openid"), g.get("legacy_group"), g.get("subject_uuid")):
            if k:
                group_names[str(k)] = g["name"]
    loaded_plugins = {
        row["plugin_id"]
        for row in manager.list_loaded_plugins_with_blocks(set())
        if isinstance(row, dict) and isinstance(row.get("plugin_id"), str)
    }
    plugins = []
    for plugin_id in sorted(loaded_plugins | set(stored_plugins)):
        memory = manager.get_snapshot(plugin_id) or {}
        stored = stored_plugins.get(plugin_id, {})
        plugins.append(
            {
                "id": plugin_id,
                "blocked_groups": sorted(
                    {
                        target["id"]
                        for target in _merge_targets(
                            _database_targets(
                                stored.get("blocked_groups", []),
                                "group",
                                aliases,
                            ),
                            memory.get("blocked_groups", []),
                            "group",
                        )
                    }
                ),
                "blocked_users": sorted(
                    {
                        target["id"]
                        for target in _merge_targets(
                            _database_targets(
                                stored.get("blocked_users", []),
                                "user",
                                aliases,
                            ),
                            memory.get("blocked_users", []),
                            "user",
                        )
                    }
                ),
            }
        )

    memory_capabilities = manager.list_capabilities()
    capability_rows = []
    for capability in sorted(set(capabilities) | set(memory_capabilities)):
        targets = _merge_targets(
            _database_targets(
                capabilities.get(capability, []),
                "user",
                aliases,
            ),
            memory_capabilities.get(capability, []),
            "user",
        )
        if targets:
            capability_rows.append(
                {"capability": capability, "targets": targets}
            )

    memory_group_capabilities = manager.list_group_capabilities()
    group_capability_rows = []
    for capability in sorted(set(group_capabilities) | set(memory_group_capabilities)):
        targets = _merge_targets(
            _database_targets(
                group_capabilities.get(capability, []),
                "group",
                aliases,
            ),
            memory_group_capabilities.get(capability, []),
            "group",
        )
        for target in targets:
            target["name"] = (
                group_names.get(str(target.get("id")))
                or group_names.get(str(target.get("subject_uuid")))
                or None
            )
        if targets:
            group_capability_rows.append(
                {"capability": capability, "targets": targets}
            )

    global_entries = {}
    for rule, memory_values in (
        ("blacklist", manager.get_blacklist()),
        ("whitelist", manager.get_whitelist()),
    ):
        global_entries[rule] = _merge_targets(
            _database_targets(
                snapshot.get("global", {}).get(rule, []),
                "user",
                aliases,
            ),
            memory_values,
            "user",
        )

    return {
        "plugins": plugins,
        "capabilities": capability_rows,
        "group_capabilities": group_capability_rows,
        "known_capabilities": list(KNOWN_CAPABILITIES),
        "capability_catalog": list(CAPABILITY_CATALOG),
        "groups": bot_groups,
        "global": global_entries,
    }


def _fallback_user_legacy(target: str) -> str:
    try:
        return number(target)
    except ValueError as exc:
        raise HTTPException(
            422,
            "身份数据库尚未就绪，无法解析该用户标识",
        ) from exc


def _fallback_group_legacy(target: str) -> int:
    try:
        return int(number(target))
    except ValueError as exc:
        raise HTTPException(
            422,
            "身份数据库尚未就绪，无法解析该群标识",
        ) from exc


async def _notify(subject_uuid: str | None) -> None:
    try:
        from src.plugins.management import (
            notify_permissions_invalidated,
            schedule_snapshot_sync,
        )

        await notify_permissions_invalidated(subject_uuid)
        schedule_snapshot_sync("permissions", delay=0.5)
    except Exception as exc:
        logger.debug(
            f"Management permission invalidation failed: {type(exc).__name__}"
        )


async def _set_capability(capability: str, target: str, *, enabled: bool) -> None:
    from src.plugins.permission_admin import store
    from src.plugins.permission_admin.core import get_permission_manager

    manager = get_permission_manager()
    primary_subject = None
    if store_ready():
        try:
            async with identity.get_session() as db, db.begin():
                owners, legacy = await identity.resolve_user_target(db, target)
                write_targets = owners[:1] if enabled else owners
                for owner in write_targets:
                    await store.set_capability(
                        db,
                        capability,
                        owner,
                        enabled=enabled,
                    )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        primary_subject = owners[0] if owners else None
    else:
        legacy = _fallback_user_legacy(target)
    if legacy is not None and str(legacy).isdecimal():
        update = manager.grant_capability if enabled else manager.revoke_capability
        update(capability, int(legacy))
    await _notify(primary_subject)


async def _set_group_capability(
    capability: str, target: str, *, enabled: bool
) -> None:
    from src.plugins.permission_admin import store
    from src.plugins.permission_admin.core import get_permission_manager

    manager = get_permission_manager()
    if store_ready():
        try:
            async with identity.get_session() as db, db.begin():
                room, legacy = await identity.resolve_group_target(db, target)
                await store.set_group_capability(
                    db,
                    capability,
                    room,
                    enabled=enabled,
                )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    else:
        legacy = _fallback_group_legacy(target)
    if legacy is not None:
        update = (
            manager.grant_group_capability
            if enabled
            else manager.revoke_group_capability
        )
        update(capability, int(legacy))
    await _notify(None)


async def _set_group_rule(plugin: str, target: str, *, blocked: bool) -> None:
    from src.plugins.permission_admin import store
    from src.plugins.permission_admin.core import get_permission_manager

    manager = get_permission_manager()
    if store_ready():
        try:
            async with identity.get_session() as db, db.begin():
                room, legacy = await identity.resolve_group_target(db, target)
                await store.set_rule(
                    db,
                    "blocked_groups",
                    room,
                    plugin=plugin,
                    enabled=blocked,
                )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    else:
        legacy = _fallback_group_legacy(target)
    if legacy is not None:
        update = manager.block_in_group if blocked else manager.unblock_in_group
        update(plugin, legacy)
    await _notify(None)


async def _set_user_rule(
    rule: str,
    plugin: str,
    target: str,
    *,
    blocked: bool,
) -> None:
    from src.plugins.permission_admin import store
    from src.plugins.permission_admin.core import get_permission_manager

    manager = get_permission_manager()
    primary_subject = None
    if store_ready():
        try:
            async with identity.get_session() as db, db.begin():
                owners, legacy = await identity.resolve_user_target(db, target)
                write_targets = owners[:1] if blocked else owners
                for owner in write_targets:
                    await store.set_rule(
                        db,
                        rule,
                        owner,
                        plugin=plugin,
                        enabled=blocked,
                    )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        primary_subject = owners[0] if owners else None
    else:
        legacy = _fallback_user_legacy(target)
    if legacy is not None and str(legacy).isdecimal():
        if rule == "blocked_users":
            update = manager.block_user if blocked else manager.unblock_user
            update(plugin, int(legacy))
        elif rule == "blacklist":
            update = manager.add_to_blacklist if blocked else manager.remove_from_blacklist
            update(int(legacy))
        elif rule == "whitelist":
            update = manager.add_to_whitelist if blocked else manager.remove_from_whitelist
            update(int(legacy))
    await _notify(primary_subject)


def _body_fields(body: dict[str, Any] | None, fields: set[str]) -> dict[str, Any]:
    if not isinstance(body, dict) or set(body) != fields:
        raise HTTPException(422, "请求参数不正确")
    return body


async def dispatch(
    member,
    method: str,
    path: str,
    query: dict,
    body: dict | None,
) -> dict[str, Any]:
    if path == "overview":
        if method != "GET":
            raise HTTPException(405, "操作方式不正确")
        return await _overview()

    if path == "groups":
        if method != "GET":
            raise HTTPException(405, "操作方式不正确")
        return {"groups": await _list_bot_groups()}

    routes = {
        "capabilities/grant",
        "capabilities/revoke",
        "capabilities/group/grant",
        "capabilities/group/revoke",
        "plugins/group",
        "plugins/user",
        "global/blacklist",
        "global/whitelist",
    }
    if path not in routes:
        raise HTTPException(404, "接口不存在")
    if method != "POST":
        raise HTTPException(405, "操作方式不正确")

    if path in {"capabilities/grant", "capabilities/revoke"}:
        data = _body_fields(body, {"capability", "target"})
        capability = _capability(data["capability"])
        target = _target(data["target"])
        await _set_capability(
            capability,
            target,
            enabled=path.endswith("/grant"),
        )
        return {"ok": True}

    if path in {"capabilities/group/grant", "capabilities/group/revoke"}:
        data = _body_fields(body, {"capability", "group"})
        capability = _capability(data["capability"])
        group = _target(data["group"])
        await _set_group_capability(
            capability,
            group,
            enabled=path.endswith("/grant"),
        )
        return {"ok": True}

    if path == "plugins/group":
        data = _body_fields(body, {"plugin", "group", "blocked"})
        plugin = _plugin_id(data["plugin"])
        group = _target(data["group"])
        blocked = _boolean(data["blocked"])
        await _set_group_rule(plugin, group, blocked=blocked)
        return {"ok": True}

    if path == "plugins/user":
        data = _body_fields(body, {"plugin", "target", "blocked"})
        plugin = _plugin_id(data["plugin"])
        target = _target(data["target"])
        blocked = _boolean(data["blocked"])
        await _set_user_rule(
            "blocked_users",
            plugin,
            target,
            blocked=blocked,
        )
        return {"ok": True}

    rule = path.split("/", 1)[1]
    data = _body_fields(body, {"target", "enabled"})
    target = _target(data["target"])
    await _set_user_rule(
        rule,
        "",
        target,
        blocked=_boolean(data["enabled"]),
    )
    return {"ok": True}


def _is_placeholder_group_name(name: str) -> bool:
    clean = name.strip()
    return (
        not clean
        or clean.startswith("QQ 群 ")
        or clean.startswith("官方群 ")
    )


async def _build_directory_payload(
    bot_groups: list[dict[str, Any]] | None = None,
) -> dict[str, dict[str, str]]:
    groups_map: dict[str, str] = {}
    users_map: dict[str, str] = {}

    group_list = bot_groups if bot_groups is not None else await _list_bot_groups()
    for g in group_list:
        name = str(g.get("name") or "").strip()
        if _is_placeholder_group_name(name):
            continue
        for key in (g.get("id"), g.get("subject_uuid"), g.get("legacy_group"), g.get("group_openid")):
            if key and str(key).strip():
                groups_map[str(key).strip()] = name

    try:
        from src.qq_group_members import list_observed_user_nicknames

        observed = await list_observed_user_nicknames()
        for (_, openid), nick in observed.items():
            users_map[openid] = nick
        if observed and store_ready():
            openids = sorted({openid for _, openid in observed})
            async with identity.get_session() as db:
                qq_rows = (
                    await db.execute(
                        select(
                            ProviderAlias.subject,
                            ProviderAlias.scope,
                            ProviderAlias.external,
                        ).where(
                            ProviderAlias.kind == "user",
                            ProviderAlias.provider == "qq",
                            ProviderAlias.external.in_(openids),
                        )
                    )
                ).all()
                subjects = {str(subj) for subj, _, _ in qq_rows if subj}
                onebot_by_subj: dict[str, str] = {}
                if subjects:
                    ob_rows = (
                        await db.execute(
                            select(ProviderAlias.subject, ProviderAlias.external).where(
                                ProviderAlias.kind == "user",
                                ProviderAlias.provider == "onebot",
                                ProviderAlias.scope == "",
                                ProviderAlias.subject.in_(sorted(subjects)),
                            )
                        )
                    ).all()
                    onebot_by_subj = {str(s): str(e) for s, e in ob_rows if s and e}
            for subj, scope_json, ext in qq_rows:
                app_id = identity._scope_app(scope_json) or ""
                nick = observed.get((app_id, str(ext))) or users_map.get(str(ext))
                if not nick:
                    continue
                if subj:
                    users_map[str(subj)] = nick
                    if str(subj) in onebot_by_subj:
                        users_map[onebot_by_subj[str(subj)]] = nick
    except Exception as exc:
        logger.debug(f"Permissions directory user lookup skipped: {type(exc).__name__}")

    return {"groups": groups_map, "users": users_map}


async def build_snapshots(scope: str | None = None) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cached_groups: list[dict[str, Any]] | None = None
    if scope in {None, "groups", "directory"}:
        try:
            cached_groups = await _list_bot_groups()
            if scope in {None, "groups"}:
                items.append(
                    {
                        "module": "permissions",
                        "resource_key": "groups",
                        "payload": {"groups": cached_groups},
                    }
                )
        except Exception as exc:
            logger.debug(f"Permissions groups snapshot build skipped: {type(exc).__name__}")
    if scope in {None, "overview"}:
        try:
            items.append(
                {
                    "module": "permissions",
                    "resource_key": "overview",
                    "payload": await _overview(bot_groups=cached_groups),
                }
            )
        except Exception as exc:
            logger.debug(f"Permissions overview snapshot build skipped: {type(exc).__name__}")
    if scope in {None, "directory"}:
        try:
            items.append(
                {
                    "module": "permissions",
                    "resource_key": "directory",
                    "payload": await _build_directory_payload(cached_groups),
                }
            )
        except Exception as exc:
            logger.debug(f"Permissions directory snapshot build skipped: {type(exc).__name__}")
    return items


def register() -> None:
    from src.plugins.management import portal, snapshot_sync

    snapshot_sync.register_provider(
        "permissions", build_snapshots, periodic=True, periodic_interval=300.0
    )
    if "permissions" in portal.modules:
        return
    portal.register(
        Module(
            id="permissions",
            title="权限管理",
            plugin="permission_admin",
            dispatch=dispatch,
            authorize=authorize,
        )
    )
