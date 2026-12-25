"""QQ identity inspection and two-sided account/group confirmation."""
import re
from contextlib import nullcontext

from nonebot import get_driver, get_plugin_config, on_command
from nonebot.adapters import Bot, Event, Message
from nonebot.adapters.onebot.v11 import GroupMessageEvent, PrivateMessageEvent, MessageSegment
from nonebot.adapters.qq import C2CMessageCreateEvent, GroupMessageCreateEvent, MessageSegment as QQSegment
from nonebot.message import event_preprocessor
from nonebot.params import CommandArg
from nonebot.plugin import PluginMetadata

from src import qq_identity as links
from src.onebot_routing import PinConfig, binding_only_event, binding_reply
from src.qq_first_command import MEMBER_PROOF, clear_first_commands, first_command_config
from src.qq_mail import confirm_email, request_email
from src.platform_identity import IdentityConflict
from src.plugin_routing import register_feature
from src.plugins.platform_adapter import send_rendered
from src.qq_markdown import HelpItem, render_help_markdown

__plugin_meta__ = PluginMetadata(
    name="OpenID 身份",
    description="查询身份、关联官方会话与认领旧账号和群。",
    usage="发送 /openid 查看当前身份和绑定方式",
    type="application",
    supported_adapters={"~onebot.v11", "~qq"},
)


OFFICIAL = (C2CMessageCreateEvent, GroupMessageCreateEvent)
GROUP_PROOF = "DR-OPENID-GROUP "


def _mentions(event):
    return [m for m in event.mentions or () if not (m.scope == "single" and m.is_you)]


def _staff(bot, event):
    if not (isinstance(event, C2CMessageCreateEvent) and links.official_superuser(bot, event)):
        raise links.BindingError("此操作需要当前应用的超管私聊。")


def _admin(event):
    if not isinstance(event, GroupMessageCreateEvent) or event.author.member_role not in {"admin", "owner"}:
        raise links.BindingError("请由当前官方群的群主或管理员操作。")


