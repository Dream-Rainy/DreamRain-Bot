"""Tournament management RPC mounted through the shared management portal."""

from __future__ import annotations

from dataclasses import asdict, is_dataclass, replace
from datetime import datetime
from enum import Enum
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from src.plugins.management import portal
from src.plugins.management.portal import Module, member_has_capability
from src.plugins.tournament.commands.handlers import get_runtime
from src.plugins.tournament.domain import (
    InvalidStateError,
    ParticipantError,
    PermissionDeniedError,
    QuotaExceededError,
    RecordLockedError,
    RuleSpec,
    RuleValidationError,
    RuleVersionConflictError,
    ScoreValidationError,
    TournamentError,
    compute_task_score,
)
from src.plugins.tournament.providers.registry import list_score_providers
from src.plugins.tournament.service import (
    ActorContext,
    ROLE_PRESETS,
    TournamentPerm,
)
from src.plugins.tournament.storage.models import (
    TournamentEvent,
    TournamentMember,
    TournamentScoreRecord,
)
from src.plugins.tournament.storage.repository import TournamentRepository

_UNSET = object()


def _wire(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if hasattr(value, "model_dump") and callable(value.model_dump):
        return value.model_dump(mode="json")
    if is_dataclass(value):
        return _wire(asdict(value))
    if isinstance(value, dict):
        return {str(key): _wire(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_wire(item) for item in value]
    return value


async def _actor(member) -> ActorContext:
    adapter = str(getattr(member, "adapter", "") or "")
    user_id = getattr(member, "business_id", None) or member.platform_id
    subjects: tuple[str, ...] = ()
    aliases: tuple[str, ...] = (str(member.platform_id),)
    if getattr(member, "subject", None):
        try:
            from src.plugins.platform_adapter import identity

            async with identity.get_session() as db, db.begin():
                current = await member.current_subject(db)
                subjects = await identity.same_user_subjects(
                    db,
                    current,
                    app_id=str(member.bot_id) if getattr(member, "bot_id", None) else None,
                    openid=str(member.platform_id) if adapter == "qq" else None,
                )
                aliases = tuple(
                    dict.fromkeys((str(member.platform_id), *await identity.user_aliases(db, subjects)))
                )
        except (SQLAlchemyError, RuntimeError, ValueError):
            pass
    return ActorContext(
        user_id=str(user_id),
        platform="qq" if adapter in {"onebot", "qq"} else adapter,
        is_superuser=portal.sessions.admin(member),
        group_id=str(member.group_id) if member.group_id is not None else None,
        subjects=subjects,
        aliases=aliases,
    )


def _providers() -> list[dict[str, Any]]:
    return [
        {
            "provider_id": provider.provider_id,
            "display_name": provider.display_name,
            "supported_game_codes": sorted(provider.supported_game_codes),
        }
        for provider in list_score_providers()
    ]


def _role_presets() -> dict[str, list[str]]:
    return {
        name: sorted(permission.value for permission in permissions)
        for name, permissions in ROLE_PRESETS.items()
    }


def _event_payload(
    event: TournamentEvent, permissions: frozenset[TournamentPerm]
) -> dict[str, Any]:
    return {
        "id": event.id,
        "slug": event.slug,
        "name": event.name,
        "description": event.description,
        "status": event.status,
        "visibility_mode": event.visibility_mode,
        "allowed_group_ids": list(event.allowed_group_ids or []),
        "timezone": event.timezone,
        "rule_version": event.rule_version,
        "created_by": event.created_by,
        "created_at": _wire(event.created_at),
        "updated_at": _wire(event.updated_at),
        "permissions": sorted(permission.value for permission in permissions),
    }


def _member_payload(member: TournamentMember) -> dict[str, Any]:
    return {
        "id": member.id,
        "tournament_id": member.tournament_id,
        "user_id": member.user_id,
        "role_preset": member.role_preset,
        "permissions": list(member.permissions or []),
        "granted_by": member.granted_by,
        "created_at": _wire(member.created_at),
        "updated_at": _wire(member.updated_at),
    }


def _participant_payload(participant) -> dict[str, Any]:
    return {
        "id": participant.id,
        "display_name": participant.display_name,
        "platform": participant.platform,
        "user_id": participant.user_id,
        "external_code": participant.external_code,
        "team_id": participant.team_id,
        "default_track_id": participant.default_track_id,
        "status": participant.status,
    }


def _team_payload(team) -> dict[str, Any]:
    return {
        "id": team.id,
        "code": team.code,
        "name": team.name,
        "captain_user_id": team.captain_user_id,
    }


def _record_payload(record: TournamentScoreRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "stage_id": record.stage_id,
        "participant_id": record.participant_id,
        "game_id": record.game_id,
        "task_id": record.task_id,
        "raw_payload": dict(record.raw_payload or {}),
        "computed_components": dict(record.computed_components or {}),
        "total_points": record.total_points,
        "tie_metrics": dict(record.tie_metrics or {}),
        "revision": record.revision,
        "source": record.source,
        "status": record.status,
        "locked_by_override": record.locked_by_override,
        "achieved_at": _wire(record.achieved_at),
        "updated_by": record.updated_by,
        "updated_at": _wire(record.updated_at),
    }


async def _member_permissions(
    runtime, actor: ActorContext, tournament_id: int
) -> frozenset[TournamentPerm]:
    async with runtime.session_factory() as session:
        return await runtime.permission_service.get_member_permissions(
            session, actor, tournament_id
        )


async def _require_any(
    runtime,
    actor: ActorContext,
    tournament_id: int,
    allowed: set[TournamentPerm],
) -> frozenset[TournamentPerm]:
    permissions = await _member_permissions(runtime, actor, tournament_id)
    if not permissions.intersection(allowed):
        raise HTTPException(403, "没有该赛事的操作权限")
    return permissions


async def _require(
    runtime,
    actor: ActorContext,
    tournament_id: int,
    permission: TournamentPerm,
) -> frozenset[TournamentPerm]:
    permissions = await _member_permissions(runtime, actor, tournament_id)
    if permission not in permissions:
        raise HTTPException(403, "没有该赛事的操作权限")
    return permissions


async def _resolve_member_group_ids(
    member, candidate_group_ids: set[str]
) -> tuple[str, ...]:
    if member is None or not candidate_group_ids:
        return ()
    from src.plugins.management.portal import _is_member_in_group

    candidates = sorted({str(gid).strip() for gid in candidate_group_ids if str(gid).strip()})
    if not candidates:
        return ()

    alias_by_subject: dict[str, list[tuple[str, str, str]]] = {}
    subjects_by_token: dict[str, set[str]] = {}
    try:
        from src.platform_identity import ProviderAlias
        from src.plugins.platform_adapter import identity

        async with identity.get_session() as db:
            matched_subjects = (
                await db.scalars(
                    select(ProviderAlias.subject).where(
                        ProviderAlias.kind == "group",
                        (ProviderAlias.subject.in_(candidates))
                        | (ProviderAlias.external.in_(candidates)),
                    )
                )
            ).all()
            unique_subjects = sorted(set(matched_subjects))
            if unique_subjects:
                rows = (
                    await db.execute(
                        select(
                            ProviderAlias.subject,
                            ProviderAlias.provider,
                            ProviderAlias.scope,
                            ProviderAlias.external,
                        ).where(
                            ProviderAlias.kind == "group",
                            ProviderAlias.subject.in_(unique_subjects),
                        )
                    )
                ).all()
                for subject, provider, scope_json, external in rows:
                    alias_by_subject.setdefault(subject, []).append(
                        (provider, scope_json, str(external))
                    )
                    subjects_by_token.setdefault(subject, set()).add(subject)
                    subjects_by_token.setdefault(str(external), set()).add(subject)
    except (SQLAlchemyError, RuntimeError, ValueError):
        pass

    qq_app_ids: list[str] = []
    if getattr(member, "adapter", None) == "qq" and getattr(member, "bot_id", None):
        qq_app_ids.append(str(member.bot_id))
    else:
        try:
            import nonebot
            from nonebot.adapters.qq import Bot as QQBot

            qq_app_ids = sorted(
                {
                    str(bot.self_id)
                    for bot in nonebot.get_bots().values()
                    if isinstance(bot, QQBot)
                }
            )
        except Exception:
            qq_app_ids = []

    from src.plugins.platform_adapter import identity as platform_identity

    matched: list[str] = []
    for raw_gid in candidates:
        onebot_gid: int | None = int(raw_gid) if raw_gid.isascii() and raw_gid.isdecimal() else None
        qq_rooms_set: set[tuple[str, str]] = set()
        for subject in subjects_by_token.get(raw_gid, ()):
            for provider, scope_json, external in alias_by_subject.get(subject, ()):
                if provider == "onebot" and external.isascii() and external.isdecimal():
                    if onebot_gid is None:
                        onebot_gid = int(external)
                elif provider == "qq":
                    parsed_app = platform_identity._scope_app(scope_json)
                    if parsed_app:
                        qq_rooms_set.add((parsed_app, external))
        if onebot_gid is None and not qq_rooms_set and qq_app_ids:
            for app_id in qq_app_ids:
                qq_rooms_set.add((app_id, raw_gid))
        if await _is_member_in_group(
            member,
            onebot_gid=onebot_gid,
            qq_rooms=sorted(qq_rooms_set),
        ):
            matched.append(raw_gid)
    return tuple(matched)


async def _detail_payload(
    runtime,
    actor: ActorContext,
    event: TournamentEvent,
    *,
    allow_read_only: bool = False,
):
    permissions = await _member_permissions(runtime, actor, event.id)
    if not permissions and not allow_read_only:
        raise HTTPException(403, "没有该赛事的访问权限")
    return {
        **_event_payload(event, permissions),
        "rule_spec": dict(event.rule_spec or {}),
        "role_presets": _role_presets(),
        "providers": _providers(),
    }


def _query(query, allowed: set[str]) -> None:
    extra = set(query) - allowed
    if extra:
        raise HTTPException(422, "查询参数不正确")


def _query_int(query, key: str, *, required: bool = False) -> int | None:
    raw = query.get(key)
    if raw is None or raw == "":
        if required:
            raise HTTPException(422, f"缺少参数: {key}")
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, f"参数格式不正确: {key}") from exc
    if value < 0:
        raise HTTPException(422, f"参数格式不正确: {key}")
    return value


def _paging(query) -> tuple[int, int]:
    offset = _query_int(query, "offset") or 0
    limit = _query_int(query, "limit") or 50
    if offset > 10000 or not 1 <= limit <= 50:
        raise HTTPException(422, "分页范围不正确")
    return offset, limit


def _body(body: Any, required: set[str], optional: set[str] = frozenset()) -> dict:
    if not isinstance(body, dict):
        raise HTTPException(422, "提交格式不正确")
    extra = set(body) - required - optional
    missing = required - set(body)
    if extra or missing:
        raise HTTPException(422, "提交格式不正确")
    return body


def _text(body: dict, key: str, *, limit: int = 512) -> str:
    value = body.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise HTTPException(422, f"字段格式不正确: {key}")
    return value


def _optional_text(body: dict, key: str, *, limit: int = 512) -> str | None:
    if key not in body or body[key] is None:
        return None
    value = body[key]
    if not isinstance(value, str) or len(value) > limit:
        raise HTTPException(422, f"字段格式不正确: {key}")
    return value


def _int(body: dict, key: str, *, required: bool = True) -> int | None:
    if key not in body or body[key] is None:
        if required:
            raise HTTPException(422, f"缺少字段: {key}")
        return None
    value = body[key]
    if type(value) is not int or value < 0:
        raise HTTPException(422, f"字段格式不正确: {key}")
    return value


async def _load_event(runtime, tournament_id: int) -> TournamentEvent:
    async with runtime.session_factory() as session:
        event = await TournamentRepository(session).get_event(tournament_id)
    if event is None:
        raise HTTPException(400, "赛事不存在")
    return event


async def _has_any_member_permission(runtime, actor: ActorContext) -> bool:
    async with runtime.session_factory() as session:
        repo = TournamentRepository(session)
        for event in await repo.list_events():
            permissions = await runtime.permission_service.get_member_permissions(
                session, actor, event.id
            )
            if permissions:
                return True
    return False


async def _list(
    actor: ActorContext,
    query,
    body,
    *,
    can_view: bool = False,
    member=None,
) -> dict[str, Any]:
    _query(query, set())
    runtime = get_runtime()
    if not await runtime.permission_service.is_context_allowed(actor):
        return {
            "can_create": False,
            "providers": _providers(),
            "items": [],
            "groups": [],
        }
    can_create = await runtime.permission_service.can_create_tournament(actor)
    items: list[dict[str, Any]] = []
    async with runtime.session_factory() as session:
        repo = TournamentRepository(session)
        events = await repo.list_events()
        perms_by_event: dict[int, frozenset[TournamentPerm]] = {}
        candidate_groups: set[str] = set()
        for event in events:
            permissions = await runtime.permission_service.get_member_permissions(
                session, actor, event.id
            )
            perms_by_event[event.id] = permissions
            if (
                can_view
                and not actor.is_superuser
                and not permissions
                and event.status != "draft"
                and event.visibility_mode == "groups"
                and event.allowed_group_ids
            ):
                candidate_groups.update(str(g) for g in event.allowed_group_ids if g)

        check_actor = actor
        if candidate_groups and member is not None:
            matched_groups = await _resolve_member_group_ids(member, candidate_groups)
            if matched_groups:
                check_actor = replace(actor, member_group_ids=matched_groups)

        for event in events:
            permissions = perms_by_event[event.id]
            if (
                not actor.is_superuser
                and not permissions
                and not (
                    can_view
                    and runtime.permission_service.can_view_tournament(
                        event, check_actor, permissions
                    )
                )
            ):
                continue
            items.append(_event_payload(event, permissions))
    groups: list[dict[str, Any]] = []
    if (
        actor.is_superuser
        or can_create
        or any("manage_event" in (item.get("permissions") or ()) for item in items)
    ):
        try:
            from src.plugins.management.permissions_adapter import _list_bot_groups

            groups = await _list_bot_groups()
        except Exception:
            groups = []
    return {
        "can_create": can_create,
        "providers": _providers(),
        "items": items,
        "groups": groups,
    }


async def _detail(
    actor: ActorContext,
    query,
    body,
    *,
    can_view: bool = False,
    member=None,
) -> dict[str, Any]:
    _query(query, {"id"})
    runtime = get_runtime()
    if not await runtime.permission_service.is_context_allowed(actor):
        raise HTTPException(403, "没有该赛事的访问权限")
    tournament_id = _query_int(query, "id", required=True)
    permissions = await _member_permissions(runtime, actor, tournament_id)
    check_actor = actor
    if not permissions and not actor.is_superuser:
        if not can_view:
            raise HTTPException(403, "没有该赛事的访问权限")
        event_preview = await _load_event(runtime, tournament_id)
        if (
            event_preview.status != "draft"
            and event_preview.visibility_mode == "groups"
            and event_preview.allowed_group_ids
            and member is not None
        ):
            matched_groups = await _resolve_member_group_ids(
                member, {str(g) for g in event_preview.allowed_group_ids if g}
            )
            if matched_groups:
                check_actor = replace(actor, member_group_ids=matched_groups)
    event = await runtime.tournaments.get_tournament(
        check_actor, tournament_id=tournament_id
    )
    return await _detail_payload(
        runtime,
        check_actor,
        event,
        allow_read_only=can_view,
    )


async def _rules_schema(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(query, set())
    return RuleSpec.model_json_schema()


async def _create(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(query, set())
    _body(
        body,
        {"slug", "name", "rule_spec"},
        {"description", "visibility_mode", "allowed_group_ids", "timezone"},
    )
    runtime = get_runtime()
    allowed_group_ids = body.get("allowed_group_ids")
    if allowed_group_ids is not None and not isinstance(allowed_group_ids, list):
        raise HTTPException(422, "字段格式不正确: allowed_group_ids")
    if not isinstance(body["rule_spec"], dict):
        raise HTTPException(422, "字段格式不正确: rule_spec")
    event = await runtime.tournaments.create_tournament(
        actor,
        slug=_text(body, "slug", limit=64),
        name=_text(body, "name", limit=128),
        description=_optional_text(body, "description", limit=4000) or "",
        visibility_mode=body.get("visibility_mode", "public"),
        allowed_group_ids=[str(item) for item in allowed_group_ids]
        if allowed_group_ids is not None
        else None,
        timezone=_optional_text(body, "timezone", limit=64) or "Asia/Shanghai",
        rule_spec=body["rule_spec"],
    )
    return await _detail_payload(runtime, actor, event)


async def _update_meta(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(query, set())
    _body(
        body,
        {"id", "expected_version"},
        {
            "name",
            "description",
            "status",
            "visibility_mode",
            "allowed_group_ids",
            "timezone",
        },
    )
    allowed_group_ids = body.get("allowed_group_ids", _UNSET)
    if allowed_group_ids is not _UNSET and not isinstance(allowed_group_ids, list):
        raise HTTPException(422, "字段格式不正确: allowed_group_ids")
    runtime = get_runtime()
    event = await runtime.tournaments.update_meta(
        actor,
        _int(body, "id"),
        expected_version=_int(body, "expected_version"),
        name=_text(body, "name", limit=128) if "name" in body else None,
        description=_optional_text(body, "description", limit=4000),
        status=_optional_text(body, "status", limit=24),
        visibility_mode=_optional_text(body, "visibility_mode", limit=16),
        allowed_group_ids=[str(item) for item in allowed_group_ids]
        if allowed_group_ids is not _UNSET
        else None,
        timezone=_optional_text(body, "timezone", limit=64),
    )
    return await _detail_payload(runtime, actor, event)


async def _update_rule(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(query, set())
    _body(body, {"id", "expected_version", "rule_spec"})
    if not isinstance(body["rule_spec"], dict):
        raise HTTPException(422, "字段格式不正确: rule_spec")
    runtime = get_runtime()
    event = await runtime.tournaments.update_rule(
        actor,
        _int(body, "id"),
        expected_version=_int(body, "expected_version"),
        rule_spec=body["rule_spec"],
    )
    return await _detail_payload(runtime, actor, event)


async def _test_rule(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(query, set())
    _body(
        body,
        {"rule_spec", "stage_id", "track_id", "game_id", "task_id", "raw_payload"},
        {"id"},
    )
    runtime = get_runtime()
    tournament_id = _int(body, "id", required=False)
    if tournament_id is not None:
        await _require(runtime, actor, tournament_id, TournamentPerm.MANAGE_EVENT)
        await _load_event(runtime, tournament_id)
    elif not await runtime.permission_service.can_create_tournament(
        actor
    ) and not await _has_any_member_permission(runtime, actor):
        raise HTTPException(403, "没有规则试算权限")
    if not isinstance(body["rule_spec"], dict):
        raise HTTPException(422, "字段格式不正确: rule_spec")
    if not isinstance(body["raw_payload"], dict):
        raise HTTPException(422, "字段格式不正确: raw_payload")
    try:
        rule = RuleSpec.model_validate(body["rule_spec"])
        stage = rule.get_stage(_text(body, "stage_id", limit=64))
        track = rule.get_track(_text(body, "track_id", limit=64))
        game = rule.get_game(_text(body, "game_id", limit=64))
        if stage.track_pools.get(track.track_id, {}).get(game.game_id) is None:
            raise KeyError(f"赛道 {track.track_id} 在本阶段没有游戏 {game.game_id}")
        task = rule.get_task(
            stage.stage_id,
            track.track_id,
            game.game_id,
            _text(body, "task_id", limit=64),
        )
    except ValidationError as exc:
        raise HTTPException(422, f"规则校验失败: {exc}") from exc
    except KeyError as exc:
        raise HTTPException(422, str(exc)) from exc
    computed = compute_task_score(body["raw_payload"], game, task)
    return {
        "valid": True,
        "components": computed.components,
        "total_points": computed.total_points,
        "tie_metrics": computed.tie_metrics,
    }


async def _recalculate(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(query, set())
    _body(body, {"id", "stage_id"})
    runtime = get_runtime()
    result = await runtime.tournaments.recalculate_stage(
        actor, _int(body, "id"), _text(body, "stage_id", limit=64)
    )
    return _wire(result)


async def _members(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(query, {"id"})
    runtime = get_runtime()
    if not await runtime.permission_service.is_context_allowed(actor):
        raise HTTPException(403, "没有该赛事的访问权限")
    tournament_id = _query_int(query, "id", required=True)
    await _require(runtime, actor, tournament_id, TournamentPerm.MANAGE_EVENT)
    async with runtime.session_factory() as session:
        members = await TournamentRepository(session).list_members(tournament_id)
    return {
        "items": [_member_payload(member) for member in members],
        "role_presets": _role_presets(),
    }


async def _member_upsert(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(query, set())
    _body(body, {"id", "user_id", "role_preset"}, {"permissions", "note"})
    permissions = body.get("permissions")
    if permissions is not None and (
        not isinstance(permissions, list)
        or any(not isinstance(item, str) for item in permissions)
    ):
        raise HTTPException(422, "字段格式不正确: permissions")
    runtime = get_runtime()
    member = await runtime.tournaments.upsert_member(
        actor,
        _int(body, "id"),
        target_user_id=_text(body, "user_id", limit=64),
        role_preset=_text(body, "role_preset", limit=24),
        permissions=permissions,
    )
    return _member_payload(member)


async def _member_remove(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(query, set())
    _body(body, {"id", "user_id"})
    runtime = get_runtime()
    await runtime.tournaments.remove_member(
        actor,
        _int(body, "id"),
        target_user_id=_text(body, "user_id", limit=64),
    )
    return {"ok": True}


async def _participants(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(query, {"id", "stage", "offset", "limit"})
    runtime = get_runtime()
    tournament_id = _query_int(query, "id", required=True)
    permissions = await _require_any(
        runtime,
        actor,
        tournament_id,
        {
            TournamentPerm.MANAGE_PARTICIPANTS,
            TournamentPerm.SUBMIT_SCORE,
            TournamentPerm.OVERRIDE_SCORE,
            TournamentPerm.MANAGE_EVENT,
        },
    )
    stage_id = query.get("stage")
    if not stage_id:
        raise HTTPException(422, "缺少参数: stage")
    offset, limit = _paging(query)
    event = await _load_event(runtime, tournament_id)
    try:
        stage = RuleSpec.model_validate(event.rule_spec).get_stage(stage_id)
    except (ValidationError, KeyError) as exc:
        raise HTTPException(422, f"阶段不存在: {stage_id}") from exc

    async with runtime.session_factory() as session:
        repo = TournamentRepository(session)
        participants = await repo.list_participants(tournament_id)
        entries = {
            entry.participant_id: entry
            for entry in await repo.list_stage_entries(
                tournament_id, stage_id=stage_id
            )
        }
        teams = await repo.list_teams(tournament_id)
        rows = []
        for participant in participants:
            entry = entries.get(participant.id)
            used_updates = await repo.count_quota_logs(
                tournament_id, stage_id, participant.id
            )
            policy = stage.submission_policy
            remaining_updates = (
                max(0, policy.max_count - used_updates)
                if policy.quota_mode != "unlimited"
                and policy.quota_scope == "participant_total"
                and policy.max_count is not None
                else None
            )
            rows.append(
                {
                    **_participant_payload(participant),
                    "stage_entry": (
                        {
                            "track_id": entry.track_id,
                            "selected_games": list(entry.selected_games or []),
                            "selection_locked": entry.selection_locked,
                        }
                        if entry is not None
                        else None
                    ),
                    "used_updates": used_updates,
                    "remaining_updates": remaining_updates,
                }
            )
    total = len(rows)
    return {
        "total": total,
        "offset": offset,
        "limit": limit,
        "has_more": total > offset + limit,
        "items": rows[offset : offset + limit],
        "teams": [_team_payload(team) for team in teams],
        "permissions": sorted(permission.value for permission in permissions),
    }


async def _participant_upsert(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(query, set())
    _body(
        body,
        {"id"},
        {
            "participant_id",
            "display_name",
            "user_id",
            "platform",
            "external_code",
            "track_id",
            "team_id",
            "status",
        },
    )
    runtime = get_runtime()
    tournament_id = _int(body, "id")
    participant_id = _int(body, "participant_id", required=False)
    if participant_id is not None:
        update: dict[str, Any] = {}
        for key in ("display_name", "track_id", "status"):
            if key in body:
                update[key] = _optional_text(body, key, limit=128)
        if "team_id" in body:
            update["team_id"] = (
                None
                if body["team_id"] is None
                else _int(body, "team_id", required=False)
            )
        if "external_code" in body:
            update["external_code"] = _optional_text(
                body, "external_code", limit=64
            )
        participant = await runtime.participants.update_participant(
            actor, tournament_id, participant_id, **update
        )
        if "user_id" in body:
            participant = await runtime.participants.bind_participant_identity(
                actor,
                tournament_id,
                participant_id,
                user_id=_optional_text(body, "user_id", limit=64),
                platform=_optional_text(body, "platform", limit=32)
                or participant.platform,
            )
    else:
        participant = await runtime.participants.register_participant(
            actor,
            tournament_id,
            display_name=_text(body, "display_name", limit=128),
            user_id=_optional_text(body, "user_id", limit=64),
            platform=_optional_text(body, "platform", limit=32) or "qq",
            external_code=_optional_text(body, "external_code", limit=64),
            track_id=_optional_text(body, "track_id", limit=64),
            team_id=_int(body, "team_id", required=False),
        )
    return _participant_payload(participant)


async def _participant_bind(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(query, set())
    _body(body, {"id", "participant_id", "user_id"}, {"platform"})
    runtime = get_runtime()
    participant = await runtime.participants.bind_participant_identity(
        actor,
        _int(body, "id"),
        _int(body, "participant_id"),
        user_id=_optional_text(body, "user_id", limit=64),
        platform=_optional_text(body, "platform", limit=32) or "qq",
    )
    return _participant_payload(participant)


async def _team_upsert(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(query, set())
    _body(
        body,
        {"id"},
        {"team_id", "code", "name", "captain_user_id"},
    )
    runtime = get_runtime()
    tournament_id = _int(body, "id")
    team_id = _int(body, "team_id", required=False)
    if team_id is not None:
        team = await runtime.participants.update_team(
            actor,
            tournament_id,
            team_id,
            code=_optional_text(body, "code", limit=64),
            name=_optional_text(body, "name", limit=128),
            captain_user_id=_optional_text(body, "captain_user_id", limit=64),
        )
    else:
        team = await runtime.participants.create_team(
            actor,
            tournament_id,
            code=_text(body, "code", limit=64),
            name=_text(body, "name", limit=128),
            captain_user_id=_optional_text(body, "captain_user_id", limit=64),
        )
    return _team_payload(team)


async def _stage_entry_update(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(query, set())
    _body(
        body,
        {"id", "stage_id", "participant_id", "selected_games"},
        {"track_id", "lock"},
    )
    selected_games = body["selected_games"]
    if not isinstance(selected_games, list) or any(
        not isinstance(item, str) for item in selected_games
    ):
        raise HTTPException(422, "字段格式不正确: selected_games")
    lock = body.get("lock")
    if lock is not None and type(lock) is not bool:
        raise HTTPException(422, "字段格式不正确: lock")
    runtime = get_runtime()
    tournament_id = _int(body, "id")
    await _require(
        runtime, actor, tournament_id, TournamentPerm.MANAGE_PARTICIPANTS
    )
    selection = await runtime.participants.set_stage_selection(
        actor,
        tournament_id,
        _text(body, "stage_id", limit=64),
        participant_id=_int(body, "participant_id"),
        track_id=_optional_text(body, "track_id", limit=64),
        selected_games=selected_games,
        force_unlock=True,
        lock=lock,
    )
    return _wire(selection)


async def _scores(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(
        query,
        {"id", "stage", "offset", "limit", "participant_id", "game_id"},
    )
    runtime = get_runtime()
    tournament_id = _query_int(query, "id", required=True)
    await _require_any(
        runtime,
        actor,
        tournament_id,
        {
            TournamentPerm.SUBMIT_SCORE,
            TournamentPerm.OVERRIDE_SCORE,
            TournamentPerm.MANAGE_EVENT,
            TournamentPerm.MANAGE_PARTICIPANTS,
        },
    )
    stage_id = query.get("stage")
    if not stage_id:
        raise HTTPException(422, "缺少参数: stage")
    offset, limit = _paging(query)
    participant_id = _query_int(query, "participant_id")
    game_id = query.get("game_id") or None
    async with runtime.session_factory() as session:
        records = await TournamentRepository(session).list_score_records(
            tournament_id,
            stage_id=stage_id,
            participant_id=participant_id,
        )
    rows = [
        _record_payload(record)
        for record in records
        if record.status in {"active", "voided"}
        and (game_id is None or record.game_id == game_id)
    ]
    rows.sort(key=lambda row: row["id"], reverse=True)
    total = len(rows)
    return {
        "total": total,
        "offset": offset,
        "limit": limit,
        "has_more": total > offset + limit,
        "items": rows[offset : offset + limit],
    }


async def _score_logs(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(query, {"id", "stage", "participant_id", "offset", "limit"})
    runtime = get_runtime()
    tournament_id = _query_int(query, "id", required=True)
    await _require_any(
        runtime,
        actor,
        tournament_id,
        {
            TournamentPerm.SUBMIT_SCORE,
            TournamentPerm.OVERRIDE_SCORE,
            TournamentPerm.MANAGE_EVENT,
        },
    )
    offset, limit = _paging(query)
    logs = await runtime.scoring.list_score_logs(
        actor,
        tournament_id,
        stage_id=query.get("stage") or None,
        participant_id=_query_int(query, "participant_id"),
        offset=offset,
        limit=limit + 1,
    )
    has_more = len(logs) > limit
    return {
        "offset": offset,
        "limit": limit,
        "has_more": has_more,
        "items": _wire(logs[:limit]),
    }


async def _score_preview(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(query, set())
    _body(
        body,
        {"id", "stage_id", "participant_id", "game_id", "task_id", "raw_payload"},
    )
    if not isinstance(body["raw_payload"], dict):
        raise HTTPException(422, "字段格式不正确: raw_payload")
    runtime = get_runtime()
    preview = await runtime.scoring.preview_score(
        actor,
        _int(body, "id"),
        _text(body, "stage_id", limit=64),
        _int(body, "participant_id"),
        _text(body, "game_id", limit=64),
        _text(body, "task_id", limit=64),
        body["raw_payload"],
    )
    return {
        "allowed": preview.allowed,
        "components": (
            preview.computed.components if preview.computed is not None else {}
        ),
        "total_points": (
            preview.computed.total_points if preview.computed is not None else None
        ),
        "tie_metrics": (
            preview.computed.tie_metrics if preview.computed is not None else {}
        ),
        "action": preview.action,
        "would_consume_quota": preview.counts_toward_quota,
        "remaining_quota_after": preview.remaining_quota_after,
        "used_quota_before": preview.used_quota_before,
        "previous_total_points": preview.previous_total_points,
        "delta_points": preview.delta_points,
        "blocked_reason": preview.rejection_reason,
        "rejection_code": preview.rejection_code,
    }


async def _score_submit(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(query, set())
    _body(
        body,
        {"id", "stage_id", "participant_id", "game_id", "task_id", "raw_payload"},
        {"note"},
    )
    if not isinstance(body["raw_payload"], dict):
        raise HTTPException(422, "字段格式不正确: raw_payload")
    runtime = get_runtime()
    result = await runtime.scoring.submit_score(
        actor,
        _int(body, "id"),
        _text(body, "stage_id", limit=64),
        _int(body, "participant_id"),
        _text(body, "game_id", limit=64),
        _text(body, "task_id", limit=64),
        body["raw_payload"],
    )
    return _wire(result)


async def _score_override(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(query, set())
    _body(
        body,
        {
            "id",
            "stage_id",
            "participant_id",
            "game_id",
            "task_id",
            "raw_payload",
            "reason",
        },
        {"lock_record"},
    )
    if not isinstance(body["raw_payload"], dict):
        raise HTTPException(422, "字段格式不正确: raw_payload")
    lock_record = body.get("lock_record", True)
    if type(lock_record) is not bool:
        raise HTTPException(422, "字段格式不正确: lock_record")
    runtime = get_runtime()
    result = await runtime.scoring.override_score(
        actor,
        _int(body, "id"),
        _text(body, "stage_id", limit=64),
        _int(body, "participant_id"),
        _text(body, "game_id", limit=64),
        _text(body, "task_id", limit=64),
        body["raw_payload"],
        reason=_text(body, "reason", limit=200),
        lock_record=lock_record,
    )
    return _wire(result)


async def _score_void(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(query, set())
    _body(body, {"id", "score_record_id", "reason"})
    runtime = get_runtime()
    tournament_id = _int(body, "id")
    await _require(runtime, actor, tournament_id, TournamentPerm.OVERRIDE_SCORE)
    record_id = _int(body, "score_record_id")
    async with runtime.session_factory() as session:
        record = await session.get(TournamentScoreRecord, record_id)
    if record is None or record.tournament_id != tournament_id:
        raise HTTPException(400, "成绩记录不存在")
    await runtime.scoring.void_score(
        actor,
        tournament_id,
        record.stage_id,
        record.participant_id,
        record.game_id,
        record.task_id,
        reason=_text(body, "reason", limit=200),
    )
    return {"ok": True}


async def _leaderboard(
    actor: ActorContext,
    query,
    body,
    *,
    can_view: bool = False,
    member=None,
) -> dict[str, Any]:
    _query(query, {"id", "leaderboard"})
    runtime = get_runtime()
    tournament_id = _query_int(query, "id", required=True)
    leaderboard_id = query.get("leaderboard")
    if not leaderboard_id:
        raise HTTPException(422, "缺少参数: leaderboard")
    event = await _load_event(runtime, tournament_id)
    permissions = await _member_permissions(runtime, actor, tournament_id)
    check_actor = actor
    if not permissions and not actor.is_superuser:
        if not can_view:
            raise HTTPException(403, "没有该赛事的访问权限")
        if (
            event.status != "draft"
            and event.visibility_mode == "groups"
            and event.allowed_group_ids
            and member is not None
        ):
            matched_groups = await _resolve_member_group_ids(
                member, {str(g) for g in event.allowed_group_ids if g}
            )
            if matched_groups:
                check_actor = replace(actor, member_group_ids=matched_groups)
    try:
        board = RuleSpec.model_validate(event.rule_spec).get_leaderboard(
            leaderboard_id
        )
    except (ValidationError, KeyError) as exc:
        raise HTTPException(422, f"榜单不存在: {leaderboard_id}") from exc
    rows = await runtime.tournaments.get_leaderboard(
        check_actor, tournament_id, leaderboard_id
    )
    return {
        "leaderboard": board.model_dump(mode="json"),
        "rows": _wire(rows),
    }


async def _sync_preview(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(query, set())
    _body(body, {"id", "stage_id"}, {"game_ids"})
    game_ids = body.get("game_ids")
    if game_ids is not None and (
        not isinstance(game_ids, list)
        or any(not isinstance(item, str) for item in game_ids)
    ):
        raise HTTPException(422, "字段格式不正确: game_ids")
    runtime = get_runtime()
    summary = await runtime.sync.preview_sync(
        actor,
        _int(body, "id"),
        _text(body, "stage_id", limit=64),
        game_ids=game_ids,
    )
    return {
        **_wire(summary),
        "total_applied": summary.total_applied,
        "total_skipped": summary.total_skipped,
        "has_errors": summary.has_errors,
    }


async def _sync_apply(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(query, set())
    _body(body, {"id", "stage_id"}, {"game_ids"})
    game_ids = body.get("game_ids")
    if game_ids is not None and (
        not isinstance(game_ids, list)
        or any(not isinstance(item, str) for item in game_ids)
    ):
        raise HTTPException(422, "字段格式不正确: game_ids")
    runtime = get_runtime()
    summary = await runtime.sync.apply_sync(
        actor,
        _int(body, "id"),
        _text(body, "stage_id", limit=64),
        game_ids=game_ids,
    )
    return {
        **_wire(summary),
        "total_applied": summary.total_applied,
        "total_skipped": summary.total_skipped,
        "has_errors": summary.has_errors,
    }


async def _catalog_games(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(query, set())
    from src.plugins.tournament import catalog_bridge

    return {"games": await catalog_bridge.list_catalog_games()}


async def _catalog_search(actor: ActorContext, query, body) -> dict[str, Any]:
    _query(query, {"q", "game", "limit"})
    q = str(query.get("q") or "").strip()
    if not q or len(q) > 128:
        raise HTTPException(422, "搜索关键词不能为空且不超过 128 字")
    game_raw = str(query.get("game") or "").strip().lower() or None
    if game_raw and len(game_raw) > 32:
        raise HTTPException(422, "游戏代号长度不能超过 32")
    limit_raw = query.get("limit")
    if limit_raw is None or str(limit_raw).strip() == "":
        limit = 20
    else:
        try:
            limit = int(limit_raw)
        except ValueError as exc:
            raise HTTPException(422, "limit 必须是整数") from exc
        if not 1 <= limit <= 50:
            raise HTTPException(422, "limit 必须在 1~50 之间")
    from src.plugins.tournament import catalog_bridge

    return await catalog_bridge.search_catalog_songs(
        q, game_code=game_raw, limit=limit
    )


_GET_ROUTES = {
    "list": _list,
    "detail": _detail,
    "rules-schema": _rules_schema,
    "catalog-games": _catalog_games,
    "catalog-search": _catalog_search,
    "members": _members,
    "participants": _participants,
    "scores": _scores,
    "score-logs": _score_logs,
    "leaderboard": _leaderboard,
}

_POST_ROUTES = {
    "create": _create,
    "update-meta": _update_meta,
    "update-rule": _update_rule,
    "test-rule": _test_rule,
    "recalculate": _recalculate,
    "member-upsert": _member_upsert,
    "member-remove": _member_remove,
    "participant-upsert": _participant_upsert,
    "participant-bind": _participant_bind,
    "team-upsert": _team_upsert,
    "stage-entry-update": _stage_entry_update,
    "score-preview": _score_preview,
    "score-submit": _score_submit,
    "score-override": _score_override,
    "score-void": _score_void,
    "sync-preview": _sync_preview,
    "sync-apply": _sync_apply,
}


_READONLY_POST_ROUTES = frozenset({"test-rule", "score-preview", "sync-preview"})


async def dispatch(member, method: str, path: str, query, body):
    actor = await _actor(member)
    try:
        if method == "GET" and path in {"list", "detail", "leaderboard"}:
            can_view = await member_has_capability(
                member, "tournament.view", "tournament.admin"
            )
            return await _GET_ROUTES[path](
                actor, query, body, can_view=can_view, member=member
            )
        if method == "GET" and path in _GET_ROUTES:
            return await _GET_ROUTES[path](actor, query, body)
        if method == "POST" and path in _POST_ROUTES:
            result = await _POST_ROUTES[path](actor, query, body)
            if path not in _READONLY_POST_ROUTES:
                from src.plugins.management import schedule_snapshot_sync

                event_id = None
                if isinstance(body, dict) and body.get("id") is not None:
                    event_id = str(body["id"])
                elif isinstance(result, dict) and result.get("id") is not None:
                    event_id = str(result["id"])
                schedule_snapshot_sync("tournament", event_id, delay=0.5)
            return result
        if path in _GET_ROUTES or path in _POST_ROUTES:
            raise HTTPException(405, "操作方式不正确")
        raise HTTPException(404, "接口不存在")
    except HTTPException:
        raise
    except PermissionDeniedError as exc:
        raise HTTPException(403, exc.message) from exc
    except RuleVersionConflictError as exc:
        raise HTTPException(409, exc.message) from exc
    except (RuleValidationError, ScoreValidationError) as exc:
        raise HTTPException(422, exc.message) from exc
    except (
        ParticipantError,
        QuotaExceededError,
        RecordLockedError,
        InvalidStateError,
    ) as exc:
        raise HTTPException(400, exc.message) from exc
    except TournamentError as exc:
        raise HTTPException(400, exc.message) from exc


async def access_provider(member) -> dict[str, Any]:
    runtime = get_runtime()
    actor = await _actor(member)
    if not await runtime.permission_service.is_context_allowed(actor):
        return {"can_create": False, "events": {}}
    can_view = await member_has_capability(
        member, "tournament.view", "tournament.admin"
    )
    can_create = await runtime.permission_service.can_create_tournament(actor)
    events_access: dict[str, list[str]] = {}
    async with runtime.session_factory() as session:
        repo = TournamentRepository(session)
        events = await repo.list_events()
        perms_by_event: dict[int, frozenset[TournamentPerm]] = {}
        candidate_groups: set[str] = set()
        for event in events:
            permissions = await runtime.permission_service.get_member_permissions(
                session, actor, event.id
            )
            perms_by_event[event.id] = permissions
            if (
                can_view
                and not actor.is_superuser
                and not permissions
                and event.status != "draft"
                and event.visibility_mode == "groups"
                and event.allowed_group_ids
            ):
                candidate_groups.update(str(g) for g in event.allowed_group_ids if g)

        check_actor = actor
        if candidate_groups:
            matched_groups = await _resolve_member_group_ids(member, candidate_groups)
            if matched_groups:
                check_actor = replace(actor, member_group_ids=matched_groups)

        for event in events:
            permissions = perms_by_event[event.id]
            if (
                not actor.is_superuser
                and not permissions
                and not (
                    can_view
                    and runtime.permission_service.can_view_tournament(
                        event, check_actor, permissions
                    )
                )
            ):
                continue
            events_access[str(event.id)] = sorted(p.value for p in permissions)
    return {"can_create": can_create, "events": events_access}


async def build_snapshots(scope: str | None = None) -> list[dict[str, Any]]:
    runtime = get_runtime()
    items: list[dict[str, Any]] = []
    if scope is None:
        items.append(
            {
                "module": "tournament",
                "resource_key": "rules-schema",
                "payload": RuleSpec.model_json_schema(),
            }
        )

    async with runtime.session_factory() as session:
        events = await TournamentRepository(session).list_events()

    groups: list[dict[str, Any]] = []
    try:
        from src.plugins.management.permissions_adapter import _list_bot_groups

        groups = await _list_bot_groups()
    except Exception:
        groups = []

    items.append(
        {
            "module": "tournament",
            "resource_key": "list",
            "payload": {
                "providers": _providers(),
                "items": [_event_payload(event, frozenset()) for event in events],
                "groups": groups,
            },
        }
    )

    target_events = [
        event
        for event in events
        if (scope is None and event.status != "archived")
        or (scope is not None and str(event.id) == str(scope))
    ]
    system_actor = ActorContext(
        user_id="system:snapshot",
        is_superuser=True,
    )
    for event in target_events:
        items.append(
            {
                "module": "tournament",
                "resource_key": f"detail:{event.id}",
                "payload": {
                    **_event_payload(event, frozenset()),
                    "rule_spec": dict(event.rule_spec or {}),
                    "role_presets": _role_presets(),
                    "providers": _providers(),
                },
            }
        )
        try:
            rule = RuleSpec.model_validate(event.rule_spec)
        except ValidationError:
            continue
        for board in rule.leaderboards:
            try:
                rows = await runtime.tournaments.get_leaderboard(
                    system_actor, event.id, board.leaderboard_id
                )
            except Exception:
                continue
            items.append(
                {
                    "module": "tournament",
                    "resource_key": f"leaderboard:{event.id}:{board.leaderboard_id}",
                    "payload": {
                        "leaderboard": board.model_dump(mode="json"),
                        "rows": _wire(rows),
                    },
                }
            )
    return items


async def authorize(member) -> bool:
    runtime = get_runtime()
    if portal.sessions.admin(member):
        return True
    if await member_has_capability(
        member, "tournament.admin", "tournament.view"
    ):
        return True
    actor = await _actor(member)
    if await runtime.permission_service.can_create_tournament(actor):
        return True
    try:
        async with runtime.session_factory() as session:
            found = (
                await session.execute(
                    select(TournamentMember.id)
                    .where(TournamentMember.user_id.in_(actor.identity_ids))
                    .limit(1)
                )
            ).scalar_one_or_none()
        return found is not None
    except (SQLAlchemyError, RuntimeError):
        return False


def register() -> None:
    from src.plugins.management import snapshot_sync

    snapshot_sync.register_provider("tournament", build_snapshots)
    module = Module(
        id="tournament",
        title="赛事管理",
        plugin="tournament",
        dispatch=dispatch,
        authorize=authorize,
        access_provider=access_provider,
    )
    if "tournament" in portal.modules:
        portal.modules["tournament"] = module
    else:
        portal.register(module)
