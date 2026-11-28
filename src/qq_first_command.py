"""Match independently delivered QQ group posts before command routing."""
import asyncio
import hashlib
import re
import secrets
import time
from dataclasses import dataclass
from datetime import datetime
from weakref import WeakKeyDictionary, WeakValueDictionary

from cachetools import TTLCache
from nonebot import get_plugin_config, logger
from nonebot.adapters.onebot.v11 import GroupMessageEvent
from nonebot.adapters.qq import GroupAtMessageCreateEvent, GroupMessageCreateEvent, Message as QQMessage
from nonebot.exception import ActionFailed, ApiNotAvailable, NetworkError
from pydantic import Field, ValidationError

from src import qq_identity as links
from src.command_syntax import command_start, may_reply_before_link, registered_command
from src.onebot_routing import PinConfig, official_member_present
from src.request_timing import timed_stage


MEMBER_PROOF = "DR-OPENID-MEMBER "  # The explicitly requested /openid auto flow.
MAX_EVENT_AGE = 10
COLLISION_WINDOW = 4


class FirstCommandConfig(PinConfig):
    openid_first_command_users: dict[str, set[str]] = Field(default_factory=dict)
    openid_auto_bind_groups: set[str] = Field(default_factory=set)
    openid_auto_bind_all: bool = False


_member_queries: set[str] = set()
_configs = WeakKeyDictionary()
_salt = secrets.token_bytes(32)
_posts = TTLCache(maxsize=2048, ttl=MAX_EVENT_AGE * 2 + COLLISION_WINDOW)
_names = TTLCache(maxsize=4096, ttl=300)
_name_locks = WeakValueDictionary()
_member_locks = WeakValueDictionary()
_pending: dict[tuple, asyncio.Task] = {}
_linked = TTLCache(maxsize=4096, ttl=300)
_generation = 0
_resume_at = 0.0


def register_member_query(command: str):
    """Allow this command to pair its selected member on both gateways."""
    _member_queries.add(command)


def first_command_config(bot):
    if bot not in _configs:
        _configs[bot] = get_plugin_config(FirstCommandConfig)
    return _configs[bot]


def _clear_posts():
    for post in _posts.values():
        if post.matched is not None and not post.matched.done():
            post.matched.set_result(None)
    _posts.clear()


def clear_first_commands():
    global _resume_at, _generation
    _generation += 1
    for task in _pending.values():
        task.cancel()
    _pending.clear()
    _clear_posts()
    _configs.clear()
    _names.clear()
    _linked.clear()
    _name_locks.clear()
    _resume_at = 0.0


def _fingerprint(text):
    return hashlib.blake2s(text.encode(), key=_salt, digest_size=16).digest() if text else None


@dataclass(eq=False)
class GroupPost:
    official: bool
    bot: str
    room: str
    author: str
    peer_room: str | None
    peer_bot: str | None
    group_name: str | None
    addressed_to: str | None
    sent: float
    content: bytes
    nickname: bytes | None
    card: bytes | None
    eligible: bool
    target: str | None = None
    matched: asyncio.Future[asyncio.Task | None] | None = None
    ready: asyncio.Task[bool] | None = None

    @property
    def sender(self):
        return self.bot, self.room, self.author

    def matches(self, other):
        if self.official == other.official or self.addressed_to != other.addressed_to:
            return False
        if (self.target is None) != (other.target is None):
            return False
        if self.peer_room and self.peer_room != other.room or other.peer_room and other.peer_room != self.room:
            return False
        if self.peer_bot and self.peer_bot != other.bot or other.peer_bot and other.peer_bot != self.bot:
            return False
        if not (self.peer_room or other.peer_room) and self.group_name != other.group_name:
            return False
        return (self.content == other.content and abs(self.sent - other.sent) <= 2
                and ((self.nickname is not None and self.nickname == other.nickname)
                     or (self.card is not None and self.card == other.card)))


def _text_after_prefix(message, mention_type, id_field, allowed):
    parts = list(message)
    while parts and parts[0].is_text() and not parts[0].data["text"].strip():
        parts.pop(0)
    target = None
    if parts and parts[0].type == mention_type:
        target = str(parts.pop(0).data[id_field])
        if target not in allowed:
            return None
    if not parts or any(not part.is_text() for part in parts):
        return None
    return "".join(part.data["text"] for part in parts).strip(), target


