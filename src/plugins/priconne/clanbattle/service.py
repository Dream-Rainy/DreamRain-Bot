"""会战查询、人员登记及可追溯纠错；QQ和Web共用。"""
import os
import asyncio
import time
from datetime import datetime

from fastapi import HTTPException
from nonebot import logger

from .sql import RecordDao, group_write_lock, data_version, game_day_start
from .reports import status_data, daily_data, snapshot_bosses, carry_inventory_members, carry_inventory_text
from .review import build_review, member_data, range_data


async def editor_context(group_id):
    from . import get_period, load_config, clan_path
    period = await get_period(now=int(time.time()))
    config = await load_config(os.path.join(clan_path, str(group_id), "clanbattle.json")) or {}
    return period, config


async def report_member_links(group_id):
    from . import load_config, clan_path
    path = os.path.join(clan_path, str(group_id), "member_links.json")
    raw = await load_config(path)
    if not isinstance(raw, dict) and os.path.isfile(path):
        raise HTTPException(503, "身份登记文件无法读取；未覆盖已有登记。")
    return raw if isinstance(raw, dict) else {}


def _link_version(period, config, links):
    return data_version([period.id, config.get("clan_battle_id"), config.get("member_by_id", config.get("member")), links])


def _edit_links(period, config, links, account, qq, uid, expected, period_id):
    from .dispatch import register_member_link
    from .reports import member_roster
    if period_id is not None and period.id != period_id:
        raise HTTPException(409, "会战期次已变化，请刷新")
    if expected is not None and expected != _link_version(period, config, links):
        raise HTTPException(409, "成员关联或名册已变化，请刷新")
    if uid is None:
        if account not in links:
            raise HTTPException(409, "该用户尚未登记会战成员。")
        updated = dict(links)
        updated.pop(account)
        return updated, f"已取消用户 {qq}的会战成员登记。"
    if config.get("clan_battle_id") != period.id:
        raise HTTPException(409, "名册尚未绑定本期，请开启出刀监控刷新。")
    roster = member_roster(config)
    try:
        updated = register_member_link(links, roster, account, uid)
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    return updated, f"已登记用户 {qq} ↔ {roster[str(uid)]}（游戏ID {uid}）。\n仅登记身份对应，不需要账号密码。"


async def change_member_link(bot, group_id, qq, uid, *, actor, admin, expected=None, period_id=None, group_number=None):
    from . import clan_path, get_period, ownership, sql, write_config
    from src.plugins.platform_adapter.identity import verified_user
    qq, actor = str(qq), str(actor)
    from src.plugins.management.session import group_identifier
    from src.plugins.platform_adapter.legacy import OfficialGroupMembers
    try:
        target = group_identifier(qq)
    except ValueError:
        raise HTTPException(422, "请输入有效 QQ 号或用户 UUID") from None
    if not isinstance(target, int) or not actor.isdecimal():
        try:
            async with sql.get_session() as db, db.begin():
                qq = (await verified_user(db, number=qq) if isinstance(target, int)
                      else await ownership.active(db, target, "user"))
                actor = (await verified_user(db, number=actor) if actor.isdecimal()
                         else await ownership.active(db, actor, "user"))
        except ownership.IdentityConflict as exc:
            raise HTTPException(422, "找不到该用户 UUID") from exc
    if qq != actor and not admin:
        raise HTTPException(403, "代他人操作会战成员登记需要群管理员权限。")
    if uid is not None and qq != actor:
        try:
            address = qq if isinstance(bot, OfficialGroupMembers) else int((await user_numbers([qq]))[qq])
            member = await bot.get_group_member_info(group_id=group_number or group_id, user_id=address, no_cache=True)
            if str(member.get("user_id")) != str(address):
                raise ValueError()
        except Exception:
            raise HTTPException(403, "无法核验该QQ属于本群，未变更关联。")
    try:
        async with group_write_lock(group_id):
            path = os.path.join(clan_path, str(group_id), "member_links.json")
            if ownership.file_target(path):
                period = await get_period(now=int(time.time()))
                async with sql.get_session() as session, session.begin():
                    room = (await ownership.import_group(session, group_id, clan_path) if ownership.is_onebot_number(group_id)
                            else await ownership.active(session, group_id, "group"))
                    user = (await verified_user(session, number=qq) if qq.isdecimal()
                            else await ownership.active(session, qq, "user"))
                    config = await ownership.group_config(session, room)
                    links = await ownership.member_links(session, room)
                    updated, message = _edit_links(period, config, links, user, qq, uid, expected, period_id)
                    await ownership.write_file(session, os.path.join(clan_path, room, "member_links.json"), updated, expected=links)
            else:
                period, config = await editor_context(group_id)
                links = await report_member_links(group_id)
                updated, message = _edit_links(period, config, links, qq, qq, uid, expected, period_id)
                await write_config(path + ".tmp", updated)
                os.replace(path + ".tmp", path)
    except ownership.IdentityConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except OSError:
        raise HTTPException(503, "身份登记保存失败，请重试；原登记已保留。")
    logger.info(f"Clanbattle identity: actor={actor}, group={group_id}, qq={qq}, linked={uid is not None}")
    return {"message": message}


