"""Resolve verified provider identities for UUID-based plugin entry points."""

import asyncio
from contextlib import nullcontext
from dataclasses import dataclass

from nonebot.adapters.onebot.v11 import GroupMessageEvent, MessageEvent, NoticeEvent, RequestEvent
from nonebot.exception import ActionFailed, NetworkError
from pydantic import ValidationError
from sqlalchemy import select, tuple_
from nonebot.adapters.qq import C2CMessageCreateEvent, GroupMessageCreateEvent

from src import qq_identity as proof
from src.platform_identity import IdentityConflict, ProviderAlias, ProviderKey, Subject, merge_verified, resolve
from src.request_timing import timed_stage
from nonebot_plugin_orm import get_session
from .context import get_platform, raw_group_id


@dataclass(frozen=True)
class EventSubjects:
    user: str
    group: str | None


async def provider_address(session, subject, kind, provider, scope):
    from src.platform_identity import active
    owner = await active(session, subject, kind, lock=False)
    return await session.scalar(select(ProviderAlias.external).filter_by(
        subject=owner, kind=kind, provider=provider, scope=scope))


async def verified_user(session, *, who=None, number=None):
    keys = set()
    if who is not None:
        keys.add(who)
        if proof.store_ready():
            from arcade_helper.storage.tortoise.models import UserAccount

            number = await proof.legacy_user(who)
            account = await UserAccount.get_or_none(platform="qq_official", account_key=who.key)
            if account is not None:
                confirmed = await UserAccount.filter(
                    user_id=account.user_id, platform="qq_official"
                ).values_list("account_key", flat=True)
                keys.update(proof.OfficialIdentity.parse(value) for value in confirmed)
    if number and proof.store_ready():
        for app, room, openid in await proof.UserBinding.filter(qq=number).values_list(
            "app_id", "room", "openid"
        ):
            keys.add(proof.OfficialIdentity(app, openid, room or None))
    legacy = ProviderKey.onebot("user", number) if number else None
    if not keys:
        return await resolve(session, legacy)
    ordered = sorted(keys, key=lambda w: (w.group is not None, w.app, w.group or "", w.member))
    target = ProviderKey.official(ordered[0], "user")
    if len(ordered) > 1 or legacy is not None:
        for item in ordered[1:]:
            await merge_verified(session, ProviderKey.official(item, "user"), target)
        if legacy:
            return await merge_verified(session, legacy, target)
    return await resolve(session, target)


async def _group_subject(session, route, *, who=None, number=None):
    if route and route.legacy_group:
        number = route.legacy_group
        who = proof.OfficialIdentity(route.app_id, "", route.group_openid)
    if number is not None:
        legacy = ProviderKey.onebot("group", number)
        if who is None:
            return await resolve(session, legacy)
        return await merge_verified(session, legacy, ProviderKey.official(who, "group"))
    return await resolve(session, ProviderKey.official(who, "group"))


async def verified_group(session, *, who=None, number=None):
    route = None
    if proof.store_ready():
        route = await proof.group_for(who) if who else await proof.group_by_number(number)
    return await _group_subject(session, route, who=who, number=number)


async def subjects_for_event(bot, event):
    async with get_session() as session, session.begin():
        if isinstance(event, (C2CMessageCreateEvent, GroupMessageCreateEvent)):
            who = proof.OfficialIdentity.from_event(bot, event)
            # A group merge can lock its roster. Acquire room identities before member identities.
            group = None
            if who.group:
                route = await proof.group_for_event(bot, event)
                group = await _group_subject(session, route, who=who)
            user = await verified_user(session, who=who)
        elif isinstance(event, (MessageEvent, NoticeEvent, RequestEvent)):
            sender = getattr(event, "user_id", None)
            if sender is None:
                raise IdentityConflict("事件缺少用户身份")
            number = getattr(event, "group_id", None)
            group = None
            if number:
                route = await proof.group_for_event(bot, event)
                group = await _group_subject(session, route, number=str(number))
            user = await verified_user(session, number=str(sender))
        else:
            provider = get_platform(bot, event)
            external = event.get_user_id()
            if not external or provider == "unknown":
                raise IdentityConflict("事件缺少 provider 身份")
            scope = str(bot.self_id)
            room = raw_group_id(event)
            group = (
                await resolve(session, ProviderKey("group", provider, scope, str(room)))
                if room is not None
                else None
            )
            user = await resolve(session, ProviderKey("user", provider, scope, str(external)))
    return EventSubjects(user, group)