def _official_body(bot, event):
    mentions = event.mentions or ()
    if event.author.bot or event.attachments or event.message_type not in (None, 0):
        return None
    if mentions and (len(mentions) != 1 or mentions[0].scope != "single" or not mentions[0].is_you):
        return None
    dedicated = isinstance(event, GroupAtMessageCreateEvent)
    addressed = bool(mentions) or dedicated
    own_ids = {bot.self_info.id}
    if mentions:
        own_ids.update((mentions[0].id, mentions[0].member_openid))
    # Command dispatch may already have stripped the native mention from get_message().
    content = (event.content or "").lstrip()
    prefix = re.match(r"<@!?([\w-]+)>", content)
    if prefix:
        target = prefix[1]
        # In dedicated @ events Tencent may omit mentions and use the bot's room-scoped ID.
        if target == "all" or (target not in own_ids and not (dedicated and not mentions)):
            return None
        parts = QQMessage(content[prefix.end():])
        if any(not part.is_text() for part in parts):
            return None
        return parts.extract_plain_text().strip(), True
    body = _text_after_prefix(QQMessage(content), "mention_user", "user_id", own_ids)
    if body is None:
        return None
    text, target = body
    return text, addressed or target is not None


def _member_query_body(bot, event, official, pins):
    if not _member_queries:
        return None
    if official:
        if event.author.bot or event.attachments or event.message_type not in (None, 0):
            return None
        mentions = event.mentions or ()
        own = [m for m in mentions if m.scope == "single" and m.is_you]
        members = [m for m in mentions if m.scope != "single" or not m.is_you]
        if len(members) != 1 or members[0].scope != "single" or members[0].bot:
            return None
        member = members[0]
        parts = list(QQMessage.from_qq_message(event))
        tag, field = "mention_user", "user_id"
        bot_ids = {bot.self_info.id, *(value for m in own for value in (m.id, m.member_openid))}
        at = str(pins[bot.self_id]) if own or isinstance(event, GroupAtMessageCreateEvent) else None
    else:
        parts = list(event.original_message)
        tag, field = "at", "qq"
        bot_ids = pins.values()
        at = None

    while parts and parts[0].is_text() and not parts[0].data["text"].strip():
        parts.pop(0)
    if parts and parts[0].type == tag and (invoked := str(parts[0].data[field])) in bot_ids:
        parts.pop(0)
        at = str(pins[bot.self_id]) if official else invoked

    indices = [i for i, part in enumerate(parts) if not part.is_text()]
    if len(indices) != 1 or parts[indices[0]].type != tag:
        return None
    i = indices[0]
    target = str(parts[i].data[field])
    before = "".join(part.data["text"] for part in parts[:i]).strip()
    after = "".join(part.data["text"] for part in parts[i + 1:]).strip()
    start = command_start(before, bot.config.command_start)
    if start is None:
        return None
    command, separator, index = before[len(start):].partition("#")
    selector = "#" + index.strip() if separator else after
    if command.rstrip() not in _member_queries or (separator and after):
        return None
    if selector and not re.fullmatch(r"#[0-9]+", selector):
        return None
    if official:
        if target not in {member.id, member.member_openid} or not member.member_openid:
            return None
        target = member.member_openid
    else:
        if target in bot_ids or target == bot.self_id:
            return None
        try:
            target = links.number(target)
        except links.BindingError:
            return None

    # The gateways use different mention IDs. Retain the surrounding text and
    # mention position, and compare the identities only after pairing the events.
    return before + "\0" + after, at, target


async def _group_name(bot, room, official, supplied):
    key = official, bot.self_id, room
    if isinstance(supplied, str) and supplied.strip():
        _names[key] = supplied
        return supplied
    if key in _names:
        return _names[key]
    async with _name_locks.setdefault(key, asyncio.Lock()):
        if key not in _names:
            try:
                if official:
                    info = await bot.get_group_info(group_id=room)
                    name = info.group_name if info.group_openid == room else None
                else:
                    info = await bot.get_group_info(group_id=int(room))
                    name = info.get("group_name") if str(info.get("group_id")) == room else None
            except (ActionFailed, ApiNotAvailable, NetworkError, ValidationError) as exc:
                logger.debug("静默绑定暂时取不到群资料 ({})", type(exc).__name__)
                return None
            if not isinstance(name, str) or not name.strip():
                return None
            _names[key] = name
        return _names[key]


