"""Arena subscription commands, profile queries and scheduled notification delivery."""
import asyncio
import base64
from dataclasses import dataclass
from datetime import datetime, timedelta
from os import getenv
from secrets import token_urlsafe
import time

from nonebot import get_driver, logger, on_command, on_fullmatch, on_notice, on_regex, require
from nonebot.adapters import Bot as BaseBot, Event, Message as BaseMessage
from nonebot.adapters.onebot.v11 import Bot, GroupDecreaseNoticeEvent, GroupMessageEvent, MessageEvent, MessageSegment, PrivateMessageEvent
from nonebot.adapters.qq import Bot as QQBot, C2CMessageCreateEvent, GroupMessageCreateEvent, Message as QQMessage, MessageSegment as QQSegment
from nonebot.adapters.qq.event import GroupMemberRemoveEvent
from nonebot.matcher import Matcher
from nonebot.message import event_preprocessor
from nonebot.params import CommandArg, Depends, RegexGroup
from nonebot.permission import Permission, SUPERUSER
from nonebot.plugin import PluginMetadata
from sqlalchemy import func, select

from src import qq_identity as proof
from src.command_syntax import command_names, command_pattern
from src.plugin_adapters.context import BOT_ADMIN, PRIVATE_BOT_ADMIN, is_private_superuser
from src.plugin_adapters.maintenance import CONFIRMATION_SUFFIX, consume_confirmation, preview_confirmation
from src.onebot_routing import binding_only_event, is_official_number
from src.plugin_routing import register_feature
from src.qq_first_command import register_member_query
from src.plugins.platform_adapter import delivery, identity
from src.plugins.platform_adapter.sender import PushDisabled, check_push_protocol, connected_onebots, send_rendered, send_to_event
from src.qq_markdown import HelpItem, render_help_markdown
from src.plugins.priconne.orm.arena import Entry, Player, Subscriber
from . import jobs, notifications, query, subscriptions as store
from .config import Config, config
from .text2img import image_draw

require("nonebot_plugin_apscheduler")
from nonebot_plugin_apscheduler import scheduler

__plugin_meta__ = PluginMetadata(
    name="pcrjjc",
    config=Config,
    description="公主连结（国服）排名监测工具",
    usage="发送 竞技场帮助 获取详细使用说明",
    type="application",
    homepage="https://github.com/reine-ishyanami/nonebot-plugin-pcrjjc",
    supported_adapters={"~onebot.v11", "~qq"},
)

driver = get_driver()
ArenaGroup = GroupMessageEvent | GroupMessageCreateEvent
ArenaMessage = MessageEvent | GroupMessageCreateEvent | C2CMessageCreateEvent
sv_help = f"""\t\t\t\t【竞技场帮助】
可以添加的订阅：[jjc][pjjc][排名上升][at][上线提醒]
#排名上升提醒对jjc和pjjc同时生效
#每个用户至多添加{config.max_pcrid}个uid的订阅
#默认开启jjc、pjjc、at，关闭排名上升、上线提醒
#手动查询时，返回昵称、jjc/pjjc排名、场次、
jjc/pjjc当天排名上升次数、最后登录时间。
#支持群聊使用。实时查询也可在好友私聊中使用。
------------------------------------------------
命令格式：
#只绑定1个uid时，绑定的序号可以不填。
[绑定的序号]1~{config.max_pcrid}对应绑定的第1~{config.max_pcrid}个uid，序号0表示全部
1）竞技场绑定[uid][昵称]（昵称可省略）
2）删除竞技场绑定[绑定的序号]（这里序号不可省略）
3）开启/关闭竞技场推送（不会删除绑定）
4）清空竞技场绑定
5）竞技场查询[uid]（uid可省略）
6）竞技场查询#[绑定的序号]
7）竞技场订阅状态
8）竞技场修改昵称 [绑定的序号] [新昵称] 
9）竞技场设置[开启/关闭][订阅内容][绑定的序号]
10）竞技场/击剑记录[绑定的序号]（序号可省略）
11）竞技场设置11110[绑定的序号]
#0表示关闭，1表示开启
#5个数字依次代表jjc、pjjc、排名上升、at、上线提醒
#例如：“竞技场设置10111 2” “竞技场设置11110 0”
#上线提醒：第5位表示上线提醒等级，可以写0~3
0表示关闭，1表示{config.notice_cd_min}分钟cd，在当天设置的时段播报（默认14:00–15:00），
2表示{config.notice_cd_min}分钟cd，全天报；3表示1分钟cd全天报。
每天5点会把上线提醒等级3改成2，有需要的可以再次手动开启。
12）在本群推送（限群聊发送，无需好友）\n13）换私聊推送（在要接收提醒的 Bot 好友私聊发送）
14）竞技场群设置 关闭排名上升 / 恢复排名上升（本群管理员）
"""
sv_help_adm = """------------------------------------------------
管理员帮助：
1）pcrjjc负载查询
2）在超管好友私聊使用 pcrjjc删除绑定 <用户 UUID 或已关联旧 QQ>，按预览确认。
""".strip()
sv_help_private_admin = """
超管好友私聊维护：
pcrjjc关闭私聊推送
pcrjjc关闭排名上升
pcrjjc删除绑定 <用户 UUID 或已关联旧 QQ>
发送命令预览，按提示确认。
pcrjjc上线时段 [10:00-11:00 或 默认] 查看或修改当天的一级上线提醒时段。
"""



