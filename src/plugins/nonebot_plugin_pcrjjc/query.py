"""Authorized profile readers run with the application, independent of connected chat bots."""
import asyncio
from contextlib import suppress
from hashlib import sha256
from pathlib import Path
import time
from tempfile import TemporaryDirectory
from urllib.parse import urlencode
from uuid import uuid4

from requests.exceptions import Timeout as TransportTimeout

from nonebot import get_driver, logger, on_regex
from nonebot.adapters import Bot, Event
from nonebot.adapters.onebot.v11 import Bot as OneBot, GroupMessageEvent, PrivateMessageEvent
from nonebot.matcher import Matcher
from nonebot.params import RegexGroup
from nonebot.permission import Permission, SUPERUSER

from src.command_syntax import command_pattern
from src.plugin_routing import register_feature
from src.plugins.priconne.credentials import CredentialKeyError
from src.qq_identity import official_superuser
from . import jobs
from .aiorequests import get
from .bsgamesdk import CAPTCHA_REQUIRED
from .config import config
from .pcrclient import ApiException, BSdkClient, LoginCredentialsRejected, PcrClient

path = Path(config.data_path)
font_path = str(path / "SourceHanSansCN-Medium.otf")
POLL = 0.4
REPLY_SECONDS = 30
GAME_REQUEST_SECONDS = 155
ERRORS = {
    "missing": "找不到这个uid，大概率是你输错了！",
    "timeout": "竞技场查询超时，请稍后重试。",
    "verification": "竞技场查询账号需要超管验证。请联系超管在管理入口发送 /validatex。",
    "unavailable": "竞技场查询服务暂不可用，请稍后重试。",
    "auth": "竞技场查询账号登录失败，请管理员检查已有授权。",
}


class QueryError(ValueError):
    def __init__(self, state):
        self.state = state
        super().__init__(ERRORS[state])


def create_client(account, verifier):
    return PcrClient(BSdkClient(account, verifier))


async def verify(ticket, gt, challenge, userid):
    code = await jobs.challenge(ticket, dict(gt=gt, challenge=challenge, userid=userid))
    if code is None:
        raise QueryError("verification")
    try:
        async with asyncio.timeout(120):
            while True:
                value = await jobs.take_answer(ticket)
                if value is not None:
                    return challenge, userid, value
                await asyncio.sleep(1)
    except TimeoutError as exc:
        raise QueryError("verification") from exc


