"""priconne 数据库模型 - 基于 nonebot-plugin-orm"""

import time

from sqlalchemy import Index, Integer, BigInteger, Float, ForeignKey, String, Text, JSON, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from nonebot_plugin_orm import Model
from src.platform_identity import register_merge_handler


class CalendarSubscription(Model):
    __tablename__ = "pcr_calendar_subscription"
    __bind_key__ = "priconne"
    group_uuid: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), primary_key=True)
    servers: Mapped[list[str]] = mapped_column(JSON)
    hour: Mapped[int]
    minute: Mapped[int]
    expire_remind: Mapped[bool]
    # NULL marks a configuration written by an administrator after cutover.
    legacy_key: Mapped[str | None] = mapped_column(String(64))

    @property
    def priority(self):
        if self.legacy_key is None:
            return 2
        return int(self.legacy_key.startswith("g:"))


async def merge_calendar_subscription(db, old, new, kind):
    if kind != "group" or (source := await db.get(CalendarSubscription, old)) is None:
        return
    target = await db.get(CalendarSubscription, new)
    if target is None:
        source.group_uuid = new
    else:
        if source.priority > target.priority:
            target.servers, target.hour, target.minute = source.servers, source.hour, source.minute
            target.expire_remind, target.legacy_key = source.expire_remind, source.legacy_key
        await db.delete(source)


register_merge_handler((CalendarSubscription.__table__,), merge_calendar_subscription)


class WinRecord(Model):
    """猜头像/猜角色游戏胜场记录"""

    gid: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    uid: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    count: Mapped[int] = mapped_column(Integer, default=0)


class _QueueOwner:
    __bind_key__ = "priconne"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    group_uuid: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), index=True)
    user_uuid: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), index=True)


class SL(_QueueOwner, Model):
    """SL 记录"""

    __tablename__ = "priconne_sl"
    __table_args__ = (UniqueConstraint("group_uuid", "user_uuid"),)
    last_sl: Mapped[int] = mapped_column(Integer, nullable=False)


class _TimedRegistration(_QueueOwner):
    changed_at_us: Mapped[int] = mapped_column(BigInteger, default=lambda: time.time_ns() // 1000, server_default="0")


class Subscribe(_TimedRegistration, Model):
    """预约"""

    __tablename__ = "priconne_subscribe"
    boss: Mapped[int] = mapped_column(Integer, nullable=False)
    lap: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)


class Tree(_TimedRegistration, Model):
    """挂树"""

    __tablename__ = "priconne_tree"
    boss: Mapped[int] = mapped_column(Integer, nullable=False)
    time: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)


class Apply(_TimedRegistration, Model):
    """申请出刀"""

    __tablename__ = "priconne_apply"
    boss: Mapped[int] = mapped_column(Integer, nullable=False)
    time: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)


class BattleReminder(_QueueOwner, Model):
    """One consumed registration; recipients for the same boss fact are sent together."""

    __tablename__ = "priconne_battle_reminder"
    __table_args__ = (Index("ix_priconne_battle_reminder_due", "state", "retry_at"),)
    period_id: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(12))
    boss: Mapped[int] = mapped_column(Integer)
    lap: Mapped[int] = mapped_column(Integer)
    source_id: Mapped[int] = mapped_column(Integer)
    source_updated_us: Mapped[int] = mapped_column(BigInteger)
    triggered_us: Mapped[int] = mapped_column(BigInteger)
    expires_at: Mapped[int] = mapped_column(BigInteger)
    state: Mapped[str] = mapped_column(String(12))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    retry_at: Mapped[int] = mapped_column(BigInteger, default=0)
    sender: Mapped[str | None] = mapped_column(String(96))
    attempted_at: Mapped[int | None] = mapped_column(BigInteger)
    message_id: Mapped[str | None] = mapped_column(Text)


class Record(Model):
    """出刀记录"""

    __tablename__ = "priconne_record"
    __bind_key__ = "priconne"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    group_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    pcrid: Mapped[int] = mapped_column(BigInteger, nullable=False)
    name: Mapped[str] = mapped_column(String(16), nullable=False)
    time: Mapped[int] = mapped_column(Integer, nullable=False)
    lap: Mapped[int] = mapped_column(Integer, nullable=False)
    boss: Mapped[str] = mapped_column(String(16), nullable=False)
    damage: Mapped[int] = mapped_column(Integer, nullable=False)
    flag: Mapped[float] = mapped_column(Float, nullable=False)
    battle_log_id: Mapped[int] = mapped_column(Integer, nullable=False)
    remain_time: Mapped[int] = mapped_column(Integer, nullable=False)
    battle_time: Mapped[int] = mapped_column(Integer, nullable=False)
    settlement: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    unit1: Mapped[int] = mapped_column(Integer, nullable=False)
    unit2: Mapped[int] = mapped_column(Integer, nullable=False)
    unit3: Mapped[int] = mapped_column(Integer, nullable=False)
    unit4: Mapped[int] = mapped_column(Integer, nullable=False)
    unit5: Mapped[int] = mapped_column(Integer, nullable=False)
    unit1_level: Mapped[int] = mapped_column(Integer, nullable=False)
    unit2_level: Mapped[int] = mapped_column(Integer, nullable=False)
    unit3_level: Mapped[int] = mapped_column(Integer, nullable=False)
    unit4_level: Mapped[int] = mapped_column(Integer, nullable=False)
    unit5_level: Mapped[int] = mapped_column(Integer, nullable=False)
    unit1_damage: Mapped[int] = mapped_column(Integer, nullable=False)
    unit2_damage: Mapped[int] = mapped_column(Integer, nullable=False)
    unit3_damage: Mapped[int] = mapped_column(Integer, nullable=False)
    unit4_damage: Mapped[int] = mapped_column(Integer, nullable=False)
    unit5_damage: Mapped[int] = mapped_column(Integer, nullable=False)
    unit1_rarity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit2_rarity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit3_rarity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit4_rarity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit5_rarity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit1_rank: Mapped[int] = mapped_column(Integer, nullable=False)
    unit2_rank: Mapped[int] = mapped_column(Integer, nullable=False)
    unit3_rank: Mapped[int] = mapped_column(Integer, nullable=False)
    unit4_rank: Mapped[int] = mapped_column(Integer, nullable=False)
    unit5_rank: Mapped[int] = mapped_column(Integer, nullable=False)
    unit1_unique_equip: Mapped[int] = mapped_column(Integer, nullable=False)
    unit2_unique_equip: Mapped[int] = mapped_column(Integer, nullable=False)
    unit3_unique_equip: Mapped[int] = mapped_column(Integer, nullable=False)
    unit4_unique_equip: Mapped[int] = mapped_column(Integer, nullable=False)
    unit5_unique_equip: Mapped[int] = mapped_column(Integer, nullable=False)
