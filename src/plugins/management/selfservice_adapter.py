"""Self-service management module for bound users (LXNS, Priconne, OpenID & group buttons)."""
from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import secrets
import time
from typing import Any

from fastapi import HTTPException
import nonebot
from nonebot import get_plugin_config, logger
from nonebot.adapters.qq import Bot as QQBot
from nonebot.adapters.qq.event import InteractionCreateEvent
from nonebot.adapters.qq.exception import ActionFailed as QQActionFailed
from nonebot.adapters.qq.models import (
    Action,
    Button,
    InlineKeyboard,
    InlineKeyboardRow,
    MessageKeyboard,
    MessageMarkdown,
    Permission,
    RenderData,
)
from nonebot.message import event_preprocessor
from pydantic import ValidationError
from sqlalchemy import select

from src.platform_identity import IdentityConflict, ProviderAlias, active
from src.plugins.platform_adapter import identity
from src.qq_group_members import list_observed_member_groups, record_observed_member
from src.qq_identity import (
    BindingError,
    GroupBinding,
    OfficialIdentity,
    UserBinding,
    group_for,
    legacy_user,
    link_verified_official,
    linked_official_scopes,
    native_group,
    recovery_request,
    store_ready,
)
from src.qq_mail import EmailChallenge, MailConfig, confirm_email, request_email

from .oauth_callback import (
    clear_waiters as _clear_oauth_waiters,
    register_web_handler as _register_oauth_web_handler,
    unregister_waiter as _unregister_oauth_waiter,
)
from .portal import Module


GROUP_BIND_TTL_SECONDS: float = 90.0
GROUP_BIND_COOLDOWN_SECONDS: float = 15.0
_JOB_RETENTION_SECONDS = 600.0
_GROUP_BIND_PREFIX = "grpbind:"


@dataclass
class _OAuthSession:
    state: str
    subject: str
    owner_id: int
    bind_uri: str
    expires_at: float
    task: asyncio.Task | None = None


@dataclass
class _PriconneBindJob:
    job_id: str
    owner: str
    status: str  # "running" | "succeeded" | "failed"
    message: str
    started_at: float
    finished_at: float | None = None
    task: asyncio.Task | None = None


@dataclass
class _GroupBindChallenge:
    token: str
    subject: str
    label: str
    legacy_qq: str | None
    existing_who: OfficialIdentity | None
    app_id: str
    group_openid: str
    member_openid: str
    message_id: str | None
    status: str  # "pending" | "confirmed" | "rejected" | "expired" | "error"
    detail: str
    created_at: float
    expires_at: float
    timer_task: asyncio.Task | None = None


_oauth_sessions: dict[str, _OAuthSession] = {}
_priconne_jobs: dict[str, _PriconneBindJob] = {}
_group_binds: dict[str, _GroupBindChallenge] = {}
_group_bind_cooldowns: dict[tuple[str, str, str], float] = {}
_handled_interactions: dict[tuple[str, str], float] = {}


def _cleanup_runtime(now: float | None = None) -> None:
    ts = time.time() if now is None else now
    for state, session in list(_oauth_sessions.items()):
        if session.expires_at + _JOB_RETENTION_SECONDS < ts and (
            session.task is None or session.task.done()
        ):
            _oauth_sessions.pop(state, None)
    for owner, job in list(_priconne_jobs.items()):
        if (
            job.finished_at is not None
            and job.finished_at + _JOB_RETENTION_SECONDS < ts
            and (job.task is None or job.task.done())
        ):
            _priconne_jobs.pop(owner, None)
    for token, item in list(_group_binds.items()):
        if (
            item.status != "pending"
            and item.expires_at + _JOB_RETENTION_SECONDS < ts
            and (item.timer_task is None or item.timer_task.done())
        ):
            _group_binds.pop(token, None)
    for key, sent_at in list(_group_bind_cooldowns.items()):
        if sent_at + max(GROUP_BIND_COOLDOWN_SECONDS, 60.0) < ts:
            _group_bind_cooldowns.pop(key, None)
    for key, seen_at in list(_handled_interactions.items()):
        if seen_at + 3600 < ts:
            _handled_interactions.pop(key, None)


async def authorize(member) -> bool:
    return bool(member.subject or member.platform_id)


async def _resolve_subject(member) -> str:
    async with identity.get_session() as db, db.begin():
        return await member.current_subject(db)


async def _resolve_user_subjects(member) -> tuple[str, list[str]]:
    async with identity.get_session() as db, db.begin():
        primary = await member.current_subject(db)
        linked = await identity.same_user_subjects(
            db,
            primary,
            app_id=member.bot_id if member.adapter == "qq" and member.bot_id else None,
            openid=member.platform_id if member.adapter == "qq" and member.platform_id else None,
        )
    subjects = list(dict.fromkeys([primary, *(s for s in (member.subject, *linked) if s)]))
    return primary, subjects


async def _resolve_lxns_identity(member):
    from arcade_helper.users import PlatformIdentity
    from src.qq_identity import arcade_owner

    subject = await _resolve_subject(member)
    platform, key = member.adapter, member.platform_id
    if platform == "qq":
        platform, key = "qq_official", OfficialIdentity(member.bot_id, member.platform_id).key
    elif platform == "onebot":
        platform = "qq"
    subject, owner_id = await arcade_owner(subject, platform, key, member.bot_id)
    return PlatformIdentity("uuid", subject), owner_id


def _lxns_client():
    from src.plugins.chiffon_bot.integrations.lxns.client import lxns_client

    return lxns_client