class QueryService:
    def __init__(self, accounts, *, client_factory=create_client):
        self.accounts = {sha256(a.account.strip().encode()).hexdigest(): a for a in accounts if a.account.strip()}
        self.client_factory = client_factory
        self.workers = []
        self.game_calls: set[asyncio.Task] = set()
        self.running = False
        self.owner = uuid4().hex

    async def start(self):
        if self.running:
            return
        self.running = True
        self.workers = [asyncio.create_task(self._worker(key, account)) for key, account in self.accounts.items()]

    async def stop(self):
        self.running = False
        # Interrupt game I/O, but let workers commit or roll back their database transactions.
        for task in self.game_calls:
            task.cancel()
        if self.workers:
            await asyncio.gather(*self.workers, return_exceptions=True)
            await jobs.release(self.owner)
        self.workers.clear()

    async def lookup(self, uid, priority):
        if not self.running:
            raise QueryError("unavailable")
        available = await jobs.availability()
        if available in ("verification", "auth") or (available == "unavailable" and not self.accounts):
            raise QueryError(available)
        request = await jobs.submit(uid, priority)
        try:
            async with asyncio.timeout(REPLY_SECONDS):
                while True:
                    state, profile = await jobs.result(request)
                    if state == "ok":
                        return profile
                    if state in ERRORS:
                        raise QueryError(state)
                    await asyncio.sleep(POLL)
        except TimeoutError as exc:
            raise QueryError("timeout") from exc

    async def _call_game(self, method, *args):
        if not self.running:
            raise asyncio.CancelledError
        task = asyncio.current_task()
        self.game_calls.add(task)
        try:
            return await method(*args)
        finally:
            self.game_calls.discard(task)

    async def _login(self, client, ticket, deadline: asyncio.Timeout):
        if not isinstance(client, PcrClient):
            await self._call_game(client.login)
            return True

        in_memory = not client.shouldLoginB
        saved = None
        if not in_memory:
            try:
                saved = await jobs.load_login_credentials(ticket)
            except (CredentialKeyError, ValueError):
                logger.warning("竞技场登录凭据无法读取，请核对凭据密钥。")
        try:
            await self._call_game(client.login, saved)
        except LoginCredentialsRejected:
            if not in_memory and saved is None:
                raise
            if not await jobs.save_login_credentials(ticket, None):
                return False
            # A rejected cache must leave the normal human verification window intact.
            deadline.reschedule(asyncio.get_running_loop().time() + GAME_REQUEST_SECONDS)
            await self._call_game(client.login)
            saved = None
        if saved is not None:
            return True
        try:
            return await jobs.save_login_credentials(ticket, (str(client.uid), client.access_key))
        except CredentialKeyError:
            logger.warning("竞技场已登录，凭据密钥不可用，本次登录凭据只保存在内存。")
            return True

    async def _read(self, client, ticket):
        started = time.monotonic()
        try:
            async with asyncio.timeout(GAME_REQUEST_SECONDS) as deadline:
                if client.shouldLogin:
                    if not await jobs.heartbeat(ticket) or not await self._login(client, ticket, deadline):
                        return None
                if not await jobs.heartbeat(ticket):
                    return None
                response = await self._call_game(client.callapi, "/profile/get_profile", {"target_viewer_id": ticket.uid})
            if error := response.get("server_error"):
                raise ApiException(error["message"], error["status"])
            info = response.get("user_info")
            if not info:
                raise QueryError("missing")
            profile = {field: int(info[field]) for field in ("arena_rank", "arena_group", "grand_arena_rank",
                                                              "grand_arena_group", "last_login_time")}
            profile["user_name"] = str(info["user_name"])
        except Exception as exc:
            if isinstance(exc, QueryError):
                state = exc.state
            elif isinstance(exc, (TimeoutError, TransportTimeout)):
                state = "timeout"
            elif isinstance(exc, ApiException) and exc.code == CAPTCHA_REQUIRED:
                state = "verification"
            elif isinstance(exc, ApiException) and any(s in str(exc) for s in ("不存在", "找不到", "not found")):
                state = "missing"
            elif "用户名或密码错误" in str(exc) or getattr(exc, "code", None) == 403:
                state = "auth"
            else:
                state = "unavailable"
                logger.warning(f"竞技场查询失败 request={ticket.request_id} error={type(exc).__name__}")
            return await jobs.finish(ticket, state=state, pause=state in ("auth", "verification"),
                                     duration=time.monotonic() - started)
        return await jobs.finish(ticket, profile, duration=time.monotonic() - started)

    async def _worker(self, key, account):
        session = client = None
        async def verifier(gt, challenge, userid):
            return await verify(ticket, gt, challenge, userid)
        while self.running:
            try:
                ticket = await jobs.claim(key, self.owner)
                if not self.running:
                    break
                if ticket is None:
                    await asyncio.sleep(POLL)
                    continue
                if session != ticket.session:
                    client = self.client_factory(account, verifier)
                    session = ticket.session
                read = asyncio.create_task(self._read(client, ticket))
                try:
                    while not (await asyncio.wait({read}, timeout=jobs.LEASE_SECONDS / 3))[0]:
                        if not await jobs.heartbeat(ticket):
                            break
                    if read.done():
                        read.result()
                finally:
                    if not read.done():
                        read.cancel()
                        with suppress(asyncio.CancelledError):
                            await read
            except Exception as exc:
                logger.warning(f"竞技场工作进程暂不可用 error={type(exc).__name__}")
                await asyncio.sleep(1)


service = QueryService(config.pcrjjc_accounts)


async def admin(bot: Bot, event: Event):
    if isinstance(bot, OneBot):
        if isinstance(event, PrivateMessageEvent) or (isinstance(event, GroupMessageEvent) and event.group_id == config.pcrjjc_group):
            return await SUPERUSER(bot, event)
        return False
    return official_superuser(bot, event)


validation = on_regex(command_pattern(r"validatex(?:\s+(\S+)(?:\s+(\S+))?)?"), permission=Permission(admin))
register_feature(validation, "arena", native=True)


@validation.handle()
async def handle_validation(matcher: Matcher, group: tuple = RegexGroup()):
    code, proof = group
    if not code:
        lines = []
        for account, request, task, fields in await jobs.pending_checks():
            if task:
                query = urlencode({"captcha_type": 1, **fields, "gs": 1})
                lines.append(f"查询 {request} 的人工验证\nhttps://help.tencentbot.top/geetest_/?{query}\n/validatex {task} <验证结果>")
            else:
                lines.append(f"账号已暂停，核对账号配置后可重试：/validatex 重试 {account}")
        await matcher.finish("\n".join(lines) or "没有待处理的竞技场验证。")
    if code == "重试" and proof:
        resumed = await jobs.resume(proof)
        await matcher.finish("已恢复查询账号。" if resumed else "找不到已暂停的账号。")
    if not proof:
        await matcher.finish("请使用 /validatex 查看本次验证任务。")
    ok = await jobs.answer(code, proof)
    await matcher.finish("已提交本次验证。" if ok else "验证已过期或已处理。")


@get_driver().on_startup
async def prepare_font():
    target = Path(font_path)
    if target.exists():
        return
    try:
        response = await get(config.font_download_url, timeout=10)
        response.raise_for_status()
        target.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=target.parent) as directory:
            download = Path(directory) / target.name
            download.write_bytes(await response.content)
            download.replace(target)
    except Exception as exc:
        logger.warning(f"竞技场字体暂不可用，将使用文字回复：{type(exc).__name__}")
