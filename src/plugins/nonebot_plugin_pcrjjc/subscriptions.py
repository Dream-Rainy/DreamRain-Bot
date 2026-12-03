"""Arena settings follow bot subjects. Game profiles and rank changes belong to B-server UIDs."""
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
import json
import re
import time
from typing import Literal
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError

from src.platform_identity import ProviderAlias, active, serialize_sqlite
from src.plugins.platform_adapter import identity
from src.plugins.priconne.orm.arena import (
    ArenaControl, Entry, GroupRiseMute, ImportedSubscriber, Player, RankChange, Subscriber, entries, merge_entry, merge_preferences,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
NO_BINDING = "您还没有绑定竞技场！"
BAD_INDEX = "序号超出范围，请检查您绑定的竞技场列表"


@dataclass(frozen=True)
class LoginWindow:
    day: str
    start_minute: int
    end_minute: int

    def contains(self, timestamp: int | float) -> bool:
        local = datetime.fromtimestamp(timestamp, SHANGHAI)
        minute = local.hour * 60 + local.minute
        return local.date().isoformat() == self.day and self.start_minute <= minute < self.end_minute

    def __str__(self):
        start_hour, start_minute = divmod(self.start_minute, 60)
        end_hour, end_minute = divmod(self.end_minute, 60)
        return f"{start_hour:02}:{start_minute:02}–{end_hour:02}:{end_minute:02}"


def login_window_at(override: dict | None, now: int | float) -> LoginWindow:
    day = datetime.fromtimestamp(now, SHANGHAI).date().isoformat()
    if override is not None and override["day"] == day:
        return LoginWindow(day, override["start_minute"], override["end_minute"])
    return LoginWindow(day, 14 * 60, 15 * 60)


def _parse_login_window(text: str) -> tuple[int, int]:
    match = re.fullmatch(r"([0-9]{2}):([0-9]{2})-([0-9]{2}):([0-9]{2})", text)
    if match:
        start_hour, start_minute, end_hour, end_minute = map(int, match.groups())
        start = start_hour * 60 + start_minute
        end = end_hour * 60 + end_minute
        if start_minute < 60 and end_minute < 60 and start < end <= 24 * 60:
            return start, end
    raise ValueError("时段格式为 HH:MM-HH:MM，结束时间须晚于开始时间，且在同一天内。")


def game_day(now):
    return str((datetime.fromtimestamp(now, SHANGHAI) - timedelta(hours=5)).date())


async def control(db):
    """One short cross-process lock for private quotas and the profile queue."""
    await serialize_sqlite(db)
    query = select(ArenaControl).filter_by(id=1).with_for_update()
    row = await db.scalar(query)
    if row is None:  # ORM create_all does not seed singleton rows.
        try:
            async with db.begin_nested():
                row = ArenaControl(id=1)
                db.add(row)
                await db.flush()
        except IntegrityError:
            row = (await db.scalars(query)).one()
    return row


async def configure_login_window(text: str | None = None) -> LoginWindow:
    minutes = None if text in (None, "默认") else _parse_login_window(text)
    async with identity.get_session() as db, db.begin():
        row = await db.get(ArenaControl, 1) if text is None else await control(db)
        now = time.time()
        if text is not None:
            override = None
            if minutes is not None:
                start, end = minutes
                override = dict(day=datetime.fromtimestamp(now, SHANGHAI).date().isoformat(),
                                start_minute=start, end_minute=end)
            row.login_window_override = override
        return login_window_at(row.login_window_override if row is not None else None, now)


@dataclass
class Settings:
    group_uuid: str | None
    private: bool
    private_app: str | None
    enabled: bool
    choices: list
    entries: list[Entry]


async def view(owner):
    async with identity.get_session() as db, db.begin():
        owner = await active(db, owner, "user")
        row = await db.get(Subscriber, owner)
        if row is not None:
            items = await entries(db, owner)
            for item in items:
                db.expunge(item)
            return Settings(row.group_uuid, row.private, row.private_app, row.enabled, row.choices or [], items)


@asynccontextmanager
async def edit(owner, room=None, *, quota=False, missing_ok=False):
    async with identity.get_session() as db, db.begin():
        room = await active(db, room, "group") if room else None
        owner = await active(db, owner, "user")
        if quota:
            await control(db)
        row = await db.get(Subscriber, owner, with_for_update=True)
        if row is None and not missing_ok:
            raise ValueError(NO_BINDING)
        yield db, row, room


def selected(items, index, *, all_allowed=False):
    if index is None:
        if len(items) != 1:
            raise ValueError("您绑定了多个uid，请指定序号。")
        index = 1
    if index == 0 and all_allowed:
        return items
    if not 1 <= index <= len(items):
        raise ValueError(BAD_INDEX)
    return [items[index - 1]]


async def add(owner, room, uid, name, *, limit):
    async with identity.get_session() as db, db.begin():
        room = await active(db, room, "group")
        owner = await active(db, owner, "user")
        row = await db.get(Subscriber, owner, with_for_update=True)
        items = await entries(db, owner)
        if any(e.uid == uid for e in items):
            raise ValueError("这个uid您已经订阅过了，不要重复订阅！")
        if len(items) >= limit:
            raise ValueError("您订阅了太多账号啦！")
        if row is None:
            db.add(Subscriber(user_uuid=owner, group_uuid=room, private=False, enabled=True))
            await db.flush()
        position = items[-1].position + 1 if items else 1
        version = await db.scalar(select(Player.version).filter_by(uid=uid))
        db.add(Entry(owner=owner, uid=uid, name=name, notice=11010, position=position, since_version=version or 0))
        return "添加成功！" + ("已为您开启群聊推送！" if row is None else "")


async def remove(owner, index=None, *, only_group=None):
    async with edit(owner, only_group, missing_ok=only_group is not None) as (db, row, room):
        if only_group and (row is None or row.private or row.group_uuid != room):
            return None
        items = await entries(db, row.user_uuid)
        if index is not None:
            if len(items) == 1:
                raise ValueError("您只有一个绑定的uid，请使用“清空竞技场绑定”删除")
            item, = selected(items, index)
            msg = f"您已成功删除：【{index:02}】{item.name}（{item.uid}）"
            await db.delete(item)
            return msg
        msg = "删除成功！" + "".join(f"\n【{i:02}】{item.name}\n（{item.uid}）" for i, item in enumerate(items, 1))
        await _drop_subscriber(db, row)
        return msg


async def _drop_subscriber(db, row):
    await db.execute(delete(Entry).filter_by(owner=row.user_uuid))
    await db.delete(row)


@dataclass(frozen=True)
class RemovalPreview:
    owner: str
    entries: int
    version: str


async def remove_by_admin(target, *, expected: RemovalPreview | None = None) -> RemovalPreview:
    """Preview one subscriber or delete exactly that confirmed subscription list."""
    async with identity.get_session() as db, db.begin():
        owner = target
        if target.isdecimal():
            owner = await db.scalar(select(ProviderAlias.subject).filter_by(
                kind="user", provider="onebot", scope="", external=target,
            ))
        if owner is None:
            raise ValueError("没有找到该旧 QQ 对应的用户。")
        owner = await active(db, owner, "user", lock=expected is not None)
        row = await db.get(Subscriber, owner, with_for_update=expected is not None)
        if row is None:
            if expected is not None:
                raise ValueError("竞技场订阅已变化，请重新预览。")
            raise ValueError("该用户没有竞技场订阅。")

        items = await entries(db, owner)
        scope = [row.destination(), row.choices, [
            (item.id, item.uid, item.name, item.notice, item.position, item.choices) for item in items
        ]]
        version = sha256(json.dumps(scope, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        preview = RemovalPreview(owner, len(items), version)
        if expected is not None:
            if expected != preview:
                raise ValueError("竞技场订阅已变化，请重新预览。")
            await _drop_subscriber(db, row)
        return preview


async def rename(owner, index, name):
    async with edit(owner) as (db, row, _):
        item, = selected(await entries(db, row.user_uuid), index)
        item.name = name
        item.choices = [dict(name=name, notice=n) for n in dict.fromkeys(
            v["notice"] for v in item.choices or [] if v["notice"] != item.notice)] or None


async def _start_from_current(db, items):
    versions = dict((await db.execute(select(Player.uid, Player.version).where(Player.uid.in_([e.uid for e in items])))).all())
    for item in items:
        item.since_version = versions.get(item.uid, 0)


async def set_options(owner, index, *, notice=None, option=None, enabled=None):
    places = {"jjc": 10000, "pjjc": 1000, "排名上升": 100, "at": 10, "上线提醒": 1}
    async with edit(owner) as (db, row, _):
        for item in selected(await entries(db, row.user_uuid), index, all_allowed=True):
            previous = item.notice
            if notice is None:
                place = places[option]
                item.notice += (int(enabled) - item.notice // place % 10) * place
                # A single switch resolves only this digit of a conflicting subscription.
                choices = [{**v, "notice": v["notice"] + (int(enabled) - v["notice"] // place % 10) * place}
                           for v in item.choices or []]
            else:
                item.notice = notice
                choices = [{**v, "notice": notice} for v in item.choices or []]
            item.choices = [v for v in choices if v != dict(name=item.name, notice=item.notice)] or None
            if (previous // 100, previous % 10) != (item.notice // 100, item.notice % 10):
                await _start_from_current(db, [item])
            if previous % 10 != item.notice % 10:
                item.login_baseline = None


async def move_group(owner, room):
    async with edit(owner, room) as (db, row, target):
        if row.private or not row.enabled or row.group_uuid != target:
            await _start_from_current(db, await entries(db, row.user_uuid))
        row.group_uuid, row.private, row.private_app, row.enabled, row.choices = target, False, None, True, None


async def _private_slot(db, row, friend, limit):
    if not friend:
        raise ValueError("开启私聊推送需要先加好友！你也可以发送“在本群推送”，改为群聊推送。")
    used = await db.scalar(select(func.count()).select_from(Subscriber).filter_by(private=True, enabled=True)
                           .where(Subscriber.user_uuid != row.user_uuid))
    if used >= limit:
        raise ValueError("私聊推送用户已达上限！")


async def set_private(owner, *, friend, limit, app=None):
    async with edit(owner, quota=True) as (db, row, _):
        await _private_slot(db, row, friend, limit)
        if not row.private or not row.enabled or row.private_app != app:
            await _start_from_current(db, await entries(db, row.user_uuid))
        row.private, row.private_app, row.enabled, row.choices = True, app, True, None


async def toggle(owner, enabled, *, friend=False, limit=0):
    async with edit(owner, quota=enabled) as (db, row, _):
        if enabled and row.choices:
            raise ValueError("推送目标有待确认，请选择“在本群推送”或“换私聊推送”。")
        if row.enabled == enabled:
            state = "开启" if enabled else "关闭"
            raise ValueError(f"您的竞技场推送，已经是{state}状态，不要重复{state}！")
        if enabled and row.private:
            await _private_slot(db, row, friend, limit)
        if enabled:
            await _start_from_current(db, await entries(db, row.user_uuid))
        row.enabled = enabled
        return row.private


def _legacy_record(key, data):
    if not key.isascii() or not key.isdecimal() or not isinstance(data, dict):
        raise ValueError
    arrays = [data[k] for k in ("pcrid", "pcrName", "noticeType")]
    if not all(isinstance(a, list) for a in arrays):
        raise ValueError
    items = []
    for uid, name, notice in zip(*arrays, strict=True):
        if not str(uid).isascii() or not str(uid).isdecimal() or len(str(uid)) != 13 or not isinstance(name, str):
            raise ValueError
        if not _valid_notice(str(notice).zfill(5)):
            raise ValueError
        items.append((int(uid), name, int(notice)))
    private, enabled = data["private"], data["notice_on"]
    group = str(data.get("gid") or "0")
    if not isinstance(private, bool) or not isinstance(enabled, bool) or not group.isascii() or not group.isdecimal():
        raise ValueError
    if not private and int(group) == 0:
        raise ValueError
    return group, private, enabled, items


def _valid_notice(value):
    return len(value) == 5 and all(x in "01" for x in value[:4]) and value[-1] in "0123"


async def import_legacy(path):
    if not path.exists():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))["arena_bind"]
    rejected = []
    for key, data in raw.items():
        try:
            number, private, enabled, items = _legacy_record(key, data)
        except (ValueError, KeyError, TypeError):
            rejected.append(key)
            continue
        async with identity.get_session() as db, db.begin():
            await serialize_sqlite(db)
            if await db.get(ImportedSubscriber, key):
                continue
            room = await identity.verified_group(db, number=number) if int(number) else None
            owner = await identity.verified_user(db, number=key)
            owner = await active(db, owner, "user")
            if await db.get(ImportedSubscriber, key):
                continue
            prefs = dict(group_uuid=room, private=private, enabled=enabled)
            row = await db.get(Subscriber, owner)
            if row is None:
                db.add(Subscriber(user_uuid=owner, **prefs))
                await db.flush()
            else:
                merge_preferences(row, prefs)
            current = await entries(db, owner)
            by_uid = {item.uid: item for item in current}
            pos = current[-1].position if current else 0
            for uid, name, notice in items:
                if uid in by_uid:
                    merge_entry(by_uid[uid], name, notice)
                else:
                    pos += 1
                    item = Entry(owner=owner, uid=uid, name=name, notice=notice, position=pos)
                    by_uid[uid] = item
                    db.add(item)
            db.add(ImportedSubscriber(number=key))
    return rejected


async def history(uids, *, limit):
    async with identity.get_session() as db:
        return list(await db.scalars(select(RankChange).where(RankChange.uid.in_(uids))
                                     .order_by(RankChange.observed_at.desc(), RankChange.version.desc(),
                                               RankChange.uid, RankChange.kind).limit(limit)))


@dataclass(frozen=True)
class BulkPreview:
    subscribers: int
    entries: int
    version: str


def _without_rises(notice):
    return notice - (notice // 100 % 10) * 100


def _entry_has_rises(item):
    return _without_rises(item.notice) != item.notice or any(
        _without_rises(choice["notice"]) != choice["notice"] for choice in item.choices or ()
    )


async def bulk_settings(action: Literal["private", "rises"], *, expected: BulkPreview | None = None) -> BulkPreview:
    async with identity.get_session() as db, db.begin():
        confirm = expected is not None
        if confirm:
            await control(db)
        if action == "private":
            query = select(Subscriber).filter_by(private=True, enabled=True).order_by(Subscriber.user_uuid)
            targets = list(await db.scalars(query.with_for_update() if confirm else query))
            owners = {row.user_uuid for row in targets}
            entries_query = (
                select(Entry.id, Entry.owner).join(Subscriber, Subscriber.user_uuid == Entry.owner)
                .where(Subscriber.private.is_(True), Subscriber.enabled.is_(True)).order_by(Entry.id)
            )
            entry_keys = [(row.id, row.owner) for row in await db.execute(entries_query) if row.owner in owners]
            scope = [[(row.user_uuid, row.private_app) for row in targets], entry_keys]
        else:
            query = select(Entry).where((Entry.notice % 1000 >= 100) | Entry.choices.is_not(None)).order_by(Entry.id)
            targets = [row for row in await db.scalars(query.with_for_update() if confirm else query)
                       if _entry_has_rises(row)]
            owners = {row.owner for row in targets}
            entry_keys = [row.id for row in targets]
            scope = [(row.id, row.owner, row.notice, row.choices) for row in targets]
        version = sha256(json.dumps(scope, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        preview = BulkPreview(len(owners), len(entry_keys), version)
        if confirm:
            if expected != preview:
                raise ValueError("竞技场订阅已变化，请重新预览。")
            for row in targets:
                if action == "private":
                    row.enabled = False
                else:
                    row.notice = _without_rises(row.notice)
                    if row.choices:
                        row.choices = [{**choice, "notice": _without_rises(choice["notice"])} for choice in row.choices]
        return preview


async def group_rises_muted(group, *, muted=None) -> bool:
    async with identity.get_session() as db, db.begin():
        group = await active(db, group, "group")
        row = await db.get(GroupRiseMute, group)
        if muted is None:
            return row is not None
        if muted and row is None:
            db.add(GroupRiseMute(group_uuid=group))
        elif not muted and row is not None:
            await db.delete(row)
        return muted


async def reset_options():
    """Restore level 3 login reminders to level 2 once per game day."""
    def downgrade_login(notice):
        return notice - 1 if notice % 10 == 3 else notice

    async with identity.get_session() as db, db.begin():
        state = await control(db)
        today = game_day(time.time())
        if state.reset_day == today:
            return
        state.reset_day = today
        for item in await db.scalars(select(Entry).order_by(Entry.id).with_for_update()):
            item.notice = downgrade_login(item.notice)
            if item.choices:
                item.choices = [{**choice, "notice": downgrade_login(choice["notice"])} for choice in item.choices]