def _require_lxns_client():
    client = _lxns_client()
    state = getattr(getattr(client, "data", None), "state", "started")
    if state != "started":
        raise HTTPException(503, "曲库与 LXNS 服务正在启动初始化，请几秒后重试")
    return client


def _cancel_oauth_task(state: str) -> None:
    _unregister_oauth_waiter(state)
    session = _oauth_sessions.get(state)
    if session is not None and session.task is not None and not session.task.done():
        session.task.cancel()


async def _run_lxns_sse_waiter(ident, session: _OAuthSession, timeout_seconds: int) -> None:
    client = _lxns_client()
    try:
        sse_future = await client.sse.register_for_oauth(session.state)
        code = await asyncio.wait_for(sse_future, timeout=max(timeout_seconds, 1))
        if not code:
            return
        async with client.accounts.oauth_owner(ident):
            await client.data.auth.complete_lxns_oauth(
                identity=ident,
                code=code,
                state=session.state,
            )
    except (asyncio.CancelledError, asyncio.TimeoutError):
        return
    except Exception as exc:
        logger.debug(f"Web LXNS OAuth SSE waiter ended: {type(exc).__name__}")
    finally:
        with suppress(Exception):
            client.sse.unregister(session.state)


async def _lxns_overview(member) -> dict[str, Any]:
    from arcade_helper.core.errors import AccountConflictError

    _cleanup_runtime()
    client = _require_lxns_client()
    ident, _ = await _resolve_lxns_identity(member)

    pending_choices = await client.accounts.pending_choices(ident)
    needs_default_choice = bool(pending_choices)
    accounts: list[dict[str, Any]] = []
    if needs_default_choice:
        for account_key, maimai_friend_code in pending_choices:
            accounts.append(
                {
                    "account_key": account_key,
                    "account_name": account_key,
                    "is_default": False,
                    "maimai_friend_code": maimai_friend_code or "",
                    "maimai_name": "",
                    "chunithm_friend_code": "",
                    "chunithm_name": "",
                }
            )
    else:
        try:
            listed = await client.data.users.list_lxns_accounts(ident)
        except AccountConflictError:
            listed = []
            needs_default_choice = True
        for acc in listed:
            accounts.append(
                {
                    "account_key": acc.account_key,
                    "account_name": acc.account_name,
                    "is_default": bool(acc.is_default),
                    "maimai_friend_code": acc.maimai_friend_code or "",
                    "maimai_name": acc.maimai_name or "",
                    "chunithm_friend_code": acc.chunithm_friend_code or "",
                    "chunithm_name": acc.chunithm_name or "",
                }
            )

    oauth_status = _lxns_oauth_status_payload(ident)
    return {
        "accounts": accounts,
        "needs_default_choice": needs_default_choice,
        "oauth_available": bool(client.oauth.redirect_uri),
        "oauth": oauth_status,
    }


def _lxns_oauth_status_payload(ident, requested_state: str | None = None) -> dict[str, Any]:
    client = _require_lxns_client()
    pending_state = client.data.auth.get_lxns_pending_state(ident)
    result = client.data.auth.get_lxns_bind_result(ident)
    active_session = None
    if requested_state and requested_state in _oauth_sessions:
        cand = _oauth_sessions[requested_state]
        if cand.subject == ident.account_key:
            active_session = cand
    elif pending_state and pending_state in _oauth_sessions:
        cand = _oauth_sessions[pending_state]
        if cand.subject == ident.account_key:
            active_session = cand

    if result is not None and (
        not requested_state or result.get("state") in {None, requested_state}
    ):
        status = str(result.get("status") or "none")
        if status in {"bound", "error"} and (
            pending_state is None or pending_state != requested_state
        ):
            return {
                "status": status,
                "message": str(result.get("message") or ""),
                "account_key": str(result.get("account_key") or ""),
                "state": str(result.get("state") or requested_state or ""),
                "bind_uri": "",
                "expires_in": 0,
            }

    if pending_state is not None:
        expires_in = 0
        bind_uri = ""
        if active_session is not None:
            expires_in = max(0, int(active_session.expires_at - time.time()))
            bind_uri = active_session.bind_uri
        return {
            "status": "pending",
            "message": "等待在浏览器中完成 OAuth 授权或手动粘贴授权码。",
            "account_key": "",
            "state": pending_state,
            "bind_uri": bind_uri,
            "expires_in": expires_in,
        }

    return {
        "status": "none",
        "message": "",
        "account_key": "",
        "state": "",
        "bind_uri": "",
        "expires_in": 0,
    }


async def _lxns_bind_friend_code(member, body: dict[str, Any]) -> dict[str, Any]:
    from arcade_helper.core.errors import AccountConflictError

    friend_code = str(body.get("friend_code") or "").strip()
    if not friend_code or len(friend_code) > 64:
        raise HTTPException(422, "请填写有效的好友码")
    client = _require_lxns_client()
    ident, _ = await _resolve_lxns_identity(member)
    try:
        result = await client.data.users.bind_lxns_by_friend_code(
            identity=ident,
            friend_code=friend_code,
        )
    except AccountConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {
        "status": result.status,
        "message": result.message.strip(),
        "account_key": result.lxns_account_key,
    }


