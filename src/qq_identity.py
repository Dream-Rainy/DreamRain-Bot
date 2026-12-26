"""Verified links between OneBot identifiers and application-scoped QQ identities."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from arcade_helper.storage.tortoise.models import ProviderAccount, User, UserAccount
from arcade_helper.users import PlatformIdentity
from nonebot.adapters.qq import C2CMessageCreateEvent, GroupMessageCreateEvent
from nonebot.adapters.qq.event import InteractionCreateEvent
from tortoise import fields
from tortoise.exceptions import IntegrityError
from tortoise.expressions import Q
from tortoise.models import Model
from tortoise import Tortoise
from tortoise.transactions import in_transaction

from src.request_timing import timed_stage


class BindingError(ValueError):
    """A binding request cannot be issued or redeemed."""


def number(value: str) -> str:
    if not re.fullmatch(r"[1-9][0-9]{0,18}", value):
        raise BindingError("请输入有效的旧 QQ 号或群号。")
    return value


def _key(*parts: str) -> str:
    if any(not isinstance(p, str) or not p or p.strip() != p for p in parts):
        raise BindingError("身份标识不完整。")
    value = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    if len(value) > 128:
        raise BindingError("身份标识过长。")
    return value


@dataclass(frozen=True)
class OfficialIdentity:
    app: str
    member: str
    group: str | None = None

    @property
    def key(self):
        if self.group is None:
            return _key(self.app, "c2c", self.member)
        return _key(self.app, "group", self.group, self.member)

    @property
    def room(self):
        if self.group is None:
            raise BindingError("请在目标群内操作。")
        return _key(self.app, "room", self.group)

    @classmethod
    def from_event(cls, bot, event):
        if isinstance(event, GroupMessageCreateEvent):
            return cls(bot.self_id, event.author.member_openid, event.group_openid)
        if isinstance(event, C2CMessageCreateEvent):
            return cls(bot.self_id, event.author.user_openid)
        if isinstance(event, InteractionCreateEvent) and event.chat_type in (1, 2):
            return cls(bot.self_id, event.get_user_id(), event.group_openid if event.chat_type == 1 else None)
        raise BindingError("请在 QQ 官方 Bot 获取目标身份。")

    @classmethod
    def parse(cls, value):
        data = parse_key(value)
        if len(data) == 3 and data[1] == "c2c":
            return cls(data[0], data[2])
        if len(data) == 4 and data[1] == "group":
            return cls(data[0], data[3], data[2])
        raise BindingError("请复制 /openid 返回的个人绑定标识。")


def parse_key(raw):
    try:
        data = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise BindingError("请完整复制 /openid 返回的标识。") from exc
    if not isinstance(data, list) or not 3 <= len(data) <= 4:
        raise BindingError("身份标识格式有误。")
    _key(*data)
    return data


class BindingRequest(Model):
    digest = fields.CharField(64, primary_key=True)
    kind = fields.CharField(16)
    target = fields.CharField(128)
    legacy = fields.CharField(32)
    details = fields.JSONField(default=dict)
    expires = fields.DatetimeField(db_index=True)
    used = fields.BooleanField(default=False)

    class Meta:
        table = "qq_binding_requests"


class UserBinding(Model):
    app_id = fields.CharField(64)
    room = fields.CharField(128, default="")
    openid = fields.CharField(128)
    qq = fields.CharField(32)
    source = fields.CharField(16)
    recorded_at = fields.DatetimeField(auto_now_add=True)

    class Meta:
        table = "qq_user_bindings"
        unique_together = (("app_id", "room", "openid"), ("app_id", "room", "qq"))


class LxnsDefaultChoice(Model):
    """A verified merge joined two accounts with competing defaults."""
    owner = fields.OneToOneField("models.User", primary_key=True, on_delete=fields.CASCADE)

    class Meta:
        table = "lxns_default_choices"


class GroupBinding(Model):
    id = fields.IntField(primary_key=True)
    legacy_group = fields.CharField(32, null=True, unique=True)
    app_id = fields.CharField(64)
    group_openid = fields.CharField(128)
    legacy_bot = fields.CharField(32, default="")
    legacy_member = fields.CharField(128, default="")
    delivery = fields.CharField(12, default="onebot")
    official_present = fields.BooleanField(default=True)
    official_presence_at = fields.BigIntField(default=0)

    @property
    def effective_delivery(self):
        if self.delivery == "qq" and not self.official_present and self.legacy_group is not None:
            return "onebot"
        return self.delivery

    @property
    def storage_key(self):
        return f"g:{self.id}"

    class Meta:
        table = "qq_groups"
        unique_together = (("app_id", "group_openid"),)


def _now():
    return datetime.now(timezone.utc)


def _digest(code):
    return hashlib.sha256(code.encode()).hexdigest()


async def _issue(kind, target, legacy, details=None, now=None):
    now = now or _now()
    await BindingRequest.filter(expires__lte=now).delete()
    code = secrets.token_urlsafe(18)
    await BindingRequest.create(digest=_digest(code), kind=kind, target=target, legacy=legacy,
                                details=details or {}, expires=now + timedelta(minutes=10))
    return code


async def _request(code, kind, db):
    r = await BindingRequest.filter(digest=_digest(code), kind=kind, expires__gt=_now()).using_db(db).select_for_update().first()
    if not r:
        raise BindingError("核验码无效或已过期。")
    return r


async def _consume(r, db):
    await BindingRequest.filter(digest=r.digest, used=False).using_db(db).update(used=True)


async def _account(platform, key, db, *, owner=None, metadata=None):
    row = await UserAccount.filter(platform=platform, account_key=key).using_db(db).select_for_update().first()
    if row is not None:
        return row
    created_user = await User.create(using_db=db) if owner is None else None
    row, created = await UserAccount.get_or_create(platform=platform, account_key=key, using_db=db,
        defaults={"user_id": created_user.id if created_user else owner, "is_default": True,
                  "account_json": metadata or {}})
    if not created and created_user:
        await created_user.delete(using_db=db)
    return await UserAccount.filter(id=row.id).using_db(db).select_for_update().get()


async def account_identity(bot, event):
    from src.plugins.platform_adapter.identity import subjects_for_event
    from src.plugins.platform_adapter.context import get_platform
    from nonebot.adapters.onebot.v11 import MessageEvent

    subject = (await subjects_for_event(bot, event)).user
    if isinstance(event, (C2CMessageCreateEvent, GroupMessageCreateEvent)):
        platform, key = "qq_official", OfficialIdentity.from_event(bot, event).key
    elif isinstance(event, MessageEvent):
        platform, key = "qq", event.get_user_id()
    else:
        platform, key = get_platform(bot, event), event.get_user_id()
    subject, _ = await arcade_owner(subject, platform, key, bot.self_id)
    return PlatformIdentity("uuid", subject)


def _scoped_arcade_key(platform, app, external):
    raw = json.dumps([platform, app, external], ensure_ascii=False, separators=(",", ":"))
    return "bot_provider", _digest(raw)


async def arcade_owner(subject, platform, key, app):
    from sqlalchemy import select
    from tortoise.expressions import Q
    from src.platform_identity import ProviderAlias, active
    from src.plugins.platform_adapter import identity

    # The stores can share a SQLite file. Finish the public read before taking arcade locks.
    async with identity.get_session() as session:
        subject = await active(session, subject, "user", lock=False)
        aliases = (await session.execute(select(ProviderAlias.provider, ProviderAlias.scope, ProviderAlias.external)
            .filter_by(subject=subject, kind="user"))).all()
    keys = {}
    for provider, scope, external in aliases:
        if provider == "onebot":
            name, address = "qq", external
        elif provider == "qq":
            origin, _, *room = json.loads(scope)
            name, address = "qq_official", OfficialIdentity(origin, external, room[0] if room else None).key
        else:
            name, address = _scoped_arcade_key(provider, scope, external)
        keys.setdefault(name, []).append(address)

    native = (platform, key) if platform in {"qq", "qq_official"} else _scoped_arcade_key(platform, app, key)
    query = Q(platform="uuid", account_key=subject)
    for name, addresses in keys.items():
        query |= Q(platform=name, account_key__in=addresses)
    async with in_transaction() as db:
        rows = await UserAccount.filter(query).using_db(db).select_for_update().order_by("id")
        owners = {r.user_id for r in rows}
        if not owners and platform in {"discord", "telegram", "kaiheila"}:
            legacy = await UserAccount.filter(platform=platform, account_key=key).using_db(db).select_for_update().first()
            if legacy and not await UserAccount.filter(user_id=legacy.user_id, platform="uuid").using_db(db).exists():
                owners.add(legacy.user_id)
        canonical = await _account("uuid", subject, db, owner=min(owners) if owners else None)
        metadata = {"source": "native"} if platform == "qq_official" else {}
        alias = await _account(*native, db, owner=canonical.user_id, metadata=metadata)
        for owner in sorted((owners | {alias.user_id}) - {canonical.user_id}):
            await _merge_arcade_users(owner, canonical.user_id, db)
        return subject, canonical.user_id


@asynccontextmanager
async def arcade_actor_write(actor):
    """Serialize a moderation write with the transfer of this actor's requests."""
    async with in_transaction() as db:
        await User.filter(id=actor).using_db(db).select_for_update().get()
        if not await UserAccount.filter(user_id=actor).using_db(db).exists():
            raise BindingError("账号归属已更新，请刷新后重试。")
        yield


