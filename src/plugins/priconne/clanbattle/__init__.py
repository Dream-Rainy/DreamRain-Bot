import re
import os
import json
import tempfile
from pathlib import Path
import traceback
import time
import asyncio
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from secrets import token_urlsafe

from zoneinfo import ZoneInfo

from nonebot import get_bot, get_bots, get_driver, logger, on_regex
from nonebot.adapters import Bot, Event
from nonebot.adapters.onebot.v11 import Bot as OneBot
from nonebot.adapters.qq import Bot as QQBot
from nonebot.matcher import Matcher
from nonebot.params import RegexGroup
from nonebot.permission import SUPERUSER

from src.command_syntax import command_pattern
from src.plugin_adapters.context import PRIVATE_BOT_ADMIN
from src.plugin_adapters.maintenance import CONFIRMATION_SUFFIX, consume_confirmation, preview_confirmation
from src.plugin_routing import register_feature
from src.qq_identity import GroupBinding, OfficialIdentity, group_by_number, native_group, official_superuser, store_ready
from src.platform_identity import IdentityConflict
from src.plugins.platform_adapter import identity
from src.plugins.platform_adapter.identity import registration_target
from src.plugins.platform_adapter.sender import check_push_protocol, connected_onebots, group_address, group_destination, send_bound_group, send_group
from src.request_timing import timed_stage, timed_to_thread

from ..captcha import CaptchaContext, private_scope
from ..compat import LegacyBot, Service, priv, on_startup, Message, MessageSegment
from .. import monitor_accounts as accounts, pcrclient, storage
from ..login import query
from ..util.tools import load_config, write_config, safe_send, check_client, DATA_PATH, stage_dict
from . import ownership, reminders, sql
from .base import *
from .model import ClanBattle
from .kpi import kpi_report
from .sql import (SubscribeDao, RecordDao, SLDao, TreeDao, ApplyDao, RegistrationConflict,
                  bind_registration_period, clear_group_data, _read_report_queues)
from .calculator import calculate, refund_seconds
from .reports import (
    boss_snapshot, snapshot_bosses, daily_report, preference_report, report_status,
    control_report, parse_declaration_input, encode_declaration, declaration_text, member_roster, status_report,
    registration_report, carryover_report, rankline_report,
)
from .sql import pcr_date
from .period import get_period
from .service import monitor_context, monitor_group, recheck_scene, report_member_links
from .dispatch import build_dispatch, activity_report, coordination_reports
from .review import build_review, render_review, REVIEW_PAGES
from .summary import send_summary, summary_due
from .settlement import battle_notice
from .rankline import get_rank_lines, parse_ranks, valid_rank, final_rankline_due, save_json

_push_settings = None
_push_lock = asyncio.Lock()

from ..pcrclient import ApiException, RETRYABLE_SERVER_ERROR_STATUS, _is_network_error as _client_network_error

help_text = '''
查看进度
【状态】监控人、五王血条、现场人数与剩余补偿提示
【boss状态】状态图及申请、挂树明细
【今日刀表 / 今日出刀】按刀数分组查看成员与人数
【剩余补偿 / 查补偿】查看今日补偿库存；【我的补偿】【查补偿 @成员】查看个人
【会战指挥台 / BOSS推进参考】排刀、合刀候选与时段规划；同一成员的冲突申报列为待核验
【出刀时段】习惯时段与本期可能活跃成员
【查档线 [名次...] / 档线 / 分数线】本期档线与采集时间
【催刀】按已保存记录提醒，需核验实际可用刀

出刀登记（示例中的空格需保留）
【开启本期登记】活动期内群主或管理员开启；离线可预约、挂树、留言申请
【申请出刀 3 完整 1000万】申报预计伤害，可追加留言
【申请出刀 3 补偿60秒 450万】申报补偿刀；血量变化后重新申请
【申请出刀 3 留言】【取消申请】普通申请与取消
【预约 3 [周目] [留言]】省略周目默认约该王下一轮。没有可用进度时请指定周目
【预约表】【取消预约 王号】查看与取消预约；监控到王时由本群选定的 Bot 提醒
【挂树 3】【查树】【下树】登记、查看与取消挂树；监控确认击破后自动下树
【sl】【sl?】记录与查询今日SL
【登记会战成员 游戏ID】【取消会战成员登记】关联当前成员与游戏ID；管理员可@成员代操作

战报与复盘
【会战复盘 / 会战总结】本期五张复盘图
【刀伤分布】五王分布；【刀伤分档】成员分档
【当前战报】【昨日出刀】本期汇总与昨日记录
【我的战报 游戏名称】【今日战报 游戏名称】【昨日战报 游戏名称】个人战报
【出刀详情 出刀编号】编号可从个人战报查看

监控与管理
【出刀监控】使用已绑定账号开启监控
【取消出刀监控】监控人或管理员关闭监控
【开启播报 / 关闭播报】管理员控制普通监控消息，采集继续
【订阅档线 / 取消档线订阅】管理员订阅当期最后一天23:55档线；监控群默认收到
【清空预约 王号】管理员清理预约
【清空KPI】管理员或群主先查看本群修正条数，再发送确认命令
【修正出刀 编号 完整刀/尾刀/补偿】修正刀型
【启用肃正协议 群 UUID】超管好友私聊预览，确认后清理指定群会战数据
'''.strip()

clanbattle_info = {}
run_group = {}
_current_monitor = ContextVar("current_clan_monitor", default=None)
_workers = {}
_import_lock = asyncio.Lock()
_imported_registry = False
semaphore = asyncio.Semaphore(40)

sv = Service(
    name="真-自动报刀remix",  # 功能名
    visible=True,  # 可见性
    enable_on_default=True,  # 默认启用
    help_=help_text,  # 帮助说明
)

@sv.on_fullmatch('自动报刀帮助', feature="clanbattle", stateless=True)
async def query_help(bot, ev):
    from nonebot.adapters.qq import GroupMessageCreateEvent
    from src.plugins.platform_adapter import send_rendered
    from src.qq_markdown import HelpItem, render_help_markdown

    raw_bot = getattr(bot, "_bot", bot)
    raw_event = getattr(ev, "_event", ev)
    if isinstance(raw_bot, QQBot):
        markdown = render_help_markdown(
            "自动报刀帮助",
            [
                "### 查看进度与战报",
                HelpItem("/状态", "查看当前 Boss 进度与血量", auto_send=True),
                HelpItem("/今日刀表", "查看今日出刀进度", auto_send=True),
                HelpItem("/剩余补偿", "查看今日剩余补偿刀", auto_send=True),
                HelpItem("/当前战报", "查看本期出刀汇总", auto_send=True),
                HelpItem("/催刀", "查看未出满三刀成员", auto_send=True),
                HelpItem("/会战复盘", "生成本期复盘统计图", auto_send=True),
                HelpItem("/刀伤分布", "查看五王刀伤分布", auto_send=True),
                "### 出刀登记与预约",
                HelpItem("/开启本期登记", "管理员开启本期出刀登记", auto_send=True),
                HelpItem("/申请出刀 ", "申请出刀或申报伤害", label="/申请出刀 <王号> [刀型 伤害/留言]"),
                HelpItem("/预约 ", "预约指定 Boss", label="/预约 <王号> [周目] [留言]"),
                HelpItem("/预约表", "查看当前预约表", auto_send=True),
                HelpItem("/挂树 ", "挂树登记", label="/挂树 <王号> [留言]"),
                HelpItem("/查树", "查看当前挂树成员", auto_send=True),
                HelpItem("/sl", "记录今日 SL", auto_send=True),
                HelpItem("/登记会战成员 ", "关联本人游戏 ID", label="/登记会战成员 <游戏ID>"),
                "### 监控与管理",
                HelpItem("/出刀监控", "使用已绑定默认账号开启出刀监控", auto_send=True),
                HelpItem("/取消出刀监控", "关闭本群出刀监控", auto_send=True),
                HelpItem("/web", "前往管理后台绑定会战账号、提交极验与管理数据", auto_send=True),
            ],
            group=isinstance(raw_event, GroupMessageCreateEvent),
        )
        await send_rendered(raw_bot, raw_event, plain_text=help_text, markdown=markdown)
        return
    await bot.send(ev, help_text)


async def _load_push_settings(*, refresh=False):
    global _push_settings
    path = os.path.join(clan_path, "push_settings.json")
    if refresh and os.path.isfile(path):
        saved = await load_config(path)
        if not isinstance(saved, dict):
            raise ValueError("无法读取会战推送设置。")
        return saved
    if _push_settings is None:
        saved = await load_config(path)
        _push_settings = saved if isinstance(saved, dict) else {}
    return _push_settings


async def _monitor_broadcast(bot, ev, group_id, msg):
    from .service import push_settings
    if msg and (await push_settings(group_id))["broadcast"]:
        await _loop_send(bot, ev, group_id, msg)


@sv.on_fullmatch('开启播报', '关闭播报', '订阅档线', '取消档线订阅',
                 feature="clanbattle", uuid_scope="qq", group_only=True)
async def manage_broadcast(bot, ev):
    if not getattr(ev, "group_id", None):
        await bot.send(ev, "请在群内设置。")
        return
    if not priv.check_priv(ev, priv.ADMIN) and not await _is_superuser(bot, ev):
        await bot.send(ev, "仅群管理员可设置。")
        return
    command = ev.message.extract_plain_text().strip()
    from .service import update_push_settings
    changes = {"broadcast": command == "开启播报"} if command in ("开启播报", "关闭播报") else {"rankline": command == "订阅档线"}
    try:
        await update_push_settings(ev.group_id, ev.self_id, changes, actor=str(ev.user_id))
    except Exception:
        await bot.send(ev, "保存失败，设置未改变。")
        return
    await bot.send(ev, {"开启播报": "普通监控播报已开启。", "关闭播报": "普通监控播报已关闭，继续采集。",
                        "订阅档线": "已订阅期末23:55档线。", "取消档线订阅": "已取消订阅；开启出刀监控的群仍会收到。"}[command])


@sv.on_prefix('查档线', '档线', '分数线', feature="clanbattle", uuid_scope="qq", group_only=True)
async def query_rankline(bot, ev):
    if not getattr(ev, "group_id", None):
        await bot.send(ev, "请在群内查询档线。")
        return
    try:
        ranks = parse_ranks(ev.message.extract_plain_text().strip())
        period = await get_period(now=int(time.time()))
        data = await get_rank_lines(os.path.join(clan_path, "rankline_cache.json"), period,
                                    ranks, clanbattle_info, await monitor_group(ev.group_id))
        image = await asyncio.to_thread(rankline_report, data, int(time.time()))
    except ValueError as error:
        await bot.send(ev, str(error))
        return
    await _send_report(bot, ev, image)


