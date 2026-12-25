from nonebot import on_message
from nonebot.adapters import Bot, Event
from nonebot.adapters.onebot.v11 import GroupMessageEvent, PrivateMessageEvent
from nonebot.adapters.qq import C2CMessageCreateEvent, GroupMessageCreateEvent
from nonebot.rule import Rule

from src.command_syntax import strip_command_start
from src.plugin_routing import register_feature
from src.plugins.platform_adapter.identity import subjects_for_event
from src.plugins.platform_adapter.sender import send_to_event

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


@account_matcher.handle()
async def account_action(bot: Bot, event: Event):
    async def reply(message):
        await send_to_event(bot, event, message)

    if not (isinstance(event, C2CMessageCreateEvent) or
            isinstance(event, PrivateMessageEvent) and event.sub_type == "friend"):
        await reply(HELP)
        return
    command, *args = strip_command_start(event.get_plaintext().strip()).split()
    member = await subjects_for_event(bot, event)
    scope = private_scope(bot)
    try:
        if command == "绑定账号帮助":
            await reply(HELP)
        elif command == "绑定账号":
            if len(args) != 2:
                await reply(HELP)
                return
            data = {"platform": 2, "channel": 1, "account": args[0], "password": args[1]}
            ctx = CaptchaContext(owner=member.user, scope=scope, prompt=reply)
            client = await query([data], is_force=True, captcha_context=ctx)
            await accounts.bind(member.user, data, client.uid, client.access_key)
            await reply("绑定成功。可用【会战账号】查看或选择默认账号。")
        elif command == "会战账号":
            items = await accounts.choices(member.user)
            if not args:
                names = [f"{item.ref}  {item.name or ('登录账号 ' + item.uid)}{'（默认）' if item.preferred else ''}" for item in items]
                await reply("\n".join([*names, "发送【会战账号 默认 账号编号】选择默认账号。"]) if names else HELP)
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