async def _bound_group_subjects(who, legacy):
    keys = (
        ProviderKey.onebot("group", legacy.group), ProviderKey.official(who, "group"),
        ProviderKey.onebot("user", legacy.qq), ProviderKey.official(who, "user"),
    )
    addresses = [(key.kind, key.provider, key.scope, key.external) for key in keys]
    columns = (ProviderAlias.kind, ProviderAlias.provider, ProviderAlias.scope, ProviderAlias.external)
    query = (select(ProviderAlias.kind, ProviderAlias.provider, ProviderAlias.subject)
             .join(Subject, Subject.id == ProviderAlias.subject)
             .where(tuple_(*columns).in_(addresses), Subject.kind == ProviderAlias.kind, Subject.redirect.is_(None)))
    async with get_session() as session:
        subjects = {(kind, provider): uid for kind, provider, uid in await session.execute(query)}
    if len(subjects) == len(keys):
        group, user = subjects["group", "qq"], subjects["user", "qq"]
        if group == subjects["group", "onebot"] and user == subjects["user", "onebot"]:
            return EventSubjects(user, group)
    return None


async def _load_dispatch_subjects(bot, event, repair_lock):
    if isinstance(event, GroupMessageCreateEvent) and proof.store_ready():
        legacy = await proof.resolve_event(bot, event)
        if legacy.qq and legacy.group:
            with timed_stage("uuid_reuse", event=event):
                subjects = await _bound_group_subjects(proof.OfficialIdentity.from_event(bot, event), legacy)
            if subjects is not None:
                return subjects
    with timed_stage("uuid_resolve", event=event):
        async with (repair_lock if repair_lock is not None else nullcontext()):
            return await subjects_for_event(bot, event)


async def dispatch_subjects(bot, event, *, repair_lock: asyncio.Lock | None = None) -> EventSubjects:
    """Share one committed resolution and serialize repairs with any pending proof."""
    lookup = getattr(event, "_dreamrain_dispatch_subjects", None)
    # Event copies may retain private attributes. A new delivery gets a fresh transaction.
    if lookup is None or lookup[0] is not bot or lookup[1] != id(event):
        task = asyncio.create_task(_load_dispatch_subjects(bot, event, repair_lock))
        lookup = (bot, id(event), task)
        object.__setattr__(event, "_dreamrain_dispatch_subjects", lookup)
    try:
        return await asyncio.shield(lookup[2])
    except Exception:
        if getattr(event, "_dreamrain_dispatch_subjects", None) is lookup:
            object.__delattr__(event, "_dreamrain_dispatch_subjects")
        raise


def clear_dispatch_subjects(event) -> None:
    vars(event).pop("_dreamrain_dispatch_subjects", None)


async def apply_verified_group(number):
    async with get_session() as session, session.begin():
        return await verified_group(session, number=number)


