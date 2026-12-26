"""Shared management plugin. Business modules register their own permission policy."""

import asyncio

from nonebot import get_driver, get_plugin_config, logger, on_command
from nonebot.adapters import Bot, Event, Message
from nonebot.adapters.qq import C2CMessageCreateEvent, GroupMessageCreateEvent
from nonebot.params import CommandArg
from nonebot.plugin import PluginMetadata

from src.command_syntax import bare_command_matcher
from src.plugin_routing import register_feature
from src.plugins.platform_adapter import send_rendered, send_to_event
from src.plugins.platform_adapter.identity import subjects_for_event
from src.qq_identity import OfficialIdentity, legacy_user
from src.qq_markdown import HelpItem, render_help_markdown

from . import ops_adapter, permissions_adapter, selfservice_adapter
from .config import Config
from .portal import Portal
from .session import Sessions
from .snapshot_sync import SnapshotSync
from .uplink import ManagementUplink, UplinkDisconnectedError

__plugin_meta__ = PluginMetadata(
    name="管理后台",
    description="通用临时管理工作台",
    usage="/web bind|reset|status|unbind 或【管理后台】",
    config=Config,
)
driver = get_driver()
config = get_plugin_config(Config)
portal = Portal(Sessions(superusers=lambda: driver.config.superusers))
uplink: ManagementUplink | None = None
snapshot_sync = SnapshotSync(lambda: uplink)
permissions_adapter.register()
selfservice_adapter.register()
ops_adapter.register()

command = on_command("管理后台", priority=5, block=True)
web_command = on_command("web", priority=5, block=True)
global_help_command = bare_command_matcher("help", "帮助", priority=6, block=True)

register_feature(command, "management", native=True)
register_feature(web_command, "management", native=True)
register_feature(global_help_command, "management", stateless=True)


def _entry_url() -> str:
    return f"{config.management_web_relay_url.rstrip('/')}/manage/"


def _web_help() -> str:
    entry = _entry_url() if config.management_web_relay_url else "管理后台入口尚未配置"
    return (
        f"管理后台：{entry}\n"
        "/web bind <验证码> — 绑定当前身份\n"
        "/web reset <验证码> — 验证密码重置\n"
        "/web status — 查看绑定状态\n"
        "/web unbind — 解除当前绑定"
    )


def _web_help_markdown(*, group: bool) -> str:
    entry = _entry_url() if config.management_web_relay_url else "管理后台入口尚未配置"
    return render_help_markdown(
        "管理后台 /web 帮助",
        [
            HelpItem("/web status", "查看当前身份绑定状态", auto_send=True),
            HelpItem("/web bind ", "绑定当前身份", label="/web bind <验证码>"),
            HelpItem("/web reset ", "验证密码重置", label="/web reset <验证码>"),
            HelpItem("/web unbind", "解除当前身份绑定", auto_send=True),
        ],
        group=group,
        intro=f"入口地址：{entry}",
    )


@global_help_command.handle()
async def show_global_help(bot: Bot, event: Event):
    plain = (
        "DreamRain Bot 帮助菜单\n"
        "音游总览：/arcade.help（或直接发 /arcade）\n"
        "舞萌 DX：/mai.help（或直接发 /mai）\n"
        "中二节奏：/chuni.help（或直接发 /chuni）\n"
        "LXNS 账号：/acc.help（或直接发 /acc）\n"
        "通用赛事：/tour help（或直接发 /tour）\n"
        "管理后台：/web help（或直接发 /web）\n"
        "公主连结会战：/自动报刀帮助\n"
        "公主连结竞技场：/竞技场帮助\n"
        "环奈笔记日历：/环奈笔记帮助\n"
        "自动清日常：/#帮助\n"
        "今日运势：/今日运势帮助\n"
        "塔罗牌占卜：/塔罗牌 帮助\n"
        "OpenID 身份：/openid"
    )
    markdown = render_help_markdown(
        "DreamRain Bot 帮助菜单",
        [
            HelpItem("/arcade.help", "街机音游总览", auto_send=True),
            HelpItem("/mai.help", "舞萌 DX 查歌 / B50 / R50", auto_send=True),
            HelpItem("/chuni.help", "中二节奏查歌 / 随机", auto_send=True),
            HelpItem("/acc.help", "LXNS 账号绑定与切换", auto_send=True),
            HelpItem("/tour help", "通用多游戏赛事系统", auto_send=True),
            HelpItem("/web help", "独立管理后台与个人工具", auto_send=True),
            HelpItem("/自动报刀帮助", "公主连结公会战报刀与监控", auto_send=True),
            HelpItem("/竞技场帮助", "公主连结竞技场查询与订阅", auto_send=True),
            HelpItem("/环奈笔记帮助", "公主连结角色资料与活动日历", auto_send=True),
            HelpItem("/#帮助", "公主连结自动清日常", auto_send=True),
            HelpItem("/今日运势帮助", "今日运势与抽签主题", auto_send=True),
            HelpItem("/塔罗牌 帮助", "塔罗牌单抽与牌阵占卜", auto_send=True),
            HelpItem("/openid", "查看 OpenID 身份与绑定方式", auto_send=True),
        ],
        group=isinstance(event, GroupMessageCreateEvent),
        footer="提示：直接发送父指令（如 /mai、/chuni、/acc、/arcade、/tour、/web）即可打开对应帮助。",
    )
    await send_rendered(bot, event, plain_text=plain, markdown=markdown)
    await global_help_command.finish()