def arena(matcher, *, member_target=False):
    register_feature(matcher, "arena", native=True, member_target=member_target)
    return matcher


def exact(text):
    return arena(on_fullmatch(command_names(text)))


def pattern(regex):
    return arena(on_regex(command_pattern(regex)))


async def identify(bot: BaseBot, event: Event):
    if isinstance(event, GroupMessageCreateEvent) and proof.store_ready():
        await proof.native_group(proof.OfficialIdentity.from_event(bot, event))
    return await identity.subjects_for_event(bot, event)


async def execute(matcher, action, success=None):
    try:
        result = await action
    except ValueError as exc:
        await matcher.finish(str(exc))
    await matcher.finish(success or result)


async def picture(bot, event, text, *, caption: str = ""):
    try:
        message = MessageSegment.image(image_draw(text))
    except OSError:
        message = text
    if caption:
        message = MessageSegment.text(caption + "\n") + message
    await send_to_event(bot, event, message)


def sender_name(event):
    if isinstance(event, (GroupMessageCreateEvent, C2CMessageCreateEvent)):
        return getattr(event.author, "username", None) or "你"
    return event.sender.card or event.sender.nickname or "你"


def _arena_help_markdown(
    *,
    group: bool,
    caption: str = "",
    include_private_admin: bool = False,
    include_query_admin: bool = False,
) -> str:
    items: list[HelpItem | str] = [
        HelpItem("/竞技场查询", "查询已绑定账号当前排名（可接 UID 或 #序号）", auto_send=True),
        HelpItem("/竞技场订阅状态", "查看当前竞技场订阅配置", auto_send=True),
        HelpItem("/竞技场绑定 ", "绑定 13 位 UID（昵称可省略）", label="/竞技场绑定 <uid> [昵称]"),
        HelpItem("/删除竞技场绑定 ", "按序号删除已绑定的 UID", label="/删除竞技场绑定 <序号>"),
        HelpItem("/竞技场设置 ", "按 5 位开关调整订阅项（如 11110 1）", label="/竞技场设置 <开关> [序号]"),
        HelpItem("/开启竞技场推送", "恢复推送提醒", auto_send=True),
        HelpItem("/关闭竞技场推送", "暂停推送提醒（不删除绑定）", auto_send=True),
        HelpItem("/在本群推送", "切换为在本群接收推送提醒", auto_send=True),
        HelpItem("/竞技场记录", "查看最近击剑记录", auto_send=True),
    ]
    if include_private_admin:
        items.append(HelpItem("/pcrjjc上线时段", "查看或修改当天一级上线提醒时段", auto_send=True))
    if include_query_admin:
        items.append(HelpItem("/validatex", "查看查询账号人工验证任务", auto_send=True))
    return render_help_markdown(
        "竞技场快捷指令",
        items,
        group=group,
        intro=caption,
    )


