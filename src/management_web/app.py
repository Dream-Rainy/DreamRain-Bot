"""FastAPI application for the independent management web backend."""
from __future__ import annotations

import asyncio
import html
import json
import re
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .db import (
    ManagementDatabase,
    WebChallenge,
    WebDataSnapshot,
    WebIdentityBinding,
    WebPermissionCache,
    WebSession,
    WebUser,
    _as_utc,
    utcnow,
)
from .directory import (
    ingest_clanbattle_groups,
    ingest_snapshot_directory,
    read_directory,
)
from .events import EventBroker
from .snapshots import (
    get_snapshot,
    invalidate_snapshots,
    resolve_snapshot_target,
    upsert_snapshots,
)
from .security import (
    RateLimiter,
    generate_challenge_code,
    generate_session_token,
    hash_password,
    hash_session_token,
    normalize_challenge_code,
    validate_password,
    validate_username,
    verify_password,
    verify_write_origin,
)
from .uplink_hub import UplinkHub, UplinkOfflineError


SESSION_COOKIE = "dr_manage_session"
_MAX_JSON_BYTES = 65536
_CHALLENGE_TTL_SECONDS = 600
_ALLOWED_MODULES = ("selfservice", "clanbattle", "aliases", "tournament", "permissions", "ops")
_ALLOWED_MODULE_SET = frozenset(_ALLOWED_MODULES)
_MODULE_SUBPATH_PATTERN = re.compile(r"^[A-Za-z0-9_/-]+$")


def _payload_subject_uuids(payload: dict[str, Any]) -> list[str]:
    result: list[str] = []
    primary = payload.get("subject_uuid")
    if isinstance(primary, str) and primary.strip():
        result.append(primary.strip())
    extras = payload.get("subject_uuids")
    if isinstance(extras, list):
        for item in extras:
            if isinstance(item, str) and item.strip() and item.strip() not in result:
                result.append(item.strip())
    return result


def _parse_json_object(raw: str | None) -> dict[str, Any] | None:
    if not isinstance(raw, str):
        return None
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _empty_permissions() -> dict[str, Any]:
    return {
        "is_superuser": False,
        "blocked": False,
        "capabilities": [],
        "modules": [],
        "clanbattle_groups": [],
    }


def _normalize_permissions(raw: dict[str, Any]) -> dict[str, Any]:
    modules = raw.get("modules", [])
    if isinstance(modules, dict):
        modules = list(modules.keys())
    if not isinstance(modules, list):
        modules = []
    normalized_modules: list[str] = []
    for item in modules:
        module_id = item.get("id") if isinstance(item, dict) else item
        if (
            isinstance(module_id, str)
            and module_id in _ALLOWED_MODULE_SET
            and module_id not in normalized_modules
        ):
            normalized_modules.append(module_id)

    capabilities = raw.get("capabilities", [])
    if not isinstance(capabilities, list):
        capabilities = []
    clanbattle_groups = raw.get("clanbattle_groups", [])
    if not isinstance(clanbattle_groups, list):
        clanbattle_groups = []

    normalized: dict[str, Any] = {
        "is_superuser": bool(raw.get("is_superuser")),
        "blocked": bool(raw.get("blocked")),
        "capabilities": capabilities,
        "modules": normalized_modules,
        "clanbattle_groups": clanbattle_groups,
    }
    raw_tournament_access = raw.get("tournament_access")
    if isinstance(raw_tournament_access, dict):
        raw_events = raw_tournament_access.get("events")
        events: dict[str, list[str]] = {}
        if isinstance(raw_events, dict):
            for key, perms in raw_events.items():
                if isinstance(perms, list):
                    events[str(key)] = [str(item) for item in perms if isinstance(item, str)]
        normalized["tournament_access"] = {
            "can_create": bool(raw_tournament_access.get("can_create")),
            "events": events,
        }
    return normalized


def _iso(value: datetime | None) -> str | None:
    normalized = _as_utc(value)
    return normalized.isoformat() if normalized is not None else None


def _user_dict(user: WebUser) -> dict[str, Any]:
    return {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name,
    }


def _binding_dict(binding: WebIdentityBinding) -> dict[str, Any]:
    return {
        "subject_uuid": binding.subject_uuid,
        "primary_adapter": binding.primary_adapter,
        "external_label": binding.external_label,
        "legacy_qq": binding.legacy_qq,
        "bound_at": _iso(binding.bound_at),
    }


async def _read_json_object(request: Request, *, max_bytes: int = _MAX_JSON_BYTES) -> dict[str, Any]:
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(413, "提交内容过长")
        chunks.append(chunk)
    try:
        payload = json.loads(b"".join(chunks))
    except (ValueError, UnicodeError):
        raise HTTPException(422, "提交格式不正确")
    if not isinstance(payload, dict):
        raise HTTPException(422, "提交格式不正确")
    return payload


def _valid_module_subpath(subpath: str) -> bool:
    return (
        isinstance(subpath, str)
        and len(subpath) <= 2048
        and ".." not in subpath
        and "%" not in subpath
        and _MODULE_SUBPATH_PATTERN.fullmatch(subpath) is not None
    )


def _render_oauth_callback_html(
    *,
    ok: bool,
    title: str,
    message: str,
    detail: str = "",
    return_url: str | None = None,
    return_label: str = "返回管理后台",
) -> str:
    safe_title = html.escape(title)
    safe_message = html.escape(message)
    safe_detail = (
        f'<p class="detail">{html.escape(detail)}</p>' if detail.strip() else ""
    )
    badge = "✓" if ok else "!"
    accent = "#16a34a" if ok else "#dc2626"
    action_html = (
        f'<a class="btn" href="{html.escape(return_url, quote=True)}">'
        f"{html.escape(return_label)}</a>"
        if return_url
        else ""
    )
    return (
        "<!doctype html>"
        '<html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{safe_title}</title>"
        "<style>"
        ":root{color-scheme:light dark;--bg:#f5f7fb;--card:#ffffff;--fg:#111827;"
        "--muted:#4b5563;--border:#e5e7eb;--btn:#2563eb;--btn-fg:#ffffff;}"
        "@media(prefers-color-scheme:dark){:root{--bg:#0f172a;--card:#1e293b;"
        "--fg:#f8fafc;--muted:#cbd5e1;--border:#334155;--btn:#3b82f6;}}"
        "body{margin:0;min-height:100vh;display:grid;place-items:center;"
        "background:var(--bg);color:var(--fg);"
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;padding:24px;}"
        ".card{max-width:460px;width:100%;background:var(--card);"
        "border:1px solid var(--border);border-radius:14px;padding:28px 24px;"
        "box-shadow:0 8px 24px rgba(0,0,0,.08);text-align:center;}"
        f".badge{{width:48px;height:48px;margin:0 auto 14px;border-radius:50%;"
        f"display:grid;place-items:center;font-size:24px;font-weight:700;"
        f"color:#fff;background:{accent};}}"
        "h1{margin:0 0 10px;font-size:20px;line-height:1.4;}"
        "p{margin:0 0 12px;color:var(--muted);font-size:14px;line-height:1.6;"
        "word-break:break-word;}"
        ".detail{font-size:12px;opacity:.85;}"
        ".btn{display:inline-block;margin-top:8px;padding:9px 18px;border-radius:8px;"
        "background:var(--btn);color:var(--btn-fg);text-decoration:none;font-size:14px;}"
        "</style></head><body>"
        f'<main class="card"><div class="badge">{badge}</div>'
        f"<h1>{safe_title}</h1><p>{safe_message}</p>{safe_detail}{action_html}</main>"
        "</body></html>"
    )