async def _lxns_oauth_start(member) -> dict[str, Any]:
    _cleanup_runtime()
    client = _require_lxns_client()
    if not client.oauth.redirect_uri:
        raise HTTPException(400, "服务端尚未配置 LXNS OAuth redirect_uri，暂不可用")
    ident, owner_id = await _resolve_lxns_identity(member)
    flow = client.data.auth.start_lxns_oauth(ident)

    # Cancel any prior web SSE waiter for the same subject.
    for old_state, old in list(_oauth_sessions.items()):
        if old.subject == ident.account_key and old_state != flow.state:
            _cancel_oauth_task(old_state)

    session = _OAuthSession(
        state=flow.state,
        subject=ident.account_key,
        owner_id=owner_id,
        bind_uri=flow.bind_uri,
        expires_at=time.time() + flow.timeout_seconds,
    )

    async def _complete_from_uplink(code: str) -> dict[str, Any]:
        from arcade_helper.core.errors import AccountConflictError

        if session.task is not None and not session.task.done():
            session.task.cancel()
        try:
            async with client.accounts.oauth_owner(ident):
                result = await client.data.auth.complete_lxns_oauth(
                    identity=ident,
                    code=code,
                    state=flow.state,
                )
        except AccountConflictError as exc:
            return {"status": "error", "message": str(exc), "account_key": ""}
        return {
            "status": result.status,
            "message": result.message,
            "account_key": result.account_key or "",
        }

    _register_oauth_web_handler(
        flow.state,
        _complete_from_uplink,
        ttl_seconds=flow.timeout_seconds,
    )
    if getattr(client.sse, "relay_url", ""):
        session.task = asyncio.create_task(
            _run_lxns_sse_waiter(ident, session, flow.timeout_seconds),
            name=f"selfservice-lxns-oauth-{flow.state[:8]}",
        )
    _oauth_sessions[flow.state] = session
    return {
        "state": flow.state,
        "bind_uri": flow.bind_uri,
        "timeout_seconds": flow.timeout_seconds,
    }


async def _lxns_oauth_complete(member, body: dict[str, Any]) -> dict[str, Any]:
    from arcade_helper.core.errors import AccountConflictError
    from src.plugins.chiffon_bot.app.commands.account import _extract_oauth_code_from_text

    raw_input = str(body.get("code_or_url") or body.get("code") or "").strip()
    if not raw_input:
        raise HTTPException(422, "请粘贴授权码或包含 code 的完整回调 URL")

    client = _require_lxns_client()
    ident, owner_id = await _resolve_lxns_identity(member)
    state = str(body.get("state") or "").strip() or (
        client.data.auth.get_lxns_pending_state(ident) or ""
    )
    if not state:
        raise HTTPException(400, "当前没有待完成的 OAuth 授权，请先生成授权链接")

    session = _oauth_sessions.get(state)
    if session is not None and (session.subject != ident.account_key or session.owner_id != owner_id):
        raise HTTPException(409, "授权期间账号归属已改变，请重新生成 OAuth 链接")

    code = _extract_oauth_code_from_text(raw_input, expected_state=state)
    if not code:
        raise HTTPException(422, "无法从输入中解析有效的 OAuth code（或 state 不匹配）")

    _cancel_oauth_task(state)
    try:
        async with client.accounts.oauth_owner(ident):
            result = await client.data.auth.complete_lxns_oauth(
                identity=ident,
                code=code,
                state=state,
            )
    except AccountConflictError as exc:
        raise HTTPException(409, str(exc)) from exc

    if result.status != "bound":
        raise HTTPException(400, result.message or "OAuth 绑定失败")
    return {
        "status": result.status,
        "message": result.message,
        "account_key": result.account_key or "",
    }


async def _lxns_set_default(member, body: dict[str, Any]) -> dict[str, Any]:
    from arcade_helper.core.errors import AccountConflictError

    account_key = str(body.get("account_key") or "").strip()
    if not account_key:
        raise HTTPException(422, "请选择要设为默认的 LXNS 账号")
    client = _require_lxns_client()
    ident, _ = await _resolve_lxns_identity(member)
    try:
        await client.data.users.set_default_lxns_account(
            identity=ident,
            account_key=account_key,
        )
    except AccountConflictError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "message": "默认 LXNS 账号已更新"}


async def _lxns_unbind(member) -> dict[str, Any]:
    client = _require_lxns_client()
    ident, _ = await _resolve_lxns_identity(member)
    result = await client.data.users.unbind_lxns(ident)
    return {
        "status": result.status,
        "message": result.message,
    }


def _challenge_source_label(scope: str) -> tuple[str, str]:
    if scope.startswith("web:"):
        return "web", "网页绑定登录"
    if scope.startswith("qq:"):
        return "qq", "官方 QQ 监控 / 会话"
    if scope.startswith("onebot:"):
        return "onebot", "OneBot 监控 / 会话"
    return "other", "游戏登录验证"


def _serialize_priconne_job(job: _PriconneBindJob | None) -> dict[str, Any] | None:
    if job is None:
        return None
    return {
        "job_id": job.job_id,
        "status": job.status,
        "message": job.message,
        "started_at": int(job.started_at),
        "finished_at": int(job.finished_at) if job.finished_at is not None else None,
    }