@sv.scheduled_job("cron", hour="23", minute="55-59", timezone=ZoneInfo("Asia/Shanghai"), max_instances=1, coalesce=True)
async def final_rankline_broadcast():
    now = int(time.time())
    try:
        period = await get_period(now=now)
    except ValueError:
        return
    if not final_rankline_due(period, now):
        return
    from src.plugins.permission_admin.core import get_permission_manager

    blocked = (get_permission_manager().get_snapshot("priconne") or {}).get("blocked_groups", [])
    settings = await _load_push_settings()
    targets = {int(gid) if gid.isdecimal() else gid: profile.get("self_id") for gid, profile in settings.items()
               if profile.get("rankline")}
    targets.update(await accounts.broadcast_targets(period.id))
    for group_id, self_id in targets.items():
        if group_id in blocked or not final_rankline_due(period, time.time()):
            continue
        profile = settings.get(str(group_id), {})
        if profile.get("rankline_sent") == period.id:
            continue
        try:
            data = await get_rank_lines(os.path.join(clan_path, "rankline_cache.json"), period,
                                        parse_ranks(""), clanbattle_info, group_id)
            image = await asyncio.to_thread(rankline_report, data, int(time.time()))
            if not final_rankline_due(period, time.time()):
                continue
            bot = await _push_bot(group_id, self_id)
            msg = _report_message(image, intro=f"第{period.id}期 · 23:55档线（非最终排名）")
            if str(group_id).isdecimal():
                await send_group(bot, group_id, msg)
            else:
                await send_bound_group(await _monitor_address(group_id), msg, preferred=bot, feature="clanbattle")
            async with _push_lock:
                latest = await _load_push_settings()
                updated = {**latest, str(group_id): {**latest.get(str(group_id), {}), "rankline_sent": period.id}}
                # shortcut: 发送确认后落盘前崩溃可能重复一次；平台提供幂等键时再消除窗口。
                await save_json(os.path.join(clan_path, "push_settings.json"), updated)
                latest.clear()
                latest.update(updated)
        except Exception as error:
            logger.warning(f"期末档线发送失败，结束前重试，group={group_id}: {error}")


@sv.on_fullmatch('出刀监控', feature="clanbattle", uuid_scope="both", group_only=True, member_target=True)
async def add_monitor(bot, ev):
    try:
        owner = await registration_target(bot._bot, ev._event, ev.user_id, admin_required=True)
        if isinstance(bot._bot, QQBot) and store_ready():
            await native_group(OfficialIdentity.from_event(bot._bot, ev._event))
        period = await get_period()
        if not period.active(time.time()):
            raise ValueError("当前不在会战期内。")
        await _import_registry(period.id)
        started = await _start_worker(ev.group_id, period.id, bot._bot, owner=owner)
    except ValueError as exc:
        await bot.send(ev, str(exc))
        return
    await bot.send(ev, "正在登录本期监控账号。" if started else "本群本期监控已在运行。")


# 服务端 server_error.status 映射到 NetworkUI.eServerErrorAct 枚举。
# native 反汇编证实：顶号/会话失效走 status=3 (ReturnTitle)。
# 保守先只把 3 视为终止态；完整终止集是 {0,1,2,3,999999}，可重试集是 {4,5,6,7,8}。
TERMINAL_ERROR_ACTS = {3}
MAX_RETRY = 10


def _terminal_status_reason(status, message):
    """若 server_error.status 表示不可恢复错误，返回退出原因；否则返回 None（走重试）。"""
    if status in TERMINAL_ERROR_ACTS:
        return "监控账号会话已失效（顶号或掉线，需回到标题重登），监控已退出，请重新开启"
    return None


def _is_network_error(e):
    return _client_network_error(e)


def _is_kicked(status, message):
    """兼容旧服务端关键字兜底（实际已由 status 判定主导）。"""
    if status in TERMINAL_ERROR_ACTS:
        return True
    return any(k in str(message) for k in KICK_KEYWORDS)


async def _median_knife_damage(clan_info, hours: int = 24):
    """全群最近 hours 小时完整刀伤害中位数（flag==0，尾刀/补偿已过滤）；无完整刀记录返回 None。"""
    try:
        return await clan_info.record.get_full_knife_median_damage(int(time.time() - hours * 3600))
    except Exception:
        return None


def _tail_compensation_seconds(remaining_hp: float, full_dmg: float) -> int | None:
    """两刀合刀时，尾刀（击杀boss那一刀）能获得的补偿秒数。

    前刀打满90s造成 full_dmg，boss剩余 H - full_dmg 由尾刀击杀。
    补偿秒数公式（与 cal 计算器一致）：e = ceil(110 - 90 * (H - d) / d)。
    """
    if not full_dmg or remaining_hp <= full_dmg or remaining_hp > 2 * full_dmg:
        return None
    return refund_seconds(remaining_hp - full_dmg, full_dmg)


async def _monitor_address(group_id):
    if str(group_id).isdecimal():
        return group_id
    async with identity.get_session() as db:
        return await group_address(db, group_id)


async def _push_bot(group_id, original_id):
    if not str(group_id).isdecimal():
        destination = await group_destination(await _monitor_address(group_id), preferred=original_id, feature="clanbattle")
        return destination.bot
    route = await group_by_number(group_id) if store_ready() else None
    if route:
        destination = await group_destination(route, preferred=original_id, feature="clanbattle")
        return destination.bot
    check_push_protocol("clanbattle", "onebot.v11")
    return get_bot(str(original_id)) if original_id is not None else get_bot()


async def _loop_send(bot, ev, group_id, msg):
    if not msg:
        return
    try:
        current = _current_monitor.get()
        if current or not str(group_id).isdecimal():
            addr = await _monitor_address(current.room if current else group_id)
            await send_bound_group(addr, msg, preferred=bot._bot if isinstance(bot, LegacyBot) else bot, feature="clanbattle")
        elif store_ready() and await group_by_number(group_id):
            await send_bound_group(group_id, msg, preferred=bot._bot if isinstance(bot, LegacyBot) else bot, feature="clanbattle")
        elif ev is not None:
            await safe_send(bot, ev, msg)
        else:
            await bot.send_group_msg(group_id=group_id, message=msg)
    except Exception as exc:
        logger.warning(f"priconne monitor send failed, group={group_id}: {exc}")


def _write_monitor_export(path, records):
    output = tempfile.NamedTemporaryFile(mode="w", dir=path.parent, suffix=".tmp", encoding="utf-8", delete=False)
    try:
        with output:
            json.dump(records, output, ensure_ascii=False)
        os.replace(output.name, path)
    finally:
        Path(output.name).unlink(missing_ok=True)


async def _export_monitor_snapshots() -> int:
    path = Path(run_path).with_name("rungroup-uuid.json")
    records = await accounts.export_monitors()
    await asyncio.to_thread(_write_monitor_export, path, records)
    return len(records)


async def _save_run_group(*, stopped_reason="监控已结束。"):
    lease = _current_monitor.get()
    if lease:
        runtime_key = await monitor_group(lease.room)
        info = run_group.get(runtime_key, {})
        if not info.get("qq_id"):
            return await accounts.mark(lease, stopped_reason, stop=True)
        return await accounts.checkpoint(lease, info.get("snapshot", {}), summary=info.get("summary"))
    try:
        await _export_monitor_snapshots()
        return True
    except Exception as e:
        logger.warning(f"priconne save run_group failed: {e}")
        return False


def _set_monitor_registered(group_id, self_id, qq_id):
    """保留监控恢复所需字段；适用于正常运行和临时重连状态。"""
    info = run_group.get(group_id)
    if not isinstance(info, dict):
        info = {}
    run_group[group_id] = {
        **info,
        "self_id": self_id,
        "qq_id": qq_id,
    }
    event = getattr(clanbattle_info.get(group_id), "event", None)
    if event is not None and event.active(time.time()) and self_id is not None:
        run_group[group_id]["summary"] = {"period_id": event.id, "self_id": str(self_id)}


def _set_monitor_stopped(group_id):
    """清除监控运行字段；存在历史快照时保留群记录。"""
    info = run_group.get(group_id)
    snapshot = info.get("snapshot") if isinstance(info, dict) else None
    summary = info.get("summary") if isinstance(info, dict) else None
    if summary:
        run_group[group_id] = {"summary": summary, **({"snapshot": snapshot} if snapshot else {})}
        return
    if snapshot:
        run_group[group_id] = {"snapshot": snapshot}
    else:
        run_group.pop(group_id, None)


def _invalidate_monitor_loop(group_id):
    """使当前监控循环失效，并立即反映为进程内离线状态。"""
    clan_info = clanbattle_info.get(group_id)
    if clan_info is not None:
        clan_info.loop_num += 1
        clan_info.loop_check = False


_MONITOR_SNAPSHOT_BUSINESS_KEYS = (
    "rank",
    "boss",
    "bosses",
    "clan_battle_id",
    "battle_start",
    "battle_end",
    "records_synced_at",
    "record_sync_ok",
    "monitor_owner_uuid",
    "monitor_name",
    "monitor_qq_id",
)
_MONITOR_HEARTBEAT_SYNC_INTERVAL_SECONDS = 60.0
_last_monitor_snapshot_sync_at: dict[str, float] = {}


def _monitor_snapshot_changed(previous: dict | None, current: dict | None) -> bool:
    prev = previous if isinstance(previous, dict) else {}
    curr = current if isinstance(current, dict) else {}
    return any(prev.get(key) != curr.get(key) for key in _MONITOR_SNAPSHOT_BUSINESS_KEYS)


def _set_monitor_snapshot(group_id, snapshot):
    """保存最近状态；只为当前或曾经登记过的群创建快照。"""
    info = run_group.get(group_id)
    if not isinstance(info, dict):
        return False
    snapshot = dict(snapshot)
    previous = info.get("snapshot", {})
    previous_at = previous.get("rank_at", previous.get("time", 0))
    start, end = snapshot.get("battle_start"), snapshot.get("battle_end")
    if type(start) is int and type(end) is int:
        observed = snapshot.get("rank_at", snapshot.get("time"))
        accepted = (valid_rank(snapshot.get("rank")) and type(observed) in (int, float)
                    and start <= observed < end + 1 and time.time() < end + 1)
        if not accepted:
            if (previous.get("clan_battle_id") == snapshot.get("clan_battle_id")
                    and valid_rank(previous.get("rank"))
                    and type(previous_at) in (int, float) and start <= previous_at < end + 1):
                snapshot["rank"] = previous["rank"]
                snapshot["rank_at"] = previous_at
            else:
                snapshot["rank"], snapshot["rank_at"] = None, 0
    run_group[group_id] = {**info, "snapshot": snapshot}
    return True


def _restore_run_group(saved):
    """从 JSON 数据恢复全部群记录，包含仅有历史快照的已停止监控群。"""
    run_group.clear()
    if not isinstance(saved, dict):
        return
    for group_id, info in saved.items():
        try:
            normalized_group_id = int(group_id)
        except (TypeError, ValueError):
            logger.warning(f"priconne run_group skipped invalid group id: {group_id!r}")
            continue
        if not isinstance(info, dict):
            logger.warning(
                f"priconne run_group skipped non-object entry, group={normalized_group_id}"
            )
            continue
        restored = info.copy()
        if "qq_id" in restored:
            try:
                restored["qq_id"] = int(restored["qq_id"])
            except (TypeError, ValueError):
                logger.warning(
                    f"priconne run_group skipped invalid qq_id, group={normalized_group_id}"
                )
                continue
        snapshot = restored.get("snapshot")
        if snapshot is not None:
            required_snapshot_fields = {"time", "rank", "boss"}
            if (
                not isinstance(snapshot, dict)
                or not required_snapshot_fields.issubset(snapshot)
                or not isinstance(snapshot["time"], (int, float))
                or (snapshot["rank"] is not None and type(snapshot["rank"]) is not int)
                or not isinstance(snapshot["boss"], str)
            ):
                logger.warning(
                    f"priconne run_group skipped invalid snapshot, group={normalized_group_id}"
                )
                continue
        summary = restored.get("summary")
        if summary is not None and (
            not isinstance(summary, dict) or type(summary.get("period_id")) is not int
            or summary["period_id"] <= 0 or not isinstance(summary.get("self_id"), str)
            or not summary["self_id"]
        ):
            restored.pop("summary", None)
        if "qq_id" not in restored and snapshot is None and not restored.get("summary"):
            logger.warning(
                f"priconne run_group skipped empty entry, group={normalized_group_id}"
            )
            continue
        run_group[normalized_group_id] = restored