async def user_numbers(users):
    """Verified OneBot aliases for the UUIDs in one report, plus numeric legacy inputs."""
    from . import ownership, sql
    numbers = {user: str(user) for user in users if ownership.is_onebot_number(user)}
    subjects = set(users) - numbers.keys()
    if subjects:
        alias = ownership.ProviderAlias
        async with sql.get_session() as session:
            numbers.update((await session.execute(sql.select(alias.subject, alias.external).where(
                alias.kind == "user", alias.provider == "onebot", alias.scope == "", alias.subject.in_(subjects)
            ))).all())
    return numbers


async def member_display_names(bot, group_number, users, links, config, numbers, *, event=None, fallbacks=None):
    from src.plugins.platform_adapter.identity import official_group_member_names
    from src.plugins.platform_adapter.legacy import OfficialGroupMembers
    from .reports import member_roster
    roster = member_roster(config)
    names = {user: roster.get(str(links.get(str(user)))) or (fallbacks or {}).get(user) or "群成员" for user in users}
    if event is not None:
        return await official_group_member_names(bot._bot, event, users, fallbacks=names)
    if isinstance(bot, OfficialGroupMembers) and bot.group_openid:
        return await official_group_member_names(bot.bot, bot.group_openid, users, fallbacks=names)
    if bot is None:
        return names
    for user in users:
        if user not in numbers:
            continue
        try:
            member = await bot.get_group_member_info(group_id=group_number, user_id=int(numbers[user]))
        except Exception:
            continue
        if str(member.get("user_id", numbers[user])) == numbers[user]:
            names[user] = member.get("card") or member.get("nickname") or names[user]
    return names


async def queue_entries(group_id, period, config, *, now=None):
    from . import ownership
    from .sql import get_session, select, Apply, Tree, Subscribe
    now = int(time.time()) if now is None else int(now)
    if config.get("clan_battle_id") != period.id or not period.active(now):
        return []
    entries = []
    async with get_session() as session:
        room = await ownership.queue_read_group(session, group_id)
        for kind, model in (("apply", Apply), ("tree", Tree), ("subscribe", Subscribe)):
            query = (select(model, ownership.ProviderAlias.external)
                     .outerjoin(ownership.ProviderAlias, ownership.queue_user_alias(model))
                     .where(model.group_uuid == room).order_by(model.id))
            for row, qq in await session.execute(query):
                if kind != "subscribe" and not period.start <= row.time < min(period.end, now + 1):
                    continue
                data = {col.name: getattr(row, col.name) for col in model.__table__.columns}
                entries.append(dict(id=row.id, kind=kind, qq=qq, user_uuid=row.user_uuid, boss=row.boss,
                                    text=row.text, value=row.lap if kind == "subscribe" else row.time,
                                    expected=data_version(data)))
    return entries