async def _priconne_overview(member) -> dict[str, Any]:
    from src.plugins.priconne import monitor_accounts as accounts

    _cleanup_runtime()
    owner, owners = await _resolve_user_subjects(member)
    # Snapshot job status before reading DB rows so "succeeded" is never paired with pre-commit accounts.
    job_snapshot = _serialize_priconne_job(_priconne_jobs.get(owner))
    items = await accounts.choices(owner)
    challenges = await accounts.pending_challenges_for_owner(owners)
    return {
        "accounts": [
            {
                "ref": item.ref,
                "uid": item.uid,
                "name": item.name or "",
                "preferred": bool(item.preferred),
            }
            for item in items
        ],
        "challenges": [
            {
                "token": token,
                "url": url,
                "expires_in": int(seconds),
                "scope": scope,
                "source": _challenge_source_label(scope)[0],
                "source_label": _challenge_source_label(scope)[1],
            }
            for token, url, seconds, scope in challenges
        ],
        "bind_job": job_snapshot,
    }


async def _run_priconne_bind(job: _PriconneBindJob, account: str, password: str) -> None:
    from src.plugins.priconne import login, monitor_accounts as accounts
    from src.plugins.priconne.captcha import CaptchaContext
    from src.plugins.priconne.credentials import CredentialKeyError

    data = {"platform": 2, "channel": 1, "account": account, "password": password}
    ctx = CaptchaContext(owner=job.owner, scope=f"web:{job.owner}")
    try:
        client = await login.query([data], is_force=True, captcha_context=ctx)
        await accounts.bind(job.owner, data, client.uid, client.access_key)
        job.status = "succeeded"
        job.message = "会战账号绑定成功。"
    except asyncio.CancelledError:
        job.status = "failed"
        job.message = "绑定任务已取消。"
        raise
    except (ValueError, CredentialKeyError) as exc:
        job.status = "failed"
        job.message = str(exc)
    except Exception:
        logger.warning("Web priconne account bind failed")
        job.status = "failed"
        job.message = "游戏登录或凭据保存失败，请核对账号密码及验证码状态后重试。"
    finally:
        job.finished_at = time.time()


async def _priconne_bind_start(member, body: dict[str, Any]) -> dict[str, Any]:
    _cleanup_runtime()
    account = str(body.get("account") or "").strip()
    password = str(body.get("password") or "")
    if not account or not password:
        raise HTTPException(422, "请输入 B 站游戏账号和密码")
    if len(account) > 128 or len(password) > 256:
        raise HTTPException(422, "账号或密码长度超出限制")

    owner = await _resolve_subject(member)
    existing = _priconne_jobs.get(owner)
    if existing is not None and existing.status == "running" and existing.task and not existing.task.done():
        raise HTTPException(409, "已有正在进行的会战账号绑定任务，请等待完成或提交验证码")

    job = _PriconneBindJob(
        job_id=secrets.token_hex(8),
        owner=owner,
        status="running",
        message="正在登录游戏服务器，如触发极验验证请在下方的验证码中心完成验证…",
        started_at=time.time(),
    )
    job.task = asyncio.create_task(
        _run_priconne_bind(job, account, password),
        name=f"selfservice-pcr-bind-{job.job_id}",
    )
    _priconne_jobs[owner] = job
    return _serialize_priconne_job(job) or {}


async def _priconne_set_default(member, body: dict[str, Any]) -> dict[str, Any]:
    from src.plugins.priconne import monitor_accounts as accounts

    ref = str(body.get("ref") or "").strip()
    if not ref:
        raise HTTPException(422, "请选择要设为默认的会战账号")
    owner = await _resolve_subject(member)
    try:
        await accounts.select_default(owner, ref)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "message": "会战默认账号已更新"}


async def _priconne_captcha_submit(member, body: dict[str, Any]) -> dict[str, Any]:
    from src.plugins.priconne import monitor_accounts as accounts

    token = str(body.get("token") or "").strip()
    validate = str(body.get("validate") or "").strip()
    if not token or not validate:
        raise HTTPException(422, "请填写验证码编号和 validate 结果")
    _, owners = await _resolve_user_subjects(member)
    try:
        await accounts.answer_challenge(owners, None, token, validate)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "message": "验证码已提交，请稍候查看结果。"}


def _mail_configured() -> bool:
    try:
        return get_plugin_config(MailConfig).openid_mail is not None
    except ValidationError:
        return False


def _online_qq_bots() -> dict[str, QQBot]:
    return {
        str(bot.self_id): bot
        for bot in nonebot.get_bots().values()
        if isinstance(bot, QQBot)
    }


async def _official_c2c_for_member(member) -> OfficialIdentity | None:
    if member.adapter == "qq" and member.bot_id and member.platform_id:
        return OfficialIdentity(member.bot_id, member.platform_id, None)
    if store_ready() and member.legacy_qq:
        row = await UserBinding.filter(qq=str(member.legacy_qq)).order_by("room").first()
        if row is not None:
            return OfficialIdentity(row.app_id, row.openid, None)
    return None


async def _live_legacy_qq(member, official_c2c: OfficialIdentity | None) -> str | None:
    if member.adapter == "onebot" and str(member.platform_id).isdecimal():
        return str(member.platform_id)
    if store_ready() and official_c2c is not None:
        found = await legacy_user(official_c2c)
        if found:
            return str(found)
    if member.legacy_qq:
        return str(member.legacy_qq)
    return None