async def _settle(key, old):
    from src.platform_identity import IdentityConflict

    try:
        # Allow simultaneous speakers on either gateway to join the same window.
        await asyncio.sleep(COLLISION_WINDOW)
        if _posts.get(key) is not old:
            return
        peers = [p for p in _posts.values() if old.matches(p)]
        target = None
        if old.target is not None:
            if len(peers) != 1 or sum(p.matches(peers[0]) for p in _posts.values()) != 1:
                return
            target = old.target, peers[0].target
        else:
            if len({p.sender for p in peers}) != 1:
                return
            if {p.sender for p in _posts.values() if any(p.matches(peer) for peer in peers)} != {old.sender}:
                return
        peer = peers[0]
        pair = old.room, old.author, peer.sender
        async with _member_locks.setdefault(peer.sender, asyncio.Lock()):
            if target is not None or pair not in _linked:
                who = links.OfficialIdentity(peer.bot, peer.author, peer.room)
                await links.link_observed_post(old.room, old.bot, old.author, who,
                                               addressed=old.addressed_to is not None, target=target)
                _linked[pair] = True
    except (links.BindingError, IdentityConflict) as exc:
        logger.info("静默绑定遇到已有归属冲突 ({})", type(exc).__name__)
        return False
    except Exception:
        logger.exception("静默绑定未完成")
        return False
    finally:
        if _pending.get(key) is asyncio.current_task():
            del _pending[key]


def _remember(key, post):
    global _resume_at
    if key in _posts:
        return _posts[key]
    if len(_posts) == _posts.maxsize:
        # An evicted collision must not turn an ambiguous observation into a unique one.
        _clear_posts()
        _resume_at = time.monotonic() + MAX_EVENT_AGE
        return
    _posts[key] = post
    for other_key, other in _posts.items():
        if not post.matches(other):
            continue
        old_key, old = (other_key, other) if post.official else (key, post)
        peer = post if post.official else other
        if not old.eligible:
            continue
        task = None
        if old.target is not None or (old.room, old.author, peer.sender) not in _linked:
            task = _pending.get(old_key)
            if task is None:
                task = _pending[old_key] = asyncio.create_task(_settle(old_key, old))
        for candidate in (old, peer):
            if candidate.matched is not None and not candidate.matched.done():
                candidate.matched.set_result(task)
    return post


async def _wait_for_link(post, bot, event):
    from src.plugins.platform_adapter.identity import clear_dispatch_subjects, dispatch_subjects

    matched = post.matched
    if post.target is not None and post.peer_room:
        if post.official:
            who = links.OfficialIdentity(post.bot, post.target, post.room)
            bound = await links.legacy_user(who)
        else:
            route = await links.group_for_event(bot, event)
            bound = await links.member_for_qq(post.target, route)
        if bound:
            return True
    elif post.peer_room:
        with timed_stage("binding_keys", event=event):
            keys = await links.resolve_event(bot, event)
        if keys.qq and keys.group:
            # A stored QQ binding can outlive a restart between the two database commits.
            lock = _member_locks.setdefault(post.sender, asyncio.Lock())
            await dispatch_subjects(bot, event, repair_lock=lock)
            _linked[keys.group, keys.qq, post.sender] = True
            return True

    with timed_stage("binding_wait", event=event):
        # Bound only the wait for another gateway. Once paired, wait through the commit.
        remaining = min(MAX_EVENT_AGE, post.sent + MAX_EVENT_AGE - time.time())
        await asyncio.wait({matched}, timeout=max(0, remaining))
        if matched.done() and (task := matched.result()) is not None:
            await asyncio.wait({task})
            if post.target is None and (task.cancelled() or task.result() is False):
                return False
    links.clear_event_keys(event)
    clear_dispatch_subjects(event)
    return True