async def _is_superuser(bot, ev):
    """在 legacy 兼容层中复用 NoneBot 原生 SUPERUSER 权限规则。"""
    raw_bot = getattr(bot, "_bot", bot)
    raw_event = getattr(ev, "_event", ev)
    if isinstance(raw_bot, QQBot):
        return official_superuser(raw_bot, raw_event)
    return await SUPERUSER(raw_bot, raw_event)


async def _stop_if_loop_invalid(bot, ev, group_id, clan_info, loop_num):
    """异步等待后检查旧循环是否已被取消；已取消则完成离线持久化。"""
    if loop_num == clan_info.loop_num:
        return False
    clan_info.loop_check = False
    _set_monitor_stopped(group_id)
    await _save_run_group()
    await _loop_send(bot, ev, group_id, f"#编号HN000{loop_num}监控已关闭")
    return True


async def _resume_monitor_if_current(
    clan_info,
    group_id,
    self_id,
    qq_id,
    loop_num,
):
    """仅允许仍有效的循环恢复心跳和持久化注册字段。"""
    if loop_num != clan_info.loop_num:
        return False
    clan_info.loop_check = time.time()
    _set_monitor_registered(group_id, self_id, qq_id)
    return True


async def _reconnect_once(group_id, lease, bot):
    clan_info = clanbattle_info[group_id]
    try:
        data = await accounts.login_data(lease.ref)
        client = await query([data], is_force=True, captcha_context=_monitor_login_context(lease, bot))
        if not await accounts.renew(lease):
            return False
        if not await check_client(client):
            return False
        await clan_info.rebind_client(client)
        await accounts.refresh(lease.ref, client.uid, client.access_key, clan_info.user_name, lease=lease)
        return True
    except Exception as e:
        logger.warning(f"priconne reconnect failed, group={group_id}: {e}")
        return False


@sv.scheduled_job("interval", seconds=15, max_instances=1, coalesce=True)
async def deliver_battle_reminders():
    await reminders.deliver_pending()


async def _monitor_loop(bot, ev, group_id, qq_id, self_id, loop_num):
    """出刀监控主循环；掉线后按错误类型自动重连（顶号不重试，其他错误退避重连）。"""
    clan_info = clanbattle_info[group_id]
    lease = _current_monitor.get()
    while True:
        async with semaphore:
            try:
                if loop_num != clan_info.loop_num:
                    clan_info.loop_check = False
                    raise CancleError

                clan_info.loop_check = time.time()
                observed_us = time.time_ns() // 1000
                clan_battle_top = await clan_info.get_clanbattle_top()
                if loop_num != clan_info.loop_num:
                    raise CancleError
                if lease:
                    if not await accounts.renew(lease):
                        return
                    if clan_battle_top["clan_battle_id"] != lease.period or not clan_info.event.active(time.time()):
                        await accounts.mark(lease, "本期会战已结束。", stop=True)
                        return
                state_updated_at = int(time.time())
                changed_event = clan_info.event is None or clan_info.event.id != clan_battle_top["clan_battle_id"]
                await clan_info.bind_period(clan_battle_top["clan_battle_id"])
                if loop_num != clan_info.loop_num:
                    raise CancleError
                if changed_event:
                    await clan_info.save_member(os.path.join(clan_path, str(group_id), "clanbattle.json"))
                    _set_monitor_registered(group_id, self_id, qq_id)
                if not clan_info.event.active(state_updated_at):
                    clan_info.loop_check = False
                    await asyncio.sleep(30)
                    continue
                queued_room = await reminders.observe(group_id, clan_info.event, clan_battle_top, observed_us)
                if queued_room is not None:
                    await reminders.deliver_pending(group=queued_room, preferred=self_id)
                clan_info.lap_num = clan_battle_top["lap_num"]
                previous_rank = run_group.get(group_id, {}).get("snapshot", {})
                if not clan_info.rank and previous_rank.get("clan_battle_id") == clan_info.event.id:
                    clan_info.update_rank(previous_rank.get("rank"), previous_rank.get("rank_at", previous_rank.get("time", 0)))
                clan_info.update_rank(clan_battle_top.get("period_rank"), time.time())

                #换面提醒
                if clan_info.period != stage_dict[lap2stage(clan_battle_top["lap_num"])]:
                    await _monitor_broadcast(bot, ev, group_id, f"阶段从{stage_dict[clan_info.period]}面到了{lap2stage(clan_battle_top['lap_num'])}面，请注意轴的切换喵")
                    clan_info.period = stage_dict[lap2stage(clan_info.lap_num)]

                change = False
                # 获取当前血量,当前王数
                for i, boss in enumerate(clan_info.boss):
                    current_boss = clan_battle_top["boss_info"][i]
                    current_hp, order, max_hp, lap_num = current_boss["current_hp"], current_boss["order_num"], current_boss["max_hp"], current_boss["lap_num"]
                    # 查看当前出刀人数
                    if fighter_num := await clan_info.refresh_fighter_num(lap_num, order):
                        clan_info.notice_fighter.append(f"{i+1}王当前有{fighter_num}人出刀")

                    # 合刀提醒：有人出刀且血量处于合刀窗口 d < H <= 2d 时提醒一次（d=全群近24h完整刀平均伤害）。
                    # 合刀 = 出补偿刀：前刀打满90s打残、尾刀（击杀boss那一刀）击杀拿补偿。
                    # H <= d 一刀直接击杀无需合刀；d < H <= 2d 两刀可收、尾刀必出补偿刀；
                    # H > 2d 两刀打不死，尾刀白打90s亏一刀，不提醒。
                    if current_hp and not boss.coop_notified:
                        if boss.fighter_num > 0:
                            d = await _median_knife_damage(clan_info)
                            if d and d < current_hp <= 2 * d:
                                comp = _tail_compensation_seconds(current_hp, d)
                                comp_text = f"，尾刀预计补偿约{comp}秒" if comp is not None else ""
                                last_kill_text = f"，上一位结算：{boss.last_kill_name}" if boss.last_kill_name else ""
                                clan_info.notice_coop.append(
                                    f"{lap_num}周目{i+1}王当前剩余{format_bignum(current_hp)}（{format_precent(current_hp / max_hp)}），"
                                    f"刀伤约{format_bignum(int(d))}/刀（中位数）{comp_text}{last_kill_text}，可以开始计划合刀了喵"
                                )
                                boss.coop_notified = True
                    elif current_hp >= max_hp:
                        boss.coop_notified = False  # 血量回满（boss刷新），重置提醒标记

                    if current_hp != boss.current_hp or lap_num != boss.lap_num:
                        change = True
                        boss.refresh(current_hp, lap_num, order, max_hp)

                await _monitor_broadcast(bot, ev, group_id, "\n".join(clan_info.notice_fighter))
                await _monitor_broadcast(bot, ev, group_id, "\n".join(clan_info.notice_coop))
                clan_info.notice_fighter.clear()
                clan_info.notice_coop.clear()

                record_sync_ok = await clan_info.add_record(
                    clan_battle_top["damage_history"], loop_num, clan_battle_top["boss_info"])
                if loop_num != clan_info.loop_num:
                    raise CancleError
                if change:
                    notice_progress = []
                    for history in clan_battle_top["damage_history"]:
                        if history["create_time"] > clan_info.latest_time:
                            key = (str(history.get("viewer_id")), history["lap_num"], str(history["order_num"]), history["create_time"])
                            clan_info.notice_dao.append(battle_notice(history, clan_info.settlements.get(key)))
                            if history["kill"]:
                                boss_order = int(history["order_num"])
                                boss = clan_info.boss[boss_order - 1]
                                boss.last_kill_name = history["name"]
                                boss.last_kill_time = history["create_time"]
                                notice_progress.append(clan_info.general_boss())

                    clan_info.refresh_latest_time(clan_battle_top)
                    await _monitor_broadcast(bot, ev, group_id, "\n".join(clan_info.notice_dao[::-1]))
                    clan_info.notice_dao.clear()
                    await _monitor_broadcast(bot, ev, group_id, "\n".join(notice_progress))

                bosses = boss_snapshot(clan_info, time.time())
                clan_info.error_count = 0
                if loop_num != clan_info.loop_num:
                    raise CancleError
                previous = run_group.get(group_id, {}).get("snapshot", {})
                if previous.get("clan_battle_id") != clan_info.event.id:
                    previous = {}
                records_synced_at = (
                    int(time.time()) if record_sync_ok is True
                    else previous.get("records_synced_at", 0)
                )

                # 保存最新状态快照，供离线「状态」命令展示
                previous_monitor_snapshot = (
                    run_group.get(group_id, {}).get("snapshot")
                    if isinstance(run_group.get(group_id), dict)
                    else None
                )
                next_monitor_snapshot = {
                    "time": state_updated_at,
                    "rank": clan_info.rank,
                    "rank_at": clan_info.rank_at,
                    "boss": clan_info.general_boss(),
                    "bosses": bosses,
                    "clan_battle_id": clan_battle_top.get("clan_battle_id", getattr(clan_info, "clan_battle_id", 0)),
                    "battle_start": clan_info.event.start,
                    "battle_end": clan_info.event.end - 1,
                    "records_synced_at": records_synced_at,
                    "record_sync_ok": record_sync_ok is True,
                    **({"monitor_owner_uuid": lease.owner, "monitor_name": clan_info.user_name}
                       if lease else {"monitor_qq_id": qq_id}),
                }
                if _set_monitor_snapshot(group_id, next_monitor_snapshot):
                    await _save_run_group()
                    try:
                        room_key = str(lease.room if lease else group_id)
                        now_mono = time.monotonic()
                        changed = _monitor_snapshot_changed(
                            previous_monitor_snapshot,
                            run_group.get(group_id, {}).get("snapshot"),
                        )
                        last_sync = _last_monitor_snapshot_sync_at.get(room_key, 0.0)
                        if (
                            changed
                            or (now_mono - last_sync) >= _MONITOR_HEARTBEAT_SYNC_INTERVAL_SECONDS
                        ):
                            _last_monitor_snapshot_sync_at[room_key] = now_mono
                            from src.plugins.management import schedule_snapshot_sync

                            schedule_snapshot_sync(
                                "clanbattle",
                                room_key,
                                delay=2.0 if changed else 5.0,
                            )
                    except Exception:
                        pass

            except Exception as e:
                print(traceback.format_exc())
                clan_info.loop_check = False
                if await _stop_if_loop_invalid(bot, ev, group_id, clan_info, loop_num):
                    return
                # 临时异常期间保留运行字段，使进程或容器重启后仍可自动恢复。
                _set_monitor_registered(group_id, self_id, qq_id)
                if lease and not await accounts.mark(lease, "采集暂时中断，等待恢复。"):
                    return

                # 探测旧会话，区分顶号/终止态、本地网络波动与普通错误
                reachable, status, message = await clan_info.probe_session()
                if await _stop_if_loop_invalid(bot, ev, group_id, clan_info, loop_num):
                    return
                logger.warning(
                    f"priconne monitor error, group={group_id}, reachable={reachable}, "
                    f"status={status}, message={message!r}, error={e!r}"
                )
                original_status = e.code if isinstance(e, ApiException) else None
                reason = _terminal_status_reason(original_status, str(e))
                if reason or (not reachable and (reason := _terminal_status_reason(status, message))):
                    _set_monitor_stopped(group_id)
                    if lease:
                        await _save_run_group(stopped_reason=reason)
                    else:
                        await _save_run_group()
                    await _loop_send(bot, ev, group_id, reason)
                    return

                # 后续探测成功不能抹掉本次临时故障，也无需重新登录。
                if (_is_network_error(e) or original_status in RETRYABLE_SERVER_ERROR_STATUS
                        or (not reachable and status in RETRYABLE_SERVER_ERROR_STATUS)):
                    clan_info.error_count += 1
                    wait = 2 ** min(clan_info.error_count, 7)
                    wait = min(wait, 120)
                    logger.warning(f"priconne monitor backoff: group={group_id}, wait={wait}s, attempt={clan_info.error_count}")
                    if await _stop_if_loop_invalid(bot, ev, group_id, clan_info, loop_num):
                        return
                    await asyncio.sleep(wait)
                    if await _stop_if_loop_invalid(bot, ev, group_id, clan_info, loop_num):
                        return
                    await _resume_monitor_if_current(
                        clan_info, group_id, self_id, qq_id, loop_num
                    )
                    continue

                if clan_info.error_count >= MAX_RETRY:
                    clan_info.error_count = 0
                    _set_monitor_stopped(group_id)
                    reason = "超过最大重试次数，监控已退出"
                    if lease:
                        await _save_run_group(stopped_reason=reason)
                    else:
                        await _save_run_group()
                    await _loop_send(bot, ev, group_id, reason)
                    return

                clan_info.error_count += 1
                if clan_info.error_count <= 2:
                    # 前两次先原地重试（网络抖动等瞬时错误）
                    await _loop_send(bot, ev, group_id, f"监控异常，正在重试（第{clan_info.error_count}次）")
                    if await _stop_if_loop_invalid(bot, ev, group_id, clan_info, loop_num):
                        return
                else:
                    if await _reconnect_once(group_id, lease, bot):
                        if await _stop_if_loop_invalid(bot, ev, group_id, clan_info, loop_num):
                            return
                        clan_info.error_count = 0
                        await _loop_send(bot, ev, group_id, "监控已自动重连")
                        if await _stop_if_loop_invalid(bot, ev, group_id, clan_info, loop_num):
                            return
                    else:
                        if await _stop_if_loop_invalid(bot, ev, group_id, clan_info, loop_num):
                            return
                        wait = min(2 ** clan_info.error_count, 60)
                        await _loop_send(bot, ev, group_id, f"重连失败，{wait}秒后继续尝试（第{clan_info.error_count}次）")
                        if await _stop_if_loop_invalid(bot, ev, group_id, clan_info, loop_num):
                            return
                        await asyncio.sleep(wait)
                        if await _stop_if_loop_invalid(bot, ev, group_id, clan_info, loop_num):
                            return
                await _resume_monitor_if_current(
                    clan_info, group_id, self_id, qq_id, loop_num
                )
        await asyncio.sleep(1)