def describe_entries(entries, names, snapshot, online, now, period):
    from .reports import declared_applications, declaration_text, decode_declaration
    queues = {}
    for entry in entries:
        queue = queues.setdefault(entry["boss"], {"apply": [], "tree": [], "subscribe": []})
        queue[entry["kind"]].append((entry["user_uuid"], entry["value"], entry["text"]))
    bosses = snapshot_bosses(snapshot) or []
    applications = declared_applications(bosses, queues, now, online, period.id)
    labels = {(boss, r["uid"], r["time"], r["text"]): r["issue"] or ("有效申报" if r["counted"] else "相同申报，合计一刀")
              for boss, rows in applications.items() for r in rows if r["declaration"]}
    for entry in entries:
        user, text = entry["user_uuid"], entry["text"]
        status = ""
        if entry["kind"] == "apply":
            key = entry["boss"], user, entry["value"], text
            status = labels.get(key, "")
            if not bosses and decode_declaration(text):
                status = "现场待核验"
        entry.update(display_name=names[user], description=declaration_text(text), status=status)


async def remove_registration(group_id, period_id, kind, record_id, expected, *, actor):
    from . import get_period, ownership
    from .sql import get_session, select, Apply, Tree, Subscribe
    model = {"apply": Apply, "tree": Tree, "subscribe": Subscribe}.get(kind)
    if model is None:
        raise HTTPException(422, "登记类型不正确")
    async with group_write_lock(group_id):
        async with get_session() as session, session.begin():
            room = await ownership.queue_owner(session, "group", group_id)
            now = int(time.time())
            period = await get_period(now=now)
            config = await ownership.group_config(session, room)
            if period.id != period_id or config.get("clan_battle_id") != period.id or not period.active(now):
                raise HTTPException(409, "期次或登记状态已变化，请刷新")
            result = await session.execute(select(model).where(model.id == record_id, model.group_uuid == room).with_for_update())
            row = result.scalar_one_or_none()
            if row is None:
                raise HTTPException(409, "登记已改变，请刷新")
            data = {col.name: getattr(row, col.name) for col in model.__table__.columns}
            if expected != data_version(data) or (kind != "subscribe" and not period.start <= row.time < min(period.end, now + 1)):
                raise HTTPException(409, "登记已改变，请刷新")
            await session.delete(row)
    logger.info(f"Clanbattle registration removed: actor={actor}, group={group_id}, kind={kind}, id={record_id}")
    return {"message": "登记已清理"}


async def battle_group(group_number):
    from src.plugins.platform_adapter import identity
    from src.plugins.platform_adapter.identity import verified_group
    from src.qq_identity import OfficialIdentity, store_ready
    from . import ownership, sql
    async with sql.get_session() as session, session.begin():
        if ownership.is_onebot_number(group_number):
            group = await verified_group(session, number=str(group_number))
        else:
            group = await ownership.active(session, group_number, "group")
            if store_ready():
                qq_rows = (
                    await session.execute(
                        sql.select(
                            ownership.ProviderAlias.scope,
                            ownership.ProviderAlias.external,
                        ).where(
                            ownership.ProviderAlias.kind == "group",
                            ownership.ProviderAlias.provider == "qq",
                            ownership.ProviderAlias.subject == group,
                        )
                    )
                ).all()
                for scope, external in qq_rows:
                    app_id = identity._scope_app(scope)
                    if app_id and external:
                        group = await verified_group(
                            session, who=OfficialIdentity(app_id, "", str(external))
                        )
                        break
        await ownership.import_subject_history(session, group)
        return group


