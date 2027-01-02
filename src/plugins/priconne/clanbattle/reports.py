"""会长调度报表；所有时间使用游戏日的 UTC+8 口径。"""

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import json
import math
import re
from statistics import median

from ..util.tools import lap2stage
from .base import float2int, format_bignum, format_time
from .render import _report_image
from .sql import pcr_date
from .settlement import attack_counts, format_knife_count, uncertain
from .carryover import analyse_day, coverage_complete, game_day_start

GAME_TZ = timezone(timedelta(hours=8))
DECLARATION_PREFIX = "[出刀申报]"


def parse_declaration_input(text):
    if text.startswith(DECLARATION_PREFIX):
        raise ValueError("请使用申请出刀的伤害申报格式。")
    if not re.match(r"^(?:完整(?:\s|$)|补偿(?:[0-9]|\s|$))", text):
        return None
    match = re.fullmatch(r"(完整|补偿([0-9]{1,2})秒)\s+([0-9]{1,10})(?:万|[wW])(?:\s+(.{1,200}))?", text)
    if not match:
        raise ValueError("申报格式：申请出刀 3 完整 1000万 [留言]，或申请出刀 3 补偿60秒 450万 [留言]。")
    seconds = int(match[2]) if match[2] else 90
    damage = int(match[3]) * 10000
    if not 1 <= seconds <= 90 or damage <= 0:
        raise ValueError("伤害须为正整数万，补偿时长须为1–90秒。")
    return {"kind": "comp" if match[2] else "full", "seconds": seconds,
            "damage": damage, "note": match[4] or ""}


def encode_declaration(declaration):
    return DECLARATION_PREFIX + json.dumps(declaration, ensure_ascii=False, separators=(",", ":"))


def decode_declaration(text):
    if not isinstance(text, str) or not text.startswith(DECLARATION_PREFIX):
        return None
    try:
        value = json.loads(text[len(DECLARATION_PREFIX):])
        if not isinstance(value, dict):
            return None
        if any(type(value.get(key)) is not int or value[key] <= 0
               for key in ("event", "lap", "hp", "damage", "seconds")):
            return None
        if value.get("kind") not in ("full", "comp") or not 1 <= value["seconds"] <= 90:
            return None
        if value["kind"] == "full" and value["seconds"] != 90:
            return None
        if not isinstance(value.get("note"), str) or len(value["note"]) > 200:
            return None
        return value
    except (ValueError, TypeError):
        return None


def declaration_text(text):
    declared = decode_declaration(text)
    if declared is None:
        return text.strip() or "无留言"
    kind = "完整90秒" if declared["kind"] == "full" else f"补偿{declared['seconds']}秒"
    return (f"{declared['lap']}周目 {kind} {format_bignum(declared['damage'])}"
            + (f"｜{declared['note']}" if declared["note"] else ""))


def _member_order(uid):
    # Legacy report callers receive QQ numbers and, for unlinked members, UUID strings.
    return isinstance(uid, str), uid


def group_label(group):
    return f"群{group}" if str(group).isdecimal() else "本群"


def _applicant_name(uid, names):
    if not str(uid).isdecimal():
        return names.get(uid, "群成员")
    name = names.get(uid, f"QQ {uid}")
    return f"{name} (QQ {uid})" if name != f"QQ {uid}" else name


def format_timestamp(value):
    try:
        if not value or isinstance(value, bool) or value <= 0:
            return "未知"
        return datetime.fromtimestamp(value, GAME_TZ).strftime("%m-%d %H:%M:%S")
    except (TypeError, ValueError, OverflowError, OSError):
        return "未知"


def member_roster(config):
    if not isinstance(config, dict):
        return {}
    by_id = config.get("member_by_id")
    if isinstance(by_id, dict):
        return {str(uid): str(name) for uid, name in by_id.items() if str(uid).isdigit()}
    legacy = config.get("member", {})
    if not isinstance(legacy, dict):
        return {}
    return {str(uid): str(name) for name, uid in legacy.items() if str(uid).isdigit()}


def report_status(snapshot, online, now):
    updated = snapshot.get("time", 0)
    synced = snapshot.get("records_synced_at", 0)
    lines = [
        f"监控：{'在线' if online else '离线/状态过期'}｜生成：{format_timestamp(now)}",
        f"游戏状态刷新：{format_timestamp(updated)}",
        f"战绩成功同步：{format_timestamp(synced)}",
    ]
    if snapshot.get("record_sync_ok") is False:
        lines.append("战绩采集异常，数据可能缺失，请核验。")
    elif not online or format_timestamp(synced) == "未知":
        lines.append("战绩同步状态待核验，仅展示已保存的数据。")
    elif now - synced > 120:
        lines.append("战绩已超过2分钟未成功同步，未完成量需核验。")
    return "\n".join(lines)


def boss_snapshot(clan_info, now):
    return [
        {"order": boss.order, "lap_num": boss.lap_num, "stage": boss.stage,
         "current_hp": boss.current_hp, "max_hp": boss.max_hp,
         "available": boss.check_available(clan_info.lap_num, clan_info.period),
         "fighter_num": boss.fighter_num if (
             boss.fighter_lap == boss.lap_num and 0 <= now - boss.fighter_updated_at <= 120
         ) else None}
        for boss in clan_info.boss
    ]


def snapshot_bosses(snapshot):
    bosses = snapshot.get("bosses")
    if not isinstance(bosses, list) or len(bosses) != 5:
        return None
    for boss in bosses:
        if not isinstance(boss, dict):
            return None
        if any(type(boss.get(key)) is not int or boss[key] < 0
               for key in ("order", "lap_num", "current_hp", "max_hp")):
            return None
        if not isinstance(boss.get("stage"), str) or type(boss.get("available")) is not bool:
            return None
        fighters = boss.get("fighter_num")
        if fighters is not None and (type(fighters) is not int or fighters < 0):
            return None
    if {boss["order"] for boss in bosses} != {1, 2, 3, 4, 5}:
        return None
    return sorted(bosses, key=lambda boss: boss["order"])