@exact("竞技场帮助").handle()
async def help_command(bot: BaseBot, event: ArenaMessage):
    help_text = sv_help
    if isinstance(bot, Bot) and await SUPERUSER(bot, event):
        help_text += "\n" + sv_help_adm
    private_admin = await is_private_superuser(bot, event)
    if private_admin:
        help_text += sv_help_private_admin
    query_admin = await query.admin(bot, event)
    if query_admin:
        help_text += "\n/validatex 查看查询账号的人工验证任务"
    repository, revision = getenv("IMAGE_SOURCE"), getenv("VCS_REF")
    caption = ""
    if repository and revision:
        caption = f"本版本源码（AGPLv3）\n{repository.rstrip('/')}/tree/{revision}"
    if isinstance(bot, QQBot):
        markdown = _arena_help_markdown(
            group=isinstance(event, GroupMessageCreateEvent),
            caption=caption,
            include_private_admin=private_admin,
            include_query_admin=query_admin,
        )
        try:
            image_b64 = image_draw(help_text)
            image_bytes = (
                base64.b64decode(image_b64[9:], validate=True)
                if isinstance(image_b64, str) and image_b64.startswith("base64://")
                else image_b64
            )
        except OSError:
            await send_rendered(
                bot,
                event,
                plain_text=(f"{caption}\n{help_text}" if caption else help_text),
                markdown=markdown,
            )
            return
        await send_to_event(
            bot,
            event,
            QQMessage([QQSegment.file_image(image_bytes), QQSegment.markdown(markdown)]),
        )
        return
    await picture(bot, event, help_text, caption=caption)


group_count_cmd = on_fullmatch(command_names("查询群数"))
register_feature(group_count_cmd, "arena", stateless=True)


@group_count_cmd.handle()
async def group_count(bot: BaseBot, event: ArenaGroup):
    if isinstance(bot, QQBot):
        count = await proof.GroupBinding.filter(app_id=bot.self_id).count()
        return await send_to_event(bot, event, f"本 Bot 已记录【{count}】个官方群")
    groups = await bot.get_group_list()
    await send_to_event(bot, event, f"本Bot目前正在为【{len(groups)}】个群服务")


subscriber_count_cmd = on_fullmatch(command_names("查询竞技场订阅数"))
register_feature(subscriber_count_cmd, "arena", stateless=True)


@subscriber_count_cmd.handle()
async def subscribers(matcher: Matcher):
    async with identity.get_session() as db:
        count = await db.scalar(select(func.count()).select_from(Subscriber))
    await matcher.finish(f"当前竞技场已订阅的账号数量为【{count}】个")


ARENA_QUERY = "竞技场查询"
register_member_query(ARENA_QUERY)


@arena(on_command(ARENA_QUERY), member_target=True).handle()
async def arena_query_handle(bot: BaseBot, event: ArenaMessage, matcher: Matcher,
                             args: BaseMessage = CommandArg(), subjects=Depends(identify)):
    owner = subjects.user
    text = args.extract_plain_text().strip()
    try:
        if isinstance(event, (GroupMessageCreateEvent, GroupMessageEvent)):
            mention = identity.group_member_mention(bot, event)
            if mention and text.isdecimal():
                raise ValueError("@用户 和 UID 不能同时使用")
            if mention:
                async with identity.get_session() as db, db.begin():
                    if isinstance(event, GroupMessageCreateEvent):
                        who = proof.OfficialIdentity(bot.self_id, mention, event.group_openid)
                        owner = await identity.verified_user(db, who=who)
                    else:
                        owner = await identity.verified_user(db, number=mention)
        if text.isascii() and text.isdecimal():
            if len(text) != 13:
                raise ValueError("位数不对，uid是13位的！")
            targets = [(1, int(text), None)]
        else:
            settings = await store.view(owner)
            if not settings or not settings.entries:
                raise ValueError("木有找到绑定信息，查询时不能省略13位uid！")
            targets = [(i, entry.uid, entry.name) for i, entry in enumerate(settings.entries, 1)]
            if text.startswith("#"):
                if not text[1:].isdecimal():
                    raise ValueError("序号格式错误")
                targets = store.selected(targets, int(text[1:]))
            elif text:
                raise ValueError("请输入13位uid或#序号。")
        profiles = await asyncio.gather(*(query.service.lookup(uid, 3) for _, uid, _ in targets))
    except ValueError as exc:
        await matcher.finish(str(exc))
    lines = []
    async with identity.get_session() as db:
        for (i, uid, nickname), info in zip(targets, profiles):
            record = await db.get(Player, uid)
            rises = record.rises if record and record.game_day == store.game_day(time.time()) else [0, 0]
            login = datetime.fromtimestamp(info["last_login_time"], store.SHANGHAI).strftime("%H:%M")
            lines.append(f"【{i:02}】{nickname or info['user_name']}\n{info['arena_rank']}({info['arena_group']}场) / "
                         f"{info['grand_arena_rank']}({info['grand_arena_group']}场)\n上升: {rises[0]}次 / {rises[1]}次\n最近上号{login}")
    await picture(bot, event, "\n\n".join(lines))