async def _member_official_aliases(member, subject: str) -> list[OfficialIdentity]:
    results: list[OfficialIdentity] = []
    seen: set[tuple[str, str, str | None]] = set()
    try:
        async with identity.get_session() as db:
            subjects = set(
                await identity.same_user_subjects(
                    db,
                    subject,
                    app_id=member.bot_id if member.adapter == "qq" else None,
                    openid=member.platform_id if member.adapter == "qq" else None,
                )
            )
            subjects.add(subject)
            rows = (
                await db.execute(
                    select(ProviderAlias.scope, ProviderAlias.external).where(
                        ProviderAlias.kind == "user",
                        ProviderAlias.provider == "qq",
                        ProviderAlias.subject.in_(subjects),
                    )
                )
            ).all()
        for scope_json, external in rows:
            try:
                parts = json.loads(scope_json)
            except (TypeError, ValueError):
                continue
            if not isinstance(parts, list) or len(parts) < 2:
                continue
            app_id = str(parts[0])
            group_openid = str(parts[2]) if len(parts) >= 3 and parts[1] == "group" else None
            key = (app_id, str(external), group_openid)
            if key not in seen:
                seen.add(key)
                results.append(OfficialIdentity(app_id, str(external), group_openid))
    except Exception:
        pass
    return results


def _serialize_group_bind(item: _GroupBindChallenge | None) -> dict[str, Any] | None:
    if item is None:
        return None
    return {
        "token": item.token,
        "status": item.status,
        "detail": item.detail,
        "app_id": item.app_id,
        "group_openid": item.group_openid,
        "expires_in": max(0, int(item.expires_at - time.time())) if item.status == "pending" else 0,
    }


async def _openid_status(member) -> dict[str, Any]:
    _cleanup_runtime()
    subject = await _resolve_subject(member)
    official_c2c = await _official_c2c_for_member(member)
    resolved_qq = await _live_legacy_qq(member, official_c2c)
    aliases = await _member_official_aliases(member, subject)
    online_qq = _online_qq_bots()

    linked_group_ids: set[tuple[str, str]] = set()
    linked_private = False
    if official_c2c is not None and store_ready():
        scopes = await linked_official_scopes(official_c2c)
        for scope in scopes:
            if scope is None:
                linked_private = True
            else:
                linked_group_ids.add((official_c2c.app, str(scope)))
    if store_ready() and resolved_qq:
        for app_id, room in await UserBinding.filter(qq=resolved_qq).values_list("app_id", "room"):
            if room:
                linked_group_ids.add((str(app_id), str(room)))
            else:
                linked_private = True
    for item in aliases:
        if item.group is None:
            linked_private = True
        else:
            linked_group_ids.add((item.app, item.group))

    # Build candidate groups where this user's known (app_id, openid) has been observed.
    candidate_pairs: dict[tuple[str, str], str] = {}
    known_openids: set[tuple[str, str]] = set()
    if official_c2c is not None:
        known_openids.add((official_c2c.app, official_c2c.member))
    for item in aliases:
        known_openids.add((item.app, item.member))

    for app_id, openid in sorted(known_openids):
        for group_openid in await list_observed_member_groups(app_id, openid):
            candidate_pairs[(app_id, group_openid)] = openid

    all_group_keys = sorted(linked_group_ids | set(candidate_pairs.keys()))
    group_routes: dict[tuple[str, str], GroupBinding] = {}
    group_names: dict[tuple[str, str], str] = {}
    if store_ready() and all_group_keys:
        for app_id, group_openid in all_group_keys:
            route = await group_for(OfficialIdentity(app_id, "", group_openid))
            if route is not None:
                group_routes[(app_id, group_openid)] = route

    if all_group_keys:
        from src.qq_group_members import fetch_qq_group_info

        for app_id, group_openid in all_group_keys:
            qq_bot = online_qq.get(app_id)
            if qq_bot is None:
                continue
            ginfo = await fetch_qq_group_info(qq_bot, group_openid)
            gname = str(ginfo.get("group_name") or "").strip() if ginfo else ""
            if gname:
                group_names[(app_id, group_openid)] = gname

    def _group_entry(app_id: str, group_openid: str) -> dict[str, Any]:
        route = group_routes.get((app_id, group_openid))
        legacy_group = str(route.legacy_group) if route and route.legacy_group else None
        gname = group_names.get((app_id, group_openid)) or ""
        return {
            "app_id": app_id,
            "group_openid": group_openid,
            "legacy_group": legacy_group,
            "group_name": gname or None,
            "effective_delivery": route.effective_delivery if route else "qq",
            "official_present": route.official_present if route else True,
            "already_linked": (app_id, group_openid) in linked_group_ids,
            "bot_online": app_id in online_qq,
            "label": gname
            or (f"QQ 群 {legacy_group}" if legacy_group else f"官方群 {group_openid[:12]}"),
        }

    linked_groups = [_group_entry(app_id, gid) for app_id, gid in sorted(linked_group_ids)]
    candidate_groups = [
        _group_entry(app_id, gid)
        for app_id, gid in sorted(candidate_pairs.keys())
        if group_routes.get((app_id, gid)) is None
        or group_routes[(app_id, gid)].official_present is not False
    ]

    pending_email = None
    if store_ready() and official_c2c is not None:
        now_utc = datetime.now(timezone.utc)
        row = await EmailChallenge.filter(
            target=official_c2c.key,
            delivered=True,
            remaining__gt=0,
            expires__gt=now_utc,
        ).first()
        if row is not None:
            pending_email = {
                "qq": row.qq,
                "remaining": row.remaining,
                "expires_in": max(0, int((row.expires - now_utc).total_seconds())),
            }

    latest_bind = None
    for item in _group_binds.values():
        if item.subject == subject and (
            latest_bind is None or item.created_at > latest_bind.created_at
        ):
            latest_bind = item

    return {
        "adapter": member.adapter,
        "subject_uuid": subject,
        "bot_id": member.bot_id,
        "platform_id": member.platform_id,
        "legacy_qq": resolved_qq,
        "is_official": official_c2c is not None,
        "email_enabled": _mail_configured(),
        "linked_private": linked_private,
        "linked_group_count": len(linked_groups),
        "linked_groups": linked_groups,
        "candidate_groups": candidate_groups,
        "pending_email": pending_email,
        "active_group_bind": _serialize_group_bind(latest_bind),
    }