async def _merge_arcade_users(source, target, db):
    from arcade_helper.catalog.importer import content_key
    from arcade_helper.storage.tortoise.alias_models import AliasEvent, AliasEvidence, AliasReceipt, AliasRequest
    from arcade_helper.storage.tortoise.models import GameProfile

    owners = await User.filter(id__in=[source, target]).using_db(db).select_for_update().order_by("id")
    profiles = {owner.id: owner.profile_json or {} for owner in owners}
    for key in profiles[source].keys() & profiles[target].keys():
        if profiles[source][key] != profiles[target][key]:
            raise BindingError("个人资料有冲突，请联系运营核对。")
    aliases = await UserAccount.filter(user_id__in=[source, target]).using_db(db).values_list("platform", "account_key")
    scopes = set()
    for platform, key in aliases:
        if platform == "qq_official":
            identity = OfficialIdentity.parse(key)
            scope = (platform, identity.app, identity.group)
        elif platform == "qq":
            scope = (platform,)
        else:
            continue
        if scope in scopes:
            raise BindingError("同一会话已有其他官方身份或已核验其他旧 QQ。")
        scopes.add(scope)

    accounts = await ProviderAccount.filter(user_id__in=[source, target], provider="lxns").using_db(db).select_for_update()
    games = {row.account_id: row for row in await GameProfile.filter(
        account_id__in=[a.id for a in accounts]).using_db(db)}
    codes = {}
    game_owners = set()
    for account in accounts:
        game_owners.add(account.user_id)
        for game in ("maimai", "chunithm"):
            field = f"{game}_friend_code"
            values = [(account.account_json or {}).get(field), getattr(games.get(account.id), field, None)]
            if account.account_key.startswith(game + ":"):
                values.append(account.account_key.split(":", 1)[1])
            for code in filter(None, values):
                previous = codes.setdefault((game, str(code)), account.user_id)
                if previous != account.user_id:
                    raise BindingError("同一游戏好友码对应两个 LXNS 账号，请联系运营核对。")
    unresolved = await LxnsDefaultChoice.filter(owner_id__in=[source, target]).using_db(db).exists()
    if unresolved or len(game_owners) == 2:
        await LxnsDefaultChoice.get_or_create(owner_id=target, using_db=db)
        await LxnsDefaultChoice.filter(owner_id=source).using_db(db).delete()
        await ProviderAccount.filter(user_id__in=[source, target], provider="lxns").using_db(db).update(is_default=False)

    for row in await AliasReceipt.filter(actor_id=source).using_db(db).select_for_update():
        key = content_key([target, row.idempotency_key])
        existing = await AliasReceipt.filter(receipt_key=key).using_db(db).first()
        if existing is not None:
            if (existing.request_id, existing.payload_hash) != (row.request_id, row.payload_hash):
                raise BindingError("双方有相同操作标识对应不同别名申请，请联系运营核对。")
            await row.delete(using_db=db)
        else:
            await AliasRequest.filter(id=row.request_id, idempotency_hash=row.receipt_key).using_db(db).update(idempotency_hash=key)
            await AliasReceipt.filter(id=row.id).using_db(db).update(receipt_key=key, actor_id=target)
    for model in (AliasEvent, AliasRequest):
        await model.filter(actor_id=source).using_db(db).update(actor_id=target)
    await AliasEvidence.filter(submitter_id=source).using_db(db).update(submitter_id=target)
    await ProviderAccount.filter(user_id=source).using_db(db).update(user_id=target)
    await UserAccount.filter(user_id=source).using_db(db).update(user_id=target)
    if profiles[source]:
        await User.filter(id=target).using_db(db).update(profile_json={**profiles[source], **profiles[target]})
    # Retain the original User row for historical tournament entrants and their scores.


