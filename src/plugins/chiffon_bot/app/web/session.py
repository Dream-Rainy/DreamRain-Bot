"""Alias identities add a business id to shared sessions."""
from dataclasses import dataclass
from nonebot import require
require("src.plugins.management")
from src.plugins.management.session import Identity, Sessions, SESSION_TTL

@dataclass
class Member(Identity):
    user_id: int = 0
    can_review: bool = False
    can_manage: bool = False


class EditorSessions(Sessions):
    member_type = Member

    def can_review(self, member) -> bool:
        return bool(
            self.admin(member)
            or getattr(member, "can_review", False)
            or getattr(member, "can_manage", False)
        )

    def can_manage(self, member) -> bool:
        return bool(self.admin(member) or getattr(member, "can_manage", False))

    def policy(self, member, mine=False):
        def allowed(actor, action, game):
            if actor != member.user_id or not self.live(member):
                return False
            if action == "submit":
                return True
            if mine:
                return False
            if action in {"review", "global"}:
                return self.can_review(member)
            return self.can_manage(member)

        return allowed
