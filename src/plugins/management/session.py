"""Short lived identities issued only from authenticated bot events."""
from dataclasses import dataclass, field
from secrets import token_urlsafe
from time import monotonic
from uuid import UUID

from fastapi import HTTPException

SESSION_TTL = 3600


@dataclass
class Identity:
    key: str = field(repr=False)
    platform_id: str
    adapter: str
    label: str
    expires: float
    bot_id: str = ""
    group_id: int | str | None = None
    cleanup: list = field(default_factory=list, repr=False)
    legacy_qq: str | None = None

    subject: str | None = None
    trusted: bool = False

    @classmethod
    def from_actor(cls, actor: dict) -> "Identity":
        platform_id = str(actor.get("platform_id") or "")
        legacy_qq = actor.get("legacy_qq") or None
        return cls(
            key=f"uplink:{actor.get('user_id') or actor.get('subject_uuid') or actor.get('platform_id') or ''}",
            platform_id=platform_id,
            adapter=str(actor.get("adapter") or ""),
            label=str(actor.get("display_name") or actor.get("username") or platform_id)[:128],
            expires=monotonic() + 300,
            bot_id=str(actor.get("bot_id") or ""),
            group_id=None,
            legacy_qq=str(legacy_qq) if legacy_qq is not None else None,
            subject=actor.get("subject_uuid") or None,
            trusted=True,
        )

    async def current_subject(self, db):
        from src.platform_identity import active
        from src.plugins.platform_adapter.identity import verified_user
        from src.qq_identity import OfficialIdentity
        if self.adapter == "qq":
            return await verified_user(db, who=OfficialIdentity(self.bot_id, self.platform_id))
        if self.adapter == "onebot":
            return await verified_user(db, number=self.platform_id)
        return await active(db, self.subject, "user")

    async def arcade_user(self):
        from src.plugins.platform_adapter import identity
        from src.qq_identity import OfficialIdentity, arcade_owner
        async with identity.get_session() as db, db.begin():
            subject = await self.current_subject(db)
        platform, key = self.adapter, self.platform_id
        if platform == "qq":
            platform, key = "qq_official", OfficialIdentity(self.bot_id, self.platform_id).key
        elif platform == "onebot":
            platform = "qq"
        _, owner = await arcade_owner(subject, platform, key, self.bot_id)
        return owner

    @property
    def business_id(self):
        return self.legacy_qq if self.adapter == "qq" else self.platform_id


def group_identifier(value):
    if value.isascii() and value.isdecimal() and not value.startswith("0") and len(value) <= 19 and int(value) < 2**63:
        return int(value)
    identifier = str(UUID(value))
    if identifier != value.lower():
        raise ValueError("群 UUID 格式不正确")
    return identifier


class Sessions:
    member_type = Identity

    # shortcut: sessions are process-local; use shared storage before adding bot workers.
    def __init__(self, *, superusers=lambda: (), clock=monotonic):
        self.superusers, self.clock = superusers, clock
        self.members, self.attempts = {}, {}

    def revoke(self, key):
        member = self.members.pop(key, None)
        if member:
            for cleanup in member.cleanup:
                cleanup()

    def clear(self):
        for key in list(self.members):
            self.revoke(key)
        self.attempts.clear()

    def clean(self):
        now = self.clock()
        for key, member in list(self.members.items()):
            if member.expires <= now:
                self.revoke(key)
        for key, (started, _) in list(self.attempts.items()):
            if now - started >= 60:
                self.attempts.pop(key, None)

    def limit(self, key):
        self.clean()
        started, count = self.attempts.get(key, (self.clock(), 0))
        if count >= 10 or (key not in self.attempts and len(self.attempts) >= 2048):
            raise HTTPException(429, "操作过于频繁，请一分钟后重试", headers={"Retry-After": "60"})
        self.attempts[key] = started, count + 1

    def issue(self, *, ttl=SESSION_TTL, **identity):
        self.clean()
        if len(self.members) >= 512:
            raise HTTPException(503, "登录会话较多，请稍后重试")
        member = self.member_type(key=token_urlsafe(32), expires=self.clock() + min(ttl, SESSION_TTL), **identity)
        self.members[member.key] = member
        return member

    def member(self, key):
        self.clean()
        member = self.members.get(key or "")
        if not member:
            raise HTTPException(401, "登录已失效，请重新私聊机器人获取链接")
        return member

    def live(self, member):
        if getattr(member, "trusted", False):
            return True
        return self.members.get(member.key) is member and member.expires > self.clock()

    def admin(self, member):
        allowed = self.superusers()
        if member.adapter == "qq":
            if not self.live(member):
                return False
            if f"qq:{member.bot_id}:{member.platform_id}" in allowed:
                return True
            legacy_qq = member.legacy_qq
            return bool(
                legacy_qq
                and (legacy_qq in allowed or f"onebot:{legacy_qq}" in allowed)
            )
        return self.live(member) and (member.platform_id in allowed or f"{member.adapter}:{member.platform_id}" in allowed)
