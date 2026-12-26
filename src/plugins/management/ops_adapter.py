"""Superuser-only operations console replacing private-chat admin commands."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
import secrets
import time
from typing import Any

from fastapi import HTTPException
import nonebot
from nonebot import logger
from nonebot.adapters.qq import Bot as QQBot
from sqlalchemy import func, select

from src.plugins.platform_adapter import delivery, identity
from src.qq_identity import (
    BindingError,
    BindingRequest,
    GroupBinding,
    approve_offline_group,
    issue_recovery,
    number,
    parse_key,
    store_ready,
)

from .portal import Module


_CONFIRM_TTL_SECONDS = 120.0


@dataclass(frozen=True)
class _PendingConfirmation:
    kind: str
    actor_key: str
    payload: Any
    expires_at: float


_confirmations: dict[str, _PendingConfirmation] = {}


def clear_confirmations() -> None:
    _confirmations.clear()


def _prune_confirmations(now: float | None = None) -> None:
    ts = time.monotonic() if now is None else now
    for token, item in list(_confirmations.items()):
        if item.expires_at <= ts:
            _confirmations.pop(token, None)


def _issue_confirmation(kind: str, actor_key: str, payload: Any) -> str:
    _prune_confirmations()
    if len(_confirmations) >= 256:
        _confirmations.clear()
    token = secrets.token_urlsafe(12)
    _confirmations[token] = _PendingConfirmation(
        kind=kind,
        actor_key=actor_key,
        payload=payload,
        expires_at=time.monotonic() + _CONFIRM_TTL_SECONDS,
    )
    return token


def _consume_confirmation(kind: str, actor_key: str, token: str) -> Any:
    _prune_confirmations()
    item = _confirmations.pop(token, None)
    if item is None or item.kind != kind or item.actor_key != actor_key:
        raise HTTPException(400, "确认令牌无效或已过期，请重新预览")
    return item.payload


def _actor_key(member) -> str:
    return str(member.subject or f"{member.adapter}:{member.bot_id}:{member.platform_id}")


async def authorize(member) -> bool:
    from src.plugins.management import portal

    return portal.sessions.admin(member)


# ── 1. OpenID routes & manual verification ──────────────────────────────

async def _openid_overview() -> dict[str, Any]:
    online_apps = sorted(
        str(bot.self_id)
        for bot in nonebot.get_bots().values()
        if isinstance(bot, QQBot)
    )
    routes: list[dict[str, Any]] = []
    pending_requests: list[dict[str, Any]] = []
    if store_ready():
        for row in await GroupBinding.all().order_by("id"):
            routes.append(
                {
                    "id": row.id,
                    "app_id": str(row.app_id),
                    "group_openid": str(row.group_openid),
                    "legacy_group": str(row.legacy_group) if row.legacy_group else None,
                    "delivery": str(row.delivery),
                    "effective_delivery": str(row.effective_delivery),
                    "official_present": bool(row.official_present),
                    "legacy_bot": str(row.legacy_bot or ""),
                }
            )
        now_utc = datetime.now(timezone.utc)
        reqs = await BindingRequest.filter(
            kind__in=["offline-group", "recover"],
            used=False,
            expires__gt=now_utc,
        ).order_by("expires")
        for req in reqs:
            app_id = ""
            target_scope = ""
            try:
                parts = parse_key(req.target)
                app_id = str(parts[0])
                target_scope = str(parts[2]) if len(parts) >= 3 else ""
            except BindingError:
                pass
            pending_requests.append(
                {
                    "kind": req.kind,
                    "app_id": app_id,
                    "legacy": str(req.legacy),
                    "target_scope": target_scope,
                    "expires_in": max(0, int((req.expires - now_utc).total_seconds())),
                }
            )
    return {
        "online_apps": online_apps,
        "routes": routes,
        "pending_requests": pending_requests,
    }


async def _openid_route(body: dict[str, Any]) -> dict[str, Any]:
    if not store_ready():
        raise HTTPException(503, "OpenID 存储尚未就绪")
    app_id = str(body.get("app_id") or "").strip()
    legacy_group = str(body.get("legacy_group") or "").strip()
    mode = str(body.get("delivery") or "").strip().lower()
    if mode not in {"onebot", "qq"}:
        raise HTTPException(422, "投递模式仅支持 onebot 或 qq")
    if not app_id:
        raise HTTPException(422, "请指定官方 Bot AppID")
    try:
        clean_group = number(legacy_group)
    except BindingError as exc:
        raise HTTPException(422, str(exc)) from exc
    changed = await GroupBinding.filter(
        legacy_group=clean_group,
        app_id=app_id,
    ).update(delivery=mode)
    if not changed and not await GroupBinding.filter(
        legacy_group=clean_group,
        app_id=app_id,
        delivery=mode,
    ).exists():
        raise HTTPException(404, "本应用没有该旧群的已核验映射")
    return {"ok": True, "message": f"群 {clean_group} 已切换为 {mode} 投递。"}


async def _openid_group_approve(body: dict[str, Any]) -> dict[str, Any]:
    if not store_ready():
        raise HTTPException(503, "OpenID 存储尚未就绪")
    code = str(body.get("code") or "").strip()
    app_id = str(body.get("app_id") or "").strip()
    legacy_group = str(body.get("legacy_group") or "").strip()
    if not code or not app_id or not legacy_group:
        raise HTTPException(422, "请填写申请号、官方 Bot AppID 与核验通过的旧群号")
    try:
        await approve_offline_group(code, app_id, legacy_group)
        await identity.apply_verified_group(legacy_group)
    except BindingError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "message": f"旧群 {legacy_group} 离线核验已批准并生效。"}


async def _openid_issue_recovery(body: dict[str, Any]) -> dict[str, Any]:
    if not store_ready():
        raise HTTPException(503, "OpenID 存储尚未就绪")
    code = str(body.get("code") or "").strip()
    app_id = str(body.get("app_id") or "").strip()
    legacy_qq = str(body.get("legacy_qq") or "").strip()
    if not code or not app_id or not legacy_qq:
        raise HTTPException(422, "请填写申请号、官方 Bot AppID 与核验通过的旧 QQ 号")
    try:
        confirm_code = await issue_recovery(code, app_id, legacy_qq)
    except BindingError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {
        "ok": True,
        "confirm_code": confirm_code,
        "command": f"/openid confirm {confirm_code}",
        "message": "已签发旧 QQ 核验确认码，请交付给已核验用户执行确认。",
    }


# ── 2. Maintenance (Catalog, Cache, Priconne Roster) ────────────────────

async def _maintenance_status() -> dict[str, Any]:
    from src.plugins.chiffon_bot.integrations.lxns.client import lxns_client
    from src.plugins.chiffon_bot.shared.search.embedding_cache import embedding_status
    from src.plugins.priconne import pcr_data_updater

    emb = await asyncio.to_thread(embedding_status)
    return {
        "catalog_status": lxns_client.catalog.refresh_status(),
        "embedding": {
            "exists": bool(emb.get("exists")),
            "path": str(emb.get("path") or ""),
            "songs": emb.get("songs") or {},
            "models": list(emb.get("models") or []),
        },
        "roster_status": pcr_data_updater._update_status(),
    }


async def _maintenance_catalog_refresh() -> dict[str, Any]:
    from src.plugins.chiffon_bot.integrations.lxns.client import lxns_client

    started = bool(lxns_client.catalog.start_background_refresh())
    return {
        "ok": True,
        "started": started,
        "message": "已启动后台曲库同步。" if started else "曲库同步已在进行中。",
    }


async def _maintenance_cache_clean() -> dict[str, Any]:
    from src.plugins.chiffon_bot.infra.html_render import _clear_background_cache
    from src.plugins.chiffon_bot.shared.game.registry import iter_domain_adapters

    adapters = list(iter_domain_adapters())
    for adapter in adapters:
        adapter.clear_image_cache()
        _clear_background_cache(Path.cwd() / "data/chiffon_bot/template" / adapter.game_code)
    names = [adapter.display_name for adapter in adapters]
    return {
        "ok": True,
        "domains": names,
        "message": f"已清除以下域的图片缓存：{'、'.join(names) if names else '无'}",
    }


async def _maintenance_roster_refresh() -> dict[str, Any]:
    from src.plugins.priconne import pcr_data_updater

    _, started = pcr_data_updater._request_update()
    return {
        "ok": True,
        "started": bool(started),
        "message": "已启动公主连结角色花名册后台更新。" if started else "花名册更新已在进行中。",
    }


# ── 3. Priconne Clanbattle Ops ──────────────────────────────────────────

async def _priconne_status() -> dict[str, Any]:
    from src.plugins.priconne import captcha, monitor_accounts

    pending_total = 0
    bot_counts: list[dict[str, Any]] = []
    for bot in nonebot.get_bots().values():
        scope = captcha.private_scope(bot)
        count = await monitor_accounts.count_pending_challenges(scope)
        pending_total += count
        bot_counts.append(
            {
                "bot_id": str(bot.self_id),
                "scope": scope,
                "pending": count,
            }
        )
    auto_enabled = captcha.is_captcha_auto_enabled()
    return {
        "captcha_auto": auto_enabled,
        "captcha_local": bool(getattr(captcha, "_captcha_local", False)),
        "mode_label": (
            ("自动优先（本地与远程）" if getattr(captcha, "_captcha_local", False) else "自动优先（远程）")
            if auto_enabled
            else "手动"
        ),
        "pending_challenges_total": pending_total,
        "bots": bot_counts,
    }


async def _priconne_captcha_mode(body: dict[str, Any]) -> dict[str, Any]:
    from src.plugins.priconne import captcha

    mode = str(body.get("mode") or "").strip().lower()
    if mode not in {"auto", "manual"}:
        raise HTTPException(422, "过码模式仅支持 auto 或 manual")
    captcha.set_captcha_auto(mode == "auto")
    return {
        "ok": True,
        "captcha_auto": captcha.is_captcha_auto_enabled(),
        "message": "旧登录入口已切换为自动优先。" if mode == "auto" else "旧登录入口已切换为手动。",
    }


async def _priconne_unrestored_preview(member) -> dict[str, Any]:
    from src.plugins.priconne import monitor_accounts

    now = int(time.time())
    preview = await monitor_accounts.preview_unrestored(now)
    items = [
        {
            "room": row[0],
            "period": row[1],
            "sender": row[2],
            "deadline": row[4],
        }
        for row in preview
    ]
    token = _issue_confirmation("pcr_unrestored", _actor_key(member), preview) if preview else ""
    return {
        "count": len(items),
        "items": items,
        "confirm_token": token,
    }


async def _priconne_unrestored_stop(member, body: dict[str, Any]) -> dict[str, Any]:
    from src.plugins.priconne import clanbattle, monitor_accounts

    token = str(body.get("confirm_token") or "").strip()
    if not token:
        raise HTTPException(422, "缺少确认令牌")
    expected = _consume_confirmation("pcr_unrestored", _actor_key(member), token)
    now = int(time.time())
    try:
        stopped = await monitor_accounts.stop_unrestored(now, expected=expected)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc

    notified = 0
    for room, sender in stopped:
        try:
            await clanbattle.send_bound_group(
                await clanbattle._monitor_address(room),
                "遭遇神秘的桥本环奈偷袭，请检查出刀监控",
                preferred=sender,
                feature="clanbattle",
            )
            notified += 1
        except Exception as exc:
            logger.warning(f"priconne offline reminder failed, group={room}, err={type(exc).__name__}")
    return {
        "ok": True,
        "stopped": len(stopped),
        "notified": notified,
        "message": f"已停止 {len(stopped)} 个过期监控，成功向 {notified} 个群发送掉线提醒。",
    }


async def _priconne_cleanup_preview(member, body: dict[str, Any]) -> dict[str, Any]:
    from src.plugins.priconne.clanbattle.sql import clear_group_data

    room = str(body.get("room") or "").strip()
    if not room:
        raise HTTPException(422, "请输入目标群 UUID")
    try:
        preview = await clear_group_data(room, expected=None)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    has_data = bool(preview.records or preview.registrations or preview.reminders)
    token = (
        _issue_confirmation("pcr_cleanup", _actor_key(member), (room, preview))
        if has_data
        else ""
    )
    return {
        "room": preview.room,
        "records": preview.records,
        "registrations": preview.registrations,
        "reminders": preview.reminders,
        "confirm_token": token,
    }


async def _priconne_cleanup_confirm(member, body: dict[str, Any]) -> dict[str, Any]:
    from src.plugins.priconne.clanbattle.sql import clear_group_data

    token = str(body.get("confirm_token") or "").strip()
    if not token:
        raise HTTPException(422, "缺少确认令牌")
    room, expected = _consume_confirmation("pcr_cleanup", _actor_key(member), token)
    try:
        result = await clear_group_data(room, expected=expected)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {
        "ok": True,
        "room": result.room,
        "records": result.records,
        "registrations": result.registrations,
        "reminders": result.reminders,
        "message": f"已清理群 {result.room} 的会战数据。",
    }


def _current_device_hash() -> str | None:
    from src.plugins.priconne import pcrclient

    try:
        return sha256(pcrclient.DEVICE_FILE.read_bytes()).hexdigest()
    except FileNotFoundError:
        return None


async def _priconne_device_preview(member) -> dict[str, Any]:
    version = _current_device_hash()
    token = _issue_confirmation("pcr_device_id", _actor_key(member), version)
    return {
        "exists": version is not None,
        "fingerprint": version[:16] if version else "",
        "confirm_token": token,
    }


async def _priconne_device_confirm(member, body: dict[str, Any]) -> dict[str, Any]:
    from src.plugins.priconne import pcrclient

    token = str(body.get("confirm_token") or "").strip()
    if not token:
        raise HTTPException(422, "缺少确认令牌")
    expected = _consume_confirmation("pcr_device_id", _actor_key(member), token)
    current = _current_device_hash()
    if current != expected:
        raise HTTPException(409, "设备文件已变化，请重新预览")
    pcrclient.init_device_id(clear_id=True)
    return {"ok": True, "message": "已重置自动报刀设备 ID，新设备 ID 将在下次启动/重连时生效。"}


# ── 4. Arena (pcrjjc) Global Ops ────────────────────────────────────────

async def _arena_status() -> dict[str, Any]:
    from src.plugins.nonebot_plugin_pcrjjc import notifications, subscriptions as store
    from src.plugins.priconne.orm.arena import Entry, Subscriber

    window = await store.configure_login_window(None)
    private_users = private_uids = group_users = group_uids = 0
    yesterday_notice = today_notice = 0
    try:
        async with identity.get_session() as db:
            totals = (
                await db.execute(
                    select(
                        Subscriber.private,
                        func.count(func.distinct(Subscriber.user_uuid)),
                        func.count(Entry.id),
                    )
                    .outerjoin(Entry, Entry.owner == Subscriber.user_uuid)
                    .where(Subscriber.enabled.is_(True))
                    .group_by(Subscriber.private)
                )
            ).all()
            for is_private, users, uids in totals:
                if is_private:
                    private_users, private_uids = int(users), int(uids)
                else:
                    group_users, group_uids = int(users), int(uids)

            local = datetime.now(store.SHANGHAI)
            start = local.replace(hour=5, minute=0, second=0, microsecond=0)
            if start > local:
                start -= timedelta(days=1)
            d, attempt = delivery.Delivery, delivery.DeliveryAttempt
            is_today = attempt.attempted_at >= int(start.timestamp())
            counts = dict(
                (
                    await db.execute(
                        select(is_today, func.count())
                        .join(d, d.id == attempt.delivery_id)
                        .where(
                            d.source == notifications.SOURCE,
                            attempt.state == "sent",
                            attempt.attempted_at >= int((start - timedelta(days=1)).timestamp()),
                        )
                        .group_by(is_today)
                    )
                ).all()
            )
            yesterday_notice = int(counts.get(False, 0))
            today_notice = int(counts.get(True, 0))
    except Exception as exc:
        logger.debug(f"Arena load query skipped: {type(exc).__name__}")

    return {
        "login_window": {
            "day": window.day,
            "text": str(window),
        },
        "load": {
            "private_users": private_users,
            "private_uids": private_uids,
            "group_users": group_users,
            "group_uids": group_uids,
            "yesterday_notice": yesterday_notice,
            "today_notice": today_notice,
        },
    }


async def _arena_login_window(body: dict[str, Any]) -> dict[str, Any]:
    from src.plugins.nonebot_plugin_pcrjjc import subscriptions as store

    raw = body.get("window")
    text = str(raw).strip() if raw is not None else ""
    if not text:
        raise HTTPException(422, "请输入一级上线提醒时段，例如 08:00-23:00 或 关闭")
    try:
        window = await store.configure_login_window(text)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {
        "ok": True,
        "day": window.day,
        "window": str(window),
        "message": f"一级上线提醒时段（北京时间 {window.day}）已更新为 {window}。",
    }


async def _arena_bulk_preview(member, body: dict[str, Any]) -> dict[str, Any]:
    from src.plugins.nonebot_plugin_pcrjjc import subscriptions as store

    action = str(body.get("action") or "").strip().lower()
    if action not in {"private", "rises"}:
        raise HTTPException(422, "批量动作仅支持 private 或 rises")
    preview = await store.bulk_settings(action)  # type: ignore[arg-type]
    token = (
        _issue_confirmation("arena_bulk", _actor_key(member), (action, preview))
        if preview.subscribers
        else ""
    )
    return {
        "action": action,
        "subscribers": preview.subscribers,
        "entries": preview.entries,
        "confirm_token": token,
    }


async def _arena_bulk_confirm(member, body: dict[str, Any]) -> dict[str, Any]:
    from src.plugins.nonebot_plugin_pcrjjc import subscriptions as store

    token = str(body.get("confirm_token") or "").strip()
    if not token:
        raise HTTPException(422, "缺少确认令牌")
    action, expected = _consume_confirmation("arena_bulk", _actor_key(member), token)
    try:
        applied = await store.bulk_settings(action, expected=expected)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {
        "ok": True,
        "action": action,
        "subscribers": applied.subscribers,
        "entries": applied.entries,
        "message": f"已应用到 {applied.subscribers} 位订阅人、{applied.entries} 条订阅。",
    }


async def _arena_remove_preview(member, body: dict[str, Any]) -> dict[str, Any]:
    from src.plugins.nonebot_plugin_pcrjjc import subscriptions as store

    target = str(body.get("target") or "").strip()
    if not target:
        raise HTTPException(422, "请输入目标 QQ 号或用户 UUID")
    try:
        preview = await store.remove_by_admin(target)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    token = _issue_confirmation("arena_remove", _actor_key(member), (target, preview))
    return {
        "owner": preview.owner,
        "entries": preview.entries,
        "confirm_token": token,
    }


async def _arena_remove_confirm(member, body: dict[str, Any]) -> dict[str, Any]:
    from src.plugins.nonebot_plugin_pcrjjc import subscriptions as store

    token = str(body.get("confirm_token") or "").strip()
    if not token:
        raise HTTPException(422, "缺少确认令牌")
    target, expected = _consume_confirmation("arena_remove", _actor_key(member), token)
    try:
        result = await store.remove_by_admin(target, expected=expected)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {
        "ok": True,
        "owner": result.owner,
        "entries": result.entries,
        "message": f"已删除用户 {result.owner} 的 {result.entries} 条竞技场订阅。",
    }


async def _dispatch_inner(member, method: str, path: str, query: dict, body: dict | None):
    payload = body or {}
    if path == "openid/overview" and method == "GET":
        return await _openid_overview()
    if path == "openid/route" and method == "POST":
        return await _openid_route(payload)
    if path == "openid/group-approve" and method == "POST":
        return await _openid_group_approve(payload)
    if path == "openid/issue-recovery" and method == "POST":
        return await _openid_issue_recovery(payload)

    if path == "maintenance/status" and method == "GET":
        return await _maintenance_status()
    if path == "maintenance/catalog-refresh" and method == "POST":
        return await _maintenance_catalog_refresh()
    if path == "maintenance/cache-clean" and method == "POST":
        return await _maintenance_cache_clean()
    if path == "maintenance/roster-refresh" and method == "POST":
        return await _maintenance_roster_refresh()

    if path == "priconne/status" and method == "GET":
        return await _priconne_status()
    if path == "priconne/captcha-mode" and method == "POST":
        return await _priconne_captcha_mode(payload)
    if path == "priconne/unrestored/preview" and method == "POST":
        return await _priconne_unrestored_preview(member)
    if path == "priconne/unrestored/stop" and method == "POST":
        return await _priconne_unrestored_stop(member, payload)
    if path == "priconne/cleanup/preview" and method == "POST":
        return await _priconne_cleanup_preview(member, payload)
    if path == "priconne/cleanup/confirm" and method == "POST":
        return await _priconne_cleanup_confirm(member, payload)
    if path == "priconne/device-id/preview" and method == "POST":
        return await _priconne_device_preview(member)
    if path == "priconne/device-id/confirm" and method == "POST":
        return await _priconne_device_confirm(member, payload)

    if path == "arena/status" and method == "GET":
        return await _arena_status()
    if path == "arena/login-window" and method == "POST":
        return await _arena_login_window(payload)
    if path == "arena/bulk/preview" and method == "POST":
        return await _arena_bulk_preview(member, payload)
    if path == "arena/bulk/confirm" and method == "POST":
        return await _arena_bulk_confirm(member, payload)
    if path == "arena/remove/preview" and method == "POST":
        return await _arena_remove_preview(member, payload)
    if path == "arena/remove/confirm" and method == "POST":
        return await _arena_remove_confirm(member, payload)

    if path == "runtime/probe" and method == "GET":
        from src.request_timing import get_runtime_probe_summary

        raw_limit = query.get("limit", "100") if isinstance(query, dict) else "100"
        try:
            limit = int(raw_limit)
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, "limit 参数必须为整数") from exc
        return get_runtime_probe_summary(limit=limit)

    raise HTTPException(404, "接口不存在")


async def dispatch(member, method: str, path: str, query: dict, body: dict | None):
    result = await _dispatch_inner(member, method, path, query, body)
    if method == "POST" and not path.endswith("/preview"):
        from . import schedule_snapshot_sync

        schedule_snapshot_sync("ops", delay=0.5)
    return result


async def build_snapshots(scope: str | None = None) -> list[dict[str, Any]]:
    builders = {
        "openid/overview": _openid_overview,
        "maintenance/status": _maintenance_status,
        "priconne/status": _priconne_status,
        "arena/status": _arena_status,
    }
    targets = [scope] if scope in builders else list(builders)
    items: list[dict[str, Any]] = []
    for key in targets:
        try:
            payload = await builders[key]()
        except Exception as exc:
            logger.debug(f"Ops snapshot build skipped for {key}: {type(exc).__name__}")
            continue
        items.append({"module": "ops", "resource_key": key, "payload": payload})
    return items


def register() -> None:
    from . import portal, snapshot_sync

    snapshot_sync.register_provider("ops", build_snapshots, periodic=True, periodic_interval=300.0)
    if "ops" not in portal.modules:
        portal.register(Module("ops", "运维中心", "management", dispatch, authorize))