async def people_data(group_id, bot=None, group_number=None):
    if str(group_id).isdecimal():
        group_number, group_id = int(group_id), await battle_group(group_id)
    async with group_write_lock(group_id):
        period, config = await editor_context(group_id)
        info = freshness(period)
        now = info["as_of"]
        links = await report_member_links(group_id)
        entries = await queue_entries(group_id, period, config, now=now)
        raw = await RecordDao(group_id, period).get_settlement_records(period.start, min(period.end, int(now) + 1)) if period.active(now) else []
    users = set(links) | {entry["user_uuid"] for entry in entries}
    numbers = await user_numbers(users)
    names = await member_display_names(bot, group_number, users, links, config, numbers)
    snapshot, online = await report_context(group_id, now, period)
    describe_entries(entries, names, snapshot, online, now, period)
    return await asyncio.to_thread(_people_snapshot, period, config, links, entries, raw, info, numbers, names)


def _people_snapshot(period, config, links, entries, raw, info, numbers, names):
    from .dispatch import member_link_rows
    from .reports import member_roster, daily_members
    from .settlement import analyse_records, format_knife_count
    now = info["as_of"]
    roster = member_roster(config) if config.get("clan_battle_id") == period.id else {}
    rows = [row for row in analyse_records(raw) if max(period.start, game_day_start(now)) <= row["time"] < min(period.end, int(now) + 1)]
    counts = {p["pcrid"]: p for p in daily_members(rows, roster)}
    inventories = {p["pcrid"]: carry_inventory_text(p["inventory"]) for p in carry_inventory_members(rows, config, int(now), period)} if period.active(now) else {}
    result = member_link_rows(links, roster, numbers)
    registrations = {}
    for entry in entries:
        user = entry["user_uuid"]
        registrations.setdefault(user, []).append(entry)
    for member in result:
        users = member["user_uuids"] = member.pop("users")
        stats = counts.get(member["pcrid"], {})
        member.update(display_name=names[users[0]] if len(users) == 1 else member["name"],
                      knife=stats.get("knife", 0) if period.active(now) else None, pending=stats.get("pending", 0),
                      knife_label=(format_knife_count(stats["knife_bounds"]) if stats.get("latest") else "暂无记录")
                      if period.active(now) else "—",
                      normal_starts=stats.get("normal_starts") if stats.get("latest") else None,
                      inventory=list(inventories.get(member["pcrid"], ("—", "当前不在活动期"))),
                      registrations=[entry for user in users for entry in registrations.pop(user, [])])
    for user, items in registrations.items():
        result.append(dict(pcrid="—", name=names[user], display_name=names[user],
                           qq=[numbers[user]] if user in numbers else [], user_uuids=[user], state="unbound",
                           knife=0, pending=0, knife_label="—", normal_starts=None,
                           inventory=["—", "身份待关联"], registrations=items))
    return dict(items=result, period_id=period.id, version=_link_version(period, config, links), freshness=info)


def record_view(row, *, history=False):
    from .settlement import facts, uncertain
    from .period import GAME_TZ
    meta = facts(row)
    value = {key: row.get(key) for key in ("id", "name", "lap", "boss", "battle_log_id", "damage", "effective_damage", "remain_time", "battle_time", "raw_flag", "flag", "kind_status", "kind_issue", "carry_source_id", "carry_source_ids")}
    value.update(pcrid=str(row["pcrid"]), time=row["time"], time_text=datetime.fromtimestamp(row["time"], GAME_TZ).strftime("%m-%d %H:%M:%S"),
                 manual_flag=meta.get("manual_flag"), manual_source=meta.get("manual_source"), pending=uncertain(row),
                 revision=meta.get("correction_revision", 0), day_start=game_day_start(row["time"]))
    if history:
        value["history"] = list(meta.get("correction_history", []))[-20:]
    return value


async def record_rows(group_id):
    period, config = await editor_context(group_id)
    rows = await RecordDao(group_id, period).get_report_records(period.start, min(period.end, int(time.time()) + 1))
    return period, rows