async def _attach_official(who, owner, db):
    alias = await _account("qq_official", who.key, db, owner=owner, metadata={"source": "native"})
    if alias.user_id != owner:
        await _merge_arcade_users(alias.user_id, owner, db)
    else:
        # Also check a newly attached alias against existing identities in this scope.
        keys = await UserAccount.filter(platform="qq_official", user_id=owner).exclude(id=alias.id).using_db(db).values_list("account_key", flat=True)
        if any((other.app, other.group) == (who.app, who.group) for other in map(OfficialIdentity.parse, keys)):
            raise BindingError("此账号在该会话已有另一个官方身份。")


async def record_number_binding(qq, who, db, *, source):
    # An equal OpenID in this app can already be used in private. A new claim must not displace its owner.
    if await UserBinding.filter(app_id=who.app, openid=who.member).exclude(qq=qq).using_db(db).exists():
        raise BindingError("此 OpenID 已核验其他旧 QQ，请联系运营核对。")
    try:
        row, _ = await UserBinding.get_or_create(app_id=who.app, room=who.group or "", openid=who.member,
                                                 defaults={"qq": qq, "source": source}, using_db=db)
    except IntegrityError:
        raise BindingError("该旧账号已关联此会话中的另一个官方身份。") from None
    if row.qq != qq:
        raise BindingError("该官方身份已关联其他账号。")


