"""Private module RPC. This router is never mounted on the bot's HTTP server."""
import json
import re
from contextvars import ContextVar
from dataclasses import dataclass
from time import perf_counter
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from nonebot import logger
from sqlalchemy.exc import SQLAlchemyError

from .session import Identity

PATH = re.compile(r"(?:me|modules|logout|[a-z][a-z0-9_-]*/[A-Za-z0-9_/-]+)")
request_scope = ContextVar("management_request", default=None)


@dataclass
class Module:
    id: str
    title: str
    plugin: str
    dispatch: object
    authorize: object
    groups_provider: object = None


async def member_capabilities(member) -> list[str]:
    from src.plugins.permission_admin import store
    from src.plugins.permission_admin.core import get_permission_manager
    from src.plugins.platform_adapter import identity

    capabilities: set[str] = set()
    business_id = member.business_id
    if business_id is not None and str(business_id).isdecimal():
        capabilities.update(
            get_permission_manager().list_user_capabilities(int(str(business_id)))
        )
    if member.subject is not None:
        try:
            async with identity.get_session() as db, db.begin():
                owner = await member.current_subject(db)
                openid = (
                    str(member.platform_id)
                    if getattr(member, "adapter", None) == "qq" and getattr(member, "platform_id", None)
                    else None
                )
                app_id = (
                    str(member.bot_id)
                    if getattr(member, "adapter", None) == "qq" and getattr(member, "bot_id", None)
                    else None
                )
                subjects = set(
                    await identity.same_user_subjects(
                        db, owner, app_id=app_id, openid=openid
                    )
                )
                subjects.add(member.subject)
                stored = await store.list_capabilities(db)
        except (SQLAlchemyError, RuntimeError, ValueError):
            stored = {}
        else:
            for capability, owners in stored.items():
                if subjects & set(owners):
                    capabilities.add(capability)
    return sorted(capabilities)


async def member_has_capability(member, *capabilities: str) -> bool:
    available = set(await member_capabilities(member))
    return any(capability.strip().lower() in available for capability in capabilities)


async def context_allowed(plugin, member, group_id=None):
    from src.platform_identity import ProviderAlias, active
    from src.plugins.platform_adapter import identity
    from src.plugins.permission_admin.core import get_permission_manager
    from src.plugins.permission_admin.store import is_allowed
    from sqlalchemy import select

    group_id = member.group_id if group_id is None else group_id
    manager = get_permission_manager()
    if member.subject is None:
        uid = member.business_id
        return uid is not None and manager.is_context_allowed(plugin, int(uid) if uid.isdecimal() else uid, group_id)
    async with identity.get_session() as db, db.begin():
        user = await member.current_subject(db)
        room = None
        if group_id is not None:
            room = (await identity.verified_group(db, number=str(group_id)) if isinstance(group_id, int)
                    else await active(db, group_id, "group"))
        if not await is_allowed(db, plugin, user=user, group=room):
            return False
        numbers = dict((await db.execute(select(ProviderAlias.kind, ProviderAlias.external).where(
            ProviderAlias.subject.in_([v for v in (user, room) if v]), ProviderAlias.provider == "onebot",
            ProviderAlias.scope == ""))).all())
    return manager.is_context_allowed(plugin, int(numbers["user"]) if "user" in numbers else user,
                                      int(numbers["group"]) if "group" in numbers else room)


