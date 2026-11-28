"""Transactional ownership of battle records, group configuration and game registrations."""

from collections import defaultdict
from copy import deepcopy
import json
from pathlib import Path

from nonebot_plugin_orm import Model
from sqlalchemy import BigInteger, ForeignKey, JSON, String, UniqueConstraint, delete, select, update
from sqlalchemy.orm import Mapped, mapped_column

from src.platform_identity import IdentityConflict, ProviderAlias, ProviderKey, active, register_merge_handler, resolve
from src.platform_identity import merge_verified as merge_verified
from ..orm.models import Apply, BattleReminder, Record, SL, Subscribe, Tree


class BattleProfile(Model):
    __tablename__ = "priconne_battle_profile"
    __bind_key__ = "priconne"
    owner: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), primary_key=True)
    config: Mapped[dict] = mapped_column(JSON)
    last_boss_poll_us: Mapped[int] = mapped_column(BigInteger, server_default="0")
    imported_number: Mapped[str | None] = mapped_column(String(32), unique=True)


class BattleMember(Model):
    __tablename__ = "priconne_battle_member"
    __bind_key__ = "priconne"
    group_uuid: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), primary_key=True)
    user_uuid: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), primary_key=True)
    game_uid: Mapped[str] = mapped_column(String(32))
    __table_args__ = (UniqueConstraint("group_uuid", "game_uid"),)


TABLES = (BattleProfile.__table__, BattleMember.__table__)