async def record_detail(group_id, record_id):
    from .settlement import _order, _ordered
    period, rows = await record_rows(group_id)
    row = next((r for r in rows if r["id"] == record_id), None)
    if row is None:
        raise HTTPException(404, "未找到本群本期记录")
    options = [record_view(r) for r in rows if str(r["pcrid"]) == str(row["pcrid"])
               and game_day_start(r["time"]) == game_day_start(row["time"])
               and (r["time"] < row["time"] or r["time"] == row["time"] and _ordered([r, row]) and _order(r) < _order(row))]
    return dict(record=record_view(row, history=True), sources=options, period_id=period.id)


async def change_record(group_id, record_id, flag, source, reason, *, actor, expected=None, period_id=None, commit=False):
    from .reports import daily_members
    from .settlement import format_knife_count
    period, config = await editor_context(group_id)
    if period_id != period.id:
        raise HTTPException(409, "会战期次已变化，请刷新")
    try:
        result = await RecordDao(group_id, period).correct_record(record_id, flag, source=source, actor=str(actor),
                    reason=reason, expected=expected, commit=commit)
    except KeyError:
        raise HTTPException(404, "未找到本群本期记录")
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    def day_view(rows):
        rows = [r for r in rows if str(r["pcrid"]) == result["pcrid"] and game_day_start(r["time"]) == result["day_start"]]
        rows.sort(key=lambda r: (r["time"], r["id"]))
        display = daily_members(rows, {})
        counts = display[0] if display else None
        inventory = rows[-1]["carry_inventory"] if rows else {}
        return dict(records=[record_view(r) for r in rows], knife=counts["knife"] if counts else 0,
                    knife_label=format_knife_count(counts["knife_bounds"]) if counts else "暂无记录",
                    normal_starts=counts["normal_starts"] if counts else None,
                    inventory=carry_inventory_text(inventory), status=inventory.get("status"), issue=inventory.get("reason"))
    return dict(version=result["version"], before=day_view(result["before"]), after=day_view(result["after"]), saved=result["saved"])


async def _settings_key(group_id, settings):
    from src.platform_identity import active
    from src.plugins.platform_adapter import identity
    from src.qq_identity import group_by_number, store_ready

    key = str(group_id)
    if key.isdecimal():
        if key in settings or not settings or not store_ready() or not await group_by_number(key):
            return key
        async with identity.get_session() as db, db.begin():
            room = await identity.verified_group(db, number=key)
        return room if room in settings else key
    async with identity.get_session() as db:
        room = await active(db, key, "group", lock=False)
        number = await identity.provider_address(db, room, "group", "onebot", "")
    if number and (number in settings or room not in settings):
        return number
    return room


async def push_settings(group_id):
    from . import _load_push_settings, _push_lock
    async with _push_lock:
        settings = await _load_push_settings()
        profile = settings.get(await _settings_key(group_id, settings), {})
        return {"broadcast": profile.get("broadcast", True), "rankline": profile.get("rankline", False)}


async def update_push_settings(group_id, self_id, changes, *, expected=None, actor=""):
    from . import _load_push_settings, _push_lock, save_json, clan_path
    if not changes or set(changes) - {"broadcast", "rankline"} or any(type(v) is not bool for v in changes.values()):
        raise HTTPException(422, "仅可修改播报与档线订阅开关")
    async with _push_lock:
        settings = await _load_push_settings()
        key = await _settings_key(group_id, settings)
        profile = dict(settings.get(key, {}))
        current = {"broadcast": profile.get("broadcast", True), "rankline": profile.get("rankline", False)}
        if expected is not None and expected != current:
            raise HTTPException(409, "设置已发生变化，请刷新后重试")
        profile.update(changes)
        profile["self_id"] = str(self_id)
        updated = {**settings, key: profile}
        await save_json(os.path.join(clan_path, "push_settings.json"), updated)
        settings.clear()
        settings.update(updated)
    logger.info(f"Clanbattle settings: actor={actor}, group={group_id}, before={current}, changes={changes}")
    return {**current, **changes}