async def _openid_email_request(member, body: dict[str, Any]) -> dict[str, Any]:
    official_c2c = await _official_c2c_for_member(member)
    if official_c2c is None:
        raise HTTPException(400, "当前账号已直接使用数字 QQ 登录，无需邮箱认领旧 QQ")
    old_qq = str(body.get("old_qq") or "").strip()
    if not old_qq:
        raise HTTPException(422, "请输入需要认领的旧 QQ 号")
    try:
        await request_email(official_c2c, old_qq)
    except BindingError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {
        "ok": True,
        "message": f"验证码邮件已发送至 {old_qq}@qq.com，请在 10 分钟内填写 6 位数字验证码。",
    }


async def _openid_email_confirm(member, body: dict[str, Any]) -> dict[str, Any]:
    from src.plugins import management

    official_c2c = await _official_c2c_for_member(member)
    if official_c2c is None:
        raise HTTPException(400, "当前账号无需邮箱认领旧 QQ")
    code = str(body.get("code") or "").strip()
    if not code:
        raise HTTPException(422, "请填写邮件中的 6 位数字验证码")
    subject = await _resolve_subject(member)
    try:
        await confirm_email(official_c2c, code)
        claimed_qq = await legacy_user(official_c2c)
        if claimed_qq:
            for alias in await _member_official_aliases(member, subject):
                if alias.app == official_c2c.app and alias.group is not None:
                    try:
                        await link_verified_official(alias, qq=claimed_qq, source="qq-email")
                    except BindingError:
                        logger.debug("Skipping conflicting group alias during email claim sync")
            async with identity.get_session() as db, db.begin():
                await identity.verified_user(db, who=official_c2c, number=claimed_qq)
    except (BindingError, IdentityConflict) as exc:
        raise HTTPException(400, str(exc)) from exc

    await management.notify_permissions_invalidated(member.subject or subject)
    return {
        "ok": True,
        "legacy_qq": claimed_qq,
        "message": "旧 QQ 身份认领成功，已同步更新权限状态。",
    }


async def _openid_recover(member, body: dict[str, Any]) -> dict[str, Any]:
    official_c2c = await _official_c2c_for_member(member)
    if official_c2c is None:
        raise HTTPException(400, "当前账号无需申请旧 QQ 人工核验")
    old_qq = str(body.get("old_qq") or "").strip()
    if not old_qq:
        raise HTTPException(422, "请输入需要认领的旧 QQ 号")
    try:
        code = await recovery_request(official_c2c, old_qq)
    except BindingError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {
        "ok": True,
        "code": code,
        "message": f"已生成人工核验申请号：{code}，请将其提供给管理员核验。",
    }


async def _recall_group_message(app_id: str, group_openid: str, message_id: str | None) -> None:
    if not message_id:
        return
    bot = _online_qq_bots().get(app_id)
    if bot is None:
        return
    try:
        await bot.delete_group_message(group_openid=group_openid, message_id=message_id)
    except Exception as exc:
        logger.debug(f"Auto-recall group bind message failed: {type(exc).__name__}")


async def _expire_group_bind(token: str, delay: float) -> None:
    try:
        await asyncio.sleep(max(delay, 0.0))
        item = _group_binds.get(token)
        if item is None or item.status != "pending":
            return
        item.status = "expired"
        item.detail = "验证已超时失效，群内验证消息已自动撤回。"
        await _recall_group_message(item.app_id, item.group_openid, item.message_id)
    except asyncio.CancelledError:
        return