def _mix_color(first, second, amount):
    channels = [round(int(first[index:index + 2], 16) * (1 - amount) + int(second[index:index + 2], 16) * amount)
                for index in (1, 3, 5)]
    return "#" + "".join(f"{channel:02x}" for channel in channels)


def boss_hp_cell(boss, typical, ready, fallback="待核验"):
    hp, maximum = boss["current_hp"], boss["max_hp"]
    color, zone = "#8793A6", fallback
    if not hp:
        zone = "已击破"
    elif not maximum:
        zone = "总血量未知"
    elif ready and typical:
        ratio = hp / typical
        if ratio > 3:
            color, zone = "#22C55E", "健康"
        elif ratio > 2:
            color, zone = _mix_color("#14B8A6", "#06B6D4", 3 - ratio), "准备合刀"
        elif ratio > 1:
            color, zone = _mix_color("#3B82F6", "#8B5CF6", 2 - ratio), "建议合刀"
        elif ratio == 1:
            color, zone = "#8B5CF6", "收尾参考"
        else:
            color, zone = "#EF4444", "烂尾"
    label = f"{format_bignum(hp)} / {format_bignum(maximum)} · {hp/maximum:.1%}" if maximum else "血量未知"
    caption = zone + (f" · 中位{format_bignum(int(typical))}" if typical else "")
    return dict(type="hp", label=label, caption=caption, color=color, zone=zone,
                ratio=hp / maximum if maximum else 0)


def status_data(snapshot, online, now, period, group_id, queues=None, names=None, details=False,
                records=None, monitor_name=None, *, config=None):
    reason = snapshot.get("monitor_reason", "")
    updated = snapshot.get("time", 0)
    if (type(updated) not in (int, float) or not period.start <= updated < period.end
            or snapshot.get("clan_battle_id") not in (None, period.id)):
        snapshot, updated = {}, 0
    live = bool(snapshot and online and period.active(now) and 0 <= now - updated <= 120)
    bosses = snapshot_bosses(snapshot)
    queues = {order: {kind: [row for row in queue[kind] if period.start <= row[1] < min(period.end, now + 1)]
                      for kind in ("apply", "tree")}
              for order, queue in (queues or {}).items()} if live and bosses else {}
    names = names or {}
    applications = declared_applications(bosses or [], queues, now, live, period.id)
    synced = snapshot.get("records_synced_at", 0)
    if type(synced) not in (int, float) or not period.start <= synced <= now:
        synced = 0
    sync_issue = ("采集异常" if snapshot.get("record_sync_ok") is False else
                  "待核验" if not synced or not live or snapshot.get("record_sync_ok") is not True else
                  "同步过期" if now - synced > 120 else "正常")
    activity = "未开始" if now < period.start else "已结束" if now >= period.end else f"第{period.days(now)}/5天"
    monitor_qq = snapshot.get("monitor_qq_id")
    if not monitor_name:
        monitor_name = snapshot.get("monitor_name") or (f"QQ {monitor_qq}" if type(monitor_qq) is int and monitor_qq > 0 else "未知")
    records = [row for row in records or [] if period.start <= row["time"] < min(period.end, now + 1)]
    sections = [("", ["监控人" if live else "上次监控人", "游戏状态刷新", "战绩成功同步"],
                 [[monitor_name, format_timestamp(updated), f"{format_timestamp(synced)} · {sync_issue}"]], [480, 440, 440])]
    if bosses:
        rows = []
        for boss in bosses:
            order = boss["order"]
            queue = queues.get(order)
            applies = applications.get(order, [])
            trees = queue["tree"] if queue is not None else []
            fighters = boss["fighter_num"] if live else None
            hp, maximum = boss["current_hp"], boss["max_hp"]
            available = boss["available"] and hp > 0
            state = "历史快照" if not live else "可挑战" if available else "暂不可挑战"
            issue = any(row["declaration"] is not None and row["issue"] for row in applies)
            if not live:
                hint = "现场待核验"
            elif fighters is not None and fighters >= 2:
                hint = "多人挑战，协调结算"
            elif trees:
                hint = "挂树待确认"
            elif issue:
                hint = "伤害申报需重确认"
            elif applies and fighters == 0 and available:
                hint = "有申请，待安排"
            elif fighters is None:
                hint = "挑战人数待刷新"
            else:
                hint = "登记待确认" if queue is None else "—"
            typical = full_damage_reference(records, boss)["median"]
            ready = live and sync_issue == "正常" and available and typical is not None
            fallback = ("历史血量" if not live else "同步待核验" if sync_issue != "正常" else
                        "暂不可挑战" if not available else "样本不足")
            rows.append([f"{order}王\n{boss['lap_num']}周目 · {boss['stage']}",
                         boss_hp_cell(boss, typical, ready, fallback),
                         state, fighters if fighters is not None else "未知",
                         len(applies) if queue is not None else "未知", len(trees) if queue is not None else "未知", hint])
        sections.append(("五王进度", ["目标", "剩余HP / 总HP", "状态", "挑战\n人数", "申请\n登记", "挂树\n登记", "待处理"],
                         rows, [180, 390, 155, 100, 100, 100, 335]))
    else:
        sections.append(("已保存进度" if snapshot else "本期进度", ["进度记录"],
                         [[snapshot.get("boss") or "暂无本期状态"]], [1360]))
    if details and queues:
        rows = []
        for boss in bosses:
            order = boss["order"]
            for row in applications[order]:
                label = (row["issue"] or ("有效伤害申报" if row["counted"] else "相同申报，合计一刀")) if row["declaration"] else "留言申请"
                elapsed = format_time(max(0, int(now - row["time"]))) or "0秒"
                rows.append([f"{order}王 · 申请", _applicant_name(row["uid"], names), f"已登记{elapsed}",
                             declaration_text(row["text"]) + "\n" + label])
            for uid, registered, text in queues.get(order, {}).get("tree", []):
                elapsed = format_time(max(0, int(now - registered))) or "0秒"
                rows.append([f"{order}王 · 挂树", _applicant_name(uid, names), f"已登记{elapsed}", declaration_text(text)])
        sections.append(("申请与挂树", ["登记", "成员", "时长", "内容 / 状态"],
                         rows or [["—", "暂无申请或挂树登记", "—", "—"]], [160, 300, 220, 680]))
    actions = []
    if now >= period.end:
        actions.append("会战已结束，发送【会战复盘】查看当期总结。")
    elif now < period.start:
        actions.append("活动尚未开始，开战后让监控人发送【出刀监控】。")
    elif not snapshot:
        actions.append("暂无本期状态，让监控人发送【出刀监控】刷新。")
    elif not live:
        issue = "状态已过期" if now - updated > 120 else "监控离线"
        actions.append(f"{issue}，让监控人发送【出刀监控】；先核验现场再排刀。")
    else:
        if sync_issue != "正常":
            actions.append(f"战绩{sync_issue}，请监控人核验；暂不按记录判断剩刀。")
        if not bosses:
            actions.append("旧版快照缺少现场人数与登记，等待监控刷新。")
        else:
            multiple = [str(b['order']) for b in bosses if b['fighter_num'] is not None and b['fighter_num'] >= 2]
            trees = [str(order) for order, queue in queues.items() if queue["tree"]]
            invalid = [str(order) for order, rows in applications.items()
                       if any(row["declaration"] is not None and row["issue"] for row in rows)]
            if multiple:
                actions.append(f"{'、'.join(multiple)}王多人挑战，先协调结算。")
            if trees:
                actions.append(f"{'、'.join(trees)}王有挂树，发送【查树】查看。")
            if invalid:
                actions.append(f"{'、'.join(invalid)}王申报待重确认，查看【boss状态】后重新【申请出刀】。")
        if not actions:
            actions.append("排刀与合刀看【会战指挥台】；成员出刀记录看【今日刀表】。")
    hints = actions[:2]
    if config is not None and period.active(now):
        if live and config.get("clan_battle_id") == period.id:
            hints.extend(_carry_inventory_hints(records, config, now, period, synced=sync_issue == "正常"))
        else:
            hints.append("补偿库存待核验，发送【剩余补偿】查看已保存记录。")
    sections.append(("提示", ["当前建议"], [[text] for text in hints], [1360]))
    start, end = datetime.fromtimestamp(period.start, GAME_TZ), datetime.fromtimestamp(period.end - 1, GAME_TZ)
    rank = snapshot.get("rank")
    monitor = ("在线" if live else "待刷新" if not snapshot else "历史" if not period.active(now) else
               "已过期" if now - updated > 120 else "离线")
    day_start = game_day_start(now)
    today = [row for row in records if row["time"] >= day_start] if period.active(now) else []
    played = "—"
    if today:
        counts = attack_counts(today)
        played = format_knife_count(counts["equivalent"] if counts else None)
    return dict(title="BOSS状态" if details else "会战状态", metadata=f"第{period.id}期｜{start:%m-%d}～{end:%m-%d}｜{group_label(group_id)}｜{format_timestamp(now)}", cards=[
        (activity, "活动进度"), (f"{rank}名" if type(rank) is int and rank > 0 else "—", "保存排名"),
        (played, "已出刀数"),
        (monitor, "监控状态")], sections=sections, note=reason)


