from nonebot import get_driver, on_command
from nonebot.adapters import Bot, Event, Message
from nonebot.adapters.qq import C2CMessageCreateEvent, GroupMessageCreateEvent
from nonebot.params import CommandArg
from nonebot.permission import Permission
from nonebot.plugin import PluginMetadata
from sqlalchemy import select

from src.platform_identity import ProviderAlias
from src.plugin_adapters.context import BOT_ADMIN
from src.plugin_routing import register_feature
from src.qq_identity import number, official_superuser, store_ready
from src.qq_markdown import HelpItem, render_help_markdown
from src.plugins.platform_adapter import identity, send_rendered
from src.plugins.platform_adapter.context import PlatformContext

from . import store  # Register permission models and their identity merger for the ORM.
from .config import Config, plugin_config
from .core import get_permission_manager
from .privilege import PrivilegeLevel, level_name

# ── 自初始化：插件加载后自动完成权限表加载和 Matcher 守卫安装 ──

_driver = get_driver()


@_driver.on_startup
async def _init_permission_admin():
    from .core import install_global_matcher_guard, load_permission_store

    load_permission_store()
    install_global_matcher_guard()

__plugin_meta__ = PluginMetadata(
    name="permission_admin",
    description="按群/用户禁用插件（SUPERUSER）；默认全群全用户可用",
    config=Config,
    usage=(
        "perm — 帮助\n"
        "perm list — 在群内查看各插件在本群是否可用（✓/✗）\n"
        "perm on|off <plugin_id> — 在当前群恢复/禁用该插件（须群内）\n"
        "perm glob|g on|off <plugin_id> <目标群号> — 在控制台群内远程设置（须配置 control_groups）\n"
        "perm user on|off <plugin_id> <uid|@成员> — 对指定用户恢复/禁用该插件\n"
        "perm wl <plugin_id> — 查看已禁用群号/用户列表\n"
        "perm clear <plugin_id> — 清除该插件全部群和用户的禁用\n"
        "perm matchers <plugin_id> — 列出插件所有 matcher 的 handler 名\n"
        "perm level list|set|reset — 管理 matcher 级最低特权等级\n"
        "perm blacklist add|del <uid|@成员> | list — 管理全局黑名单\n"
        "perm whitelist add|del <uid|@成员> | list — 管理全局白名单\n"
        "perm cap grant|revoke <capability> <uid|@成员> | group grant|revoke <capability> <群> | list [capability] — 管理全局/群能力授权"
    ),
)

async def _is_perm_admin(bot: Bot, event: Event) -> bool:
    if isinstance(event, (C2CMessageCreateEvent, GroupMessageCreateEvent)):
        return official_superuser(bot, event)
    return await BOT_ADMIN(bot, event)


_cmd = on_command("perm", permission=Permission(_is_perm_admin), priority=1, block=True, force_whitespace=True)
register_feature(_cmd, "permission_admin", stateless=True)

_TICK = "✓"
_CROSS = "✗"


async def _notify_management(subject_uuid: str | None = None) -> None:
    try:
        from src.plugins.management import notify_permissions_invalidated

        await notify_permissions_invalidated(subject_uuid)
    except Exception:
        pass


def _help(official=False) -> str:
    if official:
        return (
            "perm list <群号/群UUID/group_openid>\n"
            "perm glob|g on|off <plugin_id> <群号/群UUID/group_openid>\n"
            "perm user on|off <plugin_id> <QQ号/OpenID/用户UUID/@成员>\n"
            "perm matchers <plugin_id>\n"
            "perm level list|set|reset\n"
            "perm blacklist add|del <QQ号/OpenID/用户UUID/@成员> | list\n"
            "perm whitelist add|del <QQ号/OpenID/用户UUID/@成员> | list\n"
            "perm cap grant|revoke <capability> <QQ号/OpenID/用户UUID/@成员> | group grant|revoke <capability> <群> | list [capability]"
        )
    return (
        "[perm] SUPERUSER\n"
        "perm list [群号/群UUID/group_openid]\n"
        "perm on|off <plugin_id>（在目标群内发送）\n"
        "perm glob|g on|off <plugin_id> <目标群>（须在控制台群，见 control_groups）\n"
        "perm user on|off <plugin_id> <uid|@成员>\n"
        "perm wl <plugin_id>\n"
        "perm clear <plugin_id>\n"
        "perm matchers <plugin_id>\n"
        "perm level list|set <pid> <handler> <level>|reset <pid> <handler>\n"
        "perm blacklist add|del <uid|@成员> | list\n"
        "perm whitelist add|del <uid|@成员> | list\n"
        "perm cap grant|revoke <capability> <uid|@成员> | group grant|revoke <capability> <群> | list [capability]"
    )