async def _openid_group_bind_start(member, body: dict[str, Any]) -> dict[str, Any]:
    _cleanup_runtime()
    subject = await _resolve_subject(member)
    official_c2c = await _official_c2c_for_member(member)
    resolved_qq = await _live_legacy_qq(member, official_c2c)

    binding_key = str(body.get("binding_key") or "").strip()
    group_openid_input = str(body.get("group_openid") or "").strip()
    app_id_input = str(body.get("app_id") or "").strip()

    if binding_key:
        try:
            target = OfficialIdentity.parse(binding_key)
        except BindingError as exc:
            raise HTTPException(422, str(exc)) from exc
        if target.group is None:
            raise HTTPException(422, "请提供在目标群聊内执行 /openid 得到的个人绑定标识")
        app_id, group_openid, member_openid = target.app, target.group, target.member
    elif group_openid_input:
        if official_c2c is None:
            raise HTTPException(
                400,
                "尚未关联官方 QQ 身份，请在目标群发送 /openid 后粘贴个人绑定标识发起按钮验证",
            )
        app_id = app_id_input or official_c2c.app
        group_openid = group_openid_input
        member_openid = official_c2c.member
    else:
        raise HTTPException(422, "请选择目标群聊或粘贴群内 /openid 个人绑定标识")

    bot = _online_qq_bots().get(app_id)
    if bot is None:
        raise HTTPException(503, "目标群对应的官方 QQ Bot 当前离线，请稍后再试")

    now = time.time()
    cooldown_key = (subject, app_id, group_openid)
    last_sent = _group_bind_cooldowns.get(cooldown_key)
    if last_sent is not None and now - last_sent < GROUP_BIND_COOLDOWN_SECONDS:
        wait_sec = max(1, int(GROUP_BIND_COOLDOWN_SECONDS - (now - last_sent)))
        raise HTTPException(429, f"发送过于频繁，请在 {wait_sec} 秒后再试")

    for existing in _group_binds.values():
        if (
            existing.subject == subject
            and existing.app_id == app_id
            and existing.group_openid == group_openid
            and existing.status == "pending"
            and existing.expires_at > now
        ):
            raise HTTPException(409, "该群已有一条待确认的验证消息，请先在群内点击或取消后再试")

    token = secrets.token_urlsafe(12)
    ttl = float(GROUP_BIND_TTL_SECONDS)
    ttl_display = max(1, int(round(ttl)))
    permission = Permission(type=0, specify_user_ids=[member_openid])
    confirm_btn = Button(
        id="grpbind-ok",
        render_data=RenderData(label="确认绑定本群身份", visited_label="已确认", style=1),
        action=Action(
            type=1,
            permission=permission,
            data=f"{_GROUP_BIND_PREFIX}ok:{token}",
            unsupport_tips="请升级 QQ 客户端后重试",
        ),
    )
    cancel_btn = Button(
        id="grpbind-no",
        render_data=RenderData(label="取消 / 非本人", visited_label="已取消", style=0),
        action=Action(
            type=1,
            permission=permission,
            data=f"{_GROUP_BIND_PREFIX}no:{token}",
            unsupport_tips="请升级 QQ 客户端后重试",
        ),
    )
    identity_desc = f"QQ {resolved_qq}" if resolved_qq else (member.label or "已登录用户")
    md_text = (
        f"**群聊身份绑定确认**\n\n"
        f"发起账号：`{member.label}`（{identity_desc}）\n"
        f"仅指定群成员可点击下方按钮，**{ttl_display} 秒**后自动失效并撤回。"
    )

    try:
        sent = await bot.post_group_messages(
            group_openid=group_openid,
            msg_type=2,
            markdown=MessageMarkdown(content=md_text),
            keyboard=MessageKeyboard(
                content=InlineKeyboard(rows=[InlineKeyboardRow(buttons=[confirm_btn, cancel_btn])])
            ),
        )
    except QQActionFailed as exc:
        if exc.code == 304057:
            raise HTTPException(400, "当前官方 Bot 未开通群内自定义按钮权限，请改用群内命令核验") from exc
        raise HTTPException(502, f"发送群聊验证按钮失败（错误码 {exc.code or exc.status_code}）") from exc
    except Exception as exc:
        logger.warning(f"Failed to send group bind button message: {type(exc).__name__}")
        raise HTTPException(502, "发送群聊验证按钮失败，请确认 Bot 仍在目标群中") from exc

    message_id = getattr(sent, "id", None)
    challenge = _GroupBindChallenge(
        token=token,
        subject=subject,
        label=member.label,
        legacy_qq=resolved_qq,
        existing_who=official_c2c,
        app_id=app_id,
        group_openid=group_openid,
        member_openid=member_openid,
        message_id=str(message_id) if message_id else None,
        status="pending",
        detail="验证按钮已发送至群聊，请在群内点击「确认绑定本群身份」。",
        created_at=now,
        expires_at=now + ttl,
    )
    challenge.timer_task = asyncio.create_task(
        _expire_group_bind(token, ttl),
        name=f"selfservice-grpbind-expire-{token[:8]}",
    )
    _group_binds[token] = challenge
    _group_bind_cooldowns[cooldown_key] = now
    return _serialize_group_bind(challenge) or {}


async def _openid_group_bind_status(member, query: dict[str, Any]) -> dict[str, Any]:
    _cleanup_runtime()
    subject = await _resolve_subject(member)
    token = str(query.get("token") or "").strip()
    if token:
        item = _group_binds.get(token)
        if item is None or item.subject != subject:
            raise HTTPException(404, "未找到对应的群聊绑定验证记录")
        return _serialize_group_bind(item) or {}
    latest = None
    for item in _group_binds.values():
        if item.subject == subject and (latest is None or item.created_at > latest.created_at):
            latest = item
    return _serialize_group_bind(latest) or {"status": "none", "detail": ""}


async def _openid_group_bind_cancel(member, body: dict[str, Any]) -> dict[str, Any]:
    subject = await _resolve_subject(member)
    token = str(body.get("token") or "").strip()
    item = _group_binds.get(token)
    if item is None or item.subject != subject:
        raise HTTPException(404, "未找到对应的群聊绑定验证记录")
    if item.status == "pending":
        if item.timer_task is not None and not item.timer_task.done():
            item.timer_task.cancel()
        item.status = "rejected"
        item.detail = "已主动取消群聊绑定，验证消息已撤回。"
        await _recall_group_message(item.app_id, item.group_openid, item.message_id)
    return _serialize_group_bind(item) or {}