async def official_group_member_names(bot, event, users, *, fallbacks=None):
    """Resolve names within the event's group or the group verified by the Web session."""
    names = {user: (fallbacks or {}).get(user, "群成员") for user in users}
    if not names:
        return names
    if isinstance(event, str):
        group_openid, sender, sender_name = event, None, None
    else:
        group_openid, sender = event.group_openid, event.author.member_openid
        sender_name = getattr(event.author, "member_nickname", None) or event.author.username
    scope = ProviderKey.official_user_scope(bot.self_id, group_openid)
    async with get_session() as session:
        members = (await session.execute(select(ProviderAlias.subject, ProviderAlias.external).where(
            ProviderAlias.subject.in_(names), ProviderAlias.kind == "user", ProviderAlias.provider == "qq",
            ProviderAlias.scope == scope))).all()
    for user, openid in members:
        if openid == sender and sender_name:
            names[user] = sender_name
            continue
        try:
            profile = await bot.get_group_member(group_openid=group_openid, member_openid=openid)
        except (ActionFailed, NetworkError, ValidationError):
            continue
        if profile.member_openid == openid and not profile.bot and profile.username:
            names[user] = profile.username
    return names


def group_member_mention(bot, event):
    """Read one target from native group mentions, excluding the bot being invoked."""
    if isinstance(event, GroupMessageCreateEvent):
        mentions = [m for m in event.mentions or () if not (m.scope == "single" and m.is_you)]
        known = {v for m in event.mentions or () if m.scope == "single" for v in (m.id, m.member_openid)}
        known.add(bot.self_info.id)
        for segment in event.get_message():
            if segment.type == "mention_everyone":
                raise IdentityConflict("每次只能选择一名群成员，不能@全体。")
            if segment.type == "mention_user" and segment.data["user_id"] not in known:
                raise IdentityConflict("无法核验被提及的群成员，请使用 QQ 的 @ 选择器。")
        if not mentions:
            return None
        if len(mentions) != 1 or mentions[0].scope != "single" or mentions[0].bot:
            raise IdentityConflict("每次只能选择一名群成员，不能@全体。")
        if not mentions[0].member_openid:
            raise IdentityConflict("无法核验被提及的群成员。")
        return mentions[0].member_openid

    if not isinstance(event, GroupMessageEvent):
        raise IdentityConflict("请在公会群内登记。")
    targets = [str(seg.data["qq"]) for seg in event.message["at"] if str(seg.data["qq"]) != bot.self_id]
    if not targets:
        return None
    if len(targets) != 1 or targets[0] == "all":
        raise IdentityConflict("每次只能选择一名群成员，不能@全体。")
    member = targets[0]
    if not member.isascii() or not member.isdecimal() or member.startswith("0"):
        raise IdentityConflict("无法核验被提及的群成员。")
    return member


async def official_member_mentions(bot, event, *, admin_required=False):
    """Resolve the single native mention used for registration and carry queries."""
    member = group_member_mention(bot, event)
    if member is None:
        return []
    # Tencent supplies this human member and their group-scoped OpenID in the event itself.
    if admin_required and member != event.author.member_openid and event.author.member_role not in {"admin", "owner"}:
        raise IdentityConflict("代他人操作会战成员登记需要群管理员权限。")
    who = proof.OfficialIdentity(bot.self_id, member, event.group_openid)
    async with get_session() as session, session.begin():
        return [await verified_user(session, who=who)]


async def registration_target(bot, event, sender, *, admin_required):
    if isinstance(event, GroupMessageCreateEvent):
        targets = await official_member_mentions(bot, event, admin_required=admin_required)
        return targets[0] if targets else sender
    member = group_member_mention(bot, event)
    if member is None:
        return sender
    if member == str(event.user_id):
        return sender
    if admin_required and event.sender.role not in {"owner", "admin"}:
        raise IdentityConflict("代他人操作需要群管理员权限。")
    try:
        profile = await bot.get_group_member_info(group_id=event.group_id, user_id=int(member), no_cache=True)
    except (ActionFailed, NetworkError) as exc:
        raise IdentityConflict("无法核验被提及的群成员，请稍后重试。") from exc
    if not isinstance(profile, dict) or str(profile.get("user_id")) != member or str(profile.get("group_id", event.group_id)) != str(event.group_id):
        raise IdentityConflict("无法核验被提及的群成员。")
    async with get_session() as session, session.begin():
        return await verified_user(session, number=member)