@pattern(r"竞技场绑定 ?(\d+) ?(\S+)?").handle()
async def bind(bot: BaseBot, event: ArenaGroup, matcher: Matcher, group: tuple = RegexGroup(), subjects=Depends(identify)):
    raw, name = group
    if not raw.isascii() or len(raw) != 13:
        await matcher.finish("位数不对，uid是13位的！")
    if name and len(name) > 12:
        await matcher.finish("昵称不能超过12个字，换个短一点的昵称吧~")
    try:
        info = await query.service.lookup(int(raw), 4)
    except query.QueryError as exc:
        await matcher.finish(str(exc))
    await execute(matcher, store.add(subjects.user, subjects.group, int(raw), name or info["user_name"], limit=config.max_pcrid))


@exact("竞技场订阅状态").handle()
async def status(bot: BaseBot, event: ArenaMessage, matcher: Matcher, subjects=Depends(identify)):
    setting = await store.view(subjects.user)
    if setting is None:
        await matcher.finish(store.NO_BINDING)
    mode = "私聊推送" if setting.private else "群聊推送"
    lines = [f"{sender_name(event)}的竞技场订阅列表", f"推送方式：{mode}", "推送已开启" if setting.enabled else "推送未开启"]
    if setting.private:
        lines.append("私聊渠道：" + (f"官方 Bot {setting.private_app}" if setting.private_app else "OneBot 好友"))
        if setting.enabled and (reason := await notifications.private_status(subjects.user)):
            lines.append(reason)
    else:
        lines.append("目标群：" + ("本群" if setting.group_uuid == subjects.group else str(setting.group_uuid)))
    if setting.choices:
        for choice in setting.choices:
            target = f"私聊 {choice.get('private_app') or 'OneBot'}" if choice["private"] else f"群 {choice['group_uuid']}"
            lines.append(f"合并前设置：{target} · {'开启' if choice['enabled'] else '关闭'}")
        lines.append("请选择“在本群推送”或在目标 Bot 好友私聊选择“换私聊推送”。")
    for i, entry in enumerate(setting.entries, 1):
        bits = f"{entry.notice:05d}"
        options = [name for name, flag in zip(("jjc", "pjjc", "排名上升", "开启at"), bits) if flag == "1"]
        if entry.notice % 10:
            options.append(f"上线提醒LV{entry.notice % 10}")
        lines.append(f"【{i:02}】{entry.name}（{entry.uid}）\n推送内容：{'、'.join(options) or '无'}")
        if entry.choices:
            others = "、".join(f"{v['name']} {v['notice']:05d}" for v in entry.choices)
            lines.append(f"另有设置：{others}。可修改昵称或用“竞技场设置 五位选项 序号”确认。")
    await picture(bot, event, "\n".join(lines))