async def associate_verified_number(qq, who, db, *, source):
    """Apply established evidence inside the caller's binding transaction."""
    await record_number_binding(qq, who, db, source=source)
    official = await UserAccount.filter(platform="qq_official", account_key=who.key).using_db(db).select_for_update().first()
    linked_keys = []
    if official:
        await User.filter(id=official.user_id).using_db(db).select_for_update().get()
        if await UserAccount.filter(platform="qq", user_id=official.user_id).exclude(account_key=qq).using_db(db).exists():
            raise BindingError("此账号已核验其他旧 QQ，请联系运营核对。")
        linked_keys = await UserAccount.filter(
            platform="qq_official", user_id=official.user_id,
        ).exclude(id=official.id).using_db(db).values_list("account_key", flat=True)
    old = await _account("qq", qq, db, owner=official.user_id if official else None, metadata={"qq": qq})
    await _attach_official(who, old.user_id, db)
    for key in linked_keys:
        await record_number_binding(qq, OfficialIdentity.parse(key), db, source="official-link")


async def legacy_user(who):
    row = await UserBinding.get_or_none(app_id=who.app, room=who.group or "", openid=who.member)
    if row or who.group is not None:
        return row.qq if row else None
    # 同一 App 的同值群成员身份可用于私聊。历史上单独核验过的私聊身份优先。
    numbers = await UserBinding.filter(app_id=who.app, openid=who.member).exclude(room="").distinct().limit(2).values_list("qq", flat=True)
    if len(numbers) != 1 or await UserBinding.filter(app_id=who.app, room="", qq=numbers[0]).exists():
        return None
    return numbers[0]