async def monitor_group(group_id):
    """Locate the monitor started by the legacy game client for this group."""

    if isinstance(group_id, str) and not group_id.isdecimal():
        from src.platform_identity import ProviderAlias, active
        from . import sql
        async with sql.get_session() as session, session.begin():
            owner = await active(session, group_id, "group", lock=False)
            number = await session.scalar(sql.select(ProviderAlias.external).filter_by(
                kind="group", provider="onebot", scope="", subject=owner))
        if number:
            return int(number)
    return group_id


async def report_context(group_id, now, period=None):
    return await monitor_context(await monitor_group(group_id), now, period)


async def monitor_context(group_id, now, period):
    from . import run_group, run_path, clanbattle_info, load_config

    from .. import monitor_accounts

    row = await monitor_accounts.monitor_for(group_id)
    if row is not None:
        snapshot = dict(row.snapshot)
        updated = snapshot.get("time", 0)
        if period and (not period.start <= updated < period.end or snapshot.get("clan_battle_id") not in (None, period.id)):
            snapshot = {}
        if row.wanted and period and row.period != period.id:
            previous = f"第 {row.period} 期" if row.period else "未知期次"
            snapshot["monitor_reason"] = f"监控登记为{previous}，当前为第 {period.id} 期，请在本群重新开启出刀监控。"
        elif row.reason:
            snapshot["monitor_reason"] = row.reason
        if row.owner:
            snapshot.setdefault("monitor_owner_uuid", row.owner)
        online = bool(row.wanted and row.token and not row.reason and row.deadline > now and snapshot.get("time")
                      and 0 <= now - updated <= 120 and (period is None or period.id == row.period and period.active(now)))
        return snapshot, online
    info = run_group.get(group_id)
    if not isinstance(info, dict) or not isinstance(info.get("snapshot"), dict):
        saved = await load_config(run_path)
        info = saved.get(str(group_id), {}) if isinstance(saved, dict) else {}
    info = info if isinstance(info, dict) else {}
    snapshot = info.get("snapshot", {})
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    updated = snapshot.get("time", 0)
    if period is not None and (type(updated) not in (int, float) or not period.start <= updated < period.end
                              or snapshot.get("clan_battle_id") not in (None, period.id)):
        return {}, False
    clan = clanbattle_info.get(group_id)
    online = bool((period is None or period.active(now)) and clan and clan.loop_check
                  and (period is None or getattr(getattr(clan, "event", None), "id", period.id) == period.id)
                  and type(updated) in (int, float) and 0 <= now - updated <= 120)
    return snapshot, online


async def recheck_scene(group_id, monitor_id, monitor, period, *, at=None):
    from . import clan_path, clanbattle_info, load_config
    config = await load_config(os.path.join(clan_path, str(group_id), "clanbattle.json")) or {}
    now = int(time.time()) if at is None else at
    snapshot, online = await monitor_context(monitor_id, now, period)
    saved_period = config.get("clan_battle_id")
    online = online and monitor is clanbattle_info.get(monitor_id) and saved_period in (None, period.id)
    return now, snapshot, online, saved_period == period.id


def freshness(period):
    """A short read-cache lifetime, clipped at game-day and activity boundaries."""
    from .carryover import game_day_start
    now = time.time()
    boundary = game_day_start(now) + 86400
    if now < period.start:
        boundary = min(boundary, period.start)
    elif now < period.end:
        boundary = min(boundary, period.end)
    return dict(period_id=period.id, game_day=game_day_start(now), as_of=now,
                valid_until=min(now+10, boundary))