async def notify_permissions_invalidated(subject_uuid: str | None = None) -> None:
    if uplink is not None:
        await uplink.notify_permissions_invalidated(subject_uuid)


def schedule_snapshot_sync(
    module: str,
    scope: str | None = None,
    *,
    delay: float | None = None,
) -> None:
    snapshot_sync.schedule(module, scope, delay=delay)


async def invalidate_module_snapshots(
    module: str,
    resource_keys: list[str] | None = None,
    *,
    prefix: str | None = None,
) -> None:
    if uplink is not None and uplink.connected:
        await uplink.invalidate_snapshots(
            module=module,
            resource_keys=resource_keys,
            prefix=prefix,
        )


@command.handle()
async def open_management(bot: Bot, event: Event, args: Message = CommandArg()):
    if not config.management_web_enabled:
        await send_to_event(bot, event, "管理后台尚未启用。")
        await command.finish()
    if not config.management_web_relay_url:
        await send_to_event(bot, event, "请配置 management_web_relay_url。")
        await command.finish()

    entry = _entry_url()
    message = (
        "管理后台已升级为独立账号登录：\n"
        f"{entry}\n"
        "首次使用请先在网页注册账号，在「账号中心」生成绑定码后，于群聊或私聊发送：\n"
        "/web bind <验证码>"
    )
    if isinstance(event, (C2CMessageCreateEvent, GroupMessageCreateEvent)):
        markdown = render_help_markdown(
            "管理后台入口",
            [
                HelpItem("/web bind ", "绑定当前身份", label="/web bind <验证码>"),
                HelpItem("/web status", "查看当前身份绑定状态", auto_send=True),
                HelpItem("/web help", "查看全部 /web 指令", auto_send=True),
            ],
            group=isinstance(event, GroupMessageCreateEvent),
            intro=(
                f"管理后台已升级为独立账号登录：{entry}\n"
                "首次使用请先在网页注册账号，在「账号中心」生成绑定码后发送绑定指令。"
            ),
        )
        await send_rendered(bot, event, plain_text=message, markdown=markdown)
    else:
        await send_to_event(bot, event, message)
    await command.finish()


async def _legacy_qq_for_event(
    bot: Bot,
    event: Event,
    adapter: str,
    platform_id: str,
) -> str | None:
    if adapter == "onebot" and platform_id.isdecimal():
        return platform_id
    if adapter == "qq" or isinstance(event, (C2CMessageCreateEvent, GroupMessageCreateEvent)):
        try:
            who = OfficialIdentity.from_event(bot, event)
        except ValueError:
            return None
        try:
            legacy = await legacy_user(who)
            if legacy is None and who.group:
                legacy = await legacy_user(OfficialIdentity(who.app, who.member))
        except Exception as exc:
            logger.debug(f"Management legacy QQ lookup skipped: {type(exc).__name__}")
            return None
        return str(legacy) if legacy else None
    return None


async def _event_subject(bot: Bot, event: Event) -> str:
    return (await subjects_for_event(bot, event)).user


async def _event_subjects(bot: Bot, event: Event) -> tuple[str, list[str]]:
    subject_uuid = await _event_subject(bot, event)
    adapter = bot.adapter.get_name().split(maxsplit=1)[0].lower()
    if adapter == "qq" or isinstance(
        event, (C2CMessageCreateEvent, GroupMessageCreateEvent)
    ):
        try:
            from src.plugins.platform_adapter import identity

            async with identity.get_session() as db:
                linked = await identity.same_user_subjects(
                    db,
                    subject_uuid,
                    app_id=str(bot.self_id),
                    openid=str(event.get_user_id()),
                )
            return subject_uuid, list(dict.fromkeys((subject_uuid, *linked)))
        except Exception as exc:
            logger.debug(
                f"Management related subject lookup skipped: {type(exc).__name__}"
            )
    return subject_uuid, [subject_uuid]


async def _web_backend_error() -> str | None:
    if not config.management_web_enabled:
        return "管理后台尚未启用。"
    if uplink is None or not uplink.connected:
        return "管理后台暂未连接，请稍后再试。"
    return None


