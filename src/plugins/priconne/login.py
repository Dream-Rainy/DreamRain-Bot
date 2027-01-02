from nonebot import on_message
from nonebot.adapters import Bot, Event
from nonebot.adapters.onebot.v11 import GroupMessageEvent, PrivateMessageEvent
from nonebot.adapters.qq import C2CMessageCreateEvent, GroupMessageCreateEvent
from nonebot.rule import Rule

from src.command_syntax import strip_command_start
from src.plugin_routing import register_feature
from src.plugins.platform_adapter import send_rendered
from src.plugins.platform_adapter.identity import subjects_for_event
from src.plugins.platform_adapter.sender import send_to_event
from src.qq_markdown import HelpItem, render_help_markdown

from .captcha import CaptchaContext, create_captcha_verifier, personal_verification_prompt, private_scope
from . import monitor_accounts as accounts
from .credentials import CredentialKeyError
from .pcrclient import pcrclient, bsdkclient
from .util.tools import check_client

HELP = (
    "请前往管理后台「个人工具 → 公主连结会战」绑定账号及提交极验验证码，"
    "或在本人好友私聊发送【绑定账号 账号 密码】，用【会战账号】查看账号及选择默认账号。"
)
COMMANDS = {"绑定账号", "绑定账号帮助", "会战账号", "priconne.validate", "公主连结验证码", "自动报刀验证码"}

client_cache = {}


async def query(acccount_info, is_force=False, captcha_context: CaptchaContext | None = None):
    try:
        acccount_info = acccount_info[0].copy()
        player = acccount_info.get('account', 0) or acccount_info.get('uid')
        if player in client_cache and not is_force:
            client = client_cache[player]
            if await check_client(client):
                return client
        client = pcrclient(bsdkclient(acccount_info, create_captcha_verifier(captcha_context)))
        await client.login()
        if not (captcha_context and captcha_context.owner):
            client_cache[player] = client
        return client
    except Exception as e:
        raise Exception(f"登录失败：{e}") from e


def is_account_command(text):
    return text.split(maxsplit=1)[0] in COMMANDS if text else False


async def account_command(event: Event):
    if not isinstance(event, (PrivateMessageEvent, GroupMessageEvent, C2CMessageCreateEvent, GroupMessageCreateEvent)):
        return False
    return is_account_command(strip_command_start(event.get_plaintext().strip()))


account_matcher = on_message(priority=5, block=False, rule=Rule(account_command))
register_feature(account_matcher, "clanbattle", native=True, command_match=is_account_command)


def _login_help_markdown(*, group: bool) -> str:
    return render_help_markdown(
        "公主连结会战账号绑定帮助",
        [
            HelpItem("/web", "前往管理后台「个人工具 → 公主连结会战」绑定与过码（推荐）", auto_send=True),
            HelpItem("/会战账号", "查看已绑定会战账号与默认账号（私聊）", auto_send=True),
            HelpItem("/会战账号 默认 ", "切换默认会战账号（私聊）", label="/会战账号 默认 <账号编号>"),
            HelpItem("/绑定账号 ", "好友私聊直接绑定账号密码", label="/绑定账号 <账号> <密码>"),
            HelpItem("/priconne.validate", "查看或提交当前会话待处理极验验证码（私聊）", auto_send=True),
        ],
        group=group,
        footer="官方私域 Bot 限制私聊时，推荐使用 /web 管理后台完成账号绑定与极验提交。",
    )


def _account_list_markdown(items, *, group: bool) -> str:
    help_items = [
        HelpItem(
            f"/会战账号 默认 {item.ref}",
            "当前默认" if item.preferred else "点击设为默认账号",
            label=f"{item.ref} · {item.name or ('登录账号 ' + item.uid)}",
            auto_send=True,
        )
        for item in items
    ]
    return render_help_markdown(
        "已绑定会战账号",
        help_items,
        group=group,
        footer="也可发送 /web 在管理后台「个人工具 → 公主连结会战」中管理。",
    )


@account_matcher.handle()
async def account_action(bot: Bot, event: Event):
    group = isinstance(event, GroupMessageCreateEvent)

    async def reply(message):
        await send_to_event(bot, event, message)

    async def reply_help():
        await send_rendered(bot, event, plain_text=HELP, markdown=_login_help_markdown(group=group))

    if not (isinstance(event, C2CMessageCreateEvent) or
            isinstance(event, PrivateMessageEvent) and event.sub_type == "friend"):
        await reply_help()
        return
    command, *args = strip_command_start(event.get_plaintext().strip()).split()
    member = await subjects_for_event(bot, event)
    scope = private_scope(bot)
    try:
        if command == "绑定账号帮助":
            await reply_help()
        elif command == "绑定账号":
            if len(args) != 2:
                await reply_help()
                return
            data = {"platform": 2, "channel": 1, "account": args[0], "password": args[1]}
            ctx = CaptchaContext(owner=member.user, scope=scope, prompt=reply)
            client = await query([data], is_force=True, captcha_context=ctx)
            await accounts.bind(member.user, data, client.uid, client.access_key)
            await reply("绑定成功。可用【会战账号】查看或选择默认账号。")
        elif command == "会战账号":
            items = await accounts.choices(member.user)
            if not args:
                if not items:
                    await reply_help()
                    return
                names = [f"{item.ref}  {item.name or ('登录账号 ' + item.uid)}{'（默认）' if item.preferred else ''}" for item in items]
                plain = "\n".join([*names, "发送【会战账号 默认 账号编号】选择默认账号。"])
                await send_rendered(
                    bot,
                    event,
                    plain_text=plain,
                    markdown=_account_list_markdown(items, group=group),
                )
            elif len(args) == 2 and args[0] == "默认":
                await accounts.select_default(member.user, args[1])
                await reply("会战默认账号已更新。")
            else:
                await reply("用法：会战账号 默认 账号编号")
        elif not args:
            pending = await accounts.pending_challenges(member.user, scope)
            if pending:
                await reply("\n\n".join(personal_verification_prompt(token, url, seconds) for token, url, seconds in pending))
            else:
                await reply(
                    "本会话没有待处理的会战验证码。请在处理本次登录的 Bot 好友私聊查询。"
                    "若已超时，请重新发起绑定或出刀监控。"
                )
        elif len(args) == 2:
            await accounts.answer_challenge(member.user, scope, args[0], args[1])
            await reply("本次登录的验证码已提交。")
        else:
            await reply("用法：/priconne.validate 编号 人工验证结果")
    except (ValueError, CredentialKeyError) as exc:
        await reply(str(exc))
    except Exception:
        await reply("游戏登录或存储失败，请核对账号及服务状态后再试。")
