"""Permission storage on the identity database. The caller owns each transaction."""

import hashlib
import json
from uuid import UUID

from src.platform_identity import ProviderAlias, ProviderKey, active, register_merge_handler, resolve, serialize_sqlite
from src.qq_group_members import ObservedGroupMember
from nonebot_plugin_orm import Model
from sqlalchemy import BigInteger, ForeignKey, String, delete, literal, or_, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column


class PermissionRule(Model):
    __tablename__ = "bot_permission_rule"
    __bind_key__ = "priconne"
    subject: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), primary_key=True)
    rule: Mapped[str] = mapped_column(String(16), primary_key=True)
    plugin: Mapped[str] = mapped_column(String(255), primary_key=True)


class MatcherLevel(Model):
    __tablename__ = "bot_permission_level"
    __bind_key__ = "priconne"
    plugin: Mapped[str] = mapped_column(String(255), primary_key=True)
    handler: Mapped[str] = mapped_column(String(255), primary_key=True)
    level: Mapped[int]


class PermissionState(Model):
    __tablename__ = "bot_permission_state"
    __bind_key__ = "priconne"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    revision: Mapped[int] = mapped_column(BigInteger)
    source_digest: Mapped[str | None] = mapped_column(String(64))


TABLES = (
    PermissionRule.__table__,
    MatcherLevel.__table__,
    PermissionState.__table__,
    ObservedGroupMember.__table__,
)
GLOBAL = ("blacklist", "whitelist")
PLUGIN = ("blocked_users", "blocked_groups")
CAPABILITY = "capability"
GROUP_CAPABILITY = "group_cap"
STANDARD_RULES = (*GLOBAL, *PLUGIN)


class StaleSnapshot(ValueError):
    """Another transaction has changed permissions since this snapshot was exported."""


def _name(value):
    if not isinstance(value, str) or not 0 < len(value) <= 255:
        raise ValueError("插件或 handler 名称无效")
    return value


def _capability(value):
    if not isinstance(value, str):
        raise ValueError("能力名称不能为空")
    cap = value.strip().lower()
    if not 0 < len(cap) <= 255:
        raise ValueError("能力名称不能为空")
    return cap


def _kind(rule, plugin):
    if rule in GLOBAL and plugin == "":
        return "user"
    if rule in PLUGIN:
        _name(plugin)
        return "group" if rule == "blocked_groups" else "user"
    raise ValueError("权限规则类型或作用域错误")


async def _state(session, *, write):
    # SQLite ignores FOR UPDATE. Acquire its write reservation before any snapshot
    # reads, just as the identity resolver does. PostgreSQL readers share a lock.
    await serialize_sqlite(session)
    query = (select(PermissionState).where(PermissionState.id == 1)
             .with_for_update(read=not write).execution_options(populate_existing=True))
    state = await session.scalar(query)
    if state is not None:
        return state
    # An ORM schema sync creates the tables without running the Alembic seed insert.
    try:
        async with session.begin_nested():
            state = PermissionState(id=1, revision=0)
            session.add(state)
            await session.flush()
    except IntegrityError:
        state = await session.scalar(query)
        if state is None:
            raise
    return state


async def set_rule(session, rule, subject, *, plugin="", enabled):
    kind = _kind(rule, plugin)
    owner = await active(session, subject, kind)
    state = await _state(session, write=True)
    existing = await session.get(PermissionRule, (owner, rule, plugin))
    if (existing is not None) == enabled:
        return
    if enabled:
        session.add(PermissionRule(subject=owner, rule=rule, plugin=plugin))
    else:
        await session.delete(existing)
    state.revision += 1
    await session.flush()