def attach_management(
    app: FastAPI,
    *,
    token: str,
    public_url: str,
    db_url: str,
    static_dir: Path | None = None,
    session_ttl_seconds: int = 7 * 86400,
    permission_cache_ttl: int = 180,
    offline_permission_max_age: int = 86400,
    uplink_hub: UplinkHub | None = None,
) -> FastAPI:
    expected_origin = public_url.rstrip("/")
    cookie_secure = public_url.startswith("https://")
    hub = uplink_hub if uplink_hub is not None else UplinkHub(token)
    db = ManagementDatabase(db_url)
    rate_limiter = RateLimiter()
    event_broker = EventBroker()
    inflight_permissions: dict[str, asyncio.Task[tuple[int, Any]]] = {}

    hub.set_status_callback(
        lambda online: event_broker.publish("bot_status", {"bot_online": online})
    )

    app.state.db = db
    app.state.uplink = hub
    app.state.rate_limiter = rate_limiter
    app.state.event_broker = event_broker

    previous_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def management_lifespan(application: FastAPI):
        try:
            await db.init()
            async with previous_lifespan(application) as state:
                yield state
        finally:
            event_broker.close()
            await hub.close()
            await db.close()

    app.router.lifespan_context = management_lifespan

    @app.middleware("http")
    async def management_security_headers(request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path == "/callback":
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["Cache-Control"] = "no-store"
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; "
                "style-src 'unsafe-inline'; "
                "base-uri 'none'; "
                "frame-ancestors 'none'"
            )
            return response
        if path.startswith("/manage"):
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; "
                "script-src 'self'; "
                "style-src 'self' 'unsafe-inline'; "
                "connect-src 'self'; "
                "img-src 'self' data: https: http:; "
                "font-src 'self' data:; "
                "frame-ancestors 'none'; "
                "base-uri 'none'; "
                "form-action 'self'"
            )
            if path.startswith("/manage/api/"):
                response.headers["Cache-Control"] = "no-store"
            elif path.startswith("/manage/assets/"):
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            elif response.headers.get("content-type", "").startswith("text/html"):
                response.headers["Cache-Control"] = "no-cache"
        return response

    def _set_session_cookie(response: JSONResponse, raw_token: str) -> JSONResponse:
        response.set_cookie(
            SESSION_COOKIE,
            raw_token,
            max_age=session_ttl_seconds,
            httponly=True,
            samesite="lax",
            path="/manage",
            secure=cookie_secure,
        )
        return response

    def _clear_session_cookie(response: JSONResponse) -> JSONResponse:
        response.delete_cookie(
            SESSION_COOKIE,
            path="/manage",
            secure=cookie_secure,
            httponly=True,
            samesite="lax",
        )
        return response

    def _json(
        payload: Any,
        *,
        status_code: int = 200,
        raw_token: str | None = None,
        clear_cookie: bool = False,
    ) -> JSONResponse:
        response = JSONResponse(payload, status_code=status_code)
        if raw_token is not None:
            _set_session_cookie(response, raw_token)
        if clear_cookie:
            _clear_session_cookie(response)
        return response

    async def _find_binding(session: AsyncSession, user_id: str) -> WebIdentityBinding | None:
        return await session.scalar(
            select(WebIdentityBinding).where(WebIdentityBinding.user_id == user_id)
        )

    def _make_session_record(user_id: str, request: Request, now: datetime) -> tuple[str, WebSession]:
        raw_token, token_hash = generate_session_token()
        record = WebSession(
            token_hash=token_hash,
            user_id=user_id,
            created_at=now,
            expires_at=now + timedelta(seconds=session_ttl_seconds),
            last_seen_at=now,
            user_agent=(request.headers.get("user-agent") or "")[:255],
            ip=(request.client.host if request.client else "")[:64],
        )
        return raw_token, record

    async def _authenticate(request: Request) -> tuple[WebUser, WebSession]:
        raw_token = request.cookies.get(SESSION_COOKIE)
        if not raw_token:
            raise HTTPException(401, "请先登录")
        token_hash = hash_session_token(raw_token)
        now = utcnow()
        async with db.session() as session:
            web_session = await session.get(WebSession, token_hash)
            if web_session is None:
                raise HTTPException(401, "请先登录")
            if _as_utc(web_session.expires_at) <= now:
                await session.delete(web_session)
                await session.commit()
                raise HTTPException(401, "请先登录")
            user = await session.get(WebUser, web_session.user_id)
            if user is None:
                raise HTTPException(401, "请先登录")
            if user.is_disabled:
                raise HTTPException(403, "账号已被禁用")
            web_session.last_seen_at = now
            await session.commit()
            return user, web_session

    async def _resolve_permissions(
        binding: WebIdentityBinding,
        *,
        force_refresh: bool = False,
        allow_offline_fallback: bool = False,
        max_offline_age: int | None = None,
    ) -> tuple[dict[str, Any], bool, bool]:
        now = utcnow()
        cached_snapshot: dict[str, Any] | None = None
        cached_age_seconds: float | None = None
        async with db.session() as session:
            cached = await session.get(WebPermissionCache, binding.subject_uuid)
            if cached is not None:
                cached_snapshot = _parse_json_object(cached.snapshot_json)
                cached_refreshed = _as_utc(cached.refreshed_at)
                if cached_refreshed is not None:
                    cached_age_seconds = (now - cached_refreshed).total_seconds()
                fresh = (
                    cached_snapshot is not None
                    and not cached.stale
                    and cached_age_seconds is not None
                    and cached_age_seconds < permission_cache_ttl
                )
                if fresh and not force_refresh:
                    return cached_snapshot, False, hub.connected

        payload = {
            "subject_uuid": binding.subject_uuid,
            "adapter": binding.primary_adapter,
            "bot_id": binding.bot_id,
            "platform_id": binding.platform_id,
            "legacy_qq": binding.legacy_qq,
        }
        async def _call_permissions_single_flight() -> tuple[int, Any]:
            key = binding.subject_uuid
            existing = inflight_permissions.get(key)
            if existing is None or existing.done():
                existing = asyncio.create_task(
                    hub.call_rpc("auth.resolve_permissions", payload)
                )
                inflight_permissions[key] = existing

                def _cleanup(done_task: asyncio.Task) -> None:
                    if inflight_permissions.get(key) is done_task:
                        inflight_permissions.pop(key, None)

                existing.add_done_callback(_cleanup)
            return await asyncio.shield(existing)

        try:
            status, data = await _call_permissions_single_flight()
        except (UplinkOfflineError, HTTPException) as exc:
            is_transient = isinstance(exc, UplinkOfflineError) or exc.status_code in {503, 504}
            if not is_transient:
                raise
            if not allow_offline_fallback:
                if isinstance(exc, UplinkOfflineError):
                    raise HTTPException(503, "Bot 当前离线，请稍后重试")
                raise
            online_now = False if isinstance(exc, UplinkOfflineError) else hub.connected
            within_offline_limit = (
                cached_snapshot is not None
                and (
                    max_offline_age is None
                    or (cached_age_seconds is not None and cached_age_seconds <= max_offline_age)
                )
            )
            if within_offline_limit:
                async with db.session() as session:
                    row = await session.get(WebPermissionCache, binding.subject_uuid)
                    if row is not None:
                        row.stale = True
                        await session.commit()
                return cached_snapshot, True, online_now
            if max_offline_age is not None:
                raise HTTPException(503, "Bot 当前离线，请稍后重试")
            return _empty_permissions(), True, online_now

        if status != 200 or not isinstance(data, dict):
            raise HTTPException(503, "Bot 权限核验失败，请稍后重试")

        snapshot = _normalize_permissions(data)
        snapshot_json = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
        refreshed_at = utcnow()
        resolved_legacy_qq = data.get("legacy_qq")
        resolved_legacy_qq = (
            resolved_legacy_qq.strip()
            if isinstance(resolved_legacy_qq, str) and resolved_legacy_qq.strip()
            else None
        )
        async with db.session() as session:
            if resolved_legacy_qq and binding.legacy_qq != resolved_legacy_qq:
                db_binding = await session.get(WebIdentityBinding, binding.id)
                if db_binding is not None:
                    db_binding.legacy_qq = resolved_legacy_qq
                    if not db_binding.external_label or db_binding.external_label.startswith("qq:"):
                        db_binding.external_label = f"QQ {resolved_legacy_qq}"
                    db_binding.updated_at = refreshed_at
                binding.legacy_qq = resolved_legacy_qq
                if not binding.external_label or binding.external_label.startswith("qq:"):
                    binding.external_label = f"QQ {resolved_legacy_qq}"
            row = await session.get(WebPermissionCache, binding.subject_uuid)
            if row is None:
                session.add(
                    WebPermissionCache(
                        subject_uuid=binding.subject_uuid,
                        snapshot_json=snapshot_json,
                        refreshed_at=refreshed_at,
                        stale=False,
                    )
                )
            else:
                row.snapshot_json = snapshot_json
                row.refreshed_at = refreshed_at
                row.stale = False
            await session.commit()
        cb_groups = snapshot.get("clanbattle_groups")
        if isinstance(cb_groups, list) and cb_groups:
            await ingest_clanbattle_groups(db, cb_groups)
        return snapshot, False, True

    async def _profile_for(
        user: WebUser,
        binding: WebIdentityBinding | None,
        *,
        force_refresh: bool = False,
        enforce_blocked: bool = True,
    ) -> dict[str, Any]:
        if binding is None:
            return {
                "authenticated": True,
                "bot_online": hub.connected,
                "user": _user_dict(user),
                "bound": False,
                "binding": None,
                "admin": False,
                "capabilities": [],
                "modules": [],
                "clanbattle_groups": [],
            }

        permissions, stale, online = await _resolve_permissions(
            binding,
            force_refresh=force_refresh,
            allow_offline_fallback=True,
        )
        if permissions["blocked"] and enforce_blocked:
            raise HTTPException(403, "后台访问已被禁用")
        return {
            "authenticated": True,
            "bot_online": online,
            "permissions_stale": stale,
            "user": _user_dict(user),
            "bound": True,
            "binding": _binding_dict(binding),
            "admin": permissions["is_superuser"],
            "capabilities": permissions["capabilities"],
            "modules": permissions["modules"],
            "clanbattle_groups": permissions["clanbattle_groups"],
        }

    async def _require_superuser(request: Request) -> WebUser:
        user, _ = await _authenticate(request)
        async with db.session() as session:
            binding = await _find_binding(session, user.id)
        if binding is None:
            raise HTTPException(403, "需要超级用户权限")
        permissions, _, _ = await _resolve_permissions(
            binding,
            allow_offline_fallback=False,
        )
        if permissions["blocked"]:
            raise HTTPException(403, "后台访问已被禁用")
        if not permissions["is_superuser"]:
            raise HTTPException(403, "需要超级用户权限")
        return user

    async def _generate_unique_challenge_code(session: AsyncSession) -> str:
        for _ in range(32):
            code = generate_challenge_code()
            if await session.get(WebChallenge, code) is None:
                return code
        raise HTTPException(503, "生成验证码失败，请稍后重试")

    @app.get("/manage/api/health")
    async def health():
        return {
            "ok": True,
            "bot_online": hub.connected,
            "uplink": hub.diagnostics(),
        }

    @app.get("/manage/api/directory")
    async def get_directory(request: Request):
        user, _ = await _authenticate(request)
        async with db.session() as session:
            binding = await _find_binding(session, user.id)
        if binding is None:
            return {"groups": {}, "users": {}}

        permissions, _, _ = await _resolve_permissions(
            binding,
            allow_offline_fallback=True,
            max_offline_age=offline_permission_max_age,
        )
        if permissions["blocked"]:
            raise HTTPException(403, "后台访问已被禁用")

        is_superuser = bool(permissions.get("is_superuser"))
        modules = set(permissions.get("modules") or ())
        own_user_keys = {
            k
            for k in (binding.subject_uuid, binding.legacy_qq, binding.platform_id)
            if isinstance(k, str) and k.strip()
        }
        allowed_group_ids: set[str] = set()
        if not is_superuser:
            for g in permissions.get("clanbattle_groups") or ():
                if not isinstance(g, dict):
                    continue
                for field in ("id", "group_id", "subject_uuid", "legacy_group", "group_openid"):
                    val = g.get(field)
                    if val is not None and str(val).strip():
                        allowed_group_ids.add(str(val).strip())
            tour_access = permissions.get("tournament_access")
            if isinstance(tour_access, dict):
                events_map = tour_access.get("events")
                if isinstance(events_map, dict) and events_map:
                    list_snap = await get_snapshot(db, "tournament", "list")
                    if list_snap is not None and isinstance(list_snap.payload, dict):
                        for item in list_snap.payload.get("items") or ():
                            if isinstance(item, dict) and str(item.get("id")) in events_map:
                                for gid in item.get("allowed_group_ids") or ():
                                    if gid is not None and str(gid).strip():
                                        allowed_group_ids.add(str(gid).strip())
                        for g in list_snap.payload.get("groups") or ():
                            if not isinstance(g, dict):
                                continue
                            keys = [
                                str(g.get(f)).strip()
                                for f in ("id", "group_id", "subject_uuid", "legacy_group", "group_openid")
                                if g.get(f) is not None and str(g.get(f)).strip()
                            ]
                            if any(k in allowed_group_ids for k in keys):
                                allowed_group_ids.update(keys)

        return await read_directory(
            db,
            is_superuser=is_superuser,
            allowed_group_ids=allowed_group_ids,
            own_user_keys=own_user_keys,
            include_all_users="tournament" in modules,
        )

    @app.get("/manage/api/events/stream")
    async def events_stream(request: Request):
        await _authenticate(request)

        async def _generator():
            initial = json.dumps({"bot_online": hub.connected}, ensure_ascii=False)
            yield f"event: bot_status\ndata: {initial}\n\n"
            with event_broker.subscribe() as queue:
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=25.0)
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    if item is None:
                        break
                    payload_text = json.dumps(item["data"], ensure_ascii=False)
                    yield f"event: {item['event']}\ndata: {payload_text}\n\n"

        return StreamingResponse(
            _generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.post("/manage/api/auth/register", status_code=201)
    async def auth_register(request: Request):
        verify_write_origin(request, expected_origin)
        ip = request.client.host if request.client else ""
        rate_limiter.check("auth.register.ip", ip, 20, 600)
        data = await _read_json_object(request)
        try:
            username = validate_username(data.get("username"))
            password = validate_password(data.get("password"))
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        rate_limiter.check("auth.register.username", username.lower(), 10, 600)

        display_name_raw = data.get("display_name", "")
        if display_name_raw is None:
            display_name_raw = ""
        if not isinstance(display_name_raw, str) or len(display_name_raw.strip()) > 64:
            raise HTTPException(422, "显示名称过长")
        display_name = display_name_raw.strip()

        password_hash = await asyncio.to_thread(hash_password, password)
        now = utcnow()
        user_id = str(uuid4())
        raw_token, session_record = _make_session_record(user_id, request, now)
        user = WebUser(
            id=user_id,
            username=username,
            username_lower=username.lower(),
            password_hash=password_hash,
            display_name=display_name,
            is_disabled=False,
            created_at=now,
            updated_at=now,
            last_login_at=None,
        )
        async with db.session() as session:
            existing = await session.scalar(
                select(WebUser.id).where(WebUser.username_lower == username.lower())
            )
            if existing is not None:
                raise HTTPException(409, "用户名已存在")
            session.add(user)
            try:
                await session.flush()
                session.add(session_record)
                await session.commit()
            except IntegrityError:
                await session.rollback()
                raise HTTPException(409, "用户名已存在")
        return _json(
            {"user": _user_dict(user), "bound": False, "modules": []},
            status_code=201,
            raw_token=raw_token,
        )

    @app.post("/manage/api/auth/login")
    async def auth_login(request: Request):
        verify_write_origin(request, expected_origin)
        ip = request.client.host if request.client else ""
        rate_limiter.check("auth.login.ip", ip, 30, 300)
        data = await _read_json_object(request)
        raw_username = data.get("username")
        password = data.get("password")
        username_key = raw_username.strip().lower() if isinstance(raw_username, str) else ""
        rate_limiter.check("auth.login.username", username_key or "-", 15, 300)
        if not isinstance(raw_username, str) or not isinstance(password, str):
            raise HTTPException(401, "用户名或密码错误")

        async with db.session() as session:
            user = await session.scalar(
                select(WebUser).where(WebUser.username_lower == raw_username.strip().lower())
            )
            stored_hash = user.password_hash if user is not None else None
        if user is None or stored_hash is None:
            raise HTTPException(401, "用户名或密码错误")
        if not await asyncio.to_thread(verify_password, password, stored_hash):
            raise HTTPException(401, "用户名或密码错误")
        if user.is_disabled:
            raise HTTPException(403, "账号已被禁用")

        now = utcnow()
        raw_token, session_record = _make_session_record(user.id, request, now)
        async with db.session() as session:
            db_user = await session.get(WebUser, user.id)
            if db_user is None:
                raise HTTPException(401, "用户名或密码错误")
            db_user.last_login_at = now
            session.add(session_record)
            await session.commit()
            binding = await _find_binding(session, db_user.id)
        profile = await _profile_for(db_user, binding)
        return _json(profile, raw_token=raw_token)

    @app.post("/manage/api/auth/logout")
    async def auth_logout(request: Request):
        verify_write_origin(request, expected_origin)
        ip = request.client.host if request.client else ""
        rate_limiter.check("auth.logout.ip", ip, 60, 60)
        raw_token = request.cookies.get(SESSION_COOKIE)
        if raw_token:
            async with db.session() as session:
                await session.execute(
                    delete(WebSession).where(
                        WebSession.token_hash == hash_session_token(raw_token)
                    )
                )
                await session.commit()
        return _json({"ok": True}, clear_cookie=True)

    @app.post("/manage/api/auth/reset/start")
    async def auth_reset_start(request: Request):
        verify_write_origin(request, expected_origin)
        ip = request.client.host if request.client else ""
        rate_limiter.check("auth.reset_start.ip", ip, 10, 600)
        data = await _read_json_object(request)
        raw_username = data.get("username")
        username_key = raw_username.strip().lower() if isinstance(raw_username, str) else ""
        rate_limiter.check("auth.reset_start.username", username_key or "-", 5, 600)

        now = utcnow()
        async with db.session() as session:
            user = (
                await session.scalar(
                    select(WebUser).where(WebUser.username_lower == username_key)
                )
                if username_key
                else None
            )
            binding = await _find_binding(session, user.id) if user is not None else None
            if user is None or user.is_disabled or binding is None:
                raise HTTPException(
                    400,
                    "该账号未绑定 QQ 身份或不存在，无法自助重置密码",
                )
            code = await _generate_unique_challenge_code(session)
            session.add(
                WebChallenge(
                    code=code,
                    kind="reset_password",
                    user_id=user.id,
                    status="pending",
                    verified_payload_json=None,
                    expires_at=now + timedelta(seconds=_CHALLENGE_TTL_SECONDS),
                    created_at=now,
                )
            )
            await session.commit()
        return _json(
            {
                "code": code,
                "expires_in": _CHALLENGE_TTL_SECONDS,
                "bound": True,
            }
        )

    @app.get("/manage/api/auth/reset/status")
    async def auth_reset_status(code: str = ""):
        try:
            normalized = normalize_challenge_code(code)
        except ValueError:
            raise HTTPException(404, "验证码不存在或已过期")
        now = utcnow()
        async with db.session() as session:
            challenge = await session.get(WebChallenge, normalized)
            if (
                challenge is None
                or challenge.kind != "reset_password"
                or _as_utc(challenge.expires_at) <= now
            ):
                raise HTTPException(404, "验证码不存在或已过期")
            expires_in = max(
                0,
                int((_as_utc(challenge.expires_at) - now).total_seconds()),
            )
            return _json({"status": challenge.status, "expires_in": expires_in})

    @app.post("/manage/api/auth/reset/complete")
    async def auth_reset_complete(request: Request):
        verify_write_origin(request, expected_origin)
        ip = request.client.host if request.client else ""
        rate_limiter.check("auth.reset_complete.ip", ip, 20, 300)
        data = await _read_json_object(request)
        try:
            code = normalize_challenge_code(data.get("code"))
        except ValueError:
            raise HTTPException(404, "验证码不存在或已过期")
        rate_limiter.check("auth.reset_complete.code", code, 10, 300)
        try:
            new_password = validate_password(data.get("new_password"))
        except ValueError as exc:
            raise HTTPException(422, str(exc))

        password_hash = await asyncio.to_thread(hash_password, new_password)
        now = utcnow()
        async with db.session() as session:
            challenge = await session.get(WebChallenge, code)
            if (
                challenge is None
                or challenge.kind != "reset_password"
                or _as_utc(challenge.expires_at) <= now
            ):
                raise HTTPException(404, "验证码不存在或已过期")
            if challenge.status != "bot_verified":
                raise HTTPException(409, "验证码尚未完成身份验证")
            user = await session.get(WebUser, challenge.user_id)
            if user is None:
                raise HTTPException(404, "账号不存在")
            user.password_hash = password_hash
            user.updated_at = now
            challenge.status = "consumed"
            await session.execute(delete(WebSession).where(WebSession.user_id == user.id))
            await session.commit()
        return _json({"ok": True}, clear_cookie=True)

    @app.get("/manage/api/me")
    async def get_me(request: Request):
        user, _ = await _authenticate(request)
        force_refresh = request.query_params.get("refresh") in {"1", "true"}
        async with db.session() as session:
            binding = await _find_binding(session, user.id)
        return _json(await _profile_for(user, binding, force_refresh=force_refresh))

    @app.post("/manage/api/account/password")
    async def account_password(request: Request):
        verify_write_origin(request, expected_origin)
        user, current_session = await _authenticate(request)
        data = await _read_json_object(request)
        current_password = data.get("current_password")
        if not isinstance(current_password, str):
            raise HTTPException(400, "当前密码错误")
        if not await asyncio.to_thread(verify_password, current_password, user.password_hash):
            raise HTTPException(400, "当前密码错误")
        try:
            new_password = validate_password(data.get("new_password"))
        except ValueError as exc:
            raise HTTPException(422, str(exc))

        new_hash = await asyncio.to_thread(hash_password, new_password)
        now = utcnow()
        async with db.session() as session:
            target = await session.get(WebUser, user.id)
            if target is None:
                raise HTTPException(401, "请先登录")
            target.password_hash = new_hash
            target.updated_at = now
            await session.execute(
                delete(WebSession).where(
                    WebSession.user_id == user.id,
                    WebSession.token_hash != current_session.token_hash,
                )
            )
            await session.commit()
        return _json({"ok": True})

    @app.post("/manage/api/account/bind/start")
    async def account_bind_start(request: Request):
        verify_write_origin(request, expected_origin)
        user, _ = await _authenticate(request)
        now = utcnow()
        async with db.session() as session:
            await session.execute(
                update(WebChallenge)
                .where(
                    WebChallenge.user_id == user.id,
                    WebChallenge.kind == "bind",
                    WebChallenge.status == "pending",
                )
                .values(status="rejected")
            )
            code = await _generate_unique_challenge_code(session)
            session.add(
                WebChallenge(
                    code=code,
                    kind="bind",
                    user_id=user.id,
                    status="pending",
                    verified_payload_json=None,
                    expires_at=now + timedelta(seconds=_CHALLENGE_TTL_SECONDS),
                    created_at=now,
                )
            )
            await session.commit()
        return _json({"code": code, "expires_in": _CHALLENGE_TTL_SECONDS})

    @app.get("/manage/api/account/bind/status")
    async def account_bind_status(request: Request):
        user, _ = await _authenticate(request)
        now = utcnow()
        async with db.session() as session:
            result = await session.execute(
                select(WebChallenge)
                .where(
                    WebChallenge.user_id == user.id,
                    WebChallenge.kind == "bind",
                    WebChallenge.status.in_(("pending", "bot_verified")),
                )
                .order_by(WebChallenge.created_at.desc(), WebChallenge.code.desc())
            )
            challenges = result.scalars().all()
        active = next(
            (item for item in challenges if _as_utc(item.expires_at) > now),
            None,
        )
        if active is None:
            return _json(
                {"code": None, "status": None, "candidate": None, "expires_in": 0}
            )
        candidate = None
        payload = _parse_json_object(active.verified_payload_json)
        if payload is not None:
            candidate = {
                "adapter": payload.get("adapter", ""),
                "display_name": payload.get("display_name", ""),
                "external_label": payload.get("external_label", ""),
                "legacy_qq": payload.get("legacy_qq"),
            }
        expires_in = max(
            0,
            int((_as_utc(active.expires_at) - now).total_seconds()),
        )
        return _json(
            {
                "code": active.code,
                "status": active.status,
                "candidate": candidate,
                "expires_in": expires_in,
            }
        )

    @app.post("/manage/api/account/bind/confirm")
    async def account_bind_confirm(request: Request):
        verify_write_origin(request, expected_origin)
        user, _ = await _authenticate(request)
        data = await _read_json_object(request)
        try:
            code = normalize_challenge_code(data.get("code"))
        except ValueError as exc:
            raise HTTPException(422, str(exc))

        now = utcnow()
        async with db.session() as session:
            challenge = await session.get(WebChallenge, code)
            if (
                challenge is None
                or challenge.user_id != user.id
                or challenge.kind != "bind"
                or _as_utc(challenge.expires_at) <= now
            ):
                raise HTTPException(404, "绑定验证码不存在或已过期")
            if challenge.status != "bot_verified":
                raise HTTPException(409, "绑定验证尚未完成")

            payload = _parse_json_object(challenge.verified_payload_json)
            if payload is None or not isinstance(payload.get("subject_uuid"), str):
                raise HTTPException(409, "绑定信息不完整")
            subject_uuid = payload["subject_uuid"].strip()
            if not subject_uuid:
                raise HTTPException(409, "绑定信息不完整")

            subject_uuids = _payload_subject_uuids(payload)
            existing_subject = await session.scalar(
                select(WebIdentityBinding).where(
                    WebIdentityBinding.subject_uuid.in_(subject_uuids)
                )
            )
            if existing_subject is not None and existing_subject.user_id != user.id:
                raise HTTPException(409, "该 QQ 身份已绑定其他管理账号，请先解绑")

            legacy_qq_raw = payload.get("legacy_qq")
            legacy_qq = None if legacy_qq_raw in (None, "") else str(legacy_qq_raw)
            binding = await _find_binding(session, user.id)
            old_subject = binding.subject_uuid if binding is not None else None
            if binding is None:
                binding = WebIdentityBinding(
                    user_id=user.id,
                    subject_uuid=subject_uuid,
                    primary_adapter=str(payload.get("adapter") or ""),
                    bot_id=str(payload.get("bot_id") or ""),
                    platform_id=str(payload.get("platform_id") or ""),
                    legacy_qq=legacy_qq,
                    external_label=str(payload.get("external_label") or ""),
                    bound_at=now,
                    updated_at=now,
                )
                session.add(binding)
            else:
                binding.subject_uuid = subject_uuid
                binding.primary_adapter = str(payload.get("adapter") or "")
                binding.bot_id = str(payload.get("bot_id") or "")
                binding.platform_id = str(payload.get("platform_id") or "")
                binding.legacy_qq = legacy_qq
                binding.external_label = str(payload.get("external_label") or "")
                binding.bound_at = now
                binding.updated_at = now
            challenge.status = "consumed"
            cache_subjects = set(subject_uuids)
            if old_subject:
                cache_subjects.add(old_subject)
            await session.execute(
                delete(WebPermissionCache).where(
                    WebPermissionCache.subject_uuid.in_(cache_subjects)
                )
            )
            await session.commit()

        async with db.session() as session:
            binding = await _find_binding(session, user.id)
        return _json(await _profile_for(user, binding))

    @app.post("/manage/api/account/bind/reject")
    async def account_bind_reject(request: Request):
        verify_write_origin(request, expected_origin)
        user, _ = await _authenticate(request)
        data = await _read_json_object(request)
        try:
            code = normalize_challenge_code(data.get("code"))
        except ValueError:
            raise HTTPException(404, "绑定验证码不存在或已过期")
        async with db.session() as session:
            challenge = await session.get(WebChallenge, code)
            if (
                challenge is None
                or challenge.user_id != user.id
                or challenge.kind != "bind"
            ):
                raise HTTPException(404, "绑定验证码不存在或已过期")
            if challenge.status == "consumed":
                raise HTTPException(409, "验证码已使用")
            challenge.status = "rejected"
            await session.commit()
        return _json({"ok": True})

    @app.post("/manage/api/account/unbind")
    async def account_unbind(request: Request):
        verify_write_origin(request, expected_origin)
        user, _ = await _authenticate(request)
        async with db.session() as session:
            binding = await _find_binding(session, user.id)
            if binding is not None:
                subject_uuid = binding.subject_uuid
                await session.delete(binding)
                await session.execute(
                    delete(WebPermissionCache).where(
                        WebPermissionCache.subject_uuid == subject_uuid
                    )
                )
                await session.commit()
        return _json({"ok": True})

    async def handle_bind_submit(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            code = normalize_challenge_code(payload.get("code"))
        except ValueError:
            return {"ok": False, "detail": "验证码格式不正确"}
        subject_uuids = _payload_subject_uuids(payload)
        if not subject_uuids:
            return {"ok": False, "detail": "绑定信息不完整"}
        subject_uuid = subject_uuids[0]

        now = utcnow()
        async with db.session() as session:
            challenge = await session.get(WebChallenge, code)
            if (
                challenge is None
                or challenge.kind != "bind"
                or challenge.status != "pending"
                or _as_utc(challenge.expires_at) <= now
            ):
                return {"ok": False, "detail": "验证码不存在或已过期"}
            existing = await session.scalar(
                select(WebIdentityBinding).where(
                    WebIdentityBinding.subject_uuid.in_(subject_uuids)
                )
            )
            if existing is not None and existing.user_id != challenge.user_id:
                return {
                    "ok": False,
                    "detail": "该 QQ 身份已绑定其他管理账号，请先解绑",
                }
            user = await session.get(WebUser, challenge.user_id)
            if user is None:
                return {"ok": False, "detail": "账号不存在"}
            legacy_qq_raw = payload.get("legacy_qq")
            verified_payload = {
                "subject_uuid": subject_uuid,
                "subject_uuids": subject_uuids,
                "adapter": str(payload.get("adapter") or ""),
                "bot_id": str(payload.get("bot_id") or ""),
                "platform_id": str(payload.get("platform_id") or ""),
                "legacy_qq": None
                if legacy_qq_raw in (None, "")
                else str(legacy_qq_raw),
                "display_name": str(payload.get("display_name") or ""),
                "external_label": str(payload.get("external_label") or ""),
            }
            challenge.verified_payload_json = json.dumps(
                verified_payload,
                ensure_ascii=False,
                separators=(",", ":"),
            )
            challenge.status = "bot_verified"
            await session.commit()
            username = user.username
        return {"ok": True, "username": username}

    async def handle_reset_submit(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            code = normalize_challenge_code(payload.get("code"))
        except ValueError:
            return {"ok": False, "detail": "验证码格式不正确"}
        subject_uuids = _payload_subject_uuids(payload)
        if not subject_uuids:
            return {
                "ok": False,
                "detail": "请使用该账号已绑定的 QQ 身份进行验证",
            }

        now = utcnow()
        async with db.session() as session:
            challenge = await session.get(WebChallenge, code)
            if (
                challenge is None
                or challenge.kind != "reset_password"
                or challenge.status != "pending"
                or _as_utc(challenge.expires_at) <= now
            ):
                return {"ok": False, "detail": "验证码不存在或已过期"}
            binding = await _find_binding(session, challenge.user_id)
            if binding is None or binding.subject_uuid not in subject_uuids:
                return {
                    "ok": False,
                    "detail": "请使用该账号已绑定的 QQ 身份进行验证",
                }
            user = await session.get(WebUser, challenge.user_id)
            if user is None:
                return {"ok": False, "detail": "账号不存在"}
            challenge.status = "bot_verified"
            await session.commit()
            username = user.username
        return {"ok": True, "username": username}

    async def handle_bind_unbind(payload: dict[str, Any]) -> dict[str, Any]:
        subject_uuids = _payload_subject_uuids(payload)
        if not subject_uuids:
            return {"ok": True, "unbound": False, "username": None}
        async with db.session() as session:
            binding = await session.scalar(
                select(WebIdentityBinding).where(
                    WebIdentityBinding.subject_uuid.in_(subject_uuids)
                )
            )
            if binding is None:
                return {"ok": True, "unbound": False, "username": None}
            user = await session.get(WebUser, binding.user_id)
            username = user.username if user is not None else None
            cache_subjects = set(subject_uuids)
            cache_subjects.add(binding.subject_uuid)
            await session.delete(binding)
            await session.execute(
                delete(WebPermissionCache).where(
                    WebPermissionCache.subject_uuid.in_(cache_subjects)
                )
            )
            await session.commit()
        return {"ok": True, "unbound": True, "username": username}

    async def handle_bind_status(payload: dict[str, Any]) -> dict[str, Any]:
        subject_uuids = _payload_subject_uuids(payload)
        if not subject_uuids:
            return {"ok": True, "bound": False, "username": None, "bound_at": None}
        async with db.session() as session:
            binding = await session.scalar(
                select(WebIdentityBinding).where(
                    WebIdentityBinding.subject_uuid.in_(subject_uuids)
                )
            )
            if binding is None:
                return {
                    "ok": True,
                    "bound": False,
                    "username": None,
                    "bound_at": None,
                }
            user = await session.get(WebUser, binding.user_id)
            return {
                "ok": True,
                "bound": True,
                "username": user.username if user is not None else None,
                "bound_at": _iso(binding.bound_at),
            }

    async def handle_permissions_invalidated(payload: dict[str, Any]) -> dict[str, Any]:
        subject_uuid = payload.get("subject_uuid")
        async with db.session() as session:
            statement = update(WebPermissionCache).values(stale=True)
            if isinstance(subject_uuid, str) and subject_uuid:
                statement = statement.where(
                    WebPermissionCache.subject_uuid == subject_uuid
                )
            await session.execute(statement)
            await session.commit()
        event_broker.publish("permissions", {"subject_uuid": subject_uuid})
        return {"ok": True}

    async def handle_snapshot_upsert(payload: dict[str, Any]) -> dict[str, Any]:
        items = payload.get("items")
        if not isinstance(items, list):
            return {"ok": False, "detail": "快照列表格式不正确"}
        written = await upsert_snapshots(db, items)
        await ingest_snapshot_directory(db, items)
        if written > 0:
            modules: list[str] = []
            resource_keys: list[str] = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                mod = item.get("module")
                rkey = item.get("resource_key")
                if isinstance(mod, str) and isinstance(rkey, str):
                    if mod not in modules:
                        modules.append(mod)
                    full_key = f"{mod}:{rkey}"
                    if full_key not in resource_keys:
                        resource_keys.append(full_key)
            if modules:
                event_broker.publish(
                    "snapshot",
                    {"modules": modules, "resource_keys": resource_keys},
                )
        return {"ok": True, "count": written}

    async def handle_snapshot_invalidate(payload: dict[str, Any]) -> dict[str, Any]:
        module = payload.get("module")
        resource_keys = payload.get("resource_keys")
        prefix = payload.get("prefix")
        if module is not None and not isinstance(module, str):
            return {"ok": False, "detail": "模块名格式不正确"}
        if resource_keys is not None and (
            not isinstance(resource_keys, list)
            or any(not isinstance(item, str) for item in resource_keys)
        ):
            return {"ok": False, "detail": "资源键格式不正确"}
        if prefix is not None and not isinstance(prefix, str):
            return {"ok": False, "detail": "前缀格式不正确"}
        affected = await invalidate_snapshots(
            db,
            module=module,
            resource_keys=resource_keys,
            prefix=prefix,
        )
        return {"ok": True, "count": affected}

    hub.register_event_handler("bind.submit", handle_bind_submit)
    hub.register_event_handler("reset.submit", handle_reset_submit)
    hub.register_event_handler("bind.unbind", handle_bind_unbind)
    hub.register_event_handler("bind.status", handle_bind_status)
    hub.register_event_handler("permissions.invalidated", handle_permissions_invalidated)
    hub.register_event_handler("snapshot.upsert", handle_snapshot_upsert)
    hub.register_event_handler("snapshot.invalidate", handle_snapshot_invalidate)

    @app.get("/manage/api/admin/users")
    async def admin_list_users(request: Request):
        await _require_superuser(request)
        now = utcnow()
        async with db.session() as session:
            users = (
                await session.execute(
                    select(WebUser).order_by(
                        WebUser.created_at.asc(),
                        WebUser.username_lower.asc(),
                    )
                )
            ).scalars().all()
            bindings = (
                await session.execute(select(WebIdentityBinding))
            ).scalars().all()
            sessions = (
                await session.execute(select(WebSession.user_id, WebSession.expires_at))
            ).all()

        binding_by_user = {binding.user_id: binding for binding in bindings}
        session_counts: dict[str, int] = {}
        for user_id, expires_at in sessions:
            if _as_utc(expires_at) > now:
                session_counts[user_id] = session_counts.get(user_id, 0) + 1

        result = []
        for user in users:
            binding = binding_by_user.get(user.id)
            result.append(
                {
                    "id": user.id,
                    "username": user.username,
                    "display_name": user.display_name,
                    "is_disabled": user.is_disabled,
                    "created_at": _iso(user.created_at),
                    "last_login_at": _iso(user.last_login_at),
                    "binding": _binding_dict(binding) if binding is not None else None,
                    "subject_uuid": binding.subject_uuid if binding is not None else None,
                    "primary_adapter": binding.primary_adapter if binding is not None else "",
                    "external_label": binding.external_label if binding is not None else "",
                    "legacy_qq": binding.legacy_qq if binding is not None else None,
                    "bound_at": _iso(binding.bound_at) if binding is not None else None,
                    "active_sessions": session_counts.get(user.id, 0),
                }
            )
        return _json({"users": result})

    @app.post("/manage/api/admin/users/{user_id}/disable")
    async def admin_disable_user(user_id: str, request: Request):
        verify_write_origin(request, expected_origin)
        actor = await _require_superuser(request)
        data = await _read_json_object(request)
        disabled = data.get("disabled")
        if not isinstance(disabled, bool):
            raise HTTPException(422, "禁用状态格式不正确")
        if user_id == actor.id and disabled:
            raise HTTPException(400, "不能禁用当前登录账号")
        async with db.session() as session:
            target = await session.get(WebUser, user_id)
            if target is None:
                raise HTTPException(404, "用户不存在")
            target.is_disabled = disabled
            target.updated_at = utcnow()
            if disabled:
                await session.execute(
                    delete(WebSession).where(WebSession.user_id == user_id)
                )
            await session.commit()
        return _json({"ok": True})

    @app.post("/manage/api/admin/users/{user_id}/force-logout")
    async def admin_force_logout(user_id: str, request: Request):
        verify_write_origin(request, expected_origin)
        await _require_superuser(request)
        async with db.session() as session:
            target = await session.get(WebUser, user_id)
            if target is None:
                raise HTTPException(404, "用户不存在")
            await session.execute(
                delete(WebSession).where(WebSession.user_id == user_id)
            )
            await session.commit()
        return _json({"ok": True})

    @app.post("/manage/api/admin/users/{user_id}/unbind")
    async def admin_unbind_user(user_id: str, request: Request):
        verify_write_origin(request, expected_origin)
        await _require_superuser(request)
        async with db.session() as session:
            target = await session.get(WebUser, user_id)
            if target is None:
                raise HTTPException(404, "用户不存在")
            binding = await _find_binding(session, user_id)
            if binding is not None:
                subject_uuid = binding.subject_uuid
                await session.delete(binding)
                await session.execute(
                    delete(WebPermissionCache).where(
                        WebPermissionCache.subject_uuid == subject_uuid
                    )
                )
                await session.commit()
        return _json({"ok": True})

    @app.api_route(
        "/manage/api/{module_id}/{subpath:path}",
        methods=["GET", "POST"],
    )
    async def module_proxy(module_id: str, subpath: str, request: Request):
        if module_id not in _ALLOWED_MODULE_SET or not _valid_module_subpath(subpath):
            raise HTTPException(400, "请求路径不正确")
        if request.method == "POST":
            verify_write_origin(request, expected_origin)
            body: dict[str, Any] | None = await _read_json_object(request)
        else:
            body = None

        user, _ = await _authenticate(request)
        async with db.session() as session:
            binding = await _find_binding(session, user.id)
        if binding is None:
            raise HTTPException(403, "请先绑定 QQ 身份")

        query_params = dict(request.query_params)
        force_refresh = False
        if request.method == "GET" and "refresh" in query_params:
            raw_refresh = str(query_params.pop("refresh", "")).strip().lower()
            force_refresh = raw_refresh in {"1", "true", "yes"}

        if request.method == "GET":
            permissions, permissions_stale, bot_online = await _resolve_permissions(
                binding,
                force_refresh=force_refresh,
                allow_offline_fallback=True,
                max_offline_age=offline_permission_max_age,
            )
        else:
            permissions, permissions_stale, bot_online = await _resolve_permissions(
                binding,
                force_refresh=False,
                allow_offline_fallback=False,
            )
        if permissions["blocked"]:
            raise HTTPException(403, "后台访问已被禁用")
        if module_id not in permissions["modules"]:
            raise HTTPException(403, "没有该模块的访问权限")

        snapshot_target = (
            resolve_snapshot_target(
                module_id,
                subpath,
                query_params,
                permissions,
                user_label=user.display_name or user.username,
            )
            if request.method == "GET"
            else None
        )
        cached_record = None
        if snapshot_target is not None:
            if permissions_stale or not bot_online:
                if snapshot_target.direct_payload is not None:
                    response = JSONResponse(snapshot_target.direct_payload, status_code=200)
                    response.headers["X-Data-Source"] = "stale-snapshot"
                    response.headers["X-Data-Stale"] = "1"
                    if permissions_stale:
                        response.headers["X-Permissions-Stale"] = "1"
                    response.headers["X-Snapshot-Updated-At"] = utcnow().isoformat()
                    return response
                if snapshot_target.offline_payload is not None:
                    response = JSONResponse(snapshot_target.offline_payload, status_code=200)
                    response.headers["X-Data-Source"] = "stale-snapshot"
                    response.headers["X-Data-Stale"] = "1"
                    if permissions_stale:
                        response.headers["X-Permissions-Stale"] = "1"
                    response.headers["X-Snapshot-Updated-At"] = utcnow().isoformat()
                    return response
                cached_record = await get_snapshot(
                    db, snapshot_target.module, snapshot_target.resource_key
                )
                if cached_record is not None:
                    response = JSONResponse(
                        snapshot_target.project(cached_record.payload),
                        status_code=200,
                    )
                    response.headers["X-Data-Source"] = "stale-snapshot"
                    response.headers["X-Data-Stale"] = "1"
                    if permissions_stale:
                        response.headers["X-Permissions-Stale"] = "1"
                    response.headers["X-Snapshot-Updated-At"] = cached_record.updated_at.isoformat()
                    return response
                raise HTTPException(503, "Bot 当前离线，请稍后重试")

            if snapshot_target.direct_payload is not None and not force_refresh:
                response = JSONResponse(snapshot_target.direct_payload, status_code=200)
                response.headers["X-Data-Source"] = "snapshot"
                response.headers["X-Snapshot-Updated-At"] = utcnow().isoformat()
                return response
            cached_record = await get_snapshot(
                db, snapshot_target.module, snapshot_target.resource_key
            )
            if cached_record is not None and not cached_record.stale and not force_refresh:
                response = JSONResponse(
                    snapshot_target.project(cached_record.payload),
                    status_code=200,
                )
                response.headers["X-Data-Source"] = "snapshot"
                response.headers["X-Snapshot-Updated-At"] = cached_record.updated_at.isoformat()
                return response
        elif permissions_stale:
            raise HTTPException(503, "Bot 当前离线，请稍后重试")

        try:
            status, data = await hub.call_rpc(
                "module.dispatch",
                {
                    "module": module_id,
                    "method": request.method,
                    "path": subpath,
                    "query": query_params,
                    "body": body,
                    "actor": {
                        "user_id": user.id,
                        "username": user.username,
                        "display_name": user.display_name or user.username,
                        "subject_uuid": binding.subject_uuid,
                        "adapter": binding.primary_adapter,
                        "bot_id": binding.bot_id,
                        "platform_id": binding.platform_id,
                        "legacy_qq": binding.legacy_qq,
                    },
                },
            )
        except (UplinkOfflineError, HTTPException) as exc:
            is_transient = isinstance(exc, UplinkOfflineError) or exc.status_code in {503, 504}
            if snapshot_target is not None and cached_record is not None and is_transient:
                response = JSONResponse(
                    snapshot_target.project(cached_record.payload),
                    status_code=200,
                )
                response.headers["X-Data-Source"] = "stale-snapshot"
                response.headers["X-Data-Stale"] = "1"
                response.headers["X-Snapshot-Updated-At"] = cached_record.updated_at.isoformat()
                return response
            if isinstance(exc, UplinkOfflineError):
                raise HTTPException(503, "Bot 当前离线，请稍后重试")
            raise

        if (
            request.method == "POST"
            and 200 <= status < 300
            and module_id in {"clanbattle", "tournament", "permissions", "ops", "aliases"}
            and not subpath.endswith("/preview")
            and subpath not in {"test-rule", "score-preview", "sync-preview"}
        ):
            await invalidate_snapshots(db, module=module_id)

        if (
            status == 200
            and snapshot_target is not None
            and snapshot_target.prepare_live_cache is not None
        ):
            cache_payload = snapshot_target.prepare_live_cache(data)
            if cache_payload is not None:
                await upsert_snapshots(
                    db,
                    [
                        {
                            "module": snapshot_target.module,
                            "resource_key": snapshot_target.resource_key,
                            "payload": cache_payload,
                        }
                    ],
                )
        response = JSONResponse(data, status_code=status)
        if snapshot_target is not None and status == 200:
            response.headers["X-Data-Source"] = "live"
            response.headers["X-Snapshot-Updated-At"] = utcnow().isoformat()
        return response

    @app.get("/callback", include_in_schema=False)
    async def oauth_callback(request: Request):
        client_ip = request.client.host if request.client else "unknown"
        try:
            rate_limiter.check("oauth_callback", client_ip, 30, 60)
        except HTTPException as exc:
            return HTMLResponse(
                _render_oauth_callback_html(
                    ok=False,
                    title="请求过于频繁",
                    message="短时间内回调请求过多，请稍后再试。",
                ),
                status_code=exc.status_code,
                headers=exc.headers,
            )

        error = str(request.query_params.get("error") or "").strip()
        error_description = str(request.query_params.get("error_description") or "").strip()
        if error:
            return HTMLResponse(
                _render_oauth_callback_html(
                    ok=False,
                    title="OAuth 授权未完成",
                    message=error_description or f"授权平台返回错误：{error}",
                    return_url="/manage/selfservice/",
                ),
                status_code=400,
            )

        code = str(request.query_params.get("code") or "").strip()
        state = str(request.query_params.get("state") or "").strip()
        if not code or not state or len(code) > 1024 or len(state) > 256:
            return HTMLResponse(
                _render_oauth_callback_html(
                    ok=False,
                    title="回调参数不完整",
                    message="缺少有效的 code 或 state 参数，请重新从聊天或管理后台发起 OAuth 绑定。",
                    return_url="/manage/selfservice/",
                ),
                status_code=400,
            )

        try:
            status, data = await hub.call_rpc(
                "oauth.callback",
                {"code": code, "state": state},
                timeout=20.0,
            )
        except UplinkOfflineError:
            return HTMLResponse(
                _render_oauth_callback_html(
                    ok=False,
                    title="Bot 当前离线",
                    message="管理后台暂未连接到 Bot，无法自动完成 OAuth 绑定，请稍后重试。",
                    return_url="/manage/selfservice/",
                ),
                status_code=503,
            )
        except HTTPException as exc:
            return HTMLResponse(
                _render_oauth_callback_html(
                    ok=False,
                    title="授权处理失败",
                    message=str(exc.detail or "Bot 响应超时，请稍后重试。"),
                    return_url="/manage/selfservice/",
                ),
                status_code=exc.status_code,
            )

        payload = data if isinstance(data, dict) else {}
        matched = bool(payload.get("matched"))
        cb_status = str(payload.get("status") or "")
        cb_message = str(payload.get("message") or "")
        source = str(payload.get("source") or "")
        account_key = str(payload.get("account_key") or "")

        if status == 200 and matched and cb_status == "bound":
            return HTMLResponse(
                _render_oauth_callback_html(
                    ok=True,
                    title="OAuth 绑定成功",
                    message=cb_message or "LXNS 账号已成功绑定，现在可以关闭此页面或返回管理后台。",
                    detail=f"账号标识：{account_key}" if account_key else "",
                    return_url="/manage/selfservice/?oauth=bound",
                    return_label="返回个人工具",
                ),
                status_code=200,
            )

        if status == 200 and matched and cb_status == "delivered":
            return HTMLResponse(
                _render_oauth_callback_html(
                    ok=True,
                    title="已收到授权回调",
                    message=cb_message or "已收到授权回调，请返回聊天窗口查看绑定结果。",
                    return_url="/manage/selfservice/" if source == "web" else None,
                    return_label="返回个人工具",
                ),
                status_code=200,
            )

        return HTMLResponse(
            _render_oauth_callback_html(
                ok=False,
                title="授权会话无效或绑定失败",
                message=cb_message or "未找到对应的待绑定会话，可能已过期或已完成，请重新发起绑定。",
                return_url="/manage/selfservice/",
                return_label="返回个人工具",
            ),
            status_code=400,
        )

    @app.websocket("/manage/internal/uplink")
    async def management_uplink(websocket: WebSocket):
        await hub.handle_websocket(websocket)

    if static_dir is not None:
        directory = Path(static_dir)
        if directory.is_dir():
            index_file = directory / "index.html"

            async def serve_spa():
                return FileResponse(index_file, media_type="text/html")

            for path in (
                "/manage/",
                "/manage/login/",
                "/manage/account/",
                "/manage/selfservice/",
                "/manage/clanbattle/",
                "/manage/aliases/",
                "/manage/tournament/",
                "/manage/permissions/",
                "/manage/ops/",
            ):
                app.add_api_route(
                    path,
                    serve_spa,
                    methods=["GET"],
                    include_in_schema=False,
                )
            app.mount(
                "/manage",
                StaticFiles(directory=directory, html=True),
                name="management-static",
            )

    return app


def create_management_app(
    *,
    token: str,
    public_url: str,
    db_url: str,
    static_dir: Path | None = None,
    session_ttl_seconds: int = 7 * 86400,
    permission_cache_ttl: int = 180,
    offline_permission_max_age: int = 86400,
    uplink_hub: UplinkHub | None = None,
) -> FastAPI:
    app = FastAPI(
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    return attach_management(
        app,
        token=token,
        public_url=public_url,
        db_url=db_url,
        static_dir=static_dir,
        session_ttl_seconds=session_ttl_seconds,
        permission_cache_ttl=permission_cache_ttl,
        offline_permission_max_age=offline_permission_max_age,
        uplink_hub=uplink_hub,
    )