async def first_command_ready(bot, event, *, member_target=False):
    post = getattr(event, "_dreamrain_first_command", None)
    if post is None or (post.target is not None and not member_target):
        return True
    if post.ready is None:
        post.ready = asyncio.create_task(_wait_for_link(post, bot, event))
    return await asyncio.shield(post.ready)


async def observe_first_command(bot, event):
    cfg = first_command_config(bot)
    enrolled = cfg.openid_first_command_users
    selected_groups = cfg.openid_auto_bind_groups
    if not (cfg.openid_auto_bind_all or selected_groups or enrolled):
        return
    if not links.store_ready() or time.monotonic() < _resume_at:
        return
    generation = _generation
    pins = cfg.openid_official_uins
    if not pins:
        return
    official = isinstance(event, GroupMessageCreateEvent)
    target = None
    if official:
        pin = pins.get(bot.self_id)
        if not pin:
            return
        if (body := _official_body(bot, event)) is not None:
            text, addressed = body
            at = str(pin) if addressed else None
        elif (body := _member_query_body(bot, event, official, pins)) is not None:
            text, at, target = body
        else:
            return
        who = links.OfficialIdentity.from_event(bot, event)
        room, author, mid = who.group, who.member, event.id
        try:
            sent = datetime.fromisoformat(event.timestamp).timestamp()
        except (ValueError, TypeError):
            return
        nickname, card = event.author.username, getattr(event.author, "member_nickname", None)
    elif isinstance(event, GroupMessageEvent):
        room, author, mid = str(event.group_id), str(event.user_id), event.message_id
        if not cfg.openid_auto_bind_all and room not in selected_groups and room not in enrolled:
            return
        if event.sub_type != "normal" or author == bot.self_id or author in pins.values():
            return
        if (body := _text_after_prefix(event.original_message, "at", "qq", pins.values())) is not None:
            text, at = body
        elif (body := _member_query_body(bot, event, official, pins)) is not None:
            text, at, target = body
        else:
            return
        sent, nickname, card = event.time, event.sender.nickname, event.sender.card
    else:
        return
    if (not text or not (nickname or card) or abs(time.time() - sent) > MAX_EVENT_AGE
            or text.startswith("DR-OPENID-")):
        return
    start = command_start(text, bot.config.command_start)
    head = text.split(maxsplit=1)[0]
    if head.removeprefix(start or "").casefold() == "openid":
        return
    key = official, bot.self_id, room, mid
    cached = _posts.get(key)
    if cached is not None:
        return cached
    with timed_stage("binding_observe_group", event=event):
        route = await links.group_for_event(bot, event)
    if target is None and route and route.effective_delivery != "qq":
        return
    number = room if not official else getattr(route, "legacy_group", None)
    all_speakers = cfg.openid_auto_bind_all or number in selected_groups
    if target is not None:
        if not all_speakers and not (official and not number and selected_groups):
            return
        if not official and not route and not await official_member_present(bot, event.group_id, event):
            return
    command = bool(target or at or start) or (
        start == "" and (official or not all_speakers) and registered_command(text)
    )
    if not all_speakers and not (official and not number and selected_groups):
        if not route or number not in enrolled or not command:
            return
    if route and route.legacy_bot and not official and route.legacy_bot != bot.self_id:
        return
    peer_room = (route.legacy_group if official else route.group_openid) if route else None
    peer_bot = (route.legacy_bot if official else route.app_id) if route else None
    group_name = None
    if not peer_room:
        group_name = await _group_name(bot, room, official, getattr(event, "group_name", None) if not official else None)
        if not group_name:
            return
    if generation != _generation or time.monotonic() < _resume_at or abs(time.time() - sent) > MAX_EVENT_AGE:
        return
    eligible = all_speakers or author in enrolled.get(room, ())
    post = GroupPost(official, bot.self_id, room, author, peer_room, peer_bot, group_name,
                     at, sent, _fingerprint(text), _fingerprint(nickname), _fingerprint(card), eligible, target)
    if target is not None or (official and command and not may_reply_before_link(text)):
        post.matched = asyncio.get_running_loop().create_future()
    return _remember(key, post)