async def is_allowed(session, plugin, *, user=None, group=None):
    await _state(session, write=False)
    denied = []
    if user is not None:
        raw_users = (user,) if isinstance(user, str) else tuple(user)
        owners = [await active(session, item, "user", lock=False) for item in raw_users if item]
        if owners:
            denied.append(PermissionRule.subject.in_(owners) & (PermissionRule.rule == "blacklist"))
            denied.append(PermissionRule.subject.in_(owners) & (PermissionRule.rule == "blocked_users")
                          & (PermissionRule.plugin == plugin))
    if group is not None:
        room = await active(session, group, "group", lock=False)
        denied.append((PermissionRule.subject == room) & (PermissionRule.rule == "blocked_groups")
                      & (PermissionRule.plugin == plugin))
    if not denied:
        return True
    return await session.scalar(select(PermissionRule.subject).where(or_(*denied)).limit(1)) is None


async def set_capability(session, capability, subject, *, enabled):
    cap = _capability(capability)
    owner = await active(session, subject, "user")
    state = await _state(session, write=True)
    existing = await session.get(PermissionRule, (owner, CAPABILITY, cap))
    if (existing is not None) == enabled:
        return
    if enabled:
        session.add(PermissionRule(subject=owner, rule=CAPABILITY, plugin=cap))
    else:
        await session.delete(existing)
    state.revision += 1
    await session.flush()


async def has_capability(session, capability, user):
    cap = _capability(capability)
    raw_users = (user,) if isinstance(user, str) else tuple(user)
    owners = [await active(session, item, "user", lock=False) for item in raw_users if item]
    if not owners:
        return False
    await _state(session, write=False)
    rows = (
        await session.scalars(
            select(PermissionRule.rule).where(
                PermissionRule.subject.in_(owners),
                or_(
                    (PermissionRule.rule == "blacklist") & (PermissionRule.plugin == ""),
                    (PermissionRule.rule == CAPABILITY) & (PermissionRule.plugin == cap),
                ),
            )
        )
    ).all()
    if "blacklist" in rows:
        return False
    return CAPABILITY in rows


async def list_capabilities(session, capability=None):
    cap = _capability(capability) if capability is not None else None
    await _state(session, write=False)
    query = select(PermissionRule.plugin, PermissionRule.subject).where(
        PermissionRule.rule == CAPABILITY
    )
    if cap is not None:
        query = query.where(PermissionRule.plugin == cap)
    rows = (await session.execute(query.order_by(PermissionRule.plugin, PermissionRule.subject))).all()
    result: dict[str, list[str]] = {}
    for name, owner in rows:
        result.setdefault(name, []).append(owner)
    return result


async def set_group_capability(session, capability, group_subject, *, enabled):
    cap = _capability(capability)
    room = await active(session, group_subject, "group")
    state = await _state(session, write=True)
    existing = await session.get(PermissionRule, (room, GROUP_CAPABILITY, cap))
    if (existing is not None) == enabled:
        return
    if enabled:
        session.add(PermissionRule(subject=room, rule=GROUP_CAPABILITY, plugin=cap))
    else:
        await session.delete(existing)
    state.revision += 1
    await session.flush()


async def list_group_capabilities(session, capability=None):
    cap = _capability(capability) if capability is not None else None
    await _state(session, write=False)
    query = select(PermissionRule.plugin, PermissionRule.subject).where(
        PermissionRule.rule == GROUP_CAPABILITY
    )
    if cap is not None:
        query = query.where(PermissionRule.plugin == cap)
    rows = (await session.execute(query.order_by(PermissionRule.plugin, PermissionRule.subject))).all()
    result: dict[str, list[str]] = {}
    for name, room in rows:
        result.setdefault(name, []).append(room)
    return result


async def blocked_plugins_for_group(session, group) -> set[str]:
    room = await active(session, group, "group", lock=False)
    await _state(session, write=False)
    return set(
        (
            await session.scalars(
                select(PermissionRule.plugin).where(
                    PermissionRule.subject == room,
                    PermissionRule.rule == "blocked_groups",
                )
            )
        ).all()
    )