async def linked_official_scopes(who):
    owner = await UserAccount.get_or_none(platform="qq_official", account_key=who.key)
    if owner is None:
        return []
    keys = await UserAccount.filter(platform="qq_official", user_id=owner.user_id).values_list("account_key", flat=True)
    identities = map(OfficialIdentity.parse, keys)
    return [other.group for other in identities if other.app == who.app and other != who]


async def issue_account(qq, who, *, now=None):
    return await _issue("account", who.key, number(qq), now=now)


async def confirm_account(code, who):
    async with in_transaction() as db:
        r = await _request(code, "account", db)
        if r.target != who.key:
            raise BindingError("请用原账号在原会话确认。")
        if r.used:
            return
        await associate_verified_number(r.legacy, who, db, source=r.details.get("source", "manual"))
        await _consume(r, db)


async def recovery_request(who, qq):
    return await _issue("recover", who.key, number(qq))


async def issue_link(private, member):
    if private.group is not None or member.group is None or private.app != member.app:
        raise BindingError("请在同一应用的官方私聊提交群内的个人绑定标识。")
    async with in_transaction() as db:
        source = await _account("qq_official", private.key, db, metadata={"source": "native"})
        return await _issue("official-link", member.key, str(source.user_id), {"source": private.key})


async def confirm_link(code, member):
    async with in_transaction() as db:
        r = await _request(code, "official-link", db)
        if member.key != r.target or member.group is None:
            raise BindingError("请由指定群内的本人确认。")
        if r.used:
            return
        source = await UserAccount.filter(platform="qq_official", account_key=r.details["source"],
                                          user_id=int(r.legacy)).using_db(db).select_for_update().first()
        if source is None:
            raise BindingError("发起账号的归属已改变，请重新申请。")
        private = OfficialIdentity.parse(source.account_key)
        target = await UserAccount.filter(platform="qq_official", account_key=member.key).using_db(db).select_for_update().first()
        if target and target.user_id != source.user_id and await UserAccount.filter(user_id=target.user_id, platform="qq").using_db(db).exists():
            await _attach_official(private, target.user_id, db)
        else:
            await _attach_official(member, source.user_id, db)
        for verified, linked in ((private, member), (member, private)):
            if qq := await legacy_user(verified):
                await associate_verified_number(qq, linked, db, source="official-link")
                break
        await _consume(r, db)


async def link_verified_official(
    target: OfficialIdentity,
    *,
    existing_who: OfficialIdentity | None = None,
    qq: str | None = None,
    source: str = "web-btn",
) -> str | None:
    """Attach a newly proven OfficialIdentity to an existing verified QQ or official identity."""
    async with in_transaction() as db:
        resolved_qq = number(qq) if qq else None
        if resolved_qq is not None:
            await associate_verified_number(resolved_qq, target, db, source=source)
            return resolved_qq
        if existing_who is None:
            raise BindingError("缺少已核验的源身份。")
        source_acc = await _account("qq_official", existing_who.key, db, metadata={"source": "native"})
        target_acc = await UserAccount.filter(
            platform="qq_official", account_key=target.key
        ).using_db(db).select_for_update().first()
        if (
            target_acc
            and target_acc.user_id != source_acc.user_id
            and await UserAccount.filter(user_id=target_acc.user_id, platform="qq").using_db(db).exists()
        ):
            await _attach_official(existing_who, target_acc.user_id, db)
        else:
            await _attach_official(target, source_acc.user_id, db)
        for verified, linked in ((existing_who, target), (target, existing_who)):
            if found_qq := await legacy_user(verified):
                await associate_verified_number(found_qq, linked, db, source=source)
                return found_qq
        return None