@sv.on_fullmatch('取消出刀监控', feature="clanbattle", uuid_scope="both", group_only=True)
async def delete_monitor(bot, ev):
    try:
        await accounts.cancel(ev.group_id, ev.user_id, admin=priv.check_priv(ev, priv.ADMIN))
    except ValueError as exc:
        await bot.send(ev, str(exc))
        return
    runtime_key = await monitor_group(ev.group_id)
    _invalidate_monitor_loop(runtime_key)
    _set_monitor_stopped(runtime_key)
    if task := _workers.get(ev.group_id):
        if not task.cancelling():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    await bot.send(ev, "本群出刀监控已取消。")


def _report_message(rendered, *, intro="", details=""):
    # Recognize only complete image lines from our renderers. Keep player notes literal.
    message = Message()
    if intro:
        message.append(MessageSegment.text(intro + "\n"))
    parts = re.split(r"(?m)^\[CQ:image,file=base64://([A-Za-z0-9+/=]+)\]$", rendered)
    for index, part in enumerate(parts):
        if index % 2:
            message.append(MessageSegment.image("base64://" + part))
        elif part.strip():
            message.append(MessageSegment.text(part.strip()))
    if details:
        message.append(MessageSegment.text("\n" + details))
    return message


async def _send_report(bot, ev, rendered, *, intro="", details=""):
    if getattr(ev, "platform", None) == "qq":
        message = _report_message(rendered, intro=intro, details=details)
        if message:
            await bot.send(ev, message)
        return
    if intro:
        await bot.send(ev, MessageSegment.text(intro))
    if rendered:
        await bot.send(ev, rendered)
    if details:
        await bot.send(ev, MessageSegment.text(details))


async def _status_records(group_id, period, now):
    try:
        with timed_stage("records"):
            return await RecordDao(group_id, period).get_report_records(period.start, min(period.end, now + 1))
    except Exception as error:
        logger.opt(exception=error).warning(f"状态图伤害样本读取失败，group={group_id}")
        return []


async def _status_member_names(bot, ev, users, config, fallbacks):
    if ev.platform != "qq":
        links = await report_member_links(ev.group_id)
        return await _chat_member_names(bot, ev, users, config, links, fallbacks=fallbacks)

    from src.plugins.platform_adapter.identity import official_group_member_names

    names = await official_group_member_names(bot._bot, ev._event, users, fallbacks=dict.fromkeys(users))
    missing = [user for user, name in names.items() if not name]
    if missing:
        links = await report_member_links(ev.group_id)
        roster = member_roster(config)
        for user in missing:
            names[user] = roster.get(str(links.get(str(user)))) or fallbacks.get(user) or "群成员"
    return names


async def _send_battle_status(bot, ev, details=False):
    if not getattr(ev, "group_id", None):
        await bot.send(ev, "请在公会群中查看状态。")
        return
    period = await _event_period(bot, ev)
    if period is None:
        return
    now = int(time.time())
    with timed_stage("monitor"):
        monitor_id = await monitor_group(ev.group_id)
        snapshot, online = await monitor_context(monitor_id, now, period)
    bosses = snapshot_bosses(snapshot)
    names, config = {}, {}
    clan = clanbattle_info.get(monitor_id)
    if online and bosses and snapshot.get("clan_battle_id", getattr(getattr(clan, "event", None), "id", None)) == period.id:
        with timed_stage("roster"):
            config = await load_config(os.path.join(clan_path, str(ev.group_id), "clanbattle.json")) or {}
    qq = getattr(clan, "qq_id", None) if getattr(getattr(clan, "event", None), "id", None) == period.id else None
    qq = qq or snapshot.get("monitor_qq_id")
    owner = snapshot.get("monitor_owner_uuid")
    legacy_monitor = type(qq) is int and qq > 0 and isinstance(monitor_id, int)
    monitor_name = snapshot.get("monitor_name") if owner else None
    record_task = queue_task = None
    async with asyncio.TaskGroup() as tasks:
        if config.get("clan_battle_id") == period.id:
            record_task = tasks.create_task(_status_records(ev.group_id, period, now))
            queue_task = tasks.create_task(_period_queues(ev.group_id, bosses, period, now))
        users = _queue_users(await queue_task) if details and queue_task is not None else set()
        with timed_stage("members"):
            if owner and getattr(ev, "platform", None) and not legacy_monitor:
                users.add(owner)
            if users:
                names = await _status_member_names(bot, ev, users, config, {owner: monitor_name})
                monitor_name = names.get(owner) or monitor_name
            if legacy_monitor:
                try:
                    member = await bot.get_group_member_info(group_id=monitor_id, user_id=qq)
                    name = member.get("card") or member.get("nickname")
                    monitor_name = f"{name} (QQ {qq})" if name else f"QQ {qq}"
                except Exception:
                    monitor_name = f"QQ {qq}"
    queues = queue_task.result() if queue_task is not None else {}
    records = record_task.result() if record_task is not None else []
    with timed_stage("monitor"):
        now, snapshot, online, bound = await recheck_scene(ev.group_id, monitor_id, clan, period)
    if not online or not bound:
        queues, names = {}, {}
    if (not snapshot or clan is not clanbattle_info.get(monitor_id) or snapshot.get("monitor_qq_id", qq) != qq
            or snapshot.get("monitor_owner_uuid") != owner):
        monitor_name = None
    image = await timed_to_thread("render", status_report, snapshot, online, now, period, ev.group_id,
                                  queues, names, details, records, monitor_name, config if bound else None)
    await _send_report(bot, ev, image)


@sv.on_fullmatch('状态', feature="clanbattle", uuid_scope="both", group_only=True, report_timing="状态")
async def daostate(bot, ev):
    await _send_battle_status(bot, ev)


@sv.on_fullmatch('boss状态', feature="clanbattle", uuid_scope="both", group_only=True, report_timing="boss状态")
async def bosstate(bot, ev):
    await _send_battle_status(bot, ev, details=True)


@sv.on_fullmatch('开启本期登记', feature="clanbattle", uuid_scope="both", group_only=True)
async def open_registrations(bot, ev):
    if not priv.check_priv(ev, priv.ADMIN):
        await bot.send(ev, "开启本期登记需要群主或群管理员权限。")
        return
    try:
        period = await get_period(include_upcoming=True)
        _, changed = await bind_registration_period(ev.group_id, period, manual=True)
    except ValueError as exc:
        await bot.send(ev, str(exc))
        return
    if isinstance(bot._bot, QQBot) and store_ready():
        await native_group(OfficialIdentity.from_event(bot._bot, ev._event))
    state = "已开启" if changed else "已经开启"
    await bot.send(ev, f"本群第{period.id}期会战登记{state}，可预约、挂树和留言申请。伤害申报需要最新监控状态。")


@sv.on_rex(r'^预约\s?(\d)(\s\d+)?(\s\S*)?$', feature="clanbattle", uuid_scope="both", group_only=True)
async def subscirbe(bot, ev):
    period = await _registration_period(bot, ev)
    if period is None:
        return
    group_id = ev.group_id
    uid = ev.user_id
    match = ev['match']
    boss = int(match.group(1))

    if boss > 5 or boss < 1:
        await bot.send(ev, "不约，滚")
        return

    if lap_arg := match.group(2):
        lap = int(lap_arg)
    else:
        snapshot, online = await _report_context(group_id, int(time.time()), period)
        bosses = snapshot_bosses(snapshot) if online else None
        if not bosses or bosses[boss - 1]["lap_num"] < 1:
            await bot.send(ev, f"暂无本期有效进度，请指定周目，例如【预约 {boss} 42】。", at_sender=True)
            return
        lap = bosses[boss - 1]["lap_num"] + 1

    subDao = SubscribeDao(group_id)
    if text := match.group(3):
        text = text[1:]

    try:
        saved = await subDao.add_subscribe(uid, boss, lap, text or " ", period=period)
    except RegistrationConflict as exc:
        await bot.send(ev, str(exc), at_sender=True)
        return
    if saved:
        target = f"{lap}周目{boss}王" if lap else f"{boss}王（不限周目）"
        await bot.send(ev, f"预约成功，目标 {target}。", at_sender=True)
    else:
        await bot.send(ev, '预约失败', at_sender=True)


@sv.on_fullmatch('预约表', only_to_me=False, feature="clanbattle", uuid_scope="both", group_only=True)
async def formsubscribe(bot, ev):
    await _send_registration_list(bot, ev, "subscribe")


@sv.on_rex(r'^取消预约\s?(\d)$', feature="clanbattle", uuid_scope="both", group_only=True, member_target=True)
async def cancelsubscirbe(bot, ev):
    group_id = ev.group_id
    match = ev['match']
    boss = int(match.group(1))

    if boss > 5 or boss < 1:
        await bot.send(ev, "爬爬")
        return

    try:
        uid = await registration_target(bot._bot, ev._event, ev.user_id, admin_required=True)
    except IdentityConflict as exc:
        await bot.send(ev, str(exc))
        return
    subDao = SubscribeDao(group_id)
    await subDao.delete_subscriber(uid, boss)

    await bot.send(ev, '取消成功', at_sender=True)