async def event_rules(session, plugin, keys):
    """Read rules for provider aliases without creating a subject for a read-only command."""
    alias = ProviderAlias
    rule = PermissionRule
    level = MatcherLevel
    restrictions = (
        select(rule.rule, literal(""), literal(0))
        .join(alias, alias.subject == rule.subject)
        .where(
            tuple_(alias.kind, alias.provider, alias.scope, alias.external).in_(
                [(key.kind, key.provider, key.scope, key.external) for key in keys]
            ),
            rule.rule.in_(STANDARD_RULES),
            rule.plugin.in_(("", plugin)),
        )
    )
    levels = select(literal("level"), level.handler, level.level).where(level.plugin == plugin)
    rows = (await session.execute(restrictions.union_all(levels))).all()
    return (
        {rule for rule, _, _ in rows if rule != "level"},
        {handler: value for rule, handler, value in rows if rule == "level"},
    )


async def set_level(session, plugin, handler, level):
    key = _name(plugin), _name(handler)
    state = await _state(session, write=True)
    existing = await session.get(MatcherLevel, key)
    if level is None:
        if existing is None:
            return
        await session.delete(existing)
    elif existing is None:
        session.add(MatcherLevel(plugin=plugin, handler=handler, level=level))
    elif existing.level == level:
        return
    else:
        existing.level = level
    state.revision += 1


async def clear_blocks(session, plugin):
    state = await _state(session, write=True)
    deleted = await session.execute(
        delete(PermissionRule).where(PermissionRule.plugin == _name(plugin), PermissionRule.rule.in_(PLUGIN))
    )
    if deleted.rowcount:
        state.revision += 1


async def merge_permissions(session, old, new, kind):
    state = await _state(session, write=True)
    old_rules = (await session.scalars(select(PermissionRule).where(PermissionRule.subject == old))).all()
    if not old_rules:
        return
    for row in old_rules:
        if await session.get(PermissionRule, (new, row.rule, row.plugin)) is None:
            row.subject = new
        else:
            await session.delete(row)
    state.revision += 1
    await session.flush()


register_merge_handler((PermissionRule.__table__,), merge_permissions)


def _contents(document, version):
    if not isinstance(document, dict) or document.get("version") != version:
        raise ValueError(f"需要 v{version} 权限快照")
    global_rules = document.get("global", {} if version == 3 else None)
    plugins = document.get("plugins")
    if not isinstance(plugins, dict) or not isinstance(global_rules, dict):
        raise ValueError("权限快照缺少有效的 plugins 或 global")
    if global_rules.keys() - set(GLOBAL):
        raise ValueError("未知全局权限项")
    if version == 4 and global_rules.keys() != set(GLOBAL):
        raise ValueError("v4 快照必须同时包含全局黑名单与白名单")
    rules, levels = set(), {}
    sections = [("", global_rules, GLOBAL)]
    for plugin, entry in plugins.items():
        _name(plugin)
        if not isinstance(entry, dict):
            raise ValueError("插件权限项格式错误")
        allowed = {*PLUGIN, "matcher_levels"}
        if version == 3:
            allowed.add("group_whitelist")  # Already ignored by the v3 manager.
        if entry.keys() - allowed:
            raise ValueError("未知插件权限项")
        matchers = entry.get("matcher_levels", {})
        if not isinstance(matchers, dict):
            raise ValueError("matcher_levels 格式错误")
        for handler, level in matchers.items():
            if type(level) is not int:
                raise ValueError("handler 权限等级必须是整数")
            levels[plugin, _name(handler)] = level
        sections.append((plugin, entry, PLUGIN))
    for plugin, entry, fields in sections:
        for rule in fields:
            values = entry.get(rule, [])
            if not isinstance(values, list):
                raise ValueError(f"{rule} 应为列表")
            for value in values:
                if version == 3:
                    number = str(value)
                    if not number.isascii() or not number.isdecimal() or int(number) <= 0:
                        raise ValueError(f"{rule} 的旧号码无效")
                    value = str(int(number))
                else:
                    if not isinstance(value, str):
                        raise ValueError(f"{rule} 的 UUID 无效")
                    value = str(UUID(value))
                rules.add((rule, plugin, value))
    return rules, levels


