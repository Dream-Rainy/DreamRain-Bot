"""Local read-snapshot storage and per-user projection for management_web."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select, update

from .db import ManagementDatabase, WebDataSnapshot, _as_utc, utcnow


SNAPSHOT_MODULES = frozenset({"clanbattle", "tournament", "permissions", "ops", "aliases"})
_ALIAS_REQUEST_STATUSES = frozenset(
    {"", "pending", "approved", "rejected", "withdrawn", "superseded"}
)
_CLANBATTLE_REPORT_ROUTES = frozenset(
    {"status", "daily", "members", "ranges", "queues", "carryover"}
)
_OPS_SNAPSHOT_ROUTES = frozenset(
    {"openid/overview", "maintenance/status", "priconne/status", "arena/status"}
)
_PERMISSIONS_SNAPSHOT_ROUTES = frozenset({"groups", "overview"})


@dataclass(frozen=True)
class SnapshotRecord:
    payload: Any
    updated_at: datetime
    stale: bool


@dataclass(frozen=True)
class SnapshotTarget:
    module: str
    resource_key: str
    project: Callable[[Any], Any]
    direct_payload: Any = None
    offline_payload: Any = None
    prepare_live_cache: Callable[[Any], Any] | None = None


def _canonical_json(payload: Any) -> tuple[str, str]:
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    return encoded, digest


async def upsert_snapshots(
    db: ManagementDatabase,
    items: list[dict[str, Any]],
) -> int:
    if not items:
        return 0
    now = utcnow()
    count = 0
    async with db.session() as session:
        for item in items:
            if not isinstance(item, dict):
                continue
            module = item.get("module")
            resource_key = item.get("resource_key")
            payload = item.get("payload")
            if (
                not isinstance(module, str)
                or module not in SNAPSHOT_MODULES
                or not isinstance(resource_key, str)
                or not 1 <= len(resource_key) <= 160
                or not isinstance(payload, (dict, list))
            ):
                continue
            payload_json, digest = _canonical_json(payload)
            row = await session.get(WebDataSnapshot, (module, resource_key))
            if row is None:
                session.add(
                    WebDataSnapshot(
                        module=module,
                        resource_key=resource_key,
                        payload_json=payload_json,
                        content_hash=digest,
                        updated_at=now,
                        stale=False,
                    )
                )
            else:
                if row.content_hash != digest:
                    row.payload_json = payload_json
                    row.content_hash = digest
                row.updated_at = now
                row.stale = False
            count += 1
        if count:
            await session.commit()
    return count


async def invalidate_snapshots(
    db: ManagementDatabase,
    *,
    module: str | None = None,
    resource_keys: list[str] | None = None,
    prefix: str | None = None,
) -> int:
    async with db.session() as session:
        stmt = update(WebDataSnapshot).values(stale=True)
        if module:
            stmt = stmt.where(WebDataSnapshot.module == module)
        if resource_keys:
            stmt = stmt.where(WebDataSnapshot.resource_key.in_(resource_keys))
        if prefix:
            stmt = stmt.where(WebDataSnapshot.resource_key.like(f"{prefix}%"))
        result = await session.execute(stmt)
        await session.commit()
        return int(result.rowcount or 0)


async def get_snapshot(
    db: ManagementDatabase,
    module: str,
    resource_key: str,
) -> SnapshotRecord | None:
    async with db.session() as session:
        row = await session.get(WebDataSnapshot, (module, resource_key))
        if row is None:
            return None
        try:
            payload = json.loads(row.payload_json)
        except (TypeError, ValueError):
            return None
        return SnapshotRecord(
            payload=payload,
            updated_at=_as_utc(row.updated_at) or utcnow(),
            stale=bool(row.stale),
        )


def _clanbattle_group_id(item: dict[str, Any]) -> str:
    raw = item.get("id")
    if raw is None or str(raw).strip() == "":
        raw = item.get("group_id")
    return str(raw).strip() if raw is not None else ""


def _clanbattle_group_editable(item: dict[str, Any]) -> bool:
    if "editable" in item:
        return bool(item.get("editable"))
    return bool(item.get("admin"))


def _match_clanbattle_group(
    groups: list[dict[str, Any]],
    raw_group: str,
) -> dict[str, Any] | None:
    target = raw_group.strip()
    if not target:
        return None
    for item in groups:
        if not isinstance(item, dict):
            continue
        for key in ("id", "group_id", "legacy_group", "group_openid"):
            val = item.get(key)
            if val is not None and str(val) == target:
                return item
    return None


def _parse_paging(query: dict[str, str]) -> tuple[int, int]:
    try:
        offset = int(query.get("offset", "0"))
        limit = int(query.get("limit", "30"))
    except ValueError as exc:
        raise HTTPException(422, "分页或搜索范围不正确") from exc
    if not 0 <= offset <= 10000 or not 1 <= limit <= 50:
        raise HTTPException(422, "分页或搜索范围不正确")
    return offset, limit


def _project_clanbattle_report(
    payload: dict[str, Any],
    *,
    offset: int,
    limit: int,
    editable: bool,
) -> dict[str, Any]:
    raw_report = payload.get("report")
    report = dict(raw_report) if isinstance(raw_report, dict) else {}
    totals: list[int] = []
    if isinstance(report.get("sections"), list):
        sections = []
        for section in report["sections"]:
            if not isinstance(section, (list, tuple)) or len(section) != 4:
                sections.append(section)
                continue
            title, columns, rows, widths = section
            row_list = list(rows) if isinstance(rows, list) else []
            totals.append(len(row_list))
            sliced = row_list if title == "提示" else row_list[offset : offset + limit]
            sections.append([title, columns, sliced, widths])
        report["sections"] = sections
    if isinstance(report.get("columns"), list):
        columns_out = []
        for column in report["columns"]:
            if not isinstance(column, dict):
                columns_out.append(column)
                continue
            groups_out = []
            for group in column.get("groups") or ():
                if not isinstance(group, dict):
                    groups_out.append(group)
                    continue
                members = list(group.get("members") or ())
                totals.append(len(members))
                groups_out.append({**group, "members": members[offset : offset + limit]})
            columns_out.append({**column, "groups": groups_out})
        report["columns"] = columns_out

    result: dict[str, Any] = {
        "report": report,
        "offset": offset,
        "limit": limit,
        "has_more": any(total > offset + limit for total in totals),
        "editable": editable,
        "freshness": payload.get("freshness"),
    }
    raw_items = payload.get("items")
    if isinstance(raw_items, list):
        result["items"] = raw_items[offset : offset + limit]
    return result


def resolve_snapshot_target(
    module_id: str,
    subpath: str,
    query: dict[str, str],
    permissions: dict[str, Any],
    *,
    user_label: str = "",
) -> SnapshotTarget | None:
    """Resolve whether a GET module_proxy request can be served via local snapshot."""
    is_superuser = bool(permissions.get("is_superuser"))
    capabilities = set(permissions.get("capabilities") or ())

    if module_id == "ops":
        if subpath not in _OPS_SNAPSHOT_ROUTES or query:
            return None
        if not is_superuser:
            raise HTTPException(403, "没有该模块的访问权限")
        return SnapshotTarget(
            module="ops",
            resource_key=subpath,
            project=lambda data: data,
            prepare_live_cache=lambda data: data if isinstance(data, dict) else None,
        )

    if module_id == "permissions":
        if subpath not in _PERMISSIONS_SNAPSHOT_ROUTES or query:
            return None
        if not is_superuser:
            raise HTTPException(403, "没有该模块的访问权限")
        return SnapshotTarget(
            module="permissions",
            resource_key=subpath,
            project=lambda data: data,
            prepare_live_cache=lambda data: data if isinstance(data, dict) else None,
        )

    if module_id == "clanbattle":
        groups = permissions.get("clanbattle_groups") or []
        if subpath == "groups" and not query:
            return SnapshotTarget(
                module="clanbattle",
                resource_key="groups",
                project=lambda data: data,
                direct_payload={"groups": groups},
            )
        if subpath == "settings":
            if set(query) - {"group"}:
                return None
            matched = _match_clanbattle_group(groups, query.get("group", ""))
            if matched is None:
                if is_superuser:
                    return None
                raise HTTPException(403, "没有该群的访问权限")
            canonical_id = _clanbattle_group_id(matched)
            if not canonical_id:
                return None
            editable = _clanbattle_group_editable(matched)
            return SnapshotTarget(
                module="clanbattle",
                resource_key=f"settings:{canonical_id}",
                project=lambda data, ed=editable: {
                    "settings": data.get("settings", {}) if isinstance(data, dict) else {},
                    "editable": ed,
                },
                prepare_live_cache=lambda data: (
                    {"settings": data["settings"]}
                    if isinstance(data, dict) and isinstance(data.get("settings"), dict)
                    else None
                ),
            )
        if subpath in _CLANBATTLE_REPORT_ROUTES:
            if set(query) - {"group", "offset", "limit"}:
                return None
            offset, limit = _parse_paging(query)
            matched = _match_clanbattle_group(groups, query.get("group", ""))
            if matched is None:
                if is_superuser:
                    return None
                raise HTTPException(403, "没有该群的访问权限")
            canonical_id = _clanbattle_group_id(matched)
            if not canonical_id:
                return None
            editable = _clanbattle_group_editable(matched)

            def _cache_report(data: Any) -> Any:
                if (
                    offset == 0
                    and isinstance(data, dict)
                    and not data.get("has_more")
                    and isinstance(data.get("report"), dict)
                ):
                    cached = {
                        "report": data["report"],
                        "freshness": data.get("freshness"),
                    }
                    if isinstance(data.get("items"), list):
                        cached["items"] = data["items"]
                    return cached
                return None

            return SnapshotTarget(
                module="clanbattle",
                resource_key=f"{subpath}:{canonical_id}",
                project=lambda data, off=offset, lim=limit, ed=editable: _project_clanbattle_report(
                    data if isinstance(data, dict) else {},
                    offset=off,
                    limit=lim,
                    editable=ed,
                ),
                prepare_live_cache=_cache_report,
            )
        return None

    if module_id == "tournament":
        if subpath == "rules-schema" and not query:
            return SnapshotTarget(
                module="tournament",
                resource_key="rules-schema",
                project=lambda data: data,
                prepare_live_cache=lambda data: data if isinstance(data, dict) else None,
            )
        access = permissions.get("tournament_access")
        if not isinstance(access, dict):
            return None
        events_map = access.get("events")
        if not isinstance(events_map, dict):
            return None
        can_create = bool(access.get("can_create"))

        if subpath == "list" and not query:
            def _project_list(data: Any) -> dict[str, Any]:
                source = data if isinstance(data, dict) else {}
                raw_items = source.get("items") or []
                visible_items: list[dict[str, Any]] = []
                for item in raw_items:
                    if not isinstance(item, dict) or item.get("id") is None:
                        continue
                    key = str(item["id"])
                    if key not in events_map:
                        continue
                    perms = list(events_map.get(key) or ())
                    visible_items.append({**item, "permissions": perms})
                show_groups = (
                    is_superuser
                    or can_create
                    or any("manage_event" in (item.get("permissions") or ()) for item in visible_items)
                )
                return {
                    "can_create": can_create,
                    "providers": source.get("providers") or [],
                    "items": visible_items,
                    "groups": (source.get("groups") or []) if show_groups else [],
                }

            return SnapshotTarget(
                module="tournament",
                resource_key="list",
                project=_project_list,
                prepare_live_cache=None,
            )

        if subpath == "detail" and set(query) == {"id"}:
            event_id = str(query.get("id") or "").strip()
            if not event_id.isdigit():
                return None
            if event_id not in events_map:
                raise HTTPException(403, "没有该赛事的访问权限")
            perms = list(events_map.get(event_id) or ())
            return SnapshotTarget(
                module="tournament",
                resource_key=f"detail:{event_id}",
                project=lambda data, p=perms: (
                    {**data, "permissions": p} if isinstance(data, dict) else data
                ),
                prepare_live_cache=lambda data: (
                    {**data, "permissions": []} if isinstance(data, dict) else None
                ),
            )

        if subpath == "leaderboard" and set(query) == {"id", "leaderboard"}:
            event_id = str(query.get("id") or "").strip()
            board_id = str(query.get("leaderboard") or "").strip()
            if not event_id.isdigit() or not board_id or len(board_id) > 80:
                return None
            if event_id not in events_map:
                raise HTTPException(403, "没有该赛事的访问权限")
            return SnapshotTarget(
                module="tournament",
                resource_key=f"leaderboard:{event_id}:{board_id}",
                project=lambda data: data,
                prepare_live_cache=lambda data: data if isinstance(data, dict) else None,
            )

    if module_id == "aliases":
        can_manage = is_superuser or "aliases.manage" in capabilities
        can_review = can_manage or "aliases.review" in capabilities
        if subpath == "games" and not query:
            return SnapshotTarget(
                module="aliases",
                resource_key="games",
                project=lambda data: data,
                prepare_live_cache=lambda data: data if isinstance(data, list) else None,
            )
        if subpath == "me" and not query:
            return SnapshotTarget(
                module="aliases",
                resource_key="me",
                project=lambda data: data,
                offline_payload={
                    "user_id": 0,
                    "label": user_label or "离线用户",
                    "admin": can_manage,
                    "can_review": can_review,
                    "can_manage": can_manage,
                    "expires_in": 3600,
                },
            )
        if subpath == "imports" and not query:
            if not can_manage:
                raise HTTPException(403, "此操作需要别名管理权限（aliases.manage）")
            return SnapshotTarget(
                module="aliases",
                resource_key="imports",
                project=lambda data: data,
                prepare_live_cache=lambda data: data if isinstance(data, list) else None,
            )
        if subpath == "candidates" and set(query) <= {"after"} and query.get("after", "0") == "0":
            if not can_manage:
                raise HTTPException(403, "此操作需要别名管理权限（aliases.manage）")
            return SnapshotTarget(
                module="aliases",
                resource_key="candidates:0",
                project=lambda data: data,
                prepare_live_cache=lambda data: data if isinstance(data, dict) else None,
            )
        if (
            subpath == "requests"
            and set(query) <= {"mine", "status", "after"}
            and query.get("mine", "true").strip().lower() == "false"
            and query.get("after", "0") == "0"
        ):
            if not can_review:
                raise HTTPException(403, "此操作需要别名审核权限（aliases.review）")
            status_val = query.get("status", "pending").strip().lower()
            if status_val not in _ALIAS_REQUEST_STATUSES:
                return None

            def _cache_review_requests(data: Any) -> Any:
                if not isinstance(data, dict) or not isinstance(data.get("items"), list):
                    return None
                sanitized = [
                    {**item, "can_withdraw": False} if isinstance(item, dict) else item
                    for item in data["items"]
                ]
                return {**data, "items": sanitized}

            return SnapshotTarget(
                module="aliases",
                resource_key=f"requests:review:{status_val or 'all'}",
                project=lambda data: data,
                prepare_live_cache=_cache_review_requests,
            )

    return None