async def issue_recovery(code, app, verified_qq):
    async with in_transaction() as db:
        r = await _request(code, "recover", db)
        who = OfficialIdentity.parse(r.target)
        if r.used or who.app != app or number(verified_qq) != r.legacy:
            raise BindingError("申请、应用或人工核验的旧 QQ 不匹配。")
        result = await _issue("account", who.key, r.legacy, {"source": "recovery"})
        await _consume(r, db)
        return result


async def group_by_number(group):
    return await GroupBinding.get_or_none(legacy_group=str(group))


async def group_for(who):
    if who.group is not None:
        return await GroupBinding.get_or_none(app_id=who.app, group_openid=who.group)


async def record_group_presence(app, room, *, present: bool, observed_at: int) -> None:
    """Record an explicit membership event for a known app and room."""
    if present:
        await GroupBinding.get_or_create(
            app_id=app,
            group_openid=room,
            defaults={
                "delivery": "qq",
                "official_present": True,
                "official_presence_at": observed_at,
            },
        )
    await GroupBinding.filter(app_id=app, group_openid=room).filter(
        Q(official_presence_at__lt=observed_at)
        | Q(official_presence_at=observed_at, official_present=not present),
    ).update(official_present=present, official_presence_at=observed_at)


async def native_group(who):
    if who.group is None:
        raise BindingError("请在目标群内操作。")
    row, _ = await GroupBinding.get_or_create(app_id=who.app, group_openid=who.group, defaults={"delivery": "qq"})
    return row


async def member_for_qq(qq, group):
    row = await UserBinding.get_or_none(app_id=group.app_id, room=group.group_openid, qq=qq)
    return row.openid if row else None


async def start_group(group, admin, bot, app, room):
    return await _issue("group", _key(app, "room", room), number(group), {"admin": admin, "bot": bot})


async def prepare_group(code, admin, legacy_member, official_uin):
    async with in_transaction() as db:
        r = await _request(code, "group", db)
        if r.used or r.target != admin.room or not legacy_member or legacy_member == admin.member:
            raise BindingError("群核验请求与当前会话或提及不符。")
        proof = await _issue("group-proof", r.target, r.legacy,
            {**r.details, "member": legacy_member, "official": official_uin, "reviewer": admin.key})
        await _consume(r, db)
        return proof


async def _store_group_link(db, app, group, number, bot, member):
    try:
        await GroupBinding.get_or_create(app_id=app, group_openid=group, using_db=db,
            defaults={"legacy_group": number, "legacy_bot": bot, "legacy_member": member, "delivery": "qq"})
        row = await GroupBinding.filter(app_id=app, group_openid=group).using_db(db).select_for_update().get()
        if row.legacy_group is None:
            row.legacy_group = number
            await row.save(using_db=db, update_fields=["legacy_group"])
    except IntegrityError:
        raise BindingError("旧群已有其他关联。") from None
    if row.legacy_group != number:
        raise BindingError("该官方群已关联另一个旧群。")
    if bot and row.legacy_bot and (row.legacy_bot, row.legacy_member) != (bot, member):
        raise BindingError("旧群已有其他 Bot 关联。")
    if bot and not row.legacy_bot:
        row.legacy_bot, row.legacy_member = bot, member
        await row.save(using_db=db, update_fields=["legacy_bot", "legacy_member"])
    return row


async def _link_group(r, db):
    app, _, group = parse_key(r.target)
    await _store_group_link(db, app, group, r.legacy, r.details["bot"], r.details["member"])
    await _consume(r, db)