def _help_markdown(*, official: bool, group: bool) -> str:
    if official:
        items = [
            HelpItem("/perm list ", "查看指定群的插件禁用状态", label="/perm list <群号/UUID/group_openid>"),
            HelpItem("/perm glob ", "远程开关群插件", label="/perm glob on|off <plugin_id> <目标群>"),
            HelpItem("/perm user ", "开关用户插件权限", label="/perm user on|off <plugin_id> <用户>"),
            HelpItem("/perm matchers ", "查看插件 matcher 列表", label="/perm matchers <plugin_id>"),
            HelpItem("/perm level list", "查看 matcher 权限等级", auto_send=True),
            HelpItem("/perm blacklist list", "查看全局黑名单", auto_send=True),
            HelpItem("/perm whitelist list", "查看全局白名单", auto_send=True),
            HelpItem("/perm cap list", "查看已授予的能力列表", auto_send=True),
            HelpItem("/perm cap grant ", "授予用户能力", label="/perm cap grant <capability> <用户>"),
            HelpItem("/perm cap group grant ", "授予整群能力", label="/perm cap group grant <capability> <群>"),
        ]
    else:
        items = [
            HelpItem("/perm list", "查看当前群插件状态", auto_send=True),
            HelpItem("/perm on ", "在当前群启用插件", label="/perm on <plugin_id>"),
            HelpItem("/perm off ", "在当前群禁用插件", label="/perm off <plugin_id>"),
            HelpItem("/perm user ", "开关用户插件权限", label="/perm user on|off <plugin_id> <uid|@成员>"),
            HelpItem("/perm blacklist list", "查看全局黑名单", auto_send=True),
            HelpItem("/perm whitelist list", "查看全局白名单", auto_send=True),
            HelpItem("/perm cap list", "查看能力授予列表", auto_send=True),
            HelpItem("/perm cap grant ", "授予能力", label="/perm cap grant <capability> <uid|@成员>"),
        ]
    return render_help_markdown("权限管理 /perm 帮助", items, group=group)


async def _set_user_rule(
    rule, target, *, plugin="", enabled, app_id=None, group_openid=None
):
    async with identity.get_session() as db, db.begin():
        owners, legacy = await identity.resolve_user_target(
            db, target, app_id=app_id, group_openid=group_openid
        )
        for owner in owners:
            await store.set_rule(db, rule, owner, plugin=plugin, enabled=enabled)
    manager = get_permission_manager()
    if legacy is not None and str(legacy).isascii() and str(legacy).isdecimal():
        user_id = int(legacy)
        if rule == "blocked_users":
            update = manager.block_user if enabled else manager.unblock_user
            update(plugin, user_id)
        elif rule == "blacklist":
            update = manager.add_to_blacklist if enabled else manager.remove_from_blacklist
            update(user_id)
        elif rule == "whitelist":
            update = manager.add_to_whitelist if enabled else manager.remove_from_whitelist
            update(user_id)
    await _notify_management(owners[0] if owners else None)
    return legacy


async def _set_capability(
    capability, target, *, enabled, app_id=None, group_openid=None
):
    async with identity.get_session() as db, db.begin():
        owners, legacy = await identity.resolve_user_target(
            db, target, app_id=app_id, group_openid=group_openid
        )
        for owner in owners:
            await store.set_capability(db, capability, owner, enabled=enabled)
    if legacy is not None and str(legacy).isascii() and str(legacy).isdecimal():
        manager = get_permission_manager()
        update = manager.grant_capability if enabled else manager.revoke_capability
        update(capability, int(legacy))
    await _notify_management(owners[0] if owners else None)
    return legacy


