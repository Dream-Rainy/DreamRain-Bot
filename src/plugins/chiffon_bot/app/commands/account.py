from __future__ import annotations

import asyncio
import re
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

from nonebot import on_message
from nonebot.adapters import Bot, Event, Message
from nonebot.log import logger
from nonebot.matcher import Matcher
from nonebot.params import CommandArg
from nonebot.rule import Rule

from ...integrations.lxns.client import lxns_client
from arcade_helper.core.errors import AccountConflictError
from nonebot.adapters.qq import GroupMessageCreateEvent
from nonebot.matcher import current_bot
from src.command_syntax import bare_command_matcher
from src.plugin_routing import register_feature, RoutedPermission
from src.qq_identity import account_identity
from src.qq_markdown import HelpItem, render_help_markdown
from src.plugins.platform_adapter.context import get_message_id
from ...shared.bot_response import BotResponse
from ._response import finish_with, send_with


_OAUTH_CODE_PATTERN = re.compile(r"^[A-Za-z0-9._~+/=-]{8,512}$")
_OAUTH_CODE_PREFIX_PATTERN = re.compile(r"^code(?:\s+|[:：]\s*)(?P<code>\S+)$", re.IGNORECASE)


def _query_states_match(query: str, expected_state: str | None) -> bool:
    if expected_state is None:
        return True

    states = [item.strip() for item in parse_qs(query).get("state", []) if item.strip()]
    return not states or expected_state in states


def _extract_oauth_code_from_text(text: str, *, expected_state: str | None = None) -> str | None:
    """Extract a manual OAuth code from plain text, a query string, or a callback URL."""
    text = text.strip()
    if not text:
        return None

    prefix_match = _OAUTH_CODE_PREFIX_PATTERN.match(text)
    if prefix_match:
        return prefix_match.group("code").strip()

    normalized_query = "&".join(part.strip() for part in text.splitlines() if part.strip())
    if not _query_states_match(normalized_query, expected_state):
        return None

    candidates = [normalized_query, text, *text.split()]

    for candidate in candidates:
        parsed = urlparse(candidate)
        queries = []
        if parsed.query:
            queries.append(parsed.query)
        if "=" in candidate:
            queries.append(candidate[1:] if candidate.startswith("?") else candidate)

        for query in queries:
            params = parse_qs(query)
            code = next((item.strip() for item in params.get("code", []) if item.strip()), "")
            if not code:
                continue
            if not _query_states_match(query, expected_state):
                continue
            return code

    if _OAUTH_CODE_PATTERN.fullmatch(text):
        return text

    return None


def _destroy_matcher(matcher: type[Matcher]) -> None:
    try:
        matcher.destroy()
    except ValueError:
        pass


def _register_manual_oauth_code_waiter(
    *,
    user_id: str,
    session_id: str,
    state: str,
    timeout_seconds: int,
) -> tuple[asyncio.Future[str], type[Matcher]]:
    future: asyncio.Future[str] = asyncio.get_running_loop().create_future()

    initiating_bot = current_bot.get(None)

    async def is_manual_oauth_code(bot: Bot, event: Event) -> bool:
        if initiating_bot is not None and (type(bot) != type(initiating_bot) or bot.self_id != initiating_bot.self_id):
            return False
        if event.get_user_id() != user_id or event.get_session_id() != session_id:
            return False
        return _extract_oauth_code_from_text(event.get_plaintext(), expected_state=state) is not None

    manual_code_matcher = on_message(
        rule=Rule(is_manual_oauth_code),
        priority=1,
        block=True,
        expire_time=timedelta(seconds=timeout_seconds),
    )

    if initiating_bot is not None:
        from nonebot.adapters.qq import Bot as QQBot
        if isinstance(initiating_bot, QQBot):
            manual_code_matcher.permission = RoutedPermission(manual_code_matcher.permission, {"qq"}, "accounts")
    @manual_code_matcher.handle()
    async def handle_manual_oauth_code(event: Event):
        code = _extract_oauth_code_from_text(event.get_plaintext(), expected_state=state)
        if code and not future.done():
            future.set_result(code)
        await manual_code_matcher.finish("已收到授权码，正在完成 OAuth 绑定...")

    return future, manual_code_matcher