@sv.on_rex(r'^清空预约\s?(\d)$', feature="clanbattle", uuid_scope="both", group_only=True)
async def cleansubscirbe(bot, ev):
    group_id = ev.group_id
    if not priv.check_priv(ev, priv.ADMIN):
        await bot.send(ev, '权限不足')
    else:
        match = ev['match']
        boss = int(match.group(1))
        if boss > 5 or boss < 1:
            await bot.send(ev, "爬爬")
            return
        subDao = SubscribeDao(group_id)
        await subDao.clear_subscriber(boss)
        await bot.send(ev, '清除成功', at_sender=True)


@sv.on_fullmatch(('sl', 'SL', "Sl"), feature="clanbattle", uuid_scope="both", group_only=True)
async def addsl(bot, ev):
    group_id = ev.group_id
    sl_dao = SLDao(group_id)
    result = await sl_dao.add_sl(ev.user_id)
    if result == 0:
        await bot.send(ev, 'SL已记录', at_sender=True)
    elif result == 1:
        await bot.send(ev, '今天已经SL过了', at_sender=True)
    else:
        await bot.send(ev, '数据库错误 请查看log')


@sv.on_fullmatch(('sl?', 'SL?', 'sl？', 'SL？'), feature="clanbattle", uuid_scope="both", group_only=True)
async def issl(bot, ev):
    group_id = ev.group_id
    sl_dao = SLDao(group_id)
    result = await sl_dao.check_sl(ev.user_id)
    if result == 0:
        await bot.send(ev, '今天还没有使用过SL', at_sender=True)
    elif result == 1:
        await bot.send(ev, '今天已经SL过了', at_sender=True)
    else:
        await bot.send(ev, '数据库错误 请查看log')


@sv.on_rex(r"^(上|挂)树\s?(\d)\s?(.+)?$", feature="clanbattle", uuid_scope="both", group_only=True)
async def climbtree(bot, ev):
    period = await _registration_period(bot, ev)
    if period is None:
        return
    group_id = ev.group_id
    uid = ev.user_id
    match = ev['match']
    boss = int(match.group(2))
    if not 1 <= boss <= 5:
        await bot.send(ev, "BOSS编号须为1–5。")
        return
    text = match.group(3)

    treeDao = TreeDao(group_id)

    try:
        saved = await treeDao.add_tree(uid, boss, text or " ", period=period)
    except RegistrationConflict as exc:
        await bot.send(ev, str(exc), at_sender=True)
        return
    if saved:
        await bot.send(ev, '上树成功', at_sender=True)
    else:
        await bot.send(ev, '上树失败', at_sender=True)


@sv.on_fullmatch('下树', feature="clanbattle", uuid_scope="both", group_only=True, member_target=True)
async def offtree(bot, ev):
    try:
        uid = await registration_target(bot._bot, ev._event, ev.user_id, admin_required=True)
    except IdentityConflict as exc:
        await bot.send(ev, str(exc))
        return
    group_id = ev.group_id

    treeDao = TreeDao(group_id)
    await treeDao.delete_tree(uid)

    await bot.send(ev, '下树成功', at_sender=True)


@sv.on_fullmatch('查树', feature="clanbattle", uuid_scope="both", group_only=True)
async def tree_list(bot, ev):
    await _send_registration_list(bot, ev, "tree")


async def _send_registration_list(bot, ev, kind):
    if not getattr(ev, "group_id", None):
        await bot.send(ev, "请在公会群中查看登记。")
        return
    period = await _event_period(bot, ev)
    if period is None:
        return
    group_id, now = ev.group_id, int(time.time())
    path = os.path.join(clan_path, str(group_id), "clanbattle.json")
    config = await load_config(path) or {}
    bound = config.get("clan_battle_id") == period.id
    entries, names = {}, {}
    if period.active(now) and bound:
        dao = SubscribeDao(group_id) if kind == "subscribe" else TreeDao(group_id)
        for order in range(1, 6):
            rows = await (dao.get_subscriber(order) if kind == "subscribe" else dao.get_tree(order))
            entries[order] = [row for row in rows if kind == "subscribe" or period.start <= row[1] <= now]
        users = {row[0] for rows in entries.values() for row in rows}
        links = await report_member_links(group_id)
        names = await _chat_member_names(bot, ev, users, config, links)
        # 名称查询期间可能换期，展示前重新核验绑定与活动边界。
        now = int(time.time())
        config = await load_config(path) or {}
        bound = config.get("clan_battle_id") == period.id
        if not period.active(now) or not bound:
            entries, names = {}, {}
    snapshot, online = await _report_context(group_id, now, period)
    image = await asyncio.to_thread(registration_report, kind, entries, names, now, period,
                                    group_id, snapshot, online, bound)
    await _send_report(bot, ev, image)


@sv.on_rex(r'^(?:申请出刀|进|打)\s*(\d)\s*(.*)$', feature="clanbattle", uuid_scope="both", group_only=True, member_target=True)
async def apply(bot, ev):
    if not getattr(ev, "group_id", None):
        await bot.send(ev, "请在公会群中申请出刀。")
        return
    group_id = ev.group_id
    match = ev['match']

    applyDao = ApplyDao(group_id)
    boss = int(match.group(1))
    text = match.group(2).strip()
    if not 1 <= boss <= 5:
        await bot.send(ev, "BOSS编号须为1–5。")
        return
    try:
        declared = parse_declaration_input(text)
    except ValueError as error:
        await bot.send(ev, str(error))
        return
    period = await _registration_period(bot, ev)
    if period is None:
        return
    try:
        uid = await registration_target(bot._bot, ev._event, ev.user_id, admin_required=bool(declared))
    except IdentityConflict as exc:
        await bot.send(ev, str(exc))
        return
    if declared:
        now = int(time.time())
        snapshot, online = await _report_context(group_id, now, period)
        bosses = snapshot_bosses(snapshot)
        event = snapshot.get("clan_battle_id")
        if not online or bosses is None or event != period.id:
            await bot.send(ev, "伤害申报需要最新会战状态，请开启出刀监控并等待刷新。普通留言申请仍可使用。")
            return
        target = bosses[boss - 1]
        if not target["available"] or not target["current_hp"]:
            await bot.send(ev, "该王当前无法挑战，请使用预约登记后续安排。")
            return
        declared.update(event=event, lap=target["lap_num"], hp=target["current_hp"])
        text = encode_declaration(declared)

    try:
        saved = await applyDao.add_apply(uid, boss, text or " ", period=period)
    except RegistrationConflict as exc:
        await bot.send(ev, str(exc), at_sender=True)
        return
    if saved:
        response = "申请成功"
        if declared:
            response += f"｜{boss}王 {declaration_text(text)}\n血量变化或超过30分钟后请重新申请；多王申报需取消后确定目标。"
        await bot.send(ev, MessageSegment.text(response), at_sender=True)
    else:
        await bot.send(ev, "申请失败", at_sender=True)


@sv.on_rex(r"^(?:取消申请|不进了|不打了)$", feature="clanbattle", uuid_scope="both", group_only=True, member_target=True)
async def checktree(bot, ev):
    group_id = ev.group_id
    try:
        uid = await registration_target(bot._bot, ev._event, ev.user_id, admin_required=True)
    except IdentityConflict as exc:
        await bot.send(ev, str(exc))
        return

    applyDao = ApplyDao(group_id)
    await applyDao.delete_apply(uid)

    await bot.send(ev, '取消成功', at_sender=True)


async def _event_period(bot, ev):
    try:
        with timed_stage("period"):
            return await get_period()
    except ValueError as error:
        await bot.send(ev, str(error))
        return None


async def _registration_period(bot, ev):
    period = await _event_period(bot, ev)
    if period is None:
        return None
    if not period.active(time.time()):
        await bot.send(ev, period.label(time.time()) + "\n当前不在出刀活动时间内。")
        return None
    config = await load_config(os.path.join(clan_path, str(ev.group_id), "clanbattle.json"))
    if not config or config.get("clan_battle_id") != period.id:
        await bot.send(ev, "登记尚未绑定本期会战，请群主或管理员发送【开启本期登记】，也可开启出刀监控刷新。")
        return None
    return period


async def _report_context(group_id, now, period=None):
    from .service import report_context
    return await report_context(group_id, now, period)


async def _period_queues(group_id, bosses, period, now, *, subscribers=False):
    with timed_stage("queues"):
        queues = await _read_report_queues(group_id, [boss["order"] for boss in bosses], subscribers=subscribers)
    return {order: {kind: [row for row in rows if kind == "subscribe" or period.start <= row[1] <= now]
                    for kind, rows in queue.items()} for order, queue in queues.items()}


def _queue_users(queues):
    return {entry[0] for queue in queues.values() for entries in queue.values() for entry in entries}


async def _chat_member_names(bot, ev, users, config, links, *, fallbacks=None):
    from .service import member_display_names, user_numbers
    if ev.platform == "qq":
        return await member_display_names(bot, None, users, links, config, {}, event=ev._event, fallbacks=fallbacks)
    numbers = await user_numbers(users)
    names = await member_display_names(bot, ev._event.group_id, users, links, config, numbers, fallbacks=fallbacks)
    return {user: f"{name} (QQ {numbers[user]})" if user in numbers and isinstance(user, str) else name
            for user, name in names.items()}


@sv.on_prefix('登记会战成员', '取消会战成员登记', feature="clanbattle", uuid_scope="qq")
async def member_registration(bot, ev):
    if not getattr(ev, "group_id", None):
        await bot.send(ev, "请在公会群中登记成员身份。")
        return
    if ev.subjects is not None:
        from src.platform_identity import IdentityConflict
        from src.plugins.platform_adapter.identity import official_member_mentions
        from . import ownership, sql
        argument = ev.message.extract_plain_text().strip()
        cancel = ev.prefix == "取消会战成员登记"
        if (cancel and argument) or (not cancel and not re.fullmatch(r"[1-9][0-9]*", argument)):
            await bot.send(ev, "格式：【登记会战成员 游戏ID】或【取消会战成员登记】。")
            return
        try:
            others = await official_member_mentions(bot._bot, ev._event, admin_required=True)
            target = others[0] if others else ev.user_id
            if target != ev.user_id and not priv.check_priv(ev, priv.ADMIN):
                raise IdentityConflict("代他人操作会战成员登记需要群管理员权限。")
            period = await get_period()
            async with sql.get_session() as session, session.begin():
                result = await ownership.register_game_member(session,ev.group_id,target,None if cancel else argument,period.id)
        except ValueError as exc:
            result = str(exc)
        await bot.send(ev, result)
        return
    mentions = [segment.data.get("qq") for segment in ev.message if segment.type == "at"]
    if len(mentions) > 1 or any(not re.fullmatch(r'[1-9][0-9]{0,19}', str(qq)) for qq in mentions):
        await bot.send(ev, "每次只能为一名成员登记，不能@全体。")
        return
    qq = int(mentions[0]) if mentions else ev.user_id
    if qq != ev.user_id and not priv.check_priv(ev, priv.ADMIN) and not await _is_superuser(bot, ev):
        await bot.send(ev, "代他人操作会战成员登记需要群管理员权限。")
        return
    argument = "".join(segment.data.get("text", "") for segment in ev.message if segment.type == "text").strip()
    cancel = ev.prefix == '取消会战成员登记'
    if (cancel and argument) or (not cancel and not re.fullmatch(r'[1-9][0-9]*', argument)):
        await bot.send(ev, "格式：【登记会战成员 游戏ID】或【取消会战成员登记】；群管理员可附加@成员。")
        return
    from .service import change_member_link
    from fastapi import HTTPException
    try:
        result = await change_member_link(bot, ev.group_id, qq, None if cancel else argument,
                    actor=ev.user_id, admin=priv.check_priv(ev, priv.ADMIN) or await _is_superuser(bot, ev))
    except (HTTPException, ValueError) as error:
        await bot.send(ev, getattr(error, "detail", str(error)))
        return
    await bot.send(ev, MessageSegment.text(result["message"]))


