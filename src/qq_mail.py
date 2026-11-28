"""Self-service recovery of a personal QQ alias using its numeric mailbox."""

import asyncio
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
import hmac
import re
import secrets
import smtplib
import ssl

from nonebot import get_plugin_config
from pydantic import BaseModel, Field, SecretStr, ValidationError
from tortoise import fields
from tortoise.expressions import F
from tortoise.models import Model
from tortoise.transactions import in_transaction

from src.qq_identity import BindingError, OfficialIdentity, associate_verified_number, number


class SMTPSettings(BaseModel):
    host: str = Field(min_length=1)
    port: int = Field(default=465, ge=1, le=65535)
    sender: str = Field(min_length=1)
    username: str | None = None
    password: SecretStr = Field(min_length=1)
    code_key: SecretStr = Field(min_length=32)


class MailConfig(BaseModel):
    openid_mail: SMTPSettings | None = None


class EmailChallenge(Model):
    target = fields.CharField(128, primary_key=True)
    qq = fields.CharField(32)
    nonce = fields.CharField(32)
    digest = fields.CharField(64)
    expires = fields.DatetimeField(db_index=True)
    remaining = fields.IntField()
    delivered = fields.BooleanField(default=False)

    class Meta:
        table = "qq_mail_challenges"


class EmailLimit(Model):
    key = fields.CharField(140, primary_key=True)
    window_start = fields.DatetimeField()
    last_sent = fields.DatetimeField(null=True, db_index=True)
    count = fields.IntField(default=0)

    class Meta:
        table = "qq_mail_limits"


VALIDITY = timedelta(minutes=10)
COOLDOWN = timedelta(minutes=1)
WINDOW = timedelta(days=1)
MAX_SENDS = 5
MAX_GUESSES = 5


def _settings(who: OfficialIdentity) -> SMTPSettings:
    if who.group is not None:
        raise BindingError("请在 QQ 官方 Bot 的好友私聊申请或填写邮箱验证码。")
    try:
        settings = get_plugin_config(MailConfig).openid_mail
    except ValidationError:
        raise BindingError("发信配置不完整，请联系运营或使用 /openid recover <旧QQ号>。") from None
    if settings is None:
        raise BindingError("邮箱自助绑定尚未启用，请使用 /openid recover <旧QQ号> 申请人工核验。")
    return settings


def _digest(settings, target, qq, nonce, code):
    # The random challenge nonce and server key protect short codes in a database backup.
    data = "\x00".join((target, qq, nonce, code)).encode()
    return hmac.digest(settings.code_key.get_secret_value().encode(), data, "sha256").hex()


async def _reserve_send(db, target, qq, now):
    keys = ["from:" + target, "to:" + qq]
    await EmailLimit.filter(last_sent__lte=now - WINDOW).using_db(db).delete()
    await EmailLimit.bulk_create(
        [EmailLimit(key=key, window_start=now) for key in keys], using_db=db, ignore_conflicts=True,
    )
    limits = await EmailLimit.filter(key__in=keys).using_db(db).order_by("key").select_for_update()
    for limit in limits:
        if now >= limit.window_start + WINDOW:
            limit.count, limit.window_start = 0, now
        if (limit.last_sent and now < limit.last_sent + COOLDOWN) or limit.count >= MAX_SENDS:
            raise BindingError("验证码申请过于频繁，请稍后再试。")
        limit.count += 1
        limit.last_sent = now
        await limit.save(using_db=db)


def _deliver(settings, qq, code):
    message = EmailMessage()
    message["From"] = settings.sender
    message["To"] = f"{qq}@qq.com"
    message["Subject"] = "DreamRain Bot 旧 QQ 账号绑定验证码"
    message.set_content(
        f"你正在把旧 QQ 账号 {qq} 的 DreamRain Bot 资料关联到官方 Bot。\n"
        f"请在发起申请的官方 Bot 好友私聊中发送：\n\n/openid confirm {code}\n\n"
        "验证码十分钟内有效。若非本人发起，请忽略这封邮件，勿向他人转发验证码。"
    )
    with smtplib.SMTP_SSL(settings.host, settings.port, context=ssl.create_default_context(), timeout=10) as client:
        client.login(settings.username or settings.sender, settings.password.get_secret_value())
        client.send_message(message)


async def request_email(who: OfficialIdentity, old_qq: str) -> None:
    settings = _settings(who)
    qq = number(old_qq)
    target = who.key
    now = datetime.now(timezone.utc)
    nonce = secrets.token_hex(16)
    code = f"{secrets.randbelow(1000000):06d}"
    async with in_transaction() as db:
        await _reserve_send(db, target, qq, now)
        await EmailChallenge.filter(expires__lte=now).using_db(db).delete()
        row = await EmailChallenge.filter(target=target).using_db(db).select_for_update().first()
        if row is None:
            row = EmailChallenge(target=target)
        elif hmac.compare_digest(row.digest, _digest(settings, target, row.qq, row.nonce, code)):
            # Even a random collision must invalidate the previous emailed digits.
            code = f"{(int(code) + 1) % 1000000:06d}"
        row.qq, row.nonce = qq, nonce
        row.digest = _digest(settings, target, qq, nonce, code)
        row.expires, row.remaining, row.delivered = now + VALIDITY, MAX_GUESSES, False
        await row.save(using_db=db)

    current = EmailChallenge.filter(target=target, nonce=nonce)
    try:
        await asyncio.to_thread(_deliver, settings, qq, code)
    except OSError:
        await current.delete()
        raise BindingError("验证码邮件发送失败，请稍后重试或使用 /openid recover <旧QQ号>。") from None
    if not await current.update(delivered=True):
        raise BindingError("此申请已过期或已被更新，请使用最新邮件。")


async def confirm_email(who: OfficialIdentity, code: str) -> None:
    settings = _settings(who)
    if not re.fullmatch(r"[0-9]{6}", code):
        raise BindingError("请填写邮件中的六位数字验证码。")
    target = who.key
    async with in_transaction() as db:
        # A conditional write reserves an attempt before reading, including on SQLite.
        # Wrong guesses must commit before returning an error to the caller.
        pending = EmailChallenge.filter(target=target, delivered=True, remaining__gt=0,
                                        expires__gt=datetime.now(timezone.utc)).using_db(db)
        if await pending.update(remaining=F("remaining") - 1):
            row = await EmailChallenge.filter(target=target).using_db(db).get()
            if hmac.compare_digest(row.digest, _digest(settings, target, row.qq, row.nonce, code)):
                await associate_verified_number(row.qq, who, db, source="qq-email")
                await row.delete(using_db=db)
                return
    raise BindingError("邮箱验证码无效、已过期或已用完尝试次数。请核对邮件或重新申请。")