@event_preprocessor
async def handle_group_bind_interaction(bot: QQBot, event: InteractionCreateEvent) -> None:
    resolved = getattr(getattr(event, "data", None), "resolved", None)
    raw = getattr(resolved, "button_data", None)
    if (
        event.type != 11
        or not isinstance(raw, str)
        or not raw.startswith(_GROUP_BIND_PREFIX)
    ):
        return

    payload = raw[len(_GROUP_BIND_PREFIX) :]
    action, sep, token = payload.partition(":")
    if not sep or action not in {"ok", "no"} or not token:
        return

    receipt = (str(bot.self_id), str(event.id))
    if receipt in _handled_interactions:
        return
    _handled_interactions[receipt] = time.time()

    item = _group_binds.get(token)
    now = time.time()
    actor_openid = event.get_user_id() if event.chat_type in (0, 1, 2) else ""
    valid_actor = (
        item is not None
        and item.status == "pending"
        and now < item.expires_at
        and event.chat_type == 1
        and str(event.application_id) == item.app_id
        and str(event.group_openid or "") == item.group_openid
        and str(actor_openid) == item.member_openid
    )

    try:
        await bot.put_interaction(interaction_id=event.id, code=0 if valid_actor else 1)
    except Exception as exc:
        logger.debug(f"Group bind put_interaction failed: {type(exc).__name__}")
        if not valid_actor:
            return

    if not valid_actor or item is None:
        return

    if item.timer_task is not None and not item.timer_task.done():
        item.timer_task.cancel()

    if action == "no":
        item.status = "rejected"
        item.detail = "已取消群聊身份绑定，验证消息已自动撤回。"
        await _recall_group_message(item.app_id, item.group_openid, item.message_id)
        return

    # Confirm binding in DB, merge UUID subject, notify permissions invalidation, and auto-recall.
    from src.plugins import management

    target = OfficialIdentity(item.app_id, item.member_openid, item.group_openid)
    try:
        resolved_qq = await link_verified_official(
            target,
            existing_who=item.existing_who,
            qq=item.legacy_qq,
            source="web-btn",
        )
        if store_ready():
            await native_group(target)
        await record_observed_member(
            item.app_id,
            item.group_openid,
            item.member_openid,
            present=True,
            force=True,
        )
        async with identity.get_session() as db, db.begin():
            await identity.verified_user(db, who=target, number=resolved_qq or item.legacy_qq)
        item.status = "confirmed"
        item.detail = "群聊身份绑定成功，验证消息已自动撤回。"
        await management.notify_permissions_invalidated(item.subject)
    except (BindingError, IdentityConflict) as exc:
        item.status = "error"
        item.detail = str(exc)
    except Exception:
        logger.exception("Group button bind persistence failed")
        item.status = "error"
        item.detail = "群聊绑定写入失败，请稍后重试。"
    finally:
        await _recall_group_message(item.app_id, item.group_openid, item.message_id)


async def dispatch(member, method: str, path: str, query: dict, body: dict | None):
    payload = body or {}
    if path == "lxns/overview" and method == "GET":
        return await _lxns_overview(member)
    if path == "lxns/bind-friend-code" and method == "POST":
        return await _lxns_bind_friend_code(member, payload)
    if path == "lxns/oauth/start" and method == "POST":
        return await _lxns_oauth_start(member)
    if path == "lxns/oauth/status" and method == "GET":
        ident, _ = await _resolve_lxns_identity(member)
        return _lxns_oauth_status_payload(ident, str(query.get("state") or "").strip() or None)
    if path == "lxns/oauth/complete" and method == "POST":
        return await _lxns_oauth_complete(member, payload)
    if path == "lxns/default" and method == "POST":
        return await _lxns_set_default(member, payload)
    if path == "lxns/unbind" and method == "POST":
        return await _lxns_unbind(member)

    if path == "priconne/overview" and method == "GET":
        return await _priconne_overview(member)
    if path == "priconne/bind" and method == "POST":
        return await _priconne_bind_start(member, payload)
    if path == "priconne/default" and method == "POST":
        return await _priconne_set_default(member, payload)
    if path == "priconne/captcha/submit" and method == "POST":
        return await _priconne_captcha_submit(member, payload)

    if path == "openid/status" and method == "GET":
        return await _openid_status(member)
    if path == "openid/email/request" and method == "POST":
        return await _openid_email_request(member, payload)
    if path == "openid/email/confirm" and method == "POST":
        return await _openid_email_confirm(member, payload)
    if path == "openid/recover" and method == "POST":
        return await _openid_recover(member, payload)
    if path == "openid/group-bind/start" and method == "POST":
        return await _openid_group_bind_start(member, payload)
    if path == "openid/group-bind/status" and method == "GET":
        return await _openid_group_bind_status(member, query)
    if path == "openid/group-bind/cancel" and method == "POST":
        return await _openid_group_bind_cancel(member, payload)

    raise HTTPException(404, "接口不存在")


async def close() -> None:
    tasks: list[asyncio.Task] = []
    for session in _oauth_sessions.values():
        if session.task is not None and not session.task.done():
            session.task.cancel()
            tasks.append(session.task)
    for job in _priconne_jobs.values():
        if job.task is not None and not job.task.done():
            job.task.cancel()
            tasks.append(job.task)
    recalls = []
    for item in _group_binds.values():
        if item.timer_task is not None and not item.timer_task.done():
            item.timer_task.cancel()
            tasks.append(item.timer_task)
        if item.status == "pending" and item.message_id:
            item.status = "expired"
            recalls.append(_recall_group_message(item.app_id, item.group_openid, item.message_id))
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    if recalls:
        await asyncio.gather(*recalls, return_exceptions=True)
    _clear_oauth_waiters()
    _oauth_sessions.clear()
    _priconne_jobs.clear()
    _group_binds.clear()
    _group_bind_cooldowns.clear()
    _handled_interactions.clear()


def register() -> None:
    from . import portal

    if "selfservice" not in portal.modules:
        portal.register(Module("selfservice", "个人工具", "management", dispatch, authorize))