async def _set_group_capability(capability, target, *, enabled, app_id=None):
    async with identity.get_session() as db, db.begin():
        room, legacy_gid = await identity.resolve_group_target(
            db, str(target), app_id=app_id
        )
        await store.set_group_capability(db, capability, room, enabled=enabled)
    if legacy_gid is not None:
        manager = get_permission_manager()
        update = (
            manager.grant_group_capability
            if enabled
            else manager.revoke_group_capability
        )
        update(capability, int(legacy_gid))
    await _notify_management(None)
    return legacy_gid


async def _resolve_user_arg(
    bot: Bot,
    event: Event,
    parts: list[str],
    target_index: int,
    usage: str,
    *,
    official_group: bool,
) -> str:
    mention: str | None = None
    if official_group or isinstance(event, identity.GroupMessageEvent):
        try:
            mention = identity.group_member_mention(bot, event)
        except identity.IdentityConflict as exc:
            await _cmd.finish(str(exc))

    if len(parts) == target_index:
        if mention is not None:
            return mention
        await _cmd.finish(usage)
    if len(parts) == target_index + 1:
        if mention is not None:
            await _cmd.finish("请不要同时提供用户标识和 @成员。")
        raw_target = parts[target_index]
        if raw_target.startswith("@"):
            if official_group:
                await _cmd.finish(
                    "未能从官方 QQ 群事件中获取被 @ 成员的 OpenID"
                    "（部分普通官群回调不会下发其他成员的 @ 信息）；"
                    "请让对方发送 /openid 获取标识后再授权，或直接提供 QQ 号/用户 UUID。"
                )
            await _cmd.finish(
                "未能识别 @目标，请使用群内真实 @ 选择器，或直接提供 QQ 号/OpenID/用户 UUID。"
            )
        return raw_target
    await _cmd.finish(usage)


async def _list_capabilities_display(cap_arg, mgr, *, uuid_permissions):
    caps: dict[str, list[str]] = {
        name: [str(uid) for uid in uids]
        for name, uids in mgr.list_capabilities(cap_arg).items()
    }
    if not uuid_permissions:
        return caps
    async with identity.get_session() as db, db.begin():
        db_caps = await store.list_capabilities(db, cap_arg)
        subjects = sorted({owner for owners in db_caps.values() for owner in owners})
        labels: dict[str, str] = {}
        if subjects:
            aliases = (
                await db.execute(
                    select(
                        ProviderAlias.subject,
                        ProviderAlias.provider,
                        ProviderAlias.external,
                    ).where(
                        ProviderAlias.kind == "user",
                        ProviderAlias.subject.in_(subjects),
                    )
                )
            ).all()
            by_subject: dict[str, list[tuple[str, str]]] = {}
            for subj, provider, external in aliases:
                by_subject.setdefault(subj, []).append((provider, external))
            for subj in subjects:
                entries = by_subject.get(subj, [])
                onebot_ids = [ext for prov, ext in entries if prov == "onebot"]
                qq_ids = [ext for prov, ext in entries if prov == "qq"]
                labels[subj] = (
                    onebot_ids[0]
                    if onebot_ids
                    else qq_ids[0]
                    if qq_ids
                    else subj
                )
        for name, owners in db_caps.items():
            target_list = caps.setdefault(name, [])
            for owner in owners:
                label = labels.get(owner, owner)
                if label not in target_list:
                    target_list.append(label)
    for name, gids in mgr.list_group_capabilities(cap_arg).items():
        target_list = caps.setdefault(name, [])
        for gid in gids:
            label = f"群:{gid}"
            if label not in target_list:
                target_list.append(label)
    if uuid_permissions:
        async with identity.get_session() as db, db.begin():
            db_group_caps = await store.list_group_capabilities(db, cap_arg)
            rooms = sorted({room for items in db_group_caps.values() for room in items})
            group_labels: dict[str, str] = {}
            if rooms:
                aliases = (
                    await db.execute(
                        select(
                            ProviderAlias.subject,
                            ProviderAlias.provider,
                            ProviderAlias.external,
                        ).where(
                            ProviderAlias.kind == "group",
                            ProviderAlias.subject.in_(rooms),
                        )
                    )
                ).all()
                by_room: dict[str, list[tuple[str, str]]] = {}
                for room, provider, external in aliases:
                    by_room.setdefault(room, []).append((provider, external))
                for room in rooms:
                    entries = by_room.get(room, [])
                    onebot_ids = [ext for prov, ext in entries if prov == "onebot"]
                    qq_ids = [ext for prov, ext in entries if prov == "qq"]
                    group_labels[room] = (
                        onebot_ids[0] if onebot_ids else qq_ids[0] if qq_ids else room
                    )
            for name, items in db_group_caps.items():
                target_list = caps.setdefault(name, [])
                for room in items:
                    label = f"群:{group_labels.get(room, room)}"
                    if label not in target_list:
                        target_list.append(label)
    return {name: values for name, values in sorted(caps.items()) if values}