def _dispatch_ready(snapshot, online, now, period):
    synced = snapshot.get("records_synced_at")
    return bool(period and period.active(now) and online and snapshot.get("clan_battle_id") == period.id
                and snapshot.get("record_sync_ok") is True and type(synced) in (int, float)
                and 0 <= now - synced <= 120)


@sv.on_prefix('剩余补偿', '查补偿', '我的补偿', feature="clanbattle", uuid_scope="qq", report_timing="剩余补偿")
async def query_carry_inventory(bot, ev):
    if not getattr(ev, "group_id", None):
        await bot.send(ev, "请在公会群中查询补偿库存。")
        return
    if ev.subjects is not None:
        from src.platform_identity import IdentityConflict
        from src.plugins.platform_adapter.identity import official_member_mentions
        try:
            with timed_stage("members"):
                mentions = await official_member_mentions(bot._bot,ev._event)
        except IdentityConflict as exc:
            await bot.send(ev,str(exc))
            return
    else:
        mentions = [segment.data.get("qq") for segment in ev.message if segment.type == "at"]
    argument = "".join(segment.data.get("text", "") for segment in ev.message if segment.type == "text").strip()
    if argument or len(mentions) > 1 or (ev.subjects is None and any(not re.fullmatch(r'[1-9][0-9]{0,19}', str(qq)) for qq in mentions)):
        await bot.send(ev, "格式：【剩余补偿】【我的补偿】或【查补偿 @成员】，不能@全体。")
        return
    if mentions and ev.prefix == '我的补偿':
        await bot.send(ev, "查询他人请用【查补偿 @成员】。")
        return
    period = await _event_period(bot, ev)
    if period is None:
        return
    now, group_id = int(time.time()), ev.group_id
    if not period.active(now):
        await bot.send(ev, period.label(now) + "\n当前没有本期可用补偿。")
        return
    with timed_stage("roster"):
        config = await load_config(os.path.join(clan_path, str(group_id), "clanbattle.json"))
    if not isinstance(config, dict) or config.get("clan_battle_id") != period.id:
        await bot.send(ev, "名册尚未绑定本期会战，请让监控人发送【出刀监控】刷新。")
        return
    player_id = None
    if mentions or ev.prefix == '我的补偿':
        qq = str(mentions[0]) if mentions else str(ev.user_id)
        with timed_stage("members"):
            links = await load_config(os.path.join(clan_path, str(group_id), "member_links.json"))
        player_id = links.get(qq) if isinstance(links, dict) else None
        if str(player_id) not in member_roster(config):
            await bot.send(ev, "该成员尚未关联本期游戏ID，请使用【登记会战成员 游戏ID】；管理员可@成员代登记。")
            return
    with timed_stage("records"):
        records = await RecordDao(group_id, period).get_report_records(max(period.start, int(pcr_date(now).timestamp())), min(now + 1, period.end))
    with timed_stage("monitor"):
        snapshot, online = await _report_context(group_id, now, period)
    hint = "" if _dispatch_ready(snapshot, online, now, period) else "监控离线，记录待核验。" if not online else "战绩同步待核验。"
    with timed_stage("render"):
        message = carryover_report(records, config, now, period, player_id=player_id, status_hint=hint)
    if player_id is not None:
        await bot.send(ev, MessageSegment.text(message))
    else:
        await _send_report(bot, ev, message)


@sv.on_fullmatch('今日出刀', '今日刀表', feature="clanbattle", uuid_scope="both", report_timing="今日刀表")
async def today_state(bot, ev):
    if not getattr(ev, "group_id", None):
        await bot.send(ev, "请在公会群中查询报表。")
        return
    group_id = ev.group_id
    now = int(time.time())
    with timed_stage("roster"):
        config = await load_config(os.path.join(clan_path, str(group_id), "clanbattle.json"))
    period = await _event_period(bot, ev)
    if period is None:
        return
    with timed_stage("records"):
        data = await RecordDao(group_id).get_report_records(
            max(period.start, int(pcr_date(now).timestamp())), min(period.end, now + 1)
        ) if period.active(now) else []
    with timed_stage("monitor"):
        snapshot, online = await _report_context(group_id, now, period)
    hint = "" if _dispatch_ready(snapshot, online, now, period) else "战绩同步待核验。" if online else "监控离线，记录待核验。"
    with timed_stage("render"):
        image = daily_report(data, config, now, period, hint)
    await _send_report(bot, ev, image)


@sv.on_fullmatch('出刀时段', feature="clanbattle", uuid_scope="both")
async def time_preference(bot, ev):
    if not getattr(ev, "group_id", None):
        await bot.send(ev, "请在公会群中查询报表。")
        return
    group_id = ev.group_id
    now = int(time.time())
    config = await load_config(os.path.join(clan_path, str(group_id), "clanbattle.json"))
    data = await RecordDao(group_id).get_report_records(0, now + 1)
    try:
        period = await get_period()
    except ValueError:
        period = None
    monitor_id = await monitor_group(group_id)
    monitor = clanbattle_info.get(monitor_id)
    snapshot, online = await monitor_context(monitor_id, now, period)
    bosses = snapshot_bosses(snapshot)
    queues_ready = online and period and period.active(now) and config and config.get("clan_battle_id") == period.id
    queues = await _period_queues(group_id, bosses, period, now, subscribers=True) if queues_ready and bosses else {}
    links = await report_member_links(group_id)
    names = await _chat_member_names(bot, ev, _queue_users(queues), config, links)
    if period:
        now, snapshot, online, bound = await recheck_scene(group_id, monitor_id, monitor, period)
        if not online or not bound:
            queues, names = {}, {}
    bosses = snapshot_bosses(snapshot)
    dispatch = build_dispatch(data, config, now, period, links, bosses, queues,
                              _dispatch_ready(snapshot, online, now, period), names)
    await _send_report(bot, ev, report_status(snapshot, online, now) + "\n"
                   + preference_report(data, config, now, activity_report(dispatch, group_id)))


@sv.on_fullmatch('会战指挥台', 'BOSS推进参考', 'boss推进参考', feature="clanbattle", uuid_scope="both")
async def command_center(bot, ev):
    if not getattr(ev, "group_id", None):
        await bot.send(ev, "请在公会群中查询报表。")
        return
    group_id = ev.group_id
    now = int(time.time())
    period = await _event_period(bot, ev)
    if period is None:
        return
    monitor_id = await monitor_group(group_id)
    monitor = clanbattle_info.get(monitor_id)
    snapshot, online = await monitor_context(monitor_id, now, period)
    bosses = snapshot_bosses(snapshot)
    records = await RecordDao(group_id).get_report_records(period.start, min(period.end, now + 1))
    config = await load_config(os.path.join(clan_path, str(group_id), "clanbattle.json")) or {}
    links = await report_member_links(group_id)
    queues_ready = online and bosses and period.active(now) and config.get("clan_battle_id") == period.id
    queues = await _period_queues(group_id, bosses, period, now, subscribers=True) if queues_ready else {}
    names = await _chat_member_names(bot, ev, _queue_users(queues), config, links)
    now, snapshot, online, bound = await recheck_scene(group_id, monitor_id, monitor, period)
    bosses = snapshot_bosses(snapshot)
    if not online or not bound or not bosses:
        queues, names = {}, {}
    header = "会战指挥台\n" + period.label(now) + "\n" + report_status(snapshot, online, now)
    if not bound:
        config, links = {}, {}
    dispatch = build_dispatch(records, config, now, period, links, bosses, queues,
                              _dispatch_ready(snapshot, online, now, period), names)
    if not bosses:
        boss_text = snapshot.get("boss")
        if not isinstance(boss_text, str):
            boss_text = "暂无历史进度。"
        intro = header + "\n" + boss_text + "\n缺少结构化状态，请开启出刀监控刷新；当前队列有效性未知。"
        pages = coordination_reports(dispatch, group_id) if dispatch["active"] and dispatch["members"] else ""
        await _send_report(bot, ev, pages, intro=intro)
        return
    if not queues:
        header += "\n现场队列待确认；本期登记可通过【预约表】【查树】查看。"
    table, details = control_report(bosses, records, queues, names, now, online, period.id,
                                    coordination_reports(dispatch, group_id))
    await _send_report(bot, ev, header + "\n完整刀参考仅使用本期同王同阶段已保存战绩。\n" + table, details=details)


async def _review_payload(group_id, period, now, final=False):
    snapshot, _ = await _report_context(group_id, now, period)
    synced_at = snapshot.get("records_synced_at", 0)
    sync_ok = False
    clan = clanbattle_info.get(group_id)
    if final and clan is not None and getattr(getattr(clan, "event", None), "id", None) == period.id:
        try:
            sync_ok = await clan.sync_final_records(period) is True
            if sync_ok:
                synced_at = int(time.time())
        except Exception as e:
            logger.opt(exception=e).warning(f"期末战绩补采失败，group={group_id}")
    config = await load_config(os.path.join(clan_path, str(group_id), "clanbattle.json")) or {}
    roster = member_roster(config) if config.get("clan_battle_id") == period.id else {}
    records = await RecordDao(group_id).get_report_records(period.start, min(period.end, now + 1))
    return dict(period_id=period.id, group_id=group_id, now=now, records=records,
                config={"clan_battle_id": period.id, "member_by_id": roster},
                sync_ok=sync_ok, synced_at=synced_at)


@sv.on_fullmatch("会战复盘", "会战总结", "刀伤分布", "刀伤分档", feature="clanbattle", uuid_scope="both")
async def battle_review(bot, ev):
    if not getattr(ev, "group_id", None):
        await bot.send(ev, "请在公会群中查询报表。")
        return
    period = await _event_period(bot, ev)
    if period is None:
        return
    now = int(time.time())
    payload = await _review_payload(ev.group_id, period, now)
    data = build_review(payload["records"], payload["config"], now, period, ev.group_id)
    command = ev.message.extract_plain_text().strip()
    pages = ("distribution",) if command == "刀伤分布" else (("ranges",) if command == "刀伤分档" else REVIEW_PAGES)
    for index, page in enumerate(pages):
        image = await asyncio.to_thread(render_review, data, page)
        await _send_report(bot, ev, (f"第{period.id}期会战复盘｜已保存战绩\n" if index == 0 else "") + image)


async def _send_event_summary(bot, group_id, period, now):
    async def prepare():
        return await _review_payload(group_id, period, now, final=True)

    async def render(payload, page):
        if payload.get("group_id") != group_id:
            raise ValueError("总结发送记录群号不匹配，取消发送。")
        data = build_review(payload["records"], payload["config"], payload["now"], period, group_id)
        image = await asyncio.to_thread(render_review, data, page)
        if page == "overview":
            status = "期末战绩已同步" if payload["sync_ok"] else "期末补采未完成，仅展示已保存战绩"
            return f"第{period.id}期会战总结｜{status}\n" + image
        return image

    async def send(page, message):
        message = _report_message(message)
        if str(group_id).isdecimal():
            await send_group(bot, group_id, message)
        else:
            await send_bound_group(await _monitor_address(group_id), message, preferred=bot, feature="clanbattle")

    return await send_summary(os.path.join(clan_path, str(group_id), "summary_send.json"),
                              period, now, prepare, render, send)


