"""PCR B-server arena subscriptions, observations and query ownership on the identity database."""
from nonebot_plugin_orm import Model
from sqlalchemy import BigInteger, Float, ForeignKey, Index, JSON, String, Text, UniqueConstraint, or_, select
from sqlalchemy.orm import Mapped, mapped_column

from src.platform_identity import register_merge_handler


class Subscriber(Model):
    __tablename__ = "pcr_arena_subscriber"
    __bind_key__ = "priconne"
    user_uuid: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), primary_key=True)
    group_uuid: Mapped[str | None] = mapped_column(ForeignKey("bot_subject.id"), index=True)
    private_app: Mapped[str | None] = mapped_column(String(64))
    private: Mapped[bool]
    enabled: Mapped[bool]
    choices: Mapped[list | None] = mapped_column(JSON(none_as_null=True))

    def destination(self):
        return dict(group_uuid=self.group_uuid, private=self.private, private_app=self.private_app, enabled=self.enabled)


class Entry(Model):
    __tablename__ = "pcr_arena_entry"
    __bind_key__ = "priconne"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner: Mapped[str] = mapped_column(ForeignKey("pcr_arena_subscriber.user_uuid"), index=True)
    uid: Mapped[int] = mapped_column(BigInteger, index=True)
    since_version: Mapped[int] = mapped_column(default=0)
    login_baseline: Mapped[int | None] = mapped_column(BigInteger)
    position: Mapped[int]
    name: Mapped[str] = mapped_column(Text)
    notice: Mapped[int]
    choices: Mapped[list | None] = mapped_column(JSON(none_as_null=True))
    __table_args__ = (UniqueConstraint("owner", "uid"),)

    @property
    def paused(self):
        return any(item["notice"] != self.notice for item in self.choices or ())


class ImportedSubscriber(Model):
    __tablename__ = "pcr_arena_import"
    __bind_key__ = "priconne"
    number: Mapped[str] = mapped_column(String(32), primary_key=True)


class GroupRiseMute(Model):
    __tablename__ = "pcr_arena_group_rise_mute"
    __bind_key__ = "priconne"
    group_uuid: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), primary_key=True)


class Homework(Model):
    """A locally recorded battle between two complete teams."""
    __tablename__ = "pcr_arena_homework"
    __bind_key__ = "priconne"
    group_uuid: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), primary_key=True)
    region: Mapped[int] = mapped_column(primary_key=True)
    defense: Mapped[str] = mapped_column(String(20), primary_key=True)
    attack: Mapped[str] = mapped_column(String(20), primary_key=True)
    result: Mapped[str] = mapped_column(String(7), primary_key=True)
    recorded_at: Mapped[int] = mapped_column(BigInteger)


class ArenaControl(Model):
    __tablename__ = "pcr_arena_control"
    __bind_key__ = "priconne"
    id: Mapped[int] = mapped_column(primary_key=True)
    reset_day: Mapped[str | None] = mapped_column(String(10))
    average_seconds: Mapped[float | None] = mapped_column(Float)
    login_window_override: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))


class Player(Model):
    __tablename__ = "pcr_arena_cn_player"
    __bind_key__ = "priconne"
    uid: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    profile: Mapped[dict] = mapped_column(JSON)
    version: Mapped[int]
    game_day: Mapped[str] = mapped_column(String(10))
    rises: Mapped[list] = mapped_column(JSON)
    observed_at: Mapped[int] = mapped_column(BigInteger)