async def _set_group_rule(plugin, target, *, enabled, app_id=None, uuid_permissions=True):
    legacy_gid = None
    if uuid_permissions:
        async with identity.get_session() as db, db.begin():
            room, legacy_gid = await identity.resolve_group_target(db, str(target), app_id=app_id)
            await store.set_rule(db, "blocked_groups", room, plugin=plugin, enabled=enabled)
    else:
        legacy_gid = int(number(str(target)))
    if legacy_gid is not None:
        mgr = get_permission_manager()
        (mgr.block_in_group if enabled else mgr.unblock_in_group)(plugin, legacy_gid)
    await _notify_management(None)


async def _list_uuid_rules():
    async with identity.get_session() as db, db.begin():
        return await store.snapshot(db)


async def _is_control_group(
    here: int | str,
    control: set[int],
    *,
    app_id: str | None,
    uuid_permissions: bool,
) -> bool:
    if isinstance(here, int):
        return here in control
    if not uuid_permissions:
        return False
    try:
        async with identity.get_session() as db, db.begin():
            _, legacy_gid = await identity.resolve_group_target(db, str(here), app_id=app_id)
    except ValueError:
        return False
    return legacy_gid is not None and legacy_gid in control


@_cmd.handle()
async def _(bot: Bot, event: Event, args: Message = CommandArg()) -> None:
    ctx = PlatformContext.from_event(event)
    official_c2c = isinstance(event, C2CMessageCreateEvent)
    official_group = isinstance(event, GroupMessageCreateEvent)
    uuid_permissions = official_c2c or official_group or store_ready()
    app_id = identity.official_app_id(bot)
    parts = args.extract_plain_text().strip().split()
    if not parts or parts[0].lower() in ("help", "h", "帮助"):
        plain = _help(official_c2c)
        if official_c2c or official_group:
            await send_rendered(
                bot,
                event,
                plain_text=plain,
                markdown=_help_markdown(official=official_c2c, group=official_group),
            )
            await _cmd.finish()
        await _cmd.finish(plain)

    mgr = get_permission_manager()
    sub = parts[0].lower()
    if official_c2c and sub in {"on", "off", "reload", "clear", "wl"}:
        await _cmd.finish("官方好友私聊支持用户权限与远程群权限（list/glob）。当前群内开关请在目标群操作。")

    if sub == "reload":
        summary = mgr.reload_from_disk()
        lines = [f"权限表已重载：共 {summary['loaded_plugins']} 个插件有禁用记录"]
        if summary["added"]:
            lines.append(f"新增：{', '.join(summary['added'])}")
        if summary["removed"]:
            lines.append(f"移除：{', '.join(summary['removed'])}")
        await _cmd.finish("\n".join(lines))

    if sub == "list":
        db_blocked: set[str] = set()
        gid: int | None = None
        if len(parts) >= 2:
            if not official_c2c:
                if not ctx.is_group:
                    await _cmd.finish("perm list 请在群内使用，以查看各插件在本群是否可用。")
                control = set(plugin_config.control_groups)
                if not control:
                    await _cmd.finish(
                        "未配置 permission_admin_control_groups，"
                        "已禁用 perm list <群号>。"
                    )
                here = ctx.require_group_id()
                if not await _is_control_group(
                    here, control, app_id=app_id, uuid_permissions=uuid_permissions
                ):
                    await _cmd.finish(
                        f"当前群 {here} 不是控制台群，无法查看其他群状态。"
                    )
            target_group = parts[1]
            try:
                if uuid_permissions:
                    async with identity.get_session() as db, db.begin():
                        room, gid = await identity.resolve_group_target(db, target_group, app_id=app_id)
                        db_blocked = await store.blocked_plugins_for_group(db, room)
                else:
                    gid = int(number(target_group))
            except ValueError as exc:
                await _cmd.finish(f"群号无效：{exc}")
            header = f"群 {target_group}"
        else:
            if not ctx.is_group:
                if official_c2c:
                    await _cmd.finish("用法：perm list <群号/群UUID/group_openid>")
                await _cmd.finish("perm list 请在群内使用，以查看各插件在本群是否可用。")
            gid_raw = ctx.require_group_id()
            if uuid_permissions:
                async with identity.get_session() as db, db.begin():
                    room, gid = await identity.resolve_group_target(db, str(gid_raw), app_id=app_id)
                    db_blocked = await store.blocked_plugins_for_group(db, room)
            elif isinstance(gid_raw, int):
                gid = gid_raw
            header = f"当前群 {gid_raw}"
        rows = mgr.list_loaded_plugins_for_group(gid, extra_blocked=db_blocked)
        if not rows:
            await _cmd.finish("当前没有已加载的插件。")
        lines = [
            f"{header}：✓=可用 ✗=已禁用（perm off <id>）"
        ]
        for row in rows:
            sym = _TICK if row["available"] else _CROSS
            lines.append(f"- {row['plugin_id']} {sym}")
        await _cmd.finish("\n".join(lines))

    if sub in ("on", "off"):
        if len(parts) < 2:
            await _cmd.finish("用法：perm on|off <plugin_id>（请在目标群内发送）")
        if not ctx.is_group:
            await _cmd.finish("请在需要操作的群聊内发送本命令。")
        pid = parts[1]
        if not mgr.is_plugin_loaded(pid):
            await _cmd.finish(f"插件 {pid} 不存在，请使用 perm list 查看可用的插件 ID。")
        gid_raw = ctx.require_group_id()
        if sub == "off":
            if pid == "permission_admin":
                await _cmd.finish("permission_admin 不可禁用自身，该插件始终可用。")
            await _set_group_rule(pid, gid_raw, enabled=True, app_id=app_id, uuid_permissions=uuid_permissions)
            await _cmd.finish(f"已在当前群禁用：{pid}")
        else:
            await _set_group_rule(pid, gid_raw, enabled=False, app_id=app_id, uuid_permissions=uuid_permissions)
            await _cmd.finish(f"已在当前群恢复：{pid}")

    if sub in ("glob", "g"):
        if len(parts) < 4:
            await _cmd.finish(
                "用法：perm glob on|off <plugin_id> <群号/群UUID/group_openid>\n"
                "OneBot 须在配置项 control_groups 内的控制台群中发送；官方通道可在私聊发送。"
            )
        action = parts[1].lower()
        if action not in ("on", "off"):
            await _cmd.finish("用法：perm glob on|off <plugin_id> <群号/群UUID/group_openid>")
        pid = parts[2]
        if not mgr.is_plugin_loaded(pid):
            await _cmd.finish(f"插件 {pid} 不存在，请使用 perm list 查看可用的插件 ID。")
        target_group = parts[3]
        if not official_c2c:
            if not ctx.is_group:
                await _cmd.finish("远程设置也须在群聊内发送（控制台群）。")
            control = set(plugin_config.control_groups)
            if not control:
                await _cmd.finish(
                    "未配置 permission_admin_control_groups，已禁用 perm glob。"
                    "在 .env 中设置后再试。"
                )
            here = ctx.require_group_id()
            if not await _is_control_group(
                here, control, app_id=app_id, uuid_permissions=uuid_permissions
            ):
                await _cmd.finish(f"当前群 {here} 不是控制台群，无法使用 perm glob。")
        if action == "off" and pid == "permission_admin":
            await _cmd.finish("permission_admin 不可禁用自身，该插件始终可用。")
        try:
            await _set_group_rule(
                pid,
                target_group,
                enabled=(action == "off"),
                app_id=app_id,
                uuid_permissions=uuid_permissions,
            )
        except ValueError as exc:
            await _cmd.finish(f"目标群号无效：{exc}")
        if action == "off":
            await _cmd.finish(f"已在群 {target_group} 禁用：{pid}")
        else:
            await _cmd.finish(f"已在群 {target_group} 恢复：{pid}")

    if sub == "user":
        usage = "用法：perm user on|off <plugin_id> <uid|@成员>"
        if len(parts) < 3:
            await _cmd.finish(usage)
        action = parts[1].lower()
        if action not in ("on", "off"):
            await _cmd.finish(usage)
        pid = parts[2]
        if not mgr.is_plugin_loaded(pid):
            await _cmd.finish(f"插件 {pid} 不存在，请使用 perm list 查看可用的插件 ID。")
        blocked = action == "off"
        if blocked and pid == "permission_admin":
            await _cmd.finish("permission_admin 不可禁用自身，该插件始终可用。")
        target_uid = await _resolve_user_arg(
            bot, event, parts, 3, usage, official_group=official_group
        )
        try:
            if uuid_permissions:
                await _set_user_rule(
                    "blocked_users",
                    target_uid,
                    plugin=pid,
                    enabled=blocked,
                    app_id=app_id,
                    group_openid=event.group_openid if official_group else None,
                )
            else:
                legacy = number(target_uid)
                (mgr.block_user if blocked else mgr.unblock_user)(pid, int(legacy))
                await _notify_management()
        except ValueError as exc:
            await _cmd.finish(f"无法识别用户：{exc}")
        await _cmd.finish(f"已对用户 {target_uid} {'禁用' if blocked else '恢复'}：{pid}")

    if sub == "clear":
        if len(parts) < 2:
            await _cmd.finish("用法：perm clear <plugin_id>")
        if uuid_permissions:
            async with identity.get_session() as db, db.begin():
                await store.clear_blocks(db, parts[1])
        mgr.clear_blocks(parts[1])
        await _notify_management()
        await _cmd.finish(f"已清除禁用记录：{parts[1]}")

    if sub == "wl":
        if len(parts) < 2:
            await _cmd.finish("用法：perm wl <plugin_id>")
        pid = parts[1]
        snap = mgr.get_snapshot(pid)
        if uuid_permissions:
            saved = (await _list_uuid_rules())["plugins"].get(pid, {})
            snap = {**(snap or {}), **saved} or None
        if snap is None:
            await _cmd.finish(f"{pid}：当前没有已禁用的群或用户，也没有 matcher 等级配置")
        lines = [f"{pid}："]
        if snap.get("blocked_groups"):
            lines.append(f"已禁用群：{','.join(str(x) for x in snap['blocked_groups'])}")
        if snap.get("blocked_users"):
            lines.append(f"已禁用用户：{','.join(str(x) for x in snap['blocked_users'])}")
        if snap.get("matcher_levels"):
            ml_lines = [
                f"  {name}: {level_name(lvl)} ({lvl})"
                for name, lvl in snap["matcher_levels"].items()
            ]
            lines.append("matcher 等级：\n" + "\n".join(ml_lines))
        await _cmd.finish("\n".join(lines))

    # ── matchers ──────────────────────────────────────────────

    if sub == "matchers":
        if len(parts) < 2:
            await _cmd.finish("用法：perm matchers <plugin_id>")
        from nonebot.matcher import matchers

        pid = parts[1]
        if not mgr.is_plugin_loaded(pid):
            await _cmd.finish(f"插件 {pid} 不存在。")
        lines = [f"{pid}："]
        found = 0
        for priority_list in matchers.values():
            for m in priority_list:
                m_pid = getattr(m, "plugin_id", None)
                if m_pid != pid:
                    continue
                m_type = getattr(m, "type", "?")
                m_priority = getattr(m, "priority", "?")
                h_names = [h.call.__name__ for h in m.handlers] if m.handlers else ["(无 handler)"]
                for hn in h_names:
                    lines.append(f"  - {hn} [type={m_type}, priority={m_priority}]")
                found += 1
        if not found:
            lines.append("  (无 matcher)")
        await _cmd.finish("\n".join(lines))

    # ── level ─────────────────────────────────────────────────

    if sub == "level":
        if len(parts) < 2:
            await _cmd.finish(
                "用法：\n"
                "perm level list <plugin_id>\n"
                "perm level set <plugin_id> <handler_name> <level>\n"
                "perm level reset <plugin_id> <handler_name>"
            )
        action = parts[1].lower()
        if action == "list":
            if len(parts) < 3:
                await _cmd.finish("用法：perm level list <plugin_id>")
            pid = parts[2]
            levels = mgr.get_matcher_levels(pid)
            if uuid_permissions:
                entry = (await _list_uuid_rules())["plugins"].get(pid, {})
                levels.update(entry.get("matcher_levels", {}))
            if not levels:
                await _cmd.finish(f"{pid}：无 matcher 等级配置")
            lines = [f"{pid} matcher 等级："]
            for name, lvl in sorted(levels.items()):
                lines.append(f"  {name}: {level_name(lvl)} ({lvl})")
            await _cmd.finish("\n".join(lines))

        if action in ("set", "reset"):
            if len(parts) < 3:
                await _cmd.finish(f"用法：perm level {action} <plugin_id> <handler_name> [level]")
            pid = parts[2]
            if not mgr.is_plugin_loaded(pid):
                await _cmd.finish(f"插件 {pid} 不存在。")
            if len(parts) < 4:
                await _cmd.finish(f"用法：perm level {action} <plugin_id> <handler_name> [level]")
            handler_name = parts[3]
            if action == "set":
                if len(parts) < 5:
                    await _cmd.finish("用法：perm level set <plugin_id> <handler_name> <level>")
                lvl = PrivilegeLevel.from_string(parts[4])
                if lvl is None:
                    await _cmd.finish(
                        f"无效等级：{parts[4]}。可用：BLACK, DEFAULT, NORMAL, PRIVATE, ADMIN, OWNER, WHITE, SUPERUSER"
                    )
                if uuid_permissions:
                    async with identity.get_session() as db, db.begin():
                        await store.set_level(db, pid, handler_name, lvl.value)
                mgr.set_matcher_level(pid, handler_name, lvl.value)
                await _cmd.finish(f"已设置 {pid}/{handler_name} → {level_name(lvl.value)} ({lvl.value})")
            else:
                if uuid_permissions:
                    async with identity.get_session() as db, db.begin():
                        await store.set_level(db, pid, handler_name, None)
                mgr.reset_matcher_level(pid, handler_name)
                await _cmd.finish(f"已重置 {pid}/{handler_name} 的等级配置")
            return

        await _cmd.finish(
            "用法：perm level list|set|reset ..."
        )

    # ── blacklist ─────────────────────────────────────────────

    if sub in store.GLOBAL:
        black = sub == "blacklist"
        label = "全局黑名单" if black else "全局白名单"
        usage = f"用法：perm {sub} add|del <uid|@成员> | list"
        if len(parts) < 2:
            await _cmd.finish(usage)
        action = parts[1].lower()
        if action == "list":
            values = (
                (await _list_uuid_rules())["global"][sub] if (official_c2c or official_group)
                else mgr.get_blacklist() if black else mgr.get_whitelist()
            )
            if not values:
                await _cmd.finish(f"{label}为空")
            await _cmd.finish(f"{label}：{','.join(map(str, values))}")
        if action in ("add", "del"):
            enabled = action == "add"
            target = await _resolve_user_arg(
                bot, event, parts, 2, usage, official_group=official_group
            )
            try:
                if uuid_permissions:
                    await _set_user_rule(
                        sub,
                        target,
                        enabled=enabled,
                        app_id=app_id,
                        group_openid=event.group_openid if official_group else None,
                    )
                else:
                    legacy = number(target)
                    if black:
                        update = mgr.add_to_blacklist if enabled else mgr.remove_from_blacklist
                    else:
                        update = mgr.add_to_whitelist if enabled else mgr.remove_from_whitelist
                    update(int(legacy))
                    await _notify_management()
            except ValueError as exc:
                await _cmd.finish(f"无法识别用户：{exc}")
            await _cmd.finish(f"已添加 {target} 到{label}" if enabled else f"已从{label}移除 {target}")
        await _cmd.finish(usage)

    # ── cap ───────────────────────────────────────────────────

    if sub == "cap":
        usage = "用法：perm cap grant|revoke <capability> <uid|@成员> | group grant|revoke <capability> <群> | list [capability]"
        if len(parts) < 2:
            await _cmd.finish(usage)
        action = parts[1].lower()
        if action == "group":
            if len(parts) < 5 or parts[2].lower() not in ("grant", "revoke"):
                await _cmd.finish(usage)
            enabled = parts[2].lower() == "grant"
            cap_name = parts[3]
            target_group = parts[4]
            try:
                cap_norm = store._capability(cap_name)
                if uuid_permissions:
                    await _set_group_capability(
                        cap_norm, target_group, enabled=enabled, app_id=app_id
                    )
                else:
                    gid = int(number(target_group))
                    if enabled:
                        mgr.grant_group_capability(cap_norm, gid)
                    else:
                        mgr.revoke_group_capability(cap_norm, gid)
                    await _notify_management()
            except ValueError as exc:
                await _cmd.finish(f"无法设置群能力：{exc}")
            if enabled:
                await _cmd.finish(f"已授予群 {target_group} 能力 {cap_norm}")
            await _cmd.finish(f"已撤销群 {target_group} 的能力 {cap_norm}")
        if action == "list":
            if len(parts) > 3:
                await _cmd.finish(usage)
            cap_arg = parts[2] if len(parts) == 3 else None
            try:
                caps = await _list_capabilities_display(cap_arg, mgr, uuid_permissions=uuid_permissions)
            except ValueError as exc:
                await _cmd.finish(str(exc))
            if not caps:
                if cap_arg is not None:
                    await _cmd.finish(f"能力 {cap_arg.strip().lower()} 暂无授权用户")
                await _cmd.finish("全局能力列表为空")
            lines = [f"{name}：{','.join(uids)}" for name, uids in caps.items()]
            await _cmd.finish("\n".join(lines))
        if action in ("grant", "revoke"):
            if len(parts) < 3:
                await _cmd.finish(usage)
            cap_name = parts[2]
            target = await _resolve_user_arg(
                bot, event, parts, 3, usage, official_group=official_group
            )
            enabled = action == "grant"
            try:
                cap_norm = store._capability(cap_name)
                if uuid_permissions:
                    await _set_capability(
                        cap_norm,
                        target,
                        enabled=enabled,
                        app_id=app_id,
                        group_openid=event.group_openid if official_group else None,
                    )
                else:
                    legacy = number(target)
                    if enabled:
                        mgr.grant_capability(cap_norm, int(legacy))
                    else:
                        mgr.revoke_capability(cap_norm, int(legacy))
                    await _notify_management()
            except ValueError as exc:
                await _cmd.finish(f"无法设置能力：{exc}")
            if enabled:
                await _cmd.finish(f"已授予 {target} 全局能力 {cap_norm}")
            await _cmd.finish(f"已撤销 {target} 的全局能力 {cap_norm}")
        await _cmd.finish(usage)

    plain = _help(official_c2c)
    if official_c2c or official_group:
        await send_rendered(
            bot,
            event,
            plain_text=plain,
            markdown=_help_markdown(official=official_c2c, group=official_group),
        )
        await _cmd.finish()
    await _cmd.finish(plain)