@sv.scheduled_job("cron", minute="*/5", timezone=ZoneInfo("Asia/Shanghai"), max_instances=1, coalesce=True)
async def final_summary_broadcast():
    now = int(time.time())
    try:
        period = await get_period(now=now)
    except ValueError:
        return
    if not summary_due(period, now):
        return
    from src.plugins.permission_admin.core import get_permission_manager

    blocked = (get_permission_manager().get_snapshot("priconne") or {}).get("blocked_groups", [])
    recipients = await accounts.broadcast_targets(period.id, summary=True)
    for group_id, sender in recipients.items():
        if group_id in blocked:
            continue
        try:
            bot = await _push_bot(group_id, sender)
            await _send_event_summary(bot, group_id, period, now)
        except Exception as e:
            logger.opt(exception=e).warning(f"会战总结发送失败，将重试，group={group_id}, period={period.id}")


@sv.on_fullmatch('昨日出刀', feature="clanbattle", uuid_scope="both")
async def yesterday_state(bot, ev):
    group_id = ev.group_id
    period = await _event_period(bot, ev)
    if period is None:
        return
    db = RecordDao(group_id, period)
    data = await db.get_day_rcords(int(time.time()) - 3600 * 24)
    if not data:
        await bot.send(ev, period.label(time.time()) + "\n本期该日无战绩，请核验出刀监控。")
        return
    players = day_report(data)
    result = await get_stat(players, group_id)
    await _send_report(bot, ev, result)


@sv.on_fullmatch('回归性原理')
async def bigfun_check(bot, ev):
    try:
        msg = await bigfun_fix(ev.group_id, RecordDao(ev.group_id))
    except Exception as e:
        msg = str(e)
    await bot.send(ev, msg)


cleanup_cmd = on_regex(
    command_pattern(rf"启用肃正协议(?:\s+([0-9a-fA-F-]{{36}}))?{CONFIRMATION_SUFFIX}"),
    permission=PRIVATE_BOT_ADMIN,
)
register_feature(cleanup_cmd, "management", stateless=True)


@cleanup_cmd.handle()
async def kill_all(bot: Bot, event: Event, matcher: Matcher, group: tuple = RegexGroup()):
    room, code = group
    if room is None:
        await matcher.finish("请在超管好友私聊发送 启用肃正协议 <群 UUID>，查看待清理范围。")
    command = f"启用肃正协议 {room}"
    try:
        expected = consume_confirmation(bot, event, command, code) if code else None
        preview = await clear_group_data(room, app_id=bot.self_id if isinstance(bot, QQBot) else None, expected=expected)
    except ValueError as exc:
        await matcher.finish(str(exc))
    if code:
        await matcher.finish("已清理指定群的会战数据。")
    if not (preview.records or preview.registrations or preview.reminders):
        await matcher.finish("该群没有可清理的会战数据。")
    summary = (f"群 {preview.room} 将清理战绩 {preview.records} 条，"
               f"登记与 SL {preview.registrations} 条，提醒 {preview.reminders} 条。")
    await matcher.finish(preview_confirmation(bot, event, command, preview, summary))


@sv.on_fullmatch('当前战报', feature="clanbattle", uuid_scope="both")
async def get_report(bot, ev):
    group_id = ev.group_id
    period = await _event_period(bot, ev)
    if period is None:
        return
    db = RecordDao(group_id, period)
    data = await db.get_all_records()
    if not data:
        await bot.send(ev, "数据库为空，请确保开启出刀监控")
        return
    max_dao = await db.get_max_dao()
    players, all_damage, all_score = clanbattle_report(data, max_dao)
    img = await get_cbreport(players, all_damage, all_score)
    pending = sum(row.get("effective_damage") is None for row in data)
    coverage = f"{pending}条实际扣血待核验，排名与占比仅按已核验部分计算。" if pending else "按实际扣血计伤害与分数。"
    await _send_report(bot, ev, period.label(time.time()) + "\n" + coverage + "刀型按默认配对推断。\n" + img)


@sv.on_prefix('今日战报', '昨日战报', "我的战报", feature="clanbattle", uuid_scope="both")
async def player_report(bot, ev):
    name = ev.message.extract_plain_text().strip()
    if (preid := ev.prefix[:2]) == "今日":
        day = 0
    elif preid == "昨日":
        day = 1
    else:
        day = 5
    group_id = ev.group_id
    period = await _event_period(bot, ev)
    if period is None:
        return
    db = RecordDao(group_id, period)
    data = await db.get_player_records(name, day)
    if not data:
        await bot.send(ev, "数据库为空，请确保开启出刀监控或使用正确的角色名")
        return
    img = await get_plyerreport(data)
    await _send_report(bot, ev, period.label(time.time()) + "\n" + img)


@sv.on_prefix('出刀详情', feature="clanbattle", uuid_scope="both")
async def player_report(bot, ev):
    if id := ev.message.extract_plain_text().strip():
        if not id.isdigit():
            await bot.send(ev, "请输入正确的出刀编号")
        else:
            period = await _event_period(bot, ev)
            if period is None:
                return
            detail = RecordDao(ev.group_id, period)
            info = await detail.get_history(id)
            if info:
                await bot.send(ev, await dao_detial(info))
            else:
                await bot.send(ev, "请检查你的出刀编号是否正确。")

@sv.on_rex(r'^修正出刀\s*(\d+)(?:\s*(完整刀|尾刀|补偿))?$',
           feature="clanbattle", uuid_scope="qq", group_only=True)
async def correct_dao(bot, ev):
    if not getattr(ev, "group_id", None):
        await bot.send(ev, "请在公会群内修正出刀。")
        return
    if not priv.check_priv(ev, priv.ADMIN) and not await _is_superuser(bot, ev):
        await bot.send(ev, "仅群管理员可修正出刀。")
        return
    period = await _event_period(bot, ev)
    if period is None:
        return
    records = RecordDao(ev.group_id, period)
    info = ev["match"]
    dao_id = info.group(1)
    dao = info.group(2)
    if dao not in ("完整刀", "尾刀", "补偿"):
        await bot.send(ev, "请明确刀型：【修正出刀 编号 完整刀/尾刀/补偿】；未修改记录。")
        return
    item = 0 if dao == "完整刀" else 1 if dao == "尾刀" else 0.5
    try:
        changed = await records.correct_dao(dao_id, item, actor=str(ev.user_id))
    except ValueError as error:
        await bot.send(ev, str(error))
        return
    if changed:
        await bot.send(ev, "修改成功，已记录人工修正；可在后台查看历史并撤销。")
    else:
        await bot.send(ev, "请检查你输入了正确的出刀编号")
    
@sv.on_fullmatch('催刀', feature="clanbattle", uuid_scope="both", group_only=True)
async def nei_gui(bot, ev):
    group_id = ev.group_id
    period = await _event_period(bot, ev)
    if period is None:
        return
    if not period.active(time.time()):
        await bot.send(ev, period.label(time.time()) + "\n当前不在出刀活动时间内，不催刀。")
        return
    db = RecordDao(group_id, period)
    data = await db.get_day_rcords(int(time.time()))
    if not data:
        await bot.send(ev, "数据库为空，请确保开启出刀监控或使用“回归性原理”进行修正")
    else:
        players = day_report(data)
        result = await cuidao(players, group_id)
        await _send_report(bot, ev, result)

@sv.on_fullmatch('会战KPI', '会战kpi', feature="clanbattle", uuid_scope="both", group_only=True)
async def get_kpi(bot, ev):
    group_id = ev.group_id
    period = await _event_period(bot, ev)
    if period is None:
        return
    db = RecordDao(group_id, period)
    data = await db.get_all_records()
    if not data:
        await bot.send(ev, "数据库为空，请确保开启出刀监控或使用“回归性原理”进行修正")
    else:
        special = await load_config(os.path.join(clan_path, f'{group_id}', "clanbattle.json"))
        special = {} if not special else special["kpi"] if "kpi" in special else {}
        players = kpi_report(data, special)
        img = await get_kpireport(players)
        await _send_report(bot, ev, img, intro=period.label(time.time()))


@sv.on_prefix("kpi调整", feature="clanbattle", uuid_scope="both", group_only=True)
async def correct_kpi(bot, ev):
    if not priv.check_priv(ev, priv.ADMIN):
        await bot.send(ev, '权限不足')
        return
    try:
        info = ev.message.extract_plain_text().strip().split()
        id = info[0]
        score = int(info[1])
        config_file = os.path.join(
            clan_path, f'{ev.group_id}', "clanbattle.json")
        if not (config := await load_config(config_file)):
            config = {}
        if "kpi" not in config:
            config["kpi"] = {}
        config["kpi"][id] = score
        await write_config(config_file, config)
        await bot.send(ev, "设置成功")
    except:
        await bot.send(ev, "设置失败，一定是你输入了奇怪的东西，爬爬")


@dataclass(frozen=True)
class _KpiClearRequest:
    token: str
    expires: float
    corrections: dict[str, int]


_KPI_CLEAR_SECONDS = 120
_kpi_clear_requests: dict[tuple[str, str], _KpiClearRequest] = {}


@sv.on_rex(r"^清空[kK][pP][iI](?:\s+确认\s+([A-Za-z0-9_-]+))?$",
           feature="clanbattle", uuid_scope="both", group_only=True)
async def clean_kpi(bot, ev):
    if not priv.check_priv(ev, priv.ADMIN):
        await bot.send(ev, "权限不足")
        return

    now = time.monotonic()
    expired = [key for key, request in _kpi_clear_requests.items() if request.expires <= now]
    for key in expired:
        del _kpi_clear_requests[key]
    actor = (ev.group_id, ev.user_id)
    token = ev["match"].group(1)
    expected = None
    if token:
        request = _kpi_clear_requests.get(actor)
        if request is None or token != request.token:
            await bot.send(ev, "确认码无效或已过期，请重新发送 清空KPI。")
            return
        expected = request.corrections
        del _kpi_clear_requests[actor]

    path = os.path.join(clan_path, str(ev.group_id), "clanbattle.json")
    try:
        # Keep the group identity locked from reading the previewed field through commit.
        async with sql.get_session() as session, session.begin():
            config = await ownership.read_file(session, path)
            corrections = config.get("kpi", {})
            if expected is not None and corrections == expected:
                del config["kpi"]
                await ownership.write_file(session, path, config)
    except IdentityConflict as exc:
        await bot.send(ev, str(exc))
        return
    except Exception as exc:
        logger.opt(exception=exc).warning(f"清空 KPI 失败，群={ev.group_id}")
        await bot.send(ev, "清空 KPI 失败，请查看日志。")
        return

    if expected is None:
        if not corrections:
            await bot.send(ev, "本群没有 KPI 修正。")
            return
        token = token_urlsafe(8)
        _kpi_clear_requests[actor] = _KpiClearRequest(token, time.monotonic() + _KPI_CLEAR_SECONDS, dict(corrections))
        await bot.send(ev, f"本群有 {len(corrections)} 条 KPI 修正。"
                           f"请在两分钟内从本群发送：清空KPI 确认 {token}")
        return
    if corrections != expected:
        await bot.send(ev, "本群的 KPI 修正已变化，请重新发送 清空KPI。")
        return

    logger.info(f"已清空 KPI，群={ev.group_id} 操作者={ev.user_id} 条数={len(corrections)}")
    await bot.send(ev, f"已清除本群 {len(corrections)} 条 KPI 修正。")


@sv.on_prefix("删除kpi", "删除KPI", feature="clanbattle", uuid_scope="both", group_only=True)
async def del_kpi(bot, ev):
    if not priv.check_priv(ev, priv.ADMIN):
        await bot.send(ev, '权限不足')
        return
    try:
        id = ev.message.extract_plain_text().strip()
        config_file = os.path.join(
            clan_path, f'{ev.group_id}', "clanbattle.json")
        config = await load_config(config_file)
        del config["kpi"][id]
        await write_config(config_file, config)
        await bot.send(ev, "删除成功")
    except:
        await bot.send(ev, "删除失败，请检查此角色是否设置过kpi")