class RankChange(Model):
    __tablename__ = "pcr_arena_cn_history"
    __bind_key__ = "priconne"
    uid: Mapped[int] = mapped_column(BigInteger, ForeignKey("pcr_arena_cn_player.uid"), primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[int] = mapped_column(primary_key=True)
    observed_at: Mapped[int] = mapped_column(BigInteger)
    old: Mapped[int] = mapped_column(BigInteger)
    new: Mapped[int] = mapped_column(BigInteger)


class PendingChange(Model):
    """A committed game observation awaiting expansion into canonical delivery targets."""
    __tablename__ = "pcr_arena_pending_change"
    __bind_key__ = "priconne"
    id: Mapped[int] = mapped_column(primary_key=True)
    event_key: Mapped[str] = mapped_column(String(100), unique=True)
    observed_at: Mapped[int] = mapped_column(BigInteger)
    payload: Mapped[dict] = mapped_column(JSON)


class ProfileRequest(Model):
    __tablename__ = "pcr_arena_request"
    __bind_key__ = "priconne"
    id: Mapped[int] = mapped_column(primary_key=True)
    uid: Mapped[int] = mapped_column(BigInteger, index=True)
    priority: Mapped[int]
    state: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[int] = mapped_column(BigInteger)
    finished_at: Mapped[int | None] = mapped_column(BigInteger)
    interval: Mapped[float | None] = mapped_column(Float)
    result: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    __table_args__ = (Index("ix_pcr_arena_request_work", "state", "priority", "id"),)


class QueryAccount(Model):
    __tablename__ = "pcr_arena_query_account"
    __bind_key__ = "priconne"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    worker: Mapped[str] = mapped_column(String(36))
    session_key: Mapped[str] = mapped_column(String(32))
    expires: Mapped[int] = mapped_column(BigInteger)
    request_id: Mapped[int | None] = mapped_column(ForeignKey("pcr_arena_request.id"))
    token: Mapped[str | None] = mapped_column(String(32))
    pause_reason: Mapped[str | None] = mapped_column(String(16))
    challenge_code: Mapped[str | None] = mapped_column(String(32), unique=True)
    challenge_data: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    solution: Mapped[str | None] = mapped_column(Text)
    login_credentials_encrypted: Mapped[str | None] = mapped_column(Text)


TABLES = tuple(model.__table__ for model in (Subscriber, Entry, ImportedSubscriber, ArenaControl, Player, RankChange,
                                              ProfileRequest, QueryAccount, PendingChange, GroupRiseMute, Homework))


def combine_options(options, incoming):
    combined = list(options or [])
    for item in incoming:
        if item not in combined:
            combined.append(item)
    return combined


def merge_preferences(target, incoming, choices=None):
    before = target.destination()
    different = (before["enabled"], before["private"]) != (incoming["enabled"], incoming["private"])
    if target.private and incoming["private"]:
        different |= target.private_app != incoming.get("private_app")
    if not target.private and not incoming["private"]:
        different |= target.group_uuid != incoming["group_uuid"]
    if different or choices or target.choices:
        target.choices = combine_options(target.choices or [before], choices or [incoming])
        target.enabled = False


def merge_entry(target, name, notice, choices=None):
    alternative = dict(name=name, notice=notice)
    if (target.name, target.notice) != (name, notice) or choices:
        options = combine_options(target.choices, [alternative, *(choices or [])])
        target.choices = [i for i in options if i != dict(name=target.name, notice=target.notice)] or None


async def entries(db, owner):
    return list(await db.scalars(select(Entry).filter_by(owner=owner).order_by(Entry.position, Entry.id)))


async def merge_arena(db, old, new, kind):
    if kind == "group":
        query = select(Subscriber).where(or_(Subscriber.group_uuid == old, Subscriber.choices.is_not(None)))
        for row in await db.scalars(query.order_by(Subscriber.user_uuid).with_for_update()):
            if row.group_uuid == old:
                row.group_uuid = new
            if row.choices and any(item["group_uuid"] == old for item in row.choices):
                row.choices = [{**i, "group_uuid": new if i["group_uuid"] == old else i["group_uuid"]} for i in row.choices]
        return
    rows = await db.scalars(select(Subscriber).where(Subscriber.user_uuid.in_((old, new)))
                            .order_by(Subscriber.user_uuid).with_for_update())
    users = {row.user_uuid: row for row in rows}
    source = users.get(old)
    if source is None:
        return
    target = users.get(new)
    if target is None:
        target = Subscriber(user_uuid=new, **source.destination(), choices=source.choices)
        db.add(target)
        await db.flush()
    else:
        merge_preferences(target, source.destination(), source.choices)
    current = await entries(db, new)
    by_uid = {row.uid: row for row in current}
    position = current[-1].position if current else 0
    for item in await entries(db, old):
        if item.uid in by_uid:
            kept = by_uid[item.uid]
            merge_entry(kept, item.name, item.notice, item.choices)
            kept.since_version = min(kept.since_version, item.since_version)
            baselines = [x for x in (kept.login_baseline, item.login_baseline) if x is not None]
            kept.login_baseline = max(baselines, default=None)
            await db.delete(item)
        else:
            position += 1
            item.owner, item.position = new, position
    await db.flush()
    await db.delete(source)


async def merge_group_rise_mute(db, old, new, kind):
    if kind != "group":
        return
    source = await db.get(GroupRiseMute, old)
    if source is not None:
        if await db.get(GroupRiseMute, new) is None:
            db.add(GroupRiseMute(group_uuid=new))
        await db.delete(source)


async def merge_homework(db, old, new, kind):
    if kind != "group":
        return
    for row in await db.scalars(select(Homework).where(Homework.group_uuid == old)):
        key = (new, row.region, row.defense, row.attack, row.result)
        kept = await db.get(Homework, key)
        if kept is None:
            row.group_uuid = new
        else:
            kept.recorded_at = min(kept.recorded_at, row.recorded_at)
            await db.delete(row)


register_merge_handler((Subscriber.__table__,), merge_arena)
register_merge_handler((GroupRiseMute.__table__,), merge_group_rise_mute)
register_merge_handler((Homework.__table__,), merge_homework)