@web_command.handle()
async def manage_web(bot: Bot, event: Event, args: Message = CommandArg()):
    parts = args.extract_plain_text().strip().split()
    subcommand = parts[0].lower() if parts else "help"
    expected = 2 if subcommand in {"bind", "reset"} else 1
    if (
        subcommand in {"help", "h", "帮助"}
        or subcommand not in {"bind", "reset", "status", "unbind"}
        or len(parts) != expected
    ):
        if isinstance(event, (C2CMessageCreateEvent, GroupMessageCreateEvent)):
            await send_rendered(
                bot,
                event,
                plain_text=_web_help(),
                markdown=_web_help_markdown(group=isinstance(event, GroupMessageCreateEvent)),
            )
        else:
            await send_to_event(bot, event, _web_help())
        await web_command.finish()

    unavailable = await _web_backend_error()
    if unavailable:
        await send_to_event(bot, event, unavailable)
        await web_command.finish()

    try:
        subject_uuid, subject_uuids = await _event_subjects(bot, event)
        if subcommand == "bind":
            code = parts[1]
            adapter = bot.adapter.get_name().split(maxsplit=1)[0].lower()
            platform_id = str(event.get_user_id())
            sender = getattr(event, "sender", None)
            display_name = str(
                getattr(sender, "card", "")
                or getattr(sender, "nickname", "")
                or platform_id
            )[:128]
            legacy_qq = await _legacy_qq_for_event(
                bot,
                event,
                adapter,
                platform_id,
            )
            external_label = (
                f"QQ {legacy_qq}" if legacy_qq else f"{adapter}:{platform_id[:16]}"
            )
            payload = {
                "code": code,
                "subject_uuid": subject_uuid,
                "adapter": adapter,
                "bot_id": str(bot.self_id),
                "platform_id": platform_id,
                "legacy_qq": legacy_qq,
                "display_name": display_name,
                "external_label": external_label,
            }
            if len(subject_uuids) > 1:
                payload["subject_uuids"] = subject_uuids
            ack = await uplink.send_event("bind.submit", payload)
            if ack.get("ok"):
                message = (
                    "已核验身份，请回到管理后台网页点击【确认绑定】以完成与账号 "
                    f"{ack.get('data', {}).get('username', '')} 的绑定。"
                )
            else:
                message = ack.get("detail") or "绑定验证失败，请检查验证码后重试。"
        elif subcommand == "reset":
            payload = {"code": parts[1], "subject_uuid": subject_uuid}
            if len(subject_uuids) > 1:
                payload["subject_uuids"] = subject_uuids
            ack = await uplink.send_event("reset.submit", payload)
            if ack.get("ok"):
                message = (
                    f"已核验账号 {ack.get('data', {}).get('username', '')} 的密码重置请求，"
                    "请回到管理后台网页设置新密码。"
                )
            else:
                message = ack.get("detail") or "重置验证失败，请检查验证码后重试。"
        elif subcommand == "status":
            payload = {"subject_uuid": subject_uuid}
            if len(subject_uuids) > 1:
                payload["subject_uuids"] = subject_uuids
            ack = await uplink.send_event("bind.status", payload)
            if not ack.get("ok"):
                message = ack.get("detail") or "无法查询绑定状态，请稍后再试。"
            elif ack.get("data", {}).get("bound"):
                message = (
                    "当前身份已绑定管理后台账号："
                    f"{ack.get('data', {}).get('username', '')}"
                )
            else:
                message = "当前身份尚未绑定管理后台账号。"
        else:
            payload = {"subject_uuid": subject_uuid}
            if len(subject_uuids) > 1:
                payload["subject_uuids"] = subject_uuids
            ack = await uplink.send_event("bind.unbind", payload)
            if not ack.get("ok"):
                message = ack.get("detail") or "无法解除绑定，请稍后再试。"
            elif ack.get("data", {}).get("unbound"):
                message = (
                    f"已解除与管理后台账号 {ack.get('data', {}).get('username', '')} 的绑定。"
                )
            else:
                message = "当前身份尚未绑定管理后台账号。"
    except UplinkDisconnectedError:
        message = "管理后台暂未连接，请稍后再试。"
    except asyncio.TimeoutError:
        message = "管理后台响应超时，请稍后再试。"
    except Exception as exc:
        logger.warning(f"Management /web command failed: {type(exc).__name__}")
        message = "无法连接管理后台，请稍后再试。"

    await send_to_event(bot, event, message)
    await web_command.finish()


_registered_startup_drivers: set[int] = set()


async def ready():
    global uplink
    if (
        config.management_web_enabled
        and config.management_web_relay_url
        and config.management_web_relay_token
    ):
        uplink = ManagementUplink(
            portal,
            config.management_web_relay_url,
            config.management_web_relay_token,
            on_connected=snapshot_sync.push_all,
        )
        uplink.start()
        snapshot_sync.start_periodic()
    logger.info("Management modules: " + ", ".join(portal.modules))


def register_startup(target_driver=None) -> None:
    """Register management uplink startup after all plugin startups have registered."""
    resolved_driver = driver if target_driver is None else target_driver
    marker = id(resolved_driver)
    if marker in _registered_startup_drivers:
        return
    _registered_startup_drivers.add(marker)
    resolved_driver.on_startup(ready)


@driver.on_shutdown
async def close():
    global uplink
    await snapshot_sync.close()
    await selfservice_adapter.close()
    ops_adapter.clear_confirmations()
    if uplink is not None:
        await uplink.close()
        uplink = None
    portal.sessions.clear()