async def _execute(bot, event, command, args):
    official = isinstance(event, OFFICIAL)
    who = links.OfficialIdentity.from_event(bot, event) if official else None
    if command == "uuid":
        from src.plugins.platform_adapter.identity import subjects_for_event
        subjects = await subjects_for_event(bot,event)
        text = f"用户 UUID {subjects.user}"
        return text + (f"\n群 UUID {subjects.group}" if subjects.group else "")
    if not command:
        if who is None:
            return "请在官方 Bot 发 /openid 获取绑定标识，再私聊旧 Bot 发 /openid bind <标识>。"
        rows = [f"AppID {who.app}"]
        if who.group:
            rows += [f"group_openid {who.group}", f"member_openid {who.member}", "群绑定标识", who.room]
        else:
            rows.append(f"user_openid {who.member}")
        return "\n".join([*rows, "个人绑定标识", who.key, "查看当前内部身份：/openid uuid",
                          "关联官方私聊和群身份：私聊官方 Bot 发 /openid link <群内个人绑定标识>。",
                          "认领旧 QQ：私聊旧 Bot 发 /openid bind <个人绑定标识>。",
                          "旧 Bot 已停用：私聊官方 Bot 发 /openid email <旧QQ号> 获取邮箱验证码，或用 /openid recover <旧QQ号> 申请人工核验。"])
    if command in {"bind", "auto"}:
        if not isinstance(event, PrivateMessageEvent):
            raise links.BindingError("请私聊旧 Bot 并附上官方端给出的个人绑定标识。")
        target = links.OfficialIdentity.parse(args)
        if command == "bind":
            code = await links.issue_account(str(event.user_id), target)
            return f"请本人在原官方会话发送 /openid confirm {code}（十分钟内有效）。"
        route, code = await links.begin_mention(target, str(event.user_id))
        if route.legacy_bot != bot.self_id:
            raise links.BindingError("请私聊核验群时使用的旧 Bot。")
        with binding_reply(bot, route.legacy_group):
            await bot.send_group_msg(group_id=int(route.legacy_group), message=MessageSegment.at(event.user_id) + MEMBER_PROOF + code)
        return "已在核验群原生 @ 你，可在官方 Bot 用 /openid status 查看结果。"
    if command == "group-bind" and isinstance(event, GroupMessageEvent):
        if event.sender.role not in {"admin", "owner"}:
            raise links.BindingError("请由旧群管理员发起。")
        target = links.parse_key(args)
        if len(target) != 3 or target[1] != "room":
            raise links.BindingError("请复制官方 /openid 返回的群绑定标识。")
        code = await links.start_group(str(event.group_id), str(event.user_id), bot.self_id, target[0], target[2])
        return f"请在原群向官方 Bot 发送 /openid group-confirm {code}，并原生 @ 旧 Bot。"
    if who is None:
        raise links.BindingError("此命令需要在 QQ 官方 Bot 执行。")
    if command == "email":
        await request_email(who, args)
        return "验证码邮件已发送。请在十分钟内把邮件里的 /openid confirm 命令发回本私聊。"
    if command == "link":
        code = await links.issue_link(who, links.OfficialIdentity.parse(args))
        return f"请本人在目标群发送 /openid link-confirm {code}（十分钟内有效）。"
    if command == "link-confirm":
        await links.confirm_link(args, who)
        from src.plugins.platform_adapter.identity import subjects_for_event
        await subjects_for_event(bot,event)
        return "已关联官方私聊和群成员身份。"
    if command == "confirm":
        if re.fullmatch(r"[0-9]{6}", args):
            await confirm_email(who, args)
        else:
            await links.confirm_account(args, who)
        from src.plugins.platform_adapter.identity import subjects_for_event
        await subjects_for_event(bot,event)
        return "身份绑定成功。"
    if command == "status":
        qq = await links.legacy_user(who)
        route = await links.group_for(who)
        account = "已关联本人的旧 QQ。" if qq else "当前身份尚未关联旧 QQ。"
        scopes = await links.linked_official_scopes(who)
        if who.group and None in scopes:
            account += " 已关联官方私聊。"
        elif who.group is None and scopes:
            account += f" 已关联 {len(scopes)} 个群成员身份。"
        if route and route.legacy_group:
            return account + f" 当前群已核验，业务端为 {route.effective_delivery}。"
        return account + (" 当前群按 OpenID 使用，尚未关联旧群号。" if who.group else "")
    if command == "recover":
        code = await links.recovery_request(who, args)
        return f"请联系运营核验旧 QQ，并提供申请号 {code}。"
    if command == "issue":
        _staff(bot, event)
        request, _, qq = args.partition(" ")
        code = await links.issue_recovery(request, who.app, qq.strip())
        return f"请通过已核验的旧 QQ 私聊交付 /openid confirm {code}。"
    if command == "group-confirm":
        _admin(event)
        targets = _mentions(event)
        if len(targets) != 1 or targets[0].scope != "single":
            raise links.BindingError("请在群内原生 @ 旧 Bot 一次。")
        pinned = get_plugin_config(PinConfig).openid_official_uins.get(who.app)
        if not pinned:
            raise links.BindingError("请配置本应用的官方 Bot 数字 QQ，或用 group-request 申请人工群核验。")
        proof = await links.prepare_group(args, who, targets[0].member_openid, str(pinned))
        return QQSegment.text(GROUP_PROOF + proof) + QQSegment.mention_user(targets[0].member_openid)
    if command == "group-request":
        _admin(event)
        code = await links.offline_group_request(who, args)
        return f"请运营在原群核对本次申请，再从官方超管私聊确认。申请号 {code}"
    if command == "group-approve":
        _staff(bot, event)
        request, _, group = args.partition(" ")
        await links.approve_offline_group(request, who.app, group.strip())
        from src.plugins.platform_adapter.identity import apply_verified_group
        await apply_verified_group(group.strip())
        return "旧群关联成功。"
    if command == "route":
        _staff(bot, event)
        group, _, mode = args.partition(" ")
        if mode not in {"onebot", "qq"}:
            raise links.BindingError("用法 /openid route <旧群号> <onebot|qq>")
        changed = await links.GroupBinding.filter(legacy_group=links.number(group), app_id=who.app).update(delivery=mode)
        if not changed and not await links.GroupBinding.filter(legacy_group=group, app_id=who.app, delivery=mode).exists():
            raise links.BindingError("本应用没有该旧群的已核验映射。")
        return f"该群使用 {mode}。"
    raise links.BindingError("发 /openid 获取标识。官方身份关联用 link，旧账号迁移用 bind、email 或 recover，旧群迁移用 group-bind 或 group-request。")


@get_driver().on_bot_disconnect
async def clear_pending_commands(bot: Bot):
    clear_first_commands()

matcher = on_command("openid", priority=3, block=True)
register_feature(matcher, "openid")

def _openid_identity_markdown(who: links.OfficialIdentity, *, group: bool) -> str:
    raw_lines = [f"AppID {who.app}"]
    if who.group:
        raw_lines += [f"group_openid {who.group}", f"member_openid {who.member}", "群绑定标识", who.room]
    else:
        raw_lines.append(f"user_openid {who.member}")
    raw_lines += ["个人绑定标识", who.key]
    actions = render_help_markdown(
        "OpenID 快捷操作",
        [
            HelpItem("/openid uuid", "查看当前内部身份 UUID", auto_send=True),
            HelpItem("/openid status", "查看当前账号与群绑定状态", auto_send=True),
            HelpItem("/openid link ", "关联官方私聊和群成员身份（私聊发送）", label="/openid link <群内个人绑定标识>"),
            HelpItem("/openid email ", "旧 Bot 已停用时通过 QQ 邮箱认领旧 QQ（私聊）", label="/openid email <旧QQ号>"),
            HelpItem("/openid recover ", "申请人工核验认领旧 QQ", label="/openid recover <旧QQ号>"),
            *(
                [HelpItem("/openid group-request ", "申请人工核验绑定旧群（群管理员）", label="/openid group-request <旧群号>")]
                if who.group
                else []
            ),
        ],
        group=group,
        footer="认领旧 QQ：私聊旧 Bot 发 /openid bind <个人绑定标识>。",
    )
    return "\n".join(raw_lines) + "\n\n" + actions