def status_report(snapshot, online, now, period, group_id, queues=None, names=None, details=False,
                  records=None, monitor_name=None, config=None):
    data = status_data(snapshot, online, now, period, group_id, queues, names, details, records, monitor_name, config=config)
    return _report_image(data["title"], data["metadata"], data["cards"], data["sections"], data["note"]) if isinstance(data, dict) else data


def registration_report(kind, entries, names, now, period, group_id, snapshot=None, online=False, bound=True):
    subscriptions = kind == "subscribe"
    active = period.active(now)
    entries = entries if active and bound else {}
    snapshot = snapshot or {}
    updated = snapshot.get("time", 0)
    live = (online and active and type(updated) in (int, float)
            and period.start <= updated < period.end and 0 <= now - updated <= 120
            and snapshot.get("clan_battle_id") == period.id)
    bosses = snapshot_bosses(snapshot) if live else None
    laps = {boss["order"]: boss["lap_num"] for boss in bosses or []}
    registrations = [(order, uid, value, text) for order in range(1, 6)
                     for uid, value, text in entries.get(order, [])
                     if subscriptions or period.start <= value <= now and value < period.end]
    registrations.sort(key=lambda row: ((row[0], row[2]) if subscriptions else (row[2], row[0]), _member_order(row[1])))
    rows, expired = [], set()
    for order, uid, value, text in registrations:
        if subscriptions:
            current = laps.get(order)
            target = f"{value}周目" if value else (f"当前 · {current}周目" if current else "当前周目")
            if current is None:
                check = "待核验"
            elif value and value < current:
                check = "已过周目，请重新预约"
                expired.add(order)
            else:
                check = "当前周目" if value in (0, current) else f"后续周目 · 当前{current}"
            rows.append([f"{order}王", _applicant_name(uid, names), target, text.strip() or "—", check])
        else:
            elapsed = format_time(int(now - value)) or "0秒"
            rows.append([f"{order}王", _applicant_name(uid, names),
                         f"{elapsed}\n{format_timestamp(value)}", text.strip() or "—"])
    actions = []
    if now >= period.end:
        empty = "活动已结束"
        actions.append("发送【会战复盘】查看当期总结。")
    elif now < period.start:
        empty = "活动尚未开始"
        actions.append("开战后让监控人发送【出刀监控】。")
    elif not bound:
        empty = "本期登记尚未就绪"
        actions.append("请群主或管理员发送【开启本期登记】绑定本期，也可由出刀监控开启。")
    else:
        empty = "暂无预约登记" if subscriptions else "暂无挂树登记"
        if subscriptions:
            if not bosses:
                actions.append("周目待核验，让监控人发送【出刀监控】刷新。")
            if expired:
                order = min(expired)
                actions.append(f"已过周目的预约需重约；取消示例【取消预约 {order}】。")
            else:
                actions.append("预约示例【预约 3 42 等下一轮】；取消示例【取消预约 3】。")
        elif rows:
            actions.extend(["完成结算后发送【下树】清除登记。", "合刀安排看【会战指挥台】。"])
        else:
            actions.append("挂树示例【挂树 3 等待协调】；完成后【下树】。")
    columns = ["目标", "成员", "预约周目", "留言", "周目核验"] if subscriptions else ["目标", "成员", "登记时长 / 时间", "留言"]
    widths = [110, 310, 190, 280, 470] if subscriptions else [110, 310, 210, 730]
    if not rows:
        rows = [["—", empty, *["—"] * (len(columns) - 2)]]
    sections = [("预约登记" if subscriptions else "挂树登记 · 从久到近", columns, rows, widths),
                ("提示", ["当前建议"], [[text] for text in actions[:2]], [1360])]
    activity = "未开始" if now < period.start else "已结束" if not active else f"第{period.days(now)}/5天"
    last_value = (("最新" if bosses else "待核验") if active and bound else "—") if subscriptions else (
        (format_time(int(now - registrations[0][2])) or "0秒") if registrations else "—")
    return _report_image("预约表" if subscriptions else "挂树表",
                         f"第{period.id}期｜{group_label(group_id)}｜{format_timestamp(now)}", [
        (activity, "活动进度"), (len({row[1] for row in registrations}), "登记成员"),
        (len(registrations), "登记条数"), (last_value, "周目核验" if subscriptions else "最长登记时长")],
        sections, "")