@sv.scheduled_job('cron', hour='4', minute='59', jitter=50)
async def init_cb():
    bots = connected_onebots()
    groups = set()
    for bot in bots:
        groups.update(group["group_id"] for group in await bot.get_group_list())
    if store_ready():
        groups.update(int(gid) for gid in await GroupBinding.filter(delivery="qq", legacy_group__not_isnull=True).values_list("legacy_group", flat=True))
    for group_id in groups:
        for db in (RecordDao(group_id), SubscribeDao(group_id), SLDao(group_id), ApplyDao(group_id), TreeDao(group_id)):
            await db.refresh()

@sv.on_fullmatch("缓存运行群", feature="management", stateless=True)
async def cache_run_groups(bot, ev):
    official = getattr(ev, "platform", None) == "qq"
    if not await _is_superuser(bot, ev):
        if not official:
            await bot.send(ev, "权限不足")
        return
    if official:
        try:
            count = await _export_monitor_snapshots()
        except Exception as exc:
            logger.opt(exception=exc).warning("导出监控快照失败")
            await bot.send(ev, "保存失败，请检查日志")
        else:
            await bot.send(ev, f"已导出 {count} 个群的监控快照。")
        return
    saved = await _save_run_group()
    await bot.send(ev, "成功" if saved else "保存失败，请检查日志")

notify_offline_cmd = on_regex(
    command_pattern("提醒掉线" + CONFIRMATION_SUFFIX), permission=PRIVATE_BOT_ADMIN,
)
register_feature(notify_offline_cmd, "management", stateless=True)


@notify_offline_cmd.handle()
async def notify_offline_monitors(bot: Bot, event: Event, matcher: Matcher, group: tuple = RegexGroup()):
    (code,) = group
    command = "提醒掉线"
    now = int(time.time())
    if not code:
        preview = await accounts.preview_unrestored(now)
        if not preview:
            await matcher.finish("当前没有过期且未恢复的出刀监控。")
        summary = f"将停止 {len(preview)} 个过期且未恢复的出刀监控，并向对应群发送提醒。"
        await matcher.finish(preview_confirmation(bot, event, command, preview, summary))
    try:
        expected = consume_confirmation(bot, event, command, code)
        stopped = await accounts.stop_unrestored(now, expected=expected)
    except ValueError as exc:
        await matcher.finish(str(exc))

    notified = 0
    for room, sender in stopped:
        try:
            await send_bound_group(await _monitor_address(room), "遭遇神秘的桥本环奈偷袭，请检查出刀监控",
                                   preferred=sender, feature="clanbattle")
            notified += 1
        except Exception as exc:
            logger.opt(exception=exc).warning(f"priconne offline reminder failed, group={room}")
    await matcher.finish(f"已停止 {len(stopped)} 个过期监控，已通知 {notified} 个群。")


@sv.on_rex(r"(?s)^(?:cal(?![A-Za-z_])|合刀|尾刀计算)\s*(.*)$", feature="clanbattle", stateless=True)
async def pcr_calculator_interface(bot, ev):
    await bot.send(ev, calculate(ev["match"][1]))

device_id_cmd = on_regex(
    command_pattern(r"(?:update_device_id|自动报刀换设备id|自动报刀更新设备id)" + CONFIRMATION_SUFFIX),
    permission=PRIVATE_BOT_ADMIN,
)
register_feature(device_id_cmd, "management", stateless=True)


@device_id_cmd.handle()
async def update_device_id(bot: Bot, event: Event, matcher: Matcher, group: tuple = RegexGroup()):
    (code,) = group
    command = "update_device_id"
    try:
        version = sha256(pcrclient.DEVICE_FILE.read_bytes()).hexdigest()
    except FileNotFoundError:
        version = None
    if not code:
        summary = "将更新本机的自动报刀设备 ID，新 ID 在下次启动时生效。"
        await matcher.finish(preview_confirmation(bot, event, command, version, summary))
    try:
        expected = consume_confirmation(bot, event, command, code)
    except ValueError as exc:
        await matcher.finish(str(exc))
    if expected != version:
        await matcher.finish("设备文件已变化，请重新预览。")
    pcrclient.init_device_id(clear_id=True)
    await matcher.finish("自动报刀更新设备id成功！重启bot生效新设备id")


async def _import_registry(period_id):
    global _imported_registry
    async with _import_lock:
        if _imported_registry:
            return
        if os.path.isfile(run_path):
            registry = json.loads(await asyncio.to_thread(Path(run_path).read_text, encoding="utf-8"))
            if not isinstance(registry, dict):
                raise ValueError("旧监控注册表格式错误。")
            _restore_run_group(registry)
        await accounts.import_legacy(storage.ACCOUNT_DIR, dict(run_group), period_id)
        _imported_registry = True


def _management_selfservice_priconne_url() -> str | None:
    try:
        from src.plugins import management

        if (
            management.config.management_web_enabled
            and management.config.management_web_relay_url
        ):
            base = management.config.management_web_relay_url.rstrip("/")
            return f"{base}/manage/selfservice/?tab=priconne"
    except Exception:
        pass
    return None


def _monitor_captcha_notice(bot, ttl: int) -> str:
    bot_name = "官方 QQ Bot" if isinstance(bot, QQBot) else "OneBot"
    web_url = _management_selfservice_priconne_url()
    step_1 = (
        f"1. 打开管理后台：{web_url}（首次使用请先注册账号并在「账号中心」绑定本人身份）"
        if web_url
        else "1. 打开管理后台网页（首次使用请先注册账号并在「账号中心」绑定本人身份）"
    )
    return (
        f"出刀监控登录需要人工极验验证，请监控账号持有人在 {ttl} 秒内完成验证：\n"
        "【方式一：管理后台网页过码（推荐，无需私聊）】\n"
        f"{step_1}\n"
        "2. 进入左侧「个人工具」→「公主连结会战」→「待处理极验验证码中心」\n"
        "3. 点击「打开极验验证链接」完成拼图，复制返回的 validate 结果并粘贴提交\n"
        "【方式二：Bot 好友私聊过码】\n"
        f"在 {bot_name} 的好友私聊发送 /priconne.validate 获取链接并按提示提交验证结果"
    )


def _monitor_login_context(lease, bot):
    from ..config import config as priconne_config

    async def waiting(_private_prompt):
        bot_name = "官方 QQ Bot" if isinstance(bot, QQBot) else "OneBot"
        ttl = max(priconne_config.priconne_captcha_timeout, 1)
        await accounts.mark(
            lease,
            f"等待监控账号持有人完成极验验证：请前往管理后台「个人工具 → 公主连结会战」提交验证码，或在 {bot_name} 好友私聊发送 /priconne.validate。",
        )
        try:
            await send_bound_group(
                await _monitor_address(lease.room),
                _monitor_captcha_notice(bot, ttl),
                preferred=bot,
                feature="clanbattle",
            )
        except Exception as exc:
            logger.warning(
                f"priconne monitor captcha notice failed, group={lease.room}: {type(exc).__name__}"
            )

    return CaptchaContext(owner=lease.owner, scope=private_scope(bot), prompt=waiting)


async def _collect(lease, bot, runtime_key):
    handle = _current_monitor.set(lease)
    clan = ClanBattle(runtime_key)
    clanbattle_info[runtime_key] = clan
    try:
        data = await accounts.login_data(lease.ref)
        client = await query([data], is_force=True, captcha_context=_monitor_login_context(lease, bot))
        if not await accounts.renew(lease):
            return
        if not await check_client(client):
            raise ValueError("游戏登录失败。")
        clan.expected_period = lease.period
        await clan.init(client, lease.owner)
        if not await accounts.renew(lease):
            return
        await accounts.refresh(lease.ref, client.uid, client.access_key, clan.user_name, lease=lease)
        row = await accounts.monitor_for(lease.room)
        run_group[runtime_key] = {"snapshot": row.snapshot, "summary": row.summary} if row.snapshot or row.summary else {}
        _set_monitor_registered(runtime_key, bot.self_id, lease.owner)
        clan.loop_check = time.time()
        if lease.announce_start:
            await _loop_send(bot, None, runtime_key, f"出刀监控已启动（监控账号：{clan.user_name or '已授权账号'}）")
        await _monitor_loop(bot, None, runtime_key, lease.owner, bot.self_id, clan.loop_num)
    finally:
        clan.loop_check = False
        _current_monitor.reset(handle)


async def _run_worker(lease, bot):
    task = None
    try:
        key = await monitor_group(lease.room)
        task = asyncio.create_task(_collect(lease, bot, key))
        while not task.done():
            done, _ = await asyncio.wait({task}, timeout=accounts.LEASE_SECONDS / 3)
            if not done and not await accounts.renew(lease):
                return
        await task
    except Exception as exc:
        network = _is_network_error(exc)
        reason = "游戏连接中断，等待恢复。" if network else "游戏登录或采集失败，请持有人核对凭据、验证及期次后重新启动。"
        await accounts.mark(lease, reason, stop=not network, retry=network)
        logger.warning(f"会战监控中断，group={lease.room}, error={type(exc).__name__}")
    finally:
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await accounts.release(lease)
        if _workers.get(lease.room) is asyncio.current_task():
            _workers.pop(lease.room)


async def _start_worker(room, period, bot, *, owner=None):
    if owner is not None:
        lease = await accounts.configure(room, owner, period, bot.self_id, claim_worker=True)
    else:
        if room in _workers and not _workers[room].done():
            return False
        lease = await accounts.claim(room, period)
    if lease is None:
        return False
    if previous := _workers.get(lease.room):
        previous.cancel()
    _workers[lease.room] = asyncio.create_task(_run_worker(lease, bot))
    return True


async def _recover(bot):
    try:
        period = await get_period()
    except ValueError:
        period = None
    await _import_registry(period.id if period else None)
    if period and period.active(time.time()):
        for room in await accounts.ready_groups(period.id, int(time.time())):
            await _start_worker(room, period.id, bot)


@get_driver().on_bot_connect
async def resume_monitors(bot: OneBot | QQBot):
    await _recover(bot)


@sv.scheduled_job("interval", seconds=30, max_instances=1, coalesce=True)
async def recover_abandoned_monitors():
    bots = [bot for bot in get_bots().values() if isinstance(bot, (OneBot, QQBot))]
    if bots:
        await _recover(bots[0])


@get_driver().on_shutdown
async def stop_monitor_workers():
    workers = [task for task in _workers.values() if not task.done()]
    for task in workers:
        if not task.cancelling():
            task.cancel()
    await asyncio.gather(*workers, return_exceptions=True)


@sv.scheduled_job('cron', hour='5', minute='0', timezone=ZoneInfo("Asia/Shanghai"), jitter=300)
async def daily_rank_broadcast():
    """每天 05:00 向运行监控的群播报当前会战排名与 boss 进度。"""
    now = time.time()
    for group_id, clan_info in list(clanbattle_info.items()):
        if not clan_info.loop_check:
            continue
        if now - clan_info.loop_check > 120:
            continue  # 监控已掉线，不播报
        info = run_group.get(group_id)
        self_id = info.get("self_id") if isinstance(info, dict) else None
        if clan_info.event is None or not clan_info.event.active(now):
            continue
        from .service import push_settings
        if not (await push_settings(group_id))["broadcast"]:
            continue
        rank = f"{clan_info.rank}（最近有效排名）" if valid_rank(clan_info.rank) else "未知"
        msg = f"当前排名：{rank}\n" + clan_info.general_boss()
        try:
            await send_bound_group(await _monitor_address(group_id), msg, preferred=self_id, feature="clanbattle")
        except Exception as e:
            logger.warning(f"priconne daily rank broadcast failed, group={group_id}: {e}")


from .web import register as _register_management
_register_management()