async def _check_observed_aliases(session, group, qq, who):
    from sqlalchemy import select, tuple_
    from src.platform_identity import IdentityConflict, ProviderAlias, ProviderKey

    keys = (ProviderKey.onebot("group", group), ProviderKey.official(who, "group"),
            ProviderKey.onebot("user", qq), ProviderKey.official(who, "user"))
    addresses = [(key.kind, key.provider, key.scope, key.external) for key in keys]
    columns = (ProviderAlias.kind, ProviderAlias.provider, ProviderAlias.scope, ProviderAlias.external)
    owners = select(ProviderAlias.subject).where(tuple_(*columns).in_(addresses))
    aliases = await session.execute(select(*columns).where(ProviderAlias.subject.in_(owners)))
    # An imported UUID may already own a different address even without a QQ migration row.
    by_scope = {(kind, provider, scope): external for kind, provider, scope, external in addresses}
    for kind, provider, scope, external in aliases:
        if by_scope.setdefault((kind, provider, scope), external) != external:
            raise IdentityConflict("现有 UUID 在同一 provider 作用域已有其他身份")


async def link_observed_post(group, old_bot, qq, who, *, addressed, target=None):
    """Persist the proven room, speaker and any single selected member."""
    from src.plugins.platform_adapter.identity import get_session, verified_group, verified_user

    pairs = [(qq, who, "paired-at" if addressed else "paired-message")]
    if target is not None:
        target_qq, target_openid = target
        pairs.append((target_qq, OfficialIdentity(who.app, target_openid, who.group), "paired-target"))

    async with get_session() as session:
        for number, identity, _ in pairs:
            await _check_observed_aliases(session, group, number, identity)

    async with in_transaction() as db:
        # The human post identifies the room and members, not the old bot's own OpenID.
        row = await _store_group_link(db, who.app, who.group, group, "", "")
        if (target is None and row.effective_delivery != "qq") or (row.legacy_bot and row.legacy_bot != old_bot):
            raise BindingError("该群的投递端或旧 Bot 已变更。")
        for number, identity, source in pairs:
            existing = await UserBinding.filter(
                app_id=identity.app, room=identity.group, qq=number, openid=identity.member,
            ).using_db(db).exists()
            if not existing:
                await associate_verified_number(number, identity, db, source=source)

    # The ORM connections may share a SQLite file. Release its writer before taking UUID locks.
    async with get_session() as session, session.begin():
        await verified_group(session, number=group)
        for _, identity, _ in pairs:
            await verified_user(session, who=identity)


async def observe_group(code, group, sender, receiver=None):
    async with in_transaction() as db:
        r = await _request(code, "group-proof", db)
        if (r.used or r.legacy != group or r.details["official"] != sender
                or (receiver is not None and r.details["bot"] != receiver)):
            return False
        await _link_group(r, db)
        return True


async def begin_mention(who, qq):
    route = await group_for(who)
    if route is None or not route.legacy_member or not route.legacy_bot:
        raise BindingError("请先核验旧群和旧 Bot，或使用手动绑定。")
    return route, await _issue("mention", who.key, number(qq))


async def accept_mention(code, sender, targets, *, enrolled=None, all_groups=False):
    async with in_transaction() as db:
        r = await _request(code, "mention", db)
        target = OfficialIdentity.parse(r.target)
        if r.used or sender.app != target.app or sender.group != target.group or targets != [target.member]:
            return None
        route = await group_for(sender)
        if not route or sender.member != route.legacy_member:
            return None
        source = r.details.get("source")
        automatic = source in {"first-command", "first-message"}
        if automatic and (route.effective_delivery != "qq" or route.legacy_bot != r.details["bot"]
                          or route.legacy_group != r.details["group"] or (not all_groups and r.legacy not in (enrolled or {}).get(route.legacy_group, ()))):
            return None
        await associate_verified_number(r.legacy, target, db, source=source if automatic else "mention")
        await _consume(r, db)
        return target, automatic


async def confirm_mention(code, sender, targets):
    return bool(await accept_mention(code, sender, targets))


async def offline_group_request(admin, old_group):
    return await _issue("offline-group", admin.room, number(old_group), {"admin": admin.key, "bot": "", "member": ""})


async def approve_offline_group(code, app, group):
    async with in_transaction() as db:
        r = await _request(code, "offline-group", db)
        if parse_key(r.target)[0] != app or r.legacy != number(group):
            raise BindingError("旧群号或应用不匹配。")
        await _link_group(r, db)


