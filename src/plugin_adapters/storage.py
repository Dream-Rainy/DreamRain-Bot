"""UUID-owned entertainment state in the same transaction as verified identity merges."""
from datetime import date, datetime, time, timedelta

from nonebot_plugin_orm import Model
from sqlalchemy import Boolean, Date, DateTime, ForeignKey, JSON, String, Time, select, update
from sqlalchemy.orm import Mapped, mapped_column

from src.platform_identity import ProviderAlias, Subject, active, register_merge_handler


class MealQuota(Model):
    __tablename__ = "bot_meal_quota"
    __bind_key__ = "priconne"
    owner: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    hits: Mapped[int]


class GuessScore(Model):
    __tablename__ = "bot_guess_score"
    __bind_key__ = "priconne"
    room: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), primary_key=True)
    owner: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    mode: Mapped[str] = mapped_column(String(32), primary_key=True)
    hits: Mapped[int]
    name: Mapped[str] = mapped_column(String(128))


class GuessSettings(Model):
    __tablename__ = "bot_guess_settings"
    __bind_key__ = "priconne"
    room: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), primary_key=True)
    enabled: Mapped[dict] = mapped_column(JSON)
    options: Mapped[dict] = mapped_column(JSON)


class FortuneTheme(Model):
    __tablename__ = "bot_fortune_theme"
    __bind_key__ = "priconne"
    room: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), primary_key=True)
    theme: Mapped[str] = mapped_column(String(64))


class CloudSource(Model):
    __tablename__ = "bot_cloud_source"
    __bind_key__ = "priconne"
    id: Mapped[int] = mapped_column(primary_key=True)
    room: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), index=True)
    since: Mapped[datetime] = mapped_column(DateTime)
    provider: Mapped[str] = mapped_column(String(16))
    bot: Mapped[str] = mapped_column(String(64))
    address: Mapped[str] = mapped_column(String(128))


class CloudSchedule(Model):
    __tablename__ = "bot_cloud_schedule"
    __bind_key__ = "priconne"
    room: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean)
    utc_time: Mapped[time | None] = mapped_column(Time)


class MemeModeRule(Model):
    __tablename__ = "bot_meme_mode"
    __bind_key__ = "priconne"
    meme_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    mode: Mapped[int]


class MemeSceneRule(Model):
    __tablename__ = "bot_meme_scene_rule"
    __bind_key__ = "priconne"
    subject: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), primary_key=True)
    meme_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    mode: Mapped[int] = mapped_column(primary_key=True)
    allowed: Mapped[bool]


class MemeUse(Model):
    __tablename__ = "bot_meme_use"
    __bind_key__ = "priconne"
    id: Mapped[int] = mapped_column(primary_key=True)
    room: Mapped[str | None] = mapped_column(ForeignKey("bot_subject.id"), index=True)
    owner: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), index=True)
    adapter: Mapped[str] = mapped_column(String(32))
    bot: Mapped[str] = mapped_column(String(64))
    at: Mapped[datetime] = mapped_column(DateTime, index=True)
    meme_key: Mapped[str] = mapped_column(String(64))


TABLES = tuple(model.__table__ for model in (
    MealQuota, GuessScore, GuessSettings, FortuneTheme, CloudSource, CloudSchedule, MemeUse, MemeModeRule, MemeSceneRule
))


async def subject_keys(db, uid, kind):
    """Return the canonical UUID followed by retired UUIDs and proven provider aliases."""
    uid = await active(db, uid, kind, lock=False)
    family = select(Subject.id).where(Subject.id == uid).cte(recursive=True)
    family = family.union_all(select(Subject.id).join(family, Subject.redirect == family.c.id))
    previous = await db.scalars(select(family.c.id).where(family.c.id != uid).order_by(family.c.id))
    aliases = (await db.scalars(select(ProviderAlias).filter_by(subject=uid, kind=kind))).all()
    return [uid, *previous], aliases


async def take_meal(db, owner, limit, at):
    owner = await active(db, owner, "user")
    key = (owner, (at - timedelta(hours=8)).date())
    row = await db.get(MealQuota, key)
    if row is None:
        db.add(MealQuota(owner=owner, day=key[1], hits=1))
    elif row.hits >= limit:
        return False
    else:
        row.hits += 1
    return True


async def score(db, room, owner, mode, day, name):
    room = await active(db, room, "group")
    owner = await active(db, owner, "user")
    row = await db.get(GuessScore, (room, owner, day, mode))
    if row:
        row.hits += 1
        row.name = name
    else:
        db.add(GuessScore(room=room, owner=owner, day=day, mode=mode, hits=1, name=name))


async def ranking(db, room, day):
    room = await active(db, room, "group", lock=False)
    return list(await db.scalars(select(GuessScore).filter_by(room=room, day=day)
                                .order_by(GuessScore.mode, GuessScore.hits.desc(), GuessScore.owner)))


async def merge_entertainment(db, old, new, kind):
    column = "room" if kind == "group" else "owner"
    for row in await db.scalars(select(GuessScore).filter_by(**{column: old})):
        key = (new if kind == "group" else row.room, new if kind == "user" else row.owner, row.day, row.mode)
        other = await db.get(GuessScore, key)
        if other:
            other.hits += row.hits
            await db.delete(row)
        else:
            setattr(row, column, new)
    await db.execute(update(MemeUse).filter_by(**{column: old}).values(**{column: new}))
    for rule in await db.scalars(select(MemeSceneRule).filter_by(subject=old)):
        other = await db.get(MemeSceneRule, (new, rule.meme_key, rule.mode))
        if other is None:
            rule.subject = new
        else:
            other.allowed = other.allowed and rule.allowed
            await db.delete(rule)
    if kind == "user":
        for row in await db.scalars(select(MealQuota).filter_by(owner=old)):
            other = await db.get(MealQuota, (new, row.day))
            if other:
                other.hits += row.hits
                await db.delete(row)
            else:
                row.owner = new
        return
    await db.execute(update(CloudSource).filter_by(room=old).values(room=new))
    for model in (GuessSettings, FortuneTheme, CloudSchedule):
        row = await db.get(model, old)
        if row is None:
            continue
        other = await db.get(model, new)
        if other is None:
            row.room = new
        else:
            if model is GuessSettings:
                other.enabled = {key: row.enabled.get(key, True) and other.enabled.get(key, True)
                                 for key in row.enabled.keys() | other.enabled.keys()}
                other.options = {**row.options, **other.options}
            await db.delete(row)


register_merge_handler(TABLES, merge_entertainment)