async def query_report(bot, group_id, view, now=None, *, group_number=None):
    from . import _read_report_queues, _dispatch_ready, load_config, get_period, clan_path, clanbattle_info
    if str(group_id).isdecimal():
        group_number, group_id = int(group_id), await battle_group(group_id)
    at = now
    now = int(time.time()) if now is None else now
    period = await get_period(now=now)
    config = await load_config(os.path.join(clan_path, str(group_id), "clanbattle.json")) or {}
    bound = config.get("clan_battle_id") == period.id
    if not bound:
        config = {"clan_battle_id": period.id}
    monitor_id = await monitor_group(group_id)
    monitor = clanbattle_info.get(monitor_id)
    snapshot, online = await monitor_context(monitor_id, now, period)
    bosses = snapshot_bosses(snapshot) if view in {"status", "queues"} else None
    needs_records = (view in {"members", "ranges"} or view == "daily" and period.active(now)
                     or view == "carryover" and period.active(now) and bound or view == "status" and bool(bosses))
    records = await RecordDao(group_id, period).get_report_records(period.start, min(period.end, now + 1)) if needs_records and now >= period.start else []
    hint = "" if _dispatch_ready(snapshot, online, now, period) else "数据待核验，仅展示已保存记录。"
    def finish(data):
        if isinstance(data, str):
            data = dict(title="会战报表", metadata="", cards=[], sections=[], note=data)
        return {**data, "freshness": freshness(period)}
    if view == "daily":
        return finish(daily_data(records, config, now, period, hint))
    if view in {"members", "ranges"}:
        data = build_review(records, config, now, period, group_id)
        return finish(member_data(data) if view == "members" else range_data(data))
    if view == "carryover":
        rows = [[m["name"], *carry_inventory_text(m["inventory"])] for m in carry_inventory_members(records, config, now, period)] if period.active(now) and bound else []
        return finish(dict(title="补偿库存", metadata=period.label(now), cards=[], sections=[("", ["成员", "确定库存", "待核验"], rows, [300, 400, 600])], note=hint or "按已结算记录推断"))
    if view == "queues":
        entries = await queue_entries(group_id, period, config, now=now) if bound else []
        links = await report_member_links(group_id)
        numbers = {e["user_uuid"]: e["qq"] for e in entries if e["qq"]}
        users = {e["user_uuid"] for e in entries}
        names = await member_display_names(bot, group_number or monitor_id, users, links, config, numbers)
        now, snapshot, online, still_bound = await recheck_scene(group_id, monitor_id, monitor, period, at=at)
        if not still_bound or not period.active(now):
            entries = []
        describe_entries(entries, names, snapshot, online, now, period)
        rows = []
        for entry in entries:
            name = entry["display_name"]
            if entry["qq"]:
                name += f" (QQ {entry['qq']})"
            kind, value = entry["kind"], entry["value"]
            rows.append([f"{entry['boss']}王", {"apply":"申请", "tree":"挂树", "subscribe":"预约"}[kind], name,
                         f"{value}周目" if kind == "subscribe" else f"{max(0, now-value)//60}分钟",
                         entry["description"], entry["status"]])
        return finish(dict(title="登记队列", metadata=period.label(now), cards=[], items=entries,
                           sections=[("", ["目标", "类型", "成员", "周目/时长", "留言", "申报状态"],
                                      rows, [100,100,250,200,400,200])],
                           note="" if online else "监控离线，登记仅供核对。"))
    if view != "status":
        raise HTTPException(404, "报表不存在")
    queues = await _read_report_queues(group_id, [b["order"] for b in bosses]) if online and bound and bosses else {}
    owner = snapshot.get("monitor_owner_uuid")
    monitor_name = None
    if owner:
        links = await report_member_links(group_id)
        names = await member_display_names(bot, group_number or monitor_id, {owner}, links, config,
                                           await user_numbers({owner}), fallbacks={owner: snapshot.get("monitor_name")})
        monitor_name = names[owner]
    now, snapshot, online, still_bound = await recheck_scene(group_id, monitor_id, monitor, period, at=at)
    return finish(status_data(snapshot, online, now, period, group_number or group_id,
                              queues if online and still_bound else {}, records=records,
                              monitor_name=monitor_name if snapshot.get("monitor_owner_uuid") == owner else None,
                              config=config if bound and still_bound else None))