def daily_members(records, roster):
    players = {
        uid: {"pcrid": uid, "name": name, "full": 0, "tail": 0, "comp": 0,
              "knife": 0, "latest": None, "notes": [], "pending": 0}
        for uid, name in roster.items()
    }
    by_member = defaultdict(list)
    for record in records:
        uid = str(record["pcrid"])
        by_member[uid].append(record)
        if uid not in players:
            players[uid] = {"pcrid": uid, "name": record["name"], "full": 0,
                            "tail": 0, "comp": 0, "knife": 0, "latest": None,
                            "notes": ["名册外成员"], "pending": 0}
        player = players[uid]
        player["pending"] += uncertain(record)
        issue = record.get("kind_issue")
        if issue and issue not in player["notes"]:
            player["notes"].append(issue)
        latest = player["latest"]
        if latest is None or record["time"] >= latest["time"]:
            player["latest"] = record
            if uid not in roster:
                player["name"] = record["name"]
        kind = {0: "full", 1: "tail", 0.5: "comp"}.get(record["flag"])
        if kind is None:
            if "刀型待确认" not in player["notes"]:
                player["notes"].append("刀型待确认")
        else:
            player[kind] += 1
            player["knife"] += 1 if kind == "full" else 0.5
    for uid, player in players.items():
        counts = attack_counts(by_member[uid])
        bounds = counts["equivalent"] if counts else None
        player["knife_bounds"] = bounds
        player["normal_starts"] = counts["normal_starts"] if counts else None
        player["knife_pending"] = bounds is None or bounds[0] != bounds[1]
        if bounds is not None:
            player["knife"] = bounds[0]
        player["remaining"] = max(0, 3 - bounds[1]) if bounds is not None else 0
        if player["latest"] is None:
            player["notes"].append("今日无记录，需确认")
        if player["knife"] > 3:
            player["notes"].append("超过3等效，需核验")
    return sorted(players.values(), key=lambda p: (-p["remaining"], p["pcrid"]))


