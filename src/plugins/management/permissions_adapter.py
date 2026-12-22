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

KNOWN_CAPABILITIES = (
    "tournament.admin",
    "aliases.review",
    "aliases.manage",
    "clanbattle.manage",
    "clanbattle.view",
)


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
    aliases: dict[str, list[tuple[str, str, str]]],
) -> list[dict[str, Any]]:
    targets = []
    for subject in subjects:
        entries = aliases.get(subject, [])
        onebot = next(
            (
                external
                for entry_kind, provider, external in entries
                if entry_kind == kind and provider == "onebot"
            ),
            None,
        )
        qq = next(
            (
                external
                for entry_kind, provider, external in entries
                if entry_kind == kind and provider == "qq"
            ),
            None,
        )
        targets.append(
            {
                "id": onebot or qq or subject,
                "subject_uuid": subject,
                "legacy_qq": onebot if kind == "user" else None,
            }
        )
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
        return {}, {}, {}, {}
    async with identity.get_session() as db, db.begin():
        snapshot = await store.snapshot(db)
        capabilities = await store.list_capabilities(db)
        subjects: set[str] = set()
        subjects.update(snapshot.get("global", {}).get("blacklist", []))
        subjects.update(snapshot.get("global", {}).get("whitelist", []))
        for entry in snapshot.get("plugins", {}).values():
            subjects.update(entry.get("blocked_groups", []))
            subjects.update(entry.get("blocked_users", []))
        for owners in capabilities.values():
            subjects.update(owners)
        aliases: dict[str, list[tuple[str, str, str]]] = {}
        if subjects:
            rows = (
                await db.execute(
                    select(
                        ProviderAlias.subject,
                        ProviderAlias.kind,
                        ProviderAlias.provider,
                        ProviderAlias.external,
                    ).where(ProviderAlias.subject.in_(subjects))
                )
            ).all()
            for subject, kind, provider, external in rows:
                aliases.setdefault(subject, []).append((kind, provider, external))
    return snapshot, capabilities, aliases, snapshot.get("plugins", {})


async def _overview() -> dict[str, Any]:
    from src.plugins.permission_admin.core import get_permission_manager

    manager = get_permission_manager()
    snapshot, capabilities, aliases, stored_plugins = await _load_database_state()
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
        "known_capabilities": list(KNOWN_CAPABILITIES),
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
        from src.plugins.management import notify_permissions_invalidated

        await notify_permissions_invalidated(subject_uuid)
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
                for owner in owners:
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
                for owner in owners:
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

    routes = {
        "capabilities/grant",
        "capabilities/revoke",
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


def register() -> None:
    from src.plugins.management import portal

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