async def _wait_for_oauth_code_from_sse_or_message(
    *,
    event: Event,
    user_id: str,
    state: str,
    timeout_seconds: int,
) -> str | None:
    from src.plugins.management.oauth_callback import (
        register_command_waiter,
        unregister_waiter,
    )

    uplink_future = register_command_waiter(state, ttl_seconds=timeout_seconds)
    sse_registered = bool(getattr(lxns_client.sse, "relay_url", ""))
    sse_future = (
        await lxns_client.sse.register_for_oauth(state)
        if sse_registered
        else None
    )
    manual_future, manual_matcher = _register_manual_oauth_code_waiter(
        user_id=user_id,
        session_id=event.get_session_id(),
        state=state,
        timeout_seconds=timeout_seconds,
    )

    waitables = {uplink_future, manual_future}
    if sse_future is not None:
        waitables.add(sse_future)

    try:
        done, pending = await asyncio.wait(
            waitables,
            timeout=timeout_seconds,
            return_when=asyncio.FIRST_COMPLETED,
        )
        for pending_future in pending:
            pending_future.cancel()
        if not done:
            return None

        completed = done.pop()
        if completed.cancelled():
            return None
        return completed.result()
    finally:
        unregister_waiter(state)
        if sse_registered:
            lxns_client.sse.unregister(state)
        _destroy_matcher(manual_matcher)
        if not manual_future.done():
            manual_future.cancel()