def daily_data(records, config, now, period=None, status_hint=""):
    if period is not None and not period.active(now):
        return period.label(now) + "\n当前不在出刀活动时间内，发送【当前战报】查看本期累计。"
    roster = member_roster(config)
    start = pcr_date(now)
    records = [row for row in records if max(int(start.timestamp()), period.start if period else 0)
               <= row["time"] < min(now + 1, period.end if period else now + 1)]
    players = daily_members(records, roster)
    records_by_member = defaultdict(list)
    for row in records:
        records_by_member[str(row["pcrid"])].append(row)
    names = Counter(player["name"] for player in players)
    groups = defaultdict(list)
    player_details = []
    marked = False
    for player in players:
        bounds = player["knife_bounds"]
        in_roster = player["pcrid"] in roster
        if not in_roster:
            group = "名册外"
        elif player["latest"] is None:
            group = "暂无记录"
        elif bounds is None or bounds[1] > 3:
            group = "待核验"
        elif player["knife_pending"]:
            group = bounds
        else:
            group = player["knife"]
        base_name = player["name"] or "未命名"
        display_name = f"{base_name} ({player['pcrid']})" if names[player["name"]] > 1 else base_name
        name = display_name
        has_pending = bool(player["pending"] or player["knife_pending"] or group == "待核验")
        if has_pending:
            name += " *"
            marked = True
        groups[group].append(name)

        member_rows = sorted(
            records_by_member.get(player["pcrid"], ()),
            key=lambda r: (r.get("time", 0), r.get("id", 0)),
        )
        attacks = []
        for row in member_rows:
            boss_raw = row.get("boss")
            try:
                boss_num = int(boss_raw) if boss_raw is not None and str(boss_raw).strip() else None
            except (TypeError, ValueError):
                boss_num = None
            time_val = int(row.get("time") or 0)
            damage_val = int(row.get("damage") or 0)
            eff_raw = row.get("effective_damage")
            eff_val = int(eff_raw) if eff_raw is not None else None
            remain_raw = row.get("remain_time")
            if remain_raw is None:
                remain_raw = row.get("tail_seconds")
            attacks.append(
                {
                    "id": row.get("id"),
                    "boss": boss_num,
                    "lap": int(row.get("lap") or 0),
                    "flag": row.get("flag"),
                    "damage": damage_val,
                    "effective_damage": eff_val,
                    "killed": bool(row.get("killed") if "killed" in row else row.get("kill", False)),
                    "remain_time": int(remain_raw) if remain_raw is not None else None,
                    "time": time_val,
                    "time_text": datetime.fromtimestamp(time_val, GAME_TZ).strftime("%H:%M") if time_val else "",
                    "pending": bool(uncertain(row)),
                }
            )
        if player["latest"] is None:
            knife_label = "暂无记录"
        elif bounds is None or bounds[1] > 3:
            knife_label = "待核验"
        elif player["knife_pending"]:
            knife_label = format_knife_count(bounds)
        else:
            knife_label = f"{player['knife']:g}刀"
        status_group = format_knife_count(group) if isinstance(group, tuple) else (
            f"{group:g}刀" if isinstance(group, (int, float)) else str(group)
        )
        player_details.append(
            {
                "pcrid": player["pcrid"],
                "name": display_name,
                "in_roster": in_roster,
                "knife": player["knife"],
                "knife_bounds": list(bounds) if bounds is not None else None,
                "knife_label": knife_label,
                "remaining": player["remaining"],
                "status_group": status_group,
                "full": player["full"],
                "tail": player["tail"],
                "comp": player["comp"],
                "pending": int(player["pending"]),
                "knife_pending": bool(player["knife_pending"]),
                "bosses": sorted({a["boss"] for a in attacks if a["boss"] is not None}),
                "total_damage": sum(a["damage"] for a in attacks),
                "attacks": attacks,
                "notes": list(player["notes"]),
            }
        )
    rows = []
    ranges = sorted((group for group in groups if isinstance(group, tuple)), reverse=True)
    for value, label, color in [(3, "3刀", "#10A976"), (2.5, "2.5刀", "#0DACA5"),
                                (2, "2刀", "#D88A04"), (1.5, "1.5刀", "#EA7428"),
                                (1, "1刀", "#E74C6F"), (.5, "0.5刀", "#C75C86"),
                                (0, "0刀", "#8291A8"),
                                *((bounds, format_knife_count(bounds), "#A97800") for bounds in ranges),
                                ("暂无记录", "暂无记录", "#8291A8"), ("待核验", "待核验", "#687C99"),
                                ("名册外", "名册外", "#687C99")]:
        members = groups.get(value)
        if members:
            rows.append([dict(type="tags", items=[label], color=color, filled=True),
                         dict(type="tags", items=members, color=color), len(members)])
    end = min(int((start + timedelta(days=1)).timestamp()), period.end if period else now + 86400)
    end_display = datetime.fromtimestamp(end - 1 if period and end == period.end else end, GAME_TZ)
    metadata = f"{start:%Y-%m-%d} · 游戏日 {start:%H:%M} 至 {end_display:%m-%d %H:%M:%S}"
    if period:
        metadata += f" · 第{period.id}期 第{period.days(now)}/5天"
    metadata += f" · 更新{datetime.fromtimestamp(now, GAME_TZ):%H:%M}"
    note = status_hint
    updated = config.get("member_updated_at", 0) if isinstance(config, dict) else 0
    if not roster:
        note = "名册缺失，让监控人发送【出刀监控】刷新。"
    elif format_timestamp(updated) == "未知" or now - updated >= 86400:
        note += " 名册待刷新。"
    if marked:
        note = (note + " * 存在待核验信息，逐刀结果见个人战报。").strip()
    return dict(title="今日出刀分布", metadata=metadata, cards=[], sections=[
        ("", ["刀数", "成员", "人数"], rows or [["—", "暂无名册与战绩", 0]], [180, 1060, 120])],
        players=player_details, note=note)


def daily_report(records, config, now, period=None, status_hint=""):
    data = daily_data(records, config, now, period, status_hint)
    return _report_image(data["title"], data["metadata"], data["cards"], data["sections"], data["note"]) if isinstance(data, dict) else data


def carry_inventory_members(records, config, now, period):
    roster = member_roster(config)
    start = max(period.start, game_day_start(now))
    groups = defaultdict(list)
    for row in records:
        if start <= row["time"] <= now and row["time"] < period.end:
            groups[str(row["pcrid"])].append(row)
    coverage = config.get("record_coverage") if isinstance(config, dict) else None
    members = []
    for uid, name in roster.items():
        rows = groups.get(uid, [])
        complete = (coverage_complete(coverage, period.id, start, max((r["time"] for r in rows), default=start))
                    and coverage["through"] <= now)
        inventory = max(rows, key=lambda r: r["time"]).get("carry_inventory") if rows and complete else None
        if not isinstance(inventory, dict):
            inventory = analyse_day([], complete=complete and not rows)["inventory"]
            if not rows and not complete:
                inventory = dict(inventory, reason="无今日记录，库存未知")
        members.append(dict(pcrid=uid, name=name, inventory=inventory))
    return members