class Portal:
    def __init__(self, sessions):
        self.sessions, self.modules = sessions, {}
        self.router = APIRouter(prefix="/manage/api")
        self.router.add_api_route("/{path:path}", self.handle, methods=["GET", "POST"])

    def register(self, module):
        if module.id in self.modules:
            raise ValueError(f"Duplicate management module: {module.id}")
        self.modules[module.id] = module

    async def resolve_member_permissions(self, member) -> dict:
        scope = {"id": uuid4().hex, "active": True, "groups": {}, "auth_calls": 0, "auth_seconds": 0}
        token = request_scope.set(scope)
        try:
            if not await context_allowed("management", member):
                return {
                    "is_superuser": False,
                    "blocked": True,
                    "capabilities": [],
                    "modules": [],
                    "clanbattle_groups": [],
                }
            is_superuser = self.sessions.admin(member)
            capabilities = await member_capabilities(member)
            modules = []
            for module in self.modules.values():
                if await context_allowed(module.plugin, member) and await module.authorize(member):
                    modules.append(module.id)
            clanbattle_groups = []
            clanbattle_module = self.modules.get("clanbattle")
            if (
                "clanbattle" in modules
                and clanbattle_module is not None
                and clanbattle_module.groups_provider is not None
            ):
                clanbattle_groups = await clanbattle_module.groups_provider(member)
            return {
                "is_superuser": is_superuser,
                "blocked": False,
                "capabilities": capabilities,
                "modules": modules,
                "clanbattle_groups": clanbattle_groups,
            }
        finally:
            scope["active"] = False
            scope["groups"].clear()
            request_scope.reset(token)

    async def dispatch_actor(
        self,
        module_id: str,
        method: str,
        subpath: str,
        query: dict,
        body: dict | None,
        actor: dict,
    ) -> tuple[int, Any]:
        member = Identity.from_actor(actor)
        scope = {"id": uuid4().hex, "active": True, "groups": {}, "auth_calls": 0, "auth_seconds": 0}
        token = request_scope.set(scope)
        try:
            try:
                if method not in {"GET", "POST"}:
                    raise HTTPException(405, "操作方式不正确")
                if not PATH.fullmatch(f"{module_id}/{subpath}"):
                    raise HTTPException(404, "接口不存在")
                if not await context_allowed("management", member):
                    raise HTTPException(403, "后台访问已被禁用")
                module = self.modules.get(module_id)
                if module is None:
                    raise HTTPException(404, "模块不存在")
                if not await context_allowed(module.plugin, member) or not await module.authorize(member):
                    raise HTTPException(403, "没有该模块的访问权限")
                result = await module.dispatch(member, method, subpath, query, body)
                encoded = json.dumps(result, ensure_ascii=False).encode("utf-8")
                if len(encoded) > 480000:
                    raise HTTPException(413, "结果过多，请缩小查询范围")
                return 200, result
            except HTTPException as exc:
                return exc.status_code, {"detail": exc.detail}
            except (ValueError, TypeError, KeyError):
                return 422, {"detail": "请求参数不正确"}
            except Exception:
                logger.exception("Management dispatch failed")
                return 503, {"detail": "服务暂时不可用，请稍后重试"}
        finally:
            scope["active"] = False
            scope["groups"].clear()
            request_scope.reset(token)
            for cleanup in list(member.cleanup):
                cleanup()

    async def handle(self, request: Request, path: str):
        started = perf_counter()
        scope = {"id": uuid4().hex, "active": True, "groups": {}, "auth_calls": 0, "auth_seconds": 0}
        token = request_scope.set(scope)
        try:
            if not PATH.fullmatch(path):
                raise HTTPException(404, "接口不存在")
            scheme, _, key = request.headers.get("authorization", "").partition(" ")
            member = self.sessions.member(key if scheme == "Bearer" else None)
            if not await context_allowed("management", member):
                raise HTTPException(403, "后台访问已被禁用")
            body = None
            if request.method == "POST":
                chunks, size = [], 0
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > 65536:
                        raise HTTPException(413, "提交内容过长")
                    chunks.append(chunk)
                try:
                    body = json.loads(b"".join(chunks))
                except (ValueError, UnicodeError):
                    raise HTTPException(422, "提交格式不正确")
                if not isinstance(body, dict):
                    raise HTTPException(422, "提交格式不正确")
            if path in {"me", "modules"}:
                if request.method != "GET":
                    raise HTTPException(405, "操作方式不正确")
                modules = []
                for module in self.modules.values():
                    if await context_allowed(module.plugin, member) and await module.authorize(member):
                        modules.append({"id": module.id, "title": module.title})
                result = {"label": member.label, "admin": self.sessions.admin(member), "group_id": member.group_id,
                          "expires_in": max(0, int(member.expires - self.sessions.clock())), "modules": modules}
            elif path == "logout":
                if request.method != "POST" or body:
                    raise HTTPException(422, "退出格式不正确")
                self.sessions.revoke(member.key)
                result = {"ok": True}
            else:
                module_id, subpath = path.split("/", 1)
                module = self.modules.get(module_id)
                if not module:
                    raise HTTPException(404, "模块不存在")
                if not await context_allowed(module.plugin, member) or not await module.authorize(member):
                    raise HTTPException(403, "没有该模块的访问权限")
                result = await module.dispatch(member, request.method, subpath, request.query_params, body)
            serializing = perf_counter()
            response = JSONResponse(result)
            scope["serialize_seconds"] = perf_counter() - serializing
            if len(response.body) > 480000:
                raise HTTPException(413, "结果过多，请缩小查询范围")
        except HTTPException as exc:
            response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)
        except (ValueError, TypeError, KeyError):
            response = JSONResponse({"detail": "请求参数不正确"}, status_code=422)
        except Exception:
            logger.exception("Management request failed")
            response = JSONResponse({"detail": "服务暂时不可用，请稍后重试"}, status_code=503)
        finally:
            scope["active"] = False
            scope["groups"].clear()
            request_scope.reset(token)
            logger.debug("Management request id={} path={} seconds={:.4f} auth_calls={} auth_seconds={:.4f} serialize_seconds={:.4f}",
                         scope["id"], path if PATH.fullmatch(path) else "invalid", perf_counter()-started,
                         scope["auth_calls"], scope["auth_seconds"], scope.get("serialize_seconds", 0))
        response.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
        return response