def _legacy_json(path):
    try:
        value = json.loads(path.read_text(encoding="utf8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise IdentityConflict(f"无法读取旧会战文件 {path.name}，请核对后重试") from exc
    if not isinstance(value, dict):
        raise IdentityConflict("旧会战配置格式有误，请核对后重试")
    return value


def _union(left, right, label):
    merged = dict(left)
    for k, v in right.items():
        if k in merged and merged[k] != v:
            raise IdentityConflict(f"两端的{label}存在冲突，请核对后重试")
        merged[k] = v
    return merged


def _config_union(left, right):
    from .reports import member_roster

    a, b = dict(left), dict(right)
    roster = _union(member_roster(a), member_roster(b), "游戏名册")
    legacy_names = _union(a.pop("member", {}), b.pop("member", {}), "旧游戏名册")
    has_roster = any(k in data for data in (left, right) for k in ("member_by_id", "member"))
    for body in (a, b):
        body.pop("member_by_id", None)
    times = [body.pop("member_updated_at") for body in (a, b) if "member_updated_at" in body]
    # The collector extends a single coverage interval from the start of each event.
    # A later complete observation of that same interval includes the earlier one.
    if "record_coverage" in a and "record_coverage" in b and a["record_coverage"] != b["record_coverage"]:
        left_coverage, right_coverage = a["record_coverage"], b["record_coverage"]
        if (
            isinstance(left_coverage, dict)
            and isinstance(right_coverage, dict)
            and all(
                type(item.get(k)) is int
                for item in (left_coverage, right_coverage)
                for k in ("event_id", "start", "through")
            )
            and left_coverage["event_id"] == right_coverage["event_id"]
            and left_coverage["start"] == right_coverage["start"]
        ):
            selected = max(
                (left_coverage, right_coverage),
                key=lambda item: (item.get("complete") is True, item["through"]),
            )
            a["record_coverage"] = b["record_coverage"] = selected
    result = _union(a, b, "会战配置")
    if times:
        result["member_updated_at"] = max(times)
    if has_roster:
        result["member_by_id"] = roster
    if "member" in left or "member" in right:
        result["member"] = legacy_names
    return result


async def record_group(session, key):
    value = str(key)
    if not value.isdecimal():
        return await active(session, value, "group")
    owner = await resolve(session, ProviderKey.onebot("group", value))
    # Includes legacy restores made after the schema upgrade. The old column has an index.
    await session.execute(update(Record).where(Record.group_id == value).values(group_id=owner))
    return owner


async def group_config(session, owner):
    owner = await active(session, owner, "group")
    body = await session.scalar(select(BattleProfile.config).where(BattleProfile.owner == owner))
    return body if body is not None else {}


async def member_links(session, owner):
    owner = await active(session, owner, "group")
    return dict(
        (
            await session.execute(
                select(BattleMember.user_uuid, BattleMember.game_uid).where(BattleMember.group_uuid == owner)
            )
        ).all()
    )


async def import_group(session, number, root):
    value = str(number)
    if not value.isascii() or not value.isdecimal():
        raise ValueError("旧群号格式有误")
    owner = await record_group(session, value)
    profile = await session.get(BattleProfile, owner)
    if profile is not None and profile.imported_number == value:
        return owner
    directory = Path(root) / value
    cfg = _legacy_json(directory / "clanbattle.json")
    links = _legacy_json(directory / "member_links.json")
    if profile is None:
        session.add(BattleProfile(owner=owner, config=cfg, imported_number=value))
    else:
        profile.config = _config_union(profile.config, cfg)
        profile.imported_number = value
    existing = await member_links(session, owner)
    for qq, game in sorted(links.items()):
        if not qq.isascii() or not qq.isdecimal() or not str(game).isdigit():
            raise IdentityConflict("旧成员登记格式有误")
        user = await resolve(session, ProviderKey.onebot("user", qq))
        game = str(game)
        if user in existing and existing[user] == game:
            continue
        if user in existing or game in existing.values():
            raise IdentityConflict("游戏成员登记冲突")
        session.add(BattleMember(group_uuid=owner, user_uuid=user, game_uid=game))
        existing[user] = game
    await session.flush()
    return owner


def _redirect_sources(metadata, redirects):
    if not isinstance(metadata, dict):
        return metadata
    value = deepcopy(metadata)
    references = [value]
    for edit in value.get("correction_history", []):
        references.extend(item for key in ("before", "after") if isinstance(item := edit.get(key), dict))
    for item in references:
        if item.get("manual_source") in redirects:
            item["manual_source"] = redirects[item["manual_source"]]
    return value


def combat_key(row):
    return row.pcrid, row.battle_log_id, row.time, row.lap, row.boss


async def _move_attacks(session, old, new):
    scope = Record.group_id.in_([old, new])
    key_fields = (Record.pcrid, Record.battle_log_id, Record.time, Record.lap, Record.boss)
    rows = await session.execute(
        select(Record.id, Record.group_id, *key_fields)
        .where(scope, Record.battle_log_id != 0)
        .order_by(Record.id)
    )
    keyed = defaultdict(list)
    for id_, owner, *key in rows:
        keyed[tuple(key)].append((id_, owner))
    duplicates = {}
    for copies in keyed.values():
        if len({owner for _, owner in copies}) == 2:
            if len(copies) != 2:
                raise IdentityConflict("同一战绩存在多份候选，无法自动去重")
            duplicates[copies[1][0]] = copies[0][0]
    if duplicates:
        entries = (await session.scalars(select(Record).where(scope))).all()
        by_id = {r.id: r for r in entries}
        facts = [col.name for col in Record.__table__.columns if col.name not in {"id", "group_id"}]
        for row in entries:
            row.settlement = _redirect_sources(row.settlement, duplicates)
        for removed, keep in duplicates.items():
            if any(getattr(by_id[keep], key) != getattr(by_id[removed], key) for key in facts):
                raise IdentityConflict("两端同一笔战绩内容不同，请核对后重试")
            await session.delete(by_id[removed])
        await session.flush()
    await session.execute(update(Record).where(Record.group_id == old).values(group_id=new))


async def _move_members(session, old, new, *, group):
    owner = BattleMember.group_uuid if group else BattleMember.user_uuid
    rows = list((await session.scalars(select(BattleMember).where(owner.in_([old, new])))).all())

    def key(row):
        return row.user_uuid if group else row.group_uuid

    target = {key(row): row.game_uid for row in rows if getattr(row, owner.key) == new}
    for row in rows:
        if getattr(row, owner.key) != old:
            continue
        if key(row) in target:
            if target[key(row)] != row.game_uid:
                raise IdentityConflict("成员已登记另一个游戏 UID")
            await session.delete(row)
        elif group and row.game_uid in target.values():
            raise IdentityConflict("游戏 UID 已登记给另一成员，请先核验个人绑定")
        else:
            setattr(row, owner.key, new)
            target[key(row)] = row.game_uid
    await session.flush()


async def import_subject_history(session, *groups):
    from ..storage import CLANBATTLE_DATA_DIR

    legacy_rows = select(Record.id).where(Record.group_id == ProviderAlias.external).exists()
    query = (select(ProviderAlias.external, BattleProfile.imported_number, legacy_rows)
             .outerjoin(BattleProfile, BattleProfile.owner == ProviderAlias.subject)
             .where(ProviderAlias.subject.in_(groups), ProviderAlias.provider == "onebot",
                    ProviderAlias.scope == "", ProviderAlias.kind == "group"))
    binding = (await session.execute(query)).first()
    if binding is None:
        return
    number, imported, has_legacy_rows = binding
    if imported != number:
        await import_group(session, number, CLANBATTLE_DATA_DIR)
    elif has_legacy_rows:
        await record_group(session, number)


async def merge_battle_data(session, old, new, kind):
    group = kind == "group"
    if group:
        await import_subject_history(session, old, new)
        await _move_attacks(session, old, new)
        left, right = await session.get(BattleProfile, old), await session.get(BattleProfile, new)
        if left is not None:
            if right is None:
                left.owner = new
            else:
                merged = _config_union(left.config, right.config)
                right.last_boss_poll_us = max(left.last_boss_poll_us, right.last_boss_poll_us)
                number = left.imported_number or right.imported_number
                await session.delete(left)
                await session.flush()
                right.config, right.imported_number = merged, number
    await _move_members(session, old, new, group=group)


# Importing the legacy roster may lock members as well as the two group subjects.
register_merge_handler(TABLES, merge_battle_data, locks_other_subjects=True)


QUEUE_MODELS = (SL, Subscribe, Tree, Apply)


def is_onebot_number(value):
    return isinstance(value, int) or (isinstance(value, str) and value.isascii() and value.isdecimal())


async def queue_owner(session, kind, value):
    if is_onebot_number(value):
        return await resolve(session, ProviderKey.onebot(kind, value))
    return await active(session, value, kind)


def queue_user_alias(model):
    return (ProviderAlias.subject == model.user_uuid) & (ProviderAlias.kind == "user") & (
        ProviderAlias.provider == "onebot") & (ProviderAlias.scope == "")


async def queue_read_group(session, group):
    if is_onebot_number(group):
        return select(ProviderAlias.subject).filter_by(kind="group", provider="onebot", scope="",
                                                       external=str(group)).scalar_subquery()
    return await active(session, group, "group")


async def merge_registrations(session, old, new, kind):
    for model in QUEUE_MODELS:
        owner = model.group_uuid if kind == "group" else model.user_uuid
        other = model.user_uuid if kind == "group" else model.group_uuid
        rows = await session.scalars(select(model).where(owner.in_((old, new))).order_by(model.id).with_for_update())
        copies = defaultdict(list)
        for row in rows:
            key = (getattr(row, other.key),)
            if model is not SL:
                value = row.lap if model is Subscribe else row.time
                key += (row.boss, value, row.text)
            copies[key].append(row)
        for matching in copies.values():
            if len(matching) < 2 or not any(getattr(row, owner.key) == old for row in matching):
                continue
            keep, *duplicates = matching
            if model is SL:
                keep.last_sl = max(row.last_sl for row in matching)
            else:
                keep.changed_at_us = max(row.changed_at_us for row in matching)
            for row in duplicates:
                await session.delete(row)
        # Release the duplicate SL's unique key before moving the surviving row.
        await session.flush()
        await session.execute(update(model).where(owner == old).values({owner: new}))


# A pre-2A database still uses numeric queue owners. Run this handler only when
# the database advertises the new subject foreign keys.
register_merge_handler(tuple(model.__table__ for model in QUEUE_MODELS), merge_registrations)


async def merge_reminders(session, old, new, kind):
    # Stable row IDs also allow an in-flight receipt to settle after a merge.
    owner = BattleReminder.group_uuid if kind == "group" else BattleReminder.user_uuid
    await session.execute(update(BattleReminder).where(owner == old).values({owner: new}))


register_merge_handler((BattleReminder.__table__,), merge_reminders)


def file_target(path):
    from ..storage import CLANBATTLE_DATA_DIR

    path = Path(path)
    if path.name not in {"clanbattle.json", "member_links.json"} or path.parent.parent != CLANBATTLE_DATA_DIR:
        return False
    key = path.parent.name
    if key.isascii() and key.isdecimal():
        return True
    from uuid import UUID

    try:
        return str(UUID(key)) == key
    except ValueError:
        return False


async def _file_owner(session, path):
    path = Path(path)
    group = path.parent.name
    if group.isdecimal():
        return await import_group(session, group, path.parent.parent)
    return await active(session, group, "group")


async def _visible_links(session, owner, *, numbers):
    if not numbers:
        return await member_links(session, owner)
    # Legacy consumers can only address registrations with a proven OneBot alias.
    query = (
        select(ProviderAlias.external, BattleMember.game_uid)
        .join(BattleMember, BattleMember.user_uuid == ProviderAlias.subject)
        .where(
            BattleMember.group_uuid == owner,
            ProviderAlias.provider == "onebot",
            ProviderAlias.kind == "user",
            ProviderAlias.scope == "",
        )
    )
    return dict((await session.execute(query)).all())


class EditableConfig(dict):
    """Keep the read version for legacy callers that edit a group configuration in place."""

    def __init__(self, body):
        super().__init__(body)
        self.original = deepcopy(body)


async def read_file(session, path):
    path = Path(path)
    owner = await _file_owner(session, path)
    if path.name == "clanbattle.json":
        return EditableConfig(await group_config(session, owner))
    return await _visible_links(session, owner, numbers=path.parent.name.isdecimal())


async def write_file(session, path, value, *, expected=None):
    path = Path(path)
    owner = await _file_owner(session, path)
    if path.name == "clanbattle.json":
        profile = await session.get(BattleProfile, owner)
        if profile is None:
            session.add(BattleProfile(owner=owner, config=dict(value)))
        else:
            if isinstance(value, EditableConfig) and profile.config not in (value.original, value):
                raise IdentityConflict("群配置已变化，请重新读取后再保存")
            profile.config = dict(value)
        return
    numbers = path.parent.name.isdecimal()
    old = await _visible_links(session, owner, numbers=numbers)
    if expected is not None and old != expected:
        raise IdentityConflict("成员登记已变更，请刷新")
    changed = {str(k) for k in set(old) | set(value) if old.get(k) != value.get(k)}
    users = {}
    for k in sorted(changed):
        if numbers and not (k.isascii() and k.isdecimal()):
            raise IdentityConflict("成员 QQ 格式有误")
        users[k] = (
            await resolve(session, ProviderKey.onebot("user", k))
            if numbers
            else await active(session, k, "user")
        )
    if users:
        await session.execute(
            delete(BattleMember).where(
                BattleMember.group_uuid == owner, BattleMember.user_uuid.in_(users.values())
            )
        )
    registered = set((await member_links(session, owner)).values())
    for k, user in users.items():
        if k in value:
            game = str(value[k])
            if game in registered:
                raise IdentityConflict("游戏 UID 已有其他成员登记")
            registered.add(game)
            session.add(BattleMember(group_uuid=owner, user_uuid=user, game_uid=game))
    await session.flush()


async def register_game_member(session, group, user, game_uid, event_id):
    owner = await active(session, group, "group")
    user = await active(session, user, "user")
    existing = await session.get(BattleMember, (owner, user))
    if game_uid is None:
        if existing is None:
            raise IdentityConflict("该成员尚未登记")
        await session.delete(existing)
        return "已取消会战成员登记。"
    from .reports import member_roster

    cfg = await group_config(session, owner)
    if cfg.get("clan_battle_id") != event_id:
        raise IdentityConflict("名册尚未绑定本期，请开启出刀监控刷新。")
    roster = member_roster(cfg)
    if game_uid not in roster:
        raise IdentityConflict("游戏ID不在当前群名册，请开启出刀监控刷新名册后重试。")
    if existing is not None and existing.game_uid != game_uid:
        raise IdentityConflict("该成员已登记其他游戏ID，请先取消旧登记。")
    if existing is None:
        other = await session.scalar(
            select(BattleMember.user_uuid).where(
                BattleMember.group_uuid == owner, BattleMember.game_uid == game_uid
            )
        )
        if other is not None:
            raise IdentityConflict("该游戏ID已由其他成员登记。")
        session.add(BattleMember(group_uuid=owner, user_uuid=user, game_uid=game_uid))
    return f"已登记会战成员 {roster[game_uid]}（游戏ID {game_uid}）。"