def carry_inventory_text(inventory):
    if inventory.get("status") != "ok":
        return "—", inventory.get("reason") or "库存待核验"
    certain, possible = [], []
    for seconds, (low, high) in sorted(inventory["seconds"].items(), key=lambda item: item[0] or 0, reverse=True):
        label = f"{seconds}s" if seconds is not None else "秒数未知"
        if seconds is None:
            possible.append(f"{label}×{low}" if low == high else f"{label}×{low}～{high}")
        else:
            if low:
                certain.append(f"{label}×{low}")
            if high > low:
                possible.append(f"{label}{'另有' if low else '×'}0～{high - low}")
    low, high = inventory["total"]
    if possible:
        total = str(low) if low == high else f"{low}～{high}"
        pending = possible[0] if len(possible) == 1 and not certain else f"总库存{total}份；" + "、".join(possible)
        return "、".join(certain) or "—", pending
    return "、".join(certain) or "暂无未配对补偿", "—"


def _carry_inventory_hints(records, config, now, period, *, synced):
    members = carry_inventory_members(records, config, now, period)
    names = Counter(member["name"] for member in members)
    needs_review = not synced or not members
    holders = []
    for member in members:
        inventory = member["inventory"]
        if inventory["status"] != "ok":
            needs_review = True
            continue
        if not inventory["total"][1]:
            continue
        name = member["name"] or "未命名"
        if names[member["name"]] > 1:
            name = f"{name} ({member['pcrid']})"
        certain, possible = carry_inventory_text(inventory)
        parts = [certain] if certain != "—" else []
        if possible != "—":
            parts.append(f"待确认 {possible}")
        holders.append(f"{name}　{'，'.join(parts)}")

    if holders:
        title = "补偿库存待核验" if needs_review else "今日剩余补偿"
        return [f"{title}（按已结算战绩推断）", "\n".join(holders)]
    return ["补偿库存待核验，发送【剩余补偿】查看已保存记录。"] if needs_review else []


def carryover_report(records, config, now, period, *, player_id=None, status_hint=""):
    if not period.active(now):
        return period.label(now) + "\n当前没有本期可用补偿。"
    members = carry_inventory_members(records, config, now, period)
    coverage = config.get("record_coverage", {}) if isinstance(config, dict) else {}
    synced = coverage.get("through") if isinstance(coverage, dict) else None
    sync_text = format_timestamp(synced) if type(synced) is int and period.start <= synced <= now else "未知"
    note = "按已结算战绩推断，未结算使用可能尚未扣除。"
    if status_hint:
        note = status_hint + " " + note
    if player_id is not None:
        player = next((row for row in members if row["pcrid"] == str(player_id)), None)
        if player is None:
            return "该成员不在本期名册中，请先刷新监控名册。"
        certain, pending = carry_inventory_text(player["inventory"])
        detail = certain if pending == "—" else f"{certain}；待确认：{pending}" if certain != "—" else pending
        return f"{player['name']}：{detail}\n同步{sync_text}；{note}"
    names = Counter(row["name"] for row in members)
    rows = []
    for member in members:
        name = member["name"] or "未命名"
        if names[member["name"]] > 1:
            name += f" ({member['pcrid']})"
        rows.append([name, *carry_inventory_text(member["inventory"])])
    day = datetime.fromtimestamp(game_day_start(now), GAME_TZ)
    return _report_image("今日补偿库存", f"第{period.id}期 · 游戏日{day:%Y-%m-%d} · 同步{sync_text}", [], [
        ("", ["成员", "确定未配对", "待确认"], rows or [["—", "暂无本期名册", "—"]], [300, 400, 660])], note)


def preference_members(records, roster):
    names = dict(roster)
    active = defaultdict(set)
    counts = Counter()
    latest = {}
    for record in records:
        uid = str(record["pcrid"])
        if record["time"] >= latest.get(uid, 0):
            latest[uid] = record["time"]
            if uid not in roster:
                names[uid] = record["name"]
        moment = datetime.fromtimestamp(record["time"], GAME_TZ)
        slot = ((moment.hour - 5) % 24) // 2
        active[uid].add((pcr_date(record["time"]).date(), slot))
        counts[uid] += 1
    players = []
    for uid, name in names.items():
        slots = Counter(slot for _, slot in active[uid])
        days = len({day for day, _ in active[uid]})
        levels = sorted(set(slots.values()), reverse=True)
        common = [[slot for slot in sorted(slots) if slots[slot] == count] for count in levels[:2]]
        players.append({"pcrid": uid, "name": name, "days": days,
                        "records": counts[uid], "slots": slots, "common": common})
    return sorted(players, key=lambda p: (-p["days"], p["pcrid"]))


def _slot_text(slots):
    labels = []
    for slot in slots:
        hour = (5 + 2 * slot) % 24
        labels.append(f"{hour:02d}–{(hour + 2) % 24:02d}")
    return "、".join(labels) + ("（并列）" if len(labels) > 1 else "")