@pattern(r"(?:击剑|竞技场)记录 ?(\d+)?").handle()
async def records(bot: BaseBot, event: ArenaMessage, matcher: Matcher, group: tuple = RegexGroup(), subjects=Depends(identify)):
    settings = await store.view(subjects.user)
    if not settings or not settings.entries:
        await matcher.finish(store.NO_BINDING)
    try:
        items = store.selected(settings.entries, int(group[0])) if group[0] is not None else settings.entries
    except ValueError as exc:
        await matcher.finish(str(exc))
    names = {item.uid: item.name for item in items}
    rows = await store.history(list(names), limit=config.max_history)
    lines = [f"【{sender_name(event)}的击剑记录】"]
    if len(items) == 1:
        lines.append(f"{items[0].name}（{items[0].uid}）")
    for change in rows:
        stamp = datetime.fromtimestamp(change.observed_at, store.SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")
        label = "jjc" if change.kind == 1 else "pjjc"
        delta = change.old-change.new
        lines.append(f"{stamp} {names[change.uid]} {label}：{change.old}->{change.new} [{'▲' if delta>0 else '▽'}{abs(delta)}]")
    if not rows:
        lines.append("没有击剑记录！")
    await picture(bot, event, "\n".join(lines))


@pattern(r"删除竞技场绑定 ?(\d+)?").handle()
async def delete_one(event: ArenaGroup, matcher: Matcher, group: tuple = RegexGroup(), subjects=Depends(identify)):
    if not group[0]:
        await matcher.finish("输入格式不对！“删除竞技场绑定+【序号】”（序号不可省略）")
    await execute(matcher, store.remove(subjects.user, int(group[0])))


@exact("清空竞技场绑定").handle()
async def clear(event: ArenaGroup, matcher: Matcher, subjects=Depends(identify)):
    await execute(matcher, store.remove(subjects.user))


@pattern(r"竞技场修改昵称 ?(\d+)? ?(\S+)").handle()
async def rename(event: ArenaGroup, matcher: Matcher, group: tuple = RegexGroup(), subjects=Depends(identify)):
    index, name = group
    if len(name) > 12:
        await matcher.finish("昵称不能超过12个字，换个短一点的昵称吧~")
    await execute(matcher, store.rename(subjects.user, int(index) if index else None, name), "更改成功！")


@exact("在本群推送").handle()
async def in_this_group(event: ArenaGroup, matcher: Matcher, subjects=Depends(identify)):
    await execute(matcher, store.move_group(subjects.user, subjects.group), "设置成功！已为您开启推送。")


async def renew_friend_list():
    friends = set()
    for bot in connected_onebots():
        friends.update(str(friend["user_id"]) for friend in await bot.get_friend_list())
    return friends


@exact("换私聊推送").handle()
async def private_delivery(bot: BaseBot, event: PrivateMessageEvent | C2CMessageCreateEvent, matcher: Matcher, subjects=Depends(identify)):
    app = bot.self_id if isinstance(event, C2CMessageCreateEvent) else None
    friend = app is not None or str(event.user_id) in {str(f["user_id"]) for f in await bot.get_friend_list()}
    try:
        await store.set_private(subjects.user, friend=friend, limit=config.max_pri, app=app)
    except ValueError as exc:
        await matcher.finish(str(exc))
    if isinstance(bot, Bot) and config.onebot_admin:
        await bot.send_private_msg(user_id=config.onebot_admin, message=f"{event.user_id}开启了私聊jjc推送！")
    await matcher.finish("设置成功！已为您开启推送。")


@pattern(r"竞技场设置 ?(开启|关闭) ?(jjc|pjjc|排名上升|at|上线提醒) ?(\d+)?").handle()
async def set_one(event: ArenaGroup, matcher: Matcher, group: tuple = RegexGroup(), subjects=Depends(identify)):
    toggle, option, index = group
    await execute(matcher, store.set_options(subjects.user, int(index) if index else None,
                                            option=option, enabled=toggle=="开启"), "设置成功！")


@pattern(r"竞技场设置 ?([01]{4}[0123]) ?(\d+)?").handle()
async def set_all(event: ArenaGroup, matcher: Matcher, group: tuple = RegexGroup(), subjects=Depends(identify)):
    bits, index = group
    await execute(matcher, store.set_options(subjects.user, int(index) if index else None, notice=int(bits)), "设置成功！")


@pattern(r"(开启|关闭)竞技场推送").handle()
async def toggle(bot: BaseBot, event: ArenaGroup, matcher: Matcher, group: tuple = RegexGroup(), subjects=Depends(identify)):
    enabled = group[0] == "开启"
    friend = False
    if enabled and (settings := await store.view(subjects.user)) and settings.private:
        if settings.private_app or isinstance(bot, QQBot):
            await matcher.finish("请在要接收提醒的 Bot 好友私聊发送 /换私聊推送。")
        friend = str(event.user_id) in await renew_friend_list()
    try:
        private = await store.toggle(subjects.user, enabled, friend=friend, limit=config.max_pri)
    except ValueError as exc:
        await matcher.finish(str(exc))
    if enabled and private and config.onebot_admin:
        await bot.send_private_msg(user_id=config.onebot_admin, message=f"{event.user_id}开启了私聊jjc推送！")
    await matcher.finish(f"竞技场推送{group[0]}成功！")


load_status_cmd = on_fullmatch(command_names("pcrjjc负载查询"), permission=BOT_ADMIN)
register_feature(load_status_cmd, "arena", stateless=True)


@load_status_cmd.handle()
async def load_status(bot: BaseBot, event: ArenaMessage):
    async with identity.get_session() as db:
        totals = (await db.execute(select(Subscriber.private, func.count(func.distinct(Subscriber.user_uuid)), func.count(Entry.id))
                       .outerjoin(Entry, Entry.owner == Subscriber.user_uuid).where(Subscriber.enabled.is_(True))
                       .group_by(Subscriber.private))).all()
        local = datetime.now(store.SHANGHAI)
        start = local.replace(hour=5, minute=0, second=0, microsecond=0)
        if start > local:
            start -= timedelta(days=1)
        d, attempt = delivery.Delivery, delivery.DeliveryAttempt
        today = attempt.attempted_at >= int(start.timestamp())
        counts = dict((await db.execute(select(today, func.count()).join(d, d.id == attempt.delivery_id)
                      .where(d.source == notifications.SOURCE, attempt.state == "sent",
                             attempt.attempted_at >= int((start - timedelta(days=1)).timestamp()))
                      .group_by(today))).all())
        yesterday_notice, today_notice = counts.get(False, 0), counts.get(True, 0)
    lines = [f"{'私聊' if private else '群聊'}用户数量：{users} 绑定的uid：{uids}个" for private, users, uids in totals]
    await picture(bot, event, "\n".join(["pcrjjc负载：", *lines, f"昨天推送次数：{yesterday_notice} 今天推送次数：{today_notice}"]))


_bulk_commands = {
    "pcrjjc关闭私聊推送": "private",
    "pcrjjc关闭排名上升": "rises",
}


@dataclass(frozen=True)
class BulkConfirmation:
    code: str
    expires: float
    preview: store.BulkPreview


_bulk_confirmations: dict[tuple[str, str, str, str], BulkConfirmation] = {}
bulk_cmd = on_regex(
    command_pattern(r"(pcrjjc关闭(?:私聊推送|排名上升))(?:\s+确认\s+([A-Za-z0-9_-]+))?"),
    permission=PRIVATE_BOT_ADMIN,
)
register_feature(bulk_cmd, "arena", stateless=True)


@bulk_cmd.handle()
async def arena_bulk_settings(bot: BaseBot, event: Event, matcher: Matcher, group: tuple = RegexGroup()):
    command, code = group
    action = _bulk_commands[command]
    now = time.monotonic()
    expired = [key for key, pending in _bulk_confirmations.items() if pending.expires <= now]
    for key in expired:
        del _bulk_confirmations[key]
    actor = (bot.adapter.get_name(), bot.self_id, event.get_user_id(), command)

    if code:
        pending = _bulk_confirmations.get(actor)
        if pending is None or pending.code != code:
            await matcher.finish("确认码无效或已过期，请重新预览。")
        del _bulk_confirmations[actor]
        try:
            applied = await store.bulk_settings(action, expected=pending.preview)
        except ValueError as exc:
            await matcher.finish(str(exc))
        await matcher.finish(f"已应用 {applied.subscribers} 位订阅人、{applied.entries} 条订阅。")

    preview = await store.bulk_settings(action)
    if not preview.subscribers:
        await matcher.finish("当前没有符合条件的竞技场订阅。")
    code = token_urlsafe(8)
    _bulk_confirmations[actor] = BulkConfirmation(code, time.monotonic() + 120, preview)
    await matcher.finish(
        f"此操作作用于全实例，影响 {preview.subscribers} 位订阅人、{preview.entries} 条订阅。"
        f"\n请在两分钟内发送 {command} 确认 {code}"
    )


async def local_group_admin(event: ArenaGroup):
    role = event.author.member_role if isinstance(event, GroupMessageCreateEvent) else event.sender.role
    return role in {"admin", "owner"}


login_window_command = on_regex(
    command_pattern(r"pcrjjc上线时段(?:\s+(.+))?"),
    permission=PRIVATE_BOT_ADMIN,
)
register_feature(login_window_command, "arena", stateless=True)


@login_window_command.handle()
async def login_window_settings(matcher: Matcher, group: tuple = RegexGroup()):
    try:
        window = await store.configure_login_window(group[0])
    except ValueError as exc:
        await matcher.finish(str(exc))
    await matcher.finish(f"一级上线提醒时段（北京时间 {window.day}）为 {window}。")


group_settings = arena(on_regex(
    command_pattern(r"竞技场群设置(?:\s+(关闭|恢复)排名上升)?"),
    permission=Permission(local_group_admin),
))


@group_settings.handle()
async def arena_group_settings(matcher: Matcher, group: tuple = RegexGroup(), subjects=Depends(identify)):
    action = group[0]
    if action is None:
        muted = await store.group_rises_muted(subjects.group)
        await matcher.finish(f"本群排名上升提醒{'已关闭' if muted else '按成员订阅设置投递'}。")
    muted = await store.group_rises_muted(subjects.group, muted=action == "关闭")
    await matcher.finish(f"本群排名上升提醒已{'关闭' if muted else '恢复'}。")


delete_subscriptions = on_regex(
    command_pattern(rf"pcrjjc删除绑定\s*([0-9]{{6,19}}|[a-fA-F0-9-]{{36}}){CONFIRMATION_SUFFIX}"),
    permission=PRIVATE_BOT_ADMIN,
)
register_feature(delete_subscriptions, "arena", stateless=True)


@delete_subscriptions.handle()
async def delete_legacy(bot: BaseBot, event: Event, matcher: Matcher, group: tuple = RegexGroup()):
    target, code = group
    command = f"pcrjjc删除绑定 {target}"
    try:
        expected = consume_confirmation(bot, event, command, code) if code else None
        result = await store.remove_by_admin(target, expected=expected)
    except ValueError as exc:
        await matcher.finish(str(exc))
    if code:
        await matcher.finish(f"删除成功！已删除 {result.entries} 条竞技场订阅。")
    await matcher.finish(preview_confirmation(
        bot, event, command, result, f"将删除用户 {result.owner} 的 {result.entries} 条竞技场订阅。",
    ))


def member_left(event: GroupDecreaseNoticeEvent) -> bool:
    return (event.sub_type in {"leave", "kick"} and event.user_id != event.self_id
            and not is_official_number(event.user_id))


async def _remove_onebot_departure(bot, event):
    subjects = await identity.subjects_for_event(bot, event)
    return await store.remove(subjects.user, only_group=subjects.group)


@on_notice(rule=member_left).handle()
async def leave_notice(bot: Bot, event: GroupDecreaseNoticeEvent, matcher: Matcher):
    if await _remove_onebot_departure(bot, event):
        await matcher.finish(f"{event.user_id}退群了，已自动删除其绑定在本群的竞技场订阅推送")


@event_preprocessor
async def observe_onebot_leave(bot: Bot, event: GroupDecreaseNoticeEvent):
    if not member_left(event) or not await binding_only_event(bot, event):
        return
    route = await proof.group_for_event(bot, event)
    if route and route.legacy_bot and route.legacy_bot != bot.self_id:
        return
    try:
        check_push_protocol("arena", "qq")
    except PushDisabled:
        return
    await _remove_onebot_departure(bot, event)


@event_preprocessor
async def official_leave(bot: QQBot, event: GroupMemberRemoveEvent):
    who = proof.OfficialIdentity(bot.self_id, event.member_openid, event.group_openid)
    if not proof.store_ready() or not await proof.group_for(who):
        return
    try:
        check_push_protocol("arena", "qq")
    except PushDisabled:
        return
    async with identity.get_session() as db, db.begin():
        room = await identity.verified_group(db, who=who)
        owner = await identity.verified_user(db, who=who)
    await store.remove(owner, only_group=room)


@driver.on_startup
async def start_arena():
    rejected = await store.import_legacy(query.path / "binds.json")
    if rejected:
        logger.warning(f"竞技场旧订阅未导入，原配置留存 accounts={rejected}")
    await query.service.start()


@driver.on_shutdown
async def stop_arena():
    await query.service.stop()


@scheduler.scheduled_job("interval", seconds=config.refresh_second, id="pcrjjc_arena_schedule", coalesce=True)
async def on_arena_schedule():
    if query.service.running and (query.service.accounts or await jobs.availability() == "ready"):
        await jobs.schedule(config.refresh_second, config.notice_cd_min, max(1, len(query.service.accounts)))


@scheduler.scheduled_job("interval", seconds=config.refresh_second, id="pcrjjc_deliver_notifications", coalesce=True)
async def deliver_arena_notifications():
    await notifications.deliver_pending()


@scheduler.scheduled_job("cron", hour=5, timezone=store.SHANGHAI, id="pcrjjc_clear_ranking_rise_time", coalesce=True)
async def clear_ranking_rise_time():
    await store.reset_options()