def _openid_usage_markdown(*, group: bool) -> str:
    return render_help_markdown(
        "OpenID 身份命令帮助",
        [
            HelpItem("/openid", "获取当前身份与绑定标识", auto_send=True),
            HelpItem("/openid uuid", "查看当前内部身份 UUID", auto_send=True),
            HelpItem("/openid status", "查看绑定与群路由状态", auto_send=True),
            HelpItem("/openid link ", "关联官方私聊和群身份", label="/openid link <个人绑定标识>"),
            HelpItem("/openid email ", "通过 QQ 邮箱验证认领旧 QQ", label="/openid email <旧QQ号>"),
            HelpItem("/openid recover ", "申请人工核验旧 QQ", label="/openid recover <旧QQ号>"),
            HelpItem("/openid group-request ", "申请人工核验旧群", label="/openid group-request <旧群号>"),
        ],
        group=group,
        footer="旧群仍有旧 Bot 时，可在旧群发 /openid group-bind <群绑定标识>。",
    )


@matcher.handle()
async def handle(bot: Bot, event: Event, args: Message = CommandArg()):
    parts = args.extract_plain_text().strip().split(maxsplit=1)
    command = parts[0] if parts else ""
    # In an all-message group both bots receive the same migration command.
    if isinstance(event, GroupMessageEvent) and command not in {"group-bind", "uuid"} and (command or not event.is_tome()):
        return
    if isinstance(event, GroupMessageEvent) and command == "uuid" and not event.is_tome() and await binding_only_event(bot, event):
        return
    if isinstance(event, GroupMessageCreateEvent) and command == "group-bind":
        return
    markdown: str | None = None
    try:
        result = await _execute(bot, event, command, parts[1].strip() if len(parts) > 1 else "")
        if not command and isinstance(event, OFFICIAL):
            who = links.OfficialIdentity.from_event(bot, event)
            markdown = _openid_identity_markdown(who, group=isinstance(event, GroupMessageCreateEvent))
    except links.BindingError as exc:
        result = str(exc)
        if isinstance(event, OFFICIAL) and result.startswith("发 /openid 获取标识"):
            markdown = _openid_usage_markdown(group=isinstance(event, GroupMessageCreateEvent))
    except IdentityConflict as exc:
        result = f"{exc}。核对冲突后可在原会话发送 /openid uuid 重试。"
    if markdown is not None:
        await send_rendered(bot, event, plain_text=str(result), markdown=markdown)
        await matcher.finish()
    with binding_reply(bot, event.group_id) if isinstance(event, GroupMessageEvent) else nullcontext():
        await matcher.finish(result)


@event_preprocessor
async def observe_binding(bot: Bot, event: GroupMessageEvent | GroupMessageCreateEvent):
    text = event.get_plaintext().strip()
    prefix = GROUP_PROOF if isinstance(event, GroupMessageEvent) else MEMBER_PROOF
    if not text.startswith(prefix):
        return
    code = text[len(prefix):]
    if not re.fullmatch(r"[A-Za-z0-9_-]{24}", code):
        return
    member = None
    automatic = False
    try:
        if isinstance(event, GroupMessageEvent):
            original = event.original_message
            if [str(seg.data["qq"]) for seg in original["at"]] != [bot.self_id]:
                return
            accepted = await links.observe_group(code, str(event.group_id), str(event.user_id), bot.self_id)
        else:
            targets = _mentions(event)
            if len(targets) != 1 or targets[0].scope != "single" or targets[0].bot:
                return
            config = first_command_config(bot)
            accepted = await links.accept_mention(code, links.OfficialIdentity.from_event(bot, event),
                [targets[0].member_openid], enrolled=config.openid_first_command_users,
                all_groups=config.openid_auto_bind_all)
            if accepted:
                member, automatic = accepted
    except links.BindingError:
        return
    if accepted:
        from src.plugins.platform_adapter.identity import apply_verified_group, get_session, verified_user
        try:
            if isinstance(event, GroupMessageEvent):
                await apply_verified_group(str(event.group_id))
            else:
                async with get_session() as db, db.begin():
                    await verified_user(db, who=member)
                if automatic:
                    return
            result = "群身份核验成功。" if isinstance(event, GroupMessageEvent) else "身份绑定成功。"
        except IdentityConflict as exc:
            result = f"{exc}。核对冲突后可在原会话发送 /openid uuid 重试。"
        with binding_reply(bot, event.group_id) if isinstance(event, GroupMessageEvent) else nullcontext():
            await bot.send(event, result)