def preference_report(records, config, now, activity=""):
    players = preference_members(records, member_roster(config))
    rows = []
    for player in players:
        main, secondary = "无样本", "—"
        if 0 < player["days"] < 3:
            main = "样本不足"
        elif player["days"] >= 3:
            common = player["common"]
            main = _slot_text(common[0]) + f" {player['slots'][common[0][0]]}/{player['days']}天"
            if len(common) > 1:
                secondary = _slot_text(common[1]) + f" {player['slots'][common[1][0]]}/{player['days']}天"
        rows.append([f"{player['name']}\n{player['pcrid']}", main, secondary,
                     player["days"], player["records"]])
    summary = (
        "成员出刀时段偏好｜跨期历史样本（UTC+8）\n"
        "按结算时间统计，每个游戏日每个时段最多计一次活跃。\n"
        "覆盖天数以该成员有记录的游戏日为分母；不足3天不推断偏好。\n"
        f"实际记录范围：{format_timestamp(min((r['time'] for r in records), default=0))}"
        f" 至 {format_timestamp(max((r['time'] for r in records), default=0))}\n"
        "历史习惯仅供安排催刀/询问收尾，不代表当前在线或有空；缺失记录会影响结果。"
    )
    if not rows:
        return summary + "\n暂无成员和战绩样本，请开启出刀监控。\n" + activity
    metadata = (f"跨期历史（UTC+8） · {format_timestamp(min((r['time'] for r in records), default=0))}"
                f" 至 {format_timestamp(max((r['time'] for r in records), default=0))}")
    image = _report_image("成员出刀时段偏好", metadata, [
        (len(players), "成员"), (sum(p["days"] >= 3 for p in players), "样本达标成员"),
        (len(records), "历史战绩"), ("跨期", "统计范围")], [
        ("", ["成员 / 游戏ID", "常见时段", "次常见时段", "活跃天数", "记录数"], rows,
         [280, 360, 460, 140, 120])], "按结算时间统计；不足3天不推断偏好，习惯不代表在线。")
    return summary + "\n" + image + ("\n" + activity if activity else "")


def control_report(bosses, records, queues, names, now, online, event, dispatch=""):
    applications = declared_applications(bosses, queues, now, online, event)
    rows, details, actions = [], [], []
    lowest = min((boss["lap_num"] for boss in bosses if boss["current_hp"]), default=0)
    for boss in bosses:
        order = boss["order"]
        queue = queues.get(order, {"apply": [], "tree": [], "subscribe": []})
        queue_known = order in queues
        applies = applications[order]
        trees = sorted(queue["tree"], key=lambda row: row[1])
        subscriptions = sorted(queue["subscribe"], key=lambda row: (row[1], _member_order(row[0])))
        current = sum(lap in (0, boss["lap_num"]) for _, lap, _ in subscriptions)
        other = len(subscriptions) - current
        hp, maximum = boss["current_hp"], boss["max_hp"]
        available = boss["available"] and hp > 0
        state = "可挑战" if available else "无法挑战"
        if not online:
            state = "历史" + state
        hp_text = f"{state} {format_bignum(hp)}"
        if maximum:
            hp_text += f" ({hp / maximum:.1%})"
        fighters = boss.get("fighter_num") if online else None
        scene = f"战{fighters if fighters is not None else '未知'} 申{len(queue['apply'])} 约{current}/{other} 树{len(trees)}"
        if not queue_known:
            scene = f"战{fighters if fighters is not None else '未知'} 申未知 约未知 树未知"

        reference = full_damage_reference(records, boss)
        typical = reference["median"]
        historic = f"样本不足 {reference['count']}条/{reference['players']}人"
        knives = "—"
        if typical:
            historic = f"中{format_bignum(int(typical))}/低{format_bignum(reference['lower'])}"
            if online and available:
                knives = f"{math.ceil(hp / typical)}/{math.ceil(hp / reference['lower'])}"
        valid = [row for row in applies if row["counted"]]
        total = sum(row["declaration"]["damage"] for row in valid)
        capacity = f"{len(valid)}人/{format_bignum(total)}" if online and queue_known else "待确认"
        gap = format_bignum(max(0, hp - total)) if online and available and queue_known else "—"

        hints = []
        if not online:
            hints.append("历史状态")
        elif not available:
            hints.append("无法挑战")
        else:
            if boss["lap_num"] == lowest:
                hints.append("低周目待推进")
            if fighters is None:
                hints.append("挑战人数未知")
            elif fighters:
                hints.append("战斗未结算")
            elif applies:
                hints.append("待安排进刀")
        if online and fighters is not None:
            if applies and fighters == 0:
                actions.append(f"{order}王有申请，暂无人挑战，需确认进刀安排。")
            if fighters >= 2:
                actions.append(f"{order}王有{fighters}人同时挑战，需协调结算。")
        if trees:
            hints.append("挂树需确认")
            actions.append(f"{order}王有{len(trees)}条挂树登记，需确认收尾安排。")
        if any(lap and lap < boss["lap_num"] for _, lap, _ in subscriptions):
            hints.append("预约需确认")
            actions.append(f"{order}王存在已过周目的预约，需重新确认。")
        rows.append([f"{boss['lap_num']}周目{order}王/{boss['stage']}面", hp_text,
                     scene, historic, knives, capacity, gap, "/".join(hints) or "—"])
        details.append(f"=== {order}王｜HP {format_bignum(hp)}/{format_bignum(maximum)}"
                       f"｜完整刀样本 {reference['count']}条/{reference['players']}人 ===")
        for index, row in enumerate(applies, 1):
            elapsed = format_time(max(0, int(now - row["time"]))) or "0秒"
            details.append(f"申请{index}：{_applicant_name(row['uid'], names)}｜已登记{elapsed}"
                           f"｜{declaration_text(row['text'])}｜{row['issue'] or ('本次血量有效申报' if row['counted'] else '相同申报，合计一刀')}")
        for index, (uid, registered, text) in enumerate(trees, 1):
            elapsed = format_time(max(0, int(now - registered))) or "0秒"
            details.append(f"挂树{index}：{_applicant_name(uid, names)}｜已登记{elapsed}｜{declaration_text(text)}")
        for uid, lap, text in subscriptions:
            target = "当前周目" if not lap else f"{lap}周目"
            details.append(f"预约：{_applicant_name(uid, names)}｜{target}｜{text.strip() or '无留言'}")
        if not (applies or trees or subscriptions):
            details.append("无登记。" if queue_known else "登记待确认。")
    heading = (
        "现场队列：战=实际挑战，申=申请，约=当前/其他周目预约，树=挂树。\n"
        "同王同阶段完整刀参考；不足5条或2人不推算。中/低分别为中位数/下四分位取值。\n"
        "申报合计与缺口仅基于本次血量；申报不证明仍有可用刀。血量变化后须重新申报。\n"
        "待处理：\n" + ("\n".join(actions) or "暂无可判断的调度提示。")
    )
    if not online:
        heading = "历史状态；现场登记与申报有效性需确认。\n" + heading
    queues_known = all(boss["order"] in queues for boss in bosses)
    valid_count = sum(row["counted"] for entries in applications.values() for row in entries)
    image = _report_image("会战指挥台", f"{datetime.fromtimestamp(now, GAME_TZ):%Y-%m-%d %H:%M} · 第{event}期", [
        ("在线" if online else "历史", "现场状态"), (lowest or "—", "最低周目"),
        (valid_count if online and queues_known else "待核验", "有效申报"), (len(actions), "待处理事项")], [
        ("", ["目标", "状态与HP", "现场队列\n战 / 申 / 约 / 树", "完整刀参考\n中 / 低",
              "参考刀数\n中 / 低", "有效申报", "申报缺口", "调度提示"], rows,
         [145, 210, 210, 215, 120, 160, 120, 180])],
        ("历史状态，现场待核验；" if not online else "") + "中/低为完整刀中位数/低位参考，申报需确认可用刀。")
    return (
        image + ("\n" + dispatch if dispatch else ""),
        heading + "\n\n" + "\n".join(details),
    )