async def _canonical_rules(session, rules, *, legacy):
    keys = sorted({(_kind(rule, plugin), value) for rule, plugin, value in rules})
    owners = {}
    for kind, value in keys:
        if legacy:
            owner = await resolve(session, ProviderKey.onebot(kind, value))
        else:
            owner = await active(session, value, kind)
        owners[kind, value] = owner
    return {(owners[_kind(rule, plugin), value], rule, plugin) for rule, plugin, value in rules}


def _already_imported(recorded, digest):
    if recorded is None:
        return False
    if recorded != digest:
        raise ValueError("已导入不同来源的 v3 权限，请核对快照")
    return True


async def import_v3(session, document):
    """Import once, including old numbers with no prior bot events."""
    rules, levels = _contents(document, 3)
    normalized = [sorted(rules), sorted(levels.items())]
    digest = hashlib.sha256(json.dumps(normalized, ensure_ascii=False).encode()).hexdigest()
    await serialize_sqlite(session)
    recorded = await session.scalar(select(PermissionState.source_digest).where(PermissionState.id == 1))
    if _already_imported(recorded, digest):
        return False
    # Keep new aliases and rules atomic even when the caller handles an import conflict.
    async with session.begin_nested():
        canonical = await _canonical_rules(session, rules, legacy=True)
        state = await _state(session, write=True)
        if _already_imported(state.source_digest, digest):
            return False
        for owner, rule, plugin in sorted(canonical):
            if await session.get(PermissionRule, (owner, rule, plugin)) is None:
                session.add(PermissionRule(subject=owner, rule=rule, plugin=plugin))
        for (plugin, handler), level in levels.items():
            existing = await session.get(MatcherLevel, (plugin, handler))
            if existing is None:
                session.add(MatcherLevel(plugin=plugin, handler=handler, level=level))
            elif existing.level != level:
                raise ValueError("已存在不同的 handler 等级，请核对旧权限")
        state.source_digest = digest
        state.revision += 1
        await session.flush()
    return True


async def snapshot(session):
    state = await _state(session, write=False)
    global_rules = {rule: [] for rule in GLOBAL}
    plugins = {}
    rows = await session.execute(select(PermissionRule.subject, PermissionRule.rule, PermissionRule.plugin)
                                 .where(PermissionRule.rule.in_(STANDARD_RULES))
                                 .order_by(PermissionRule.plugin, PermissionRule.rule, PermissionRule.subject))
    for owner, rule, plugin in rows:
        entry = plugins.setdefault(plugin, {}) if plugin else global_rules
        entry.setdefault(rule, []).append(owner)
    for row in await session.scalars(select(MatcherLevel).order_by(MatcherLevel.plugin, MatcherLevel.handler)):
        plugins.setdefault(row.plugin, {}).setdefault("matcher_levels", {})[row.handler] = row.level
    return {"version": 4, "revision": state.revision, "global": global_rules, "plugins": plugins}


async def reload_v4(session, document):
    """Replace rules only from a complete, current revision of the database."""
    rules, levels = _contents(document, 4)
    revision = document.get("revision")
    if type(revision) is not int or revision < 0:
        raise ValueError("缺少有效的权限修订号")
    canonical = await _canonical_rules(session, rules, legacy=False)
    state = await _state(session, write=True)
    if state.revision != revision:
        raise StaleSnapshot(f"权限快照修订 {revision} 已过时，当前修订为 {state.revision}")
    await session.execute(delete(PermissionRule).where(PermissionRule.rule.in_(STANDARD_RULES)))
    await session.execute(delete(MatcherLevel))
    session.add_all(PermissionRule(subject=owner, rule=rule, plugin=plugin)
                    for owner, rule, plugin in sorted(canonical))
    session.add_all(MatcherLevel(plugin=plugin, handler=handler, level=level)
                    for (plugin, handler), level in levels.items())
    state.revision += 1
    await session.flush()