def register_account_commands(acc_group):
    help_command = acc_group.command("help", force_whitespace=True)
    bare_command = bare_command_matcher("acc")

    async def _send_help(event: Event):
        plain = (
            "[account] 帮助\n"
            + "绑定（friend_code）：/acc.bind <friend_code>\n"
            + "OAuth 绑定：/acc.bind\n"
            + "OAuth 绑定状态：/acc.oauth-status\n"
            + "解绑 LXNS：/acc.unbind\n"
            + "查看默认账号：/acc.default show\n"
            + "设置默认账号：/acc.default set <lxns_account_key>\n"
            + "列出已绑定账号：/acc.list\n"
        )
        markdown = render_help_markdown(
            "LXNS 账号管理帮助",
            [
                HelpItem("/acc.list", "列出已绑定账号", auto_send=True),
                HelpItem("/acc.default show", "查看当前默认账号", auto_send=True),
                HelpItem("/acc.default set ", "切换默认账号", label="/acc.default set <account_key>"),
                HelpItem("/acc.bind", "发起 OAuth 绑定（私聊或前往管理后台个人工具）", auto_send=True),
                HelpItem("/acc.bind ", "使用舞萌好友码绑定", label="/acc.bind <friend_code>"),
                HelpItem("/acc.oauth-status", "查询最近一次 OAuth 状态", auto_send=True),
                HelpItem("/acc.unbind", "解绑 LXNS 账号", auto_send=True),
            ],
            group=isinstance(event, GroupMessageCreateEvent),
            footer="官方私域 Bot 限制私聊时，可发送 /web 前往管理后台「个人工具」完成绑定与管理。",
        )
        await finish_with(BotResponse(text=plain, markdown=markdown))

    @help_command.handle()
    async def handle_help(event: Event):
        await _send_help(event)

    @bare_command.handle()
    async def handle_bare_help(event: Event):
        await _send_help(event)

    bind_command = acc_group.command("bind", force_whitespace=True)

    @bind_command.handle()
    async def handle_bind(event: Event, args: Message = CommandArg()):
        if isinstance(event, GroupMessageCreateEvent):
            await bind_command.finish("请在官方私聊中完成 LXNS 绑定。")
        friend_code = args.extract_plain_text().strip()

        identity = await account_identity(current_bot.get(), event)
        # 有 friend_code → 传统绑定
        if friend_code:
            try:
                result = await lxns_client.data.users.bind_lxns_by_friend_code(identity=identity, friend_code=friend_code)
            except AccountConflictError as exc:
                await bind_command.finish(str(exc))
            await finish_with(BotResponse(text=result.message, reply_to=get_message_id(event)))

        # 无参数 → OAuth 流程
        if not lxns_client.oauth.redirect_uri:
            await bind_command.finish(
                "OAuth 未配置 redirect_uri 或 relay_url，暂不可用"
            )

        async with lxns_client.accounts.oauth_owner(identity):
            await authorize(event, identity)

    async def authorize(event, identity):
        flow = lxns_client.data.auth.start_lxns_oauth(identity)
        state = flow.state
        await send_with(BotResponse(
            text="已生成 OAuth 授权链接，请在浏览器中打开完成授权：\n"
            + f"{flow.bind_uri}\n"
            + "也可以直接在当前会话发送授权后的 code 或包含 code 的回调 URL。",
            reply_to=get_message_id(event),
        ))

        code = await _wait_for_oauth_code_from_sse_or_message(
            event=event,
            user_id=event.get_user_id(),
            state=state,
            timeout_seconds=flow.timeout_seconds,
        )
        if code is None:
            await finish_with(BotResponse(text="OAuth 绑定超时，请重试", reply_to=get_message_id(event)))

        result = await lxns_client.data.auth.complete_lxns_oauth(
            identity=identity,
            code=code,
            state=state,
        )

        if result.status == "bound":
            account_key = result.account_key
            await finish_with(BotResponse(
                text=f"OAuth 绑定成功！你现在可以使用相关功能。\naccount_key: {account_key}",
                reply_to=get_message_id(event),
            ))
        else:
            await finish_with(BotResponse(
                text=f"OAuth 绑定失败：{result.message}",
                reply_to=get_message_id(event),
            ))

    oauth_status_command = acc_group.command("oauth-status", force_whitespace=True)

    @oauth_status_command.handle()
    async def handle_oauth_status(event: Event):
        identity = await account_identity(current_bot.get(), event)
        result = lxns_client.data.auth.get_lxns_bind_result(identity)
        if result is not None:
            account_key = result.get("account_key") or ""
            await finish_with(BotResponse(
                text=f"最近一次 OAuth 状态：{result.get('status')}\n"
                + f"说明：{result.get('message')}\n"
                + (f"account_key: {account_key}" if account_key else ""),
                reply_to=get_message_id(event),
            ))

        pending_state = lxns_client.data.auth.get_lxns_pending_state(identity)
        if pending_state is not None:
            await finish_with(BotResponse(
                text="当前 OAuth 授权仍在等待回调完成，请稍后重试。",
                reply_to=get_message_id(event),
            ))

        await finish_with(BotResponse(text="暂无 OAuth 绑定记录", reply_to=get_message_id(event)))

    unbind_command = acc_group.command("unbind", force_whitespace=True)

    @unbind_command.handle()
    async def handle_unbind(event: Event):
        identity = await account_identity(current_bot.get(), event)
        result = await lxns_client.data.users.unbind_lxns(identity)
        await unbind_command.finish(result.message)

    default_command = acc_group.command("default", force_whitespace=True)

    @default_command.handle()
    async def handle_default(event: Event, args: Message = CommandArg()):
        identity = await account_identity(current_bot.get(), event)
        text = args.extract_plain_text().strip()
        if not text:
            await default_command.finish("用法：/acc default show | /acc default set <lxns_account_key>")

        parts = text.split()
        action = parts[0].lower()

        if action == "show":
            try:
                gp = await lxns_client.data.users.get_default_lxns_game_profile(identity)
            except AccountConflictError as exc:
                await default_command.finish(str(exc))
            if gp is None:
                await default_command.finish("尚未绑定 LXNS 账号")

            await default_command.finish(
                "当前默认账号：\n"
                + f"- lxns_account_key: {gp.account_key}\n"
                + f"- account_name: {gp.account_name}\n"
                + f"- maimai_friend_code: {gp.maimai_friend_code or ''}"
            )

        if action == "set":
            if len(parts) < 2:
                await default_command.finish("用法：/acc default set <lxns_account_key>")

            account_key = parts[1]
            try:
                await lxns_client.data.users.set_default_lxns_account(identity=identity, account_key=account_key)
            except AccountConflictError as exc:
                await default_command.finish(str(exc))
            await default_command.finish("默认账号已更新")

        await default_command.finish("用法：/acc default show | /acc default set <lxns_account_key>")

    list_command = acc_group.command("list", force_whitespace=True)

    @list_command.handle()
    async def handle_list(event: Event):
        identity = await account_identity(current_bot.get(), event)
        choices = await lxns_client.accounts.pending_choices(identity)
        if choices:
            await list_command.finish("已绑定账号：\n" + "\n".join(f"- {key}  {code or ''}" for key, code in choices))
        lxns_accounts = await lxns_client.data.users.list_lxns_accounts(identity)
        if not lxns_accounts:
            await list_command.finish("尚未绑定 LXNS 账号")

        lines: list[str] = []
        for acc in lxns_accounts:
            default_marker = " *" if acc.is_default else ""
            lines.append(f"- {acc.account_key}{default_marker}  {acc.maimai_friend_code or ''}")

        logger.debug(f"[acc.list] platform={identity.platform} accounts={len(lxns_accounts)}")
        await list_command.finish("已绑定账号：\n" + "\n".join(lines))

    for matcher in (help_command, bare_command):
        register_feature(matcher, "accounts", stateless=True)
    for matcher in (bind_command, oauth_status_command, unbind_command, default_command, list_command):
        register_feature(matcher, "accounts")