def declared_applications(bosses, queues, now, online, event):
    hanging = {uid for queue in queues.values() for uid, _, _ in queue["tree"]}
    result, targets = {}, defaultdict(list)
    for boss in bosses:
        order = boss["order"]
        entries = dict.fromkeys(queues.get(order, {}).get("apply", []))
        rows = []
        for uid, registered, text in sorted(entries, key=lambda row: (row[1], _member_order(row[0]), row[2])):
            declared = decode_declaration(text)
            issue = ""
            if declared is None:
                issue = "未申报伤害"
            elif not online:
                issue = "状态过期，需确认"
            elif type(event) is not int or event <= 0 or declared["event"] != event:
                issue = "会战已变化或未知"
            elif declared["lap"] != boss["lap_num"]:
                issue = "周目已变化，请重新申请"
            elif registered > now:
                issue = "登记时间异常"
            elif now - registered > 1800:
                issue = "申报超过30分钟，请重新申请"
            elif not boss["available"] or not boss["current_hp"]:
                issue = "目标暂不可挑战"
            elif declared["hp"] != boss["current_hp"]:
                # 申请只在击破时清空，血量绑定避免把已结算的刀重复计入。
                issue = "血量已变化，请重新申请"
            elif uid in hanging:
                issue = "有挂树登记，需确认"
            row = {"uid": uid, "time": registered, "text": text, "declaration": declared, "issue": issue,
                   "counted": False, "conflict": False}
            rows.append(row)
            if not issue:
                targets[uid].append((order, row))
        result[order] = rows
    for entries in targets.values():
        # 同一刀可有两端的时间和备注；只有目标、刀型、时长与伤害一致才计一次。
        knives = {(order, row["declaration"]["kind"], row["declaration"]["seconds"], row["declaration"]["damage"])
                  for order, row in entries}
        if len(knives) == 1:
            entries[-1][1]["counted"] = True
        else:
            reason = "多王申报待核验" if len({order for order, _ in entries}) > 1 else "同王多条伤害申报待核验"
            for _, row in entries:
                row.update(issue=reason, conflict=True)
    return result


def full_damage_reference(records, boss):
    samples, seen = [], set()
    for record in records:
        if (str(record["boss"]) != str(boss["order"]) or record["flag"] != 0 or uncertain(record)
                or lap2stage(record["lap"]) != boss["stage"]):
            continue
        damage = record.get("damage")
        if type(damage) is not int or damage <= 0:
            continue
        log = record.get("battle_log_id")
        if log:
            key = (record["pcrid"], log)
            if key in seen:
                continue
            seen.add(key)
        samples.append(record)
    damages = sorted(record["damage"] for record in samples)
    enough = len(samples) >= 5 and len({record["pcrid"] for record in samples}) >= 2
    return {"count": len(samples), "players": len({r["pcrid"] for r in samples}),
            "median": median(damages) if enough else None,
            "lower": damages[(len(damages) - 1) // 4] if enough else None}


def rankline_report(data, now):
    updated = datetime.fromtimestamp(data["updated_at"], GAME_TZ)
    my, last = data.get("my"), data.get("last")
    lines = {line["rank"]: line for line in data["lines"]}
    if last:
        lines[last["rank"]] = last
    if my:
        lines[my["rank"]] = my
    rows = []
    for rank, line in sorted(lines.items()):
        position = str(rank)
        if my and rank == my["rank"]:
            position = {"type": "tags", "items": [str(rank)], "color": "#245BBA", "filled": True}
        elif last and rank == last["rank"]:
            position = {"type": "tags", "items": [str(rank)], "color": "#718096", "filled": False}
        damage = line.get("damage")
        gap = "—" if my is None or damage is None else f"{(my['damage'] - damage) / 1e8:+.2f}"
        rows.append([position, "—" if damage is None else f"{damage / 1e8:.2f}", line["clan_name"], gap])
    if my is None:
        rows.append(["本会待核验", "—", "—", "—"])
    if "last" in data and last is None:
        rows.append(["末位待核验", "—", "—", "—"])
    return _report_image("会战档线", f"第{data['period_id']}期 · 采集{updated:%m-%d %H:%M:%S}", [], [
        ("", ["名次", "分数（亿）", "公会", "本会差线（亿）"], rows, [160, 260, 650, 290])
    ], "旧缓存，尚未刷新；不代表最终排名。" if data.get("stale") else "本会差线：正数领先，负数落后。" if my else "— 表示暂无数据。")