@dataclass(frozen=True)
class LegacyKeys:
    qq: str | None
    group: str | None
    delivery: str | None


def store_ready():
    return bool(Tortoise._inited and "GroupBinding" in Tortoise.apps.get("models", {}))


async def group_for_event(bot, event) -> GroupBinding | None:
    """Share the observed group binding within one delivery, including an absent row."""
    if not store_ready():
        return None

    pending = vars(event).get("_dreamrain_group_lookup")
    if pending is None or pending[0] is not bot or pending[1] != id(event):
        if isinstance(event, (GroupMessageCreateEvent, InteractionCreateEvent)):
            request = group_for(OfficialIdentity.from_event(bot, event))
        else:
            group = getattr(event, "group_id", None)
            if group is None:
                return None
            request = group_by_number(group)
        pending = (bot, id(event), asyncio.create_task(request))
        object.__setattr__(event, "_dreamrain_group_lookup", pending)
    try:
        return await asyncio.shield(pending[2])
    except Exception:
        if vars(event).get("_dreamrain_group_lookup") is pending:
            vars(event).pop("_dreamrain_group_lookup")
        raise


async def _read_keys(bot, event):
    from nonebot.adapters.onebot.v11 import GroupMessageEvent
    if isinstance(event, (GroupMessageCreateEvent, C2CMessageCreateEvent, InteractionCreateEvent)):
        who = OfficialIdentity.from_event(bot, event)
        with timed_stage("binding_group", event=event):
            route = await group_for_event(bot, event) if who.group else None
        with timed_stage("binding_member", event=event):
            qq = await legacy_user(who)
        return LegacyKeys(qq, route.legacy_group if route else None, route.effective_delivery if route else None)
    gid = str(event.group_id) if isinstance(event, GroupMessageEvent) else None
    with timed_stage("binding_group", event=event):
        route = await group_for_event(bot, event) if gid else None
    return LegacyKeys(event.get_user_id(), gid, route.effective_delivery if route else None)


async def resolve_event(bot, event):
    """Concurrent matcher permissions share one lookup for this bot and event."""
    pending = vars(event).get("_dreamrain_identity_lookup")
    if pending is None or pending[0] is not bot or pending[1] != id(event):
        pending = (bot, id(event), asyncio.create_task(_read_keys(bot, event)))
        object.__setattr__(event, "_dreamrain_identity_lookup", pending)
    keys = await asyncio.shield(pending[2])
    if vars(event).get("_dreamrain_identity_lookup") is pending:
        object.__setattr__(event, "_dreamrain_legacy_keys", keys)
    return keys


def clear_event_keys(event):
    """Discard the pre-binding reads so matchers see the committed association."""
    state = vars(event)
    state.pop("_dreamrain_group_lookup", None)
    state.pop("_dreamrain_binding_only", None)
    state.pop("_dreamrain_identity_lookup", None)
    state.pop("_dreamrain_legacy_keys", None)


def business_user(event):
    if isinstance(event, (GroupMessageCreateEvent, C2CMessageCreateEvent)):
        keys = getattr(event, "_dreamrain_legacy_keys", None)
        if not keys or not keys.qq:
            raise BindingError("请先使用 /openid 关联旧 QQ。")
        return keys.qq
    return event.get_user_id()


def business_group(event):
    if isinstance(event, GroupMessageCreateEvent):
        keys = getattr(event, "_dreamrain_legacy_keys", None)
        if not keys or not keys.group:
            raise BindingError("当前群尚未关联旧群。")
        return keys.group
    group = getattr(event, "group_id", None)
    return None if group is None else str(group)


def official_superuser(bot, event):
    if isinstance(event, C2CMessageCreateEvent):
        uid = event.author.user_openid
    elif isinstance(event, GroupMessageCreateEvent):
        uid = event.author.member_openid
    elif isinstance(event, InteractionCreateEvent) and event.chat_type in (1, 2):
        uid = event.get_user_id()
    else:
        return False
    return f"qq:{bot.self_id}:{uid}" in bot.config.superusers
