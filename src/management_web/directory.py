"""Persistent UUID / ID <-> readable group & user name directory for management_web."""
from __future__ import annotations

from typing import Any

from sqlalchemy import select

from .db import (
    ManagementDatabase,
    WebDirectoryEntry,
    WebIdentityBinding,
    WebUser,
    utcnow,
)

_SOURCE_PRIORITY: dict[str, int] = {
    "fallback": 10,
    "clan_name": 20,
    "bot_user": 30,
    "bot_group": 40,
    "web_user": 50,
}


def is_placeholder_group_name(name: str, identifier: str = "") -> bool:
    clean = str(name or "").strip()
    if not clean:
        return True
    if identifier and clean == str(identifier).strip():
        return True
    if clean.startswith("QQ 群 ") or clean.startswith("官方群 "):
        return True
    return False


def _clean_text(value: Any, *, max_len: int = 160) -> str:
    if value is None or isinstance(value, bool):
        return ""
    return str(value).strip()[:max_len]


def _extract_group_entries(
    raw_groups: Any,
    *,
    default_source: str = "bot_group",
) -> list[tuple[str, str, str, str]]:
    if not isinstance(raw_groups, list):
        return []
    out: list[tuple[str, str, str, str]] = []
    for item in raw_groups:
        if not isinstance(item, dict):
            continue
        keys = [
            _clean_text(item.get(field))
            for field in ("id", "group_id", "subject_uuid", "legacy_group", "group_openid")
        ]
        unique_keys = [k for k in dict.fromkeys(keys) if k]
        if not unique_keys:
            continue
        raw_name = _clean_text(item.get("name"))
        raw_label = _clean_text(item.get("label"))
        raw_clan = _clean_text(item.get("clan_name"))
        chosen_name = ""
        chosen_source = default_source
        if raw_name and not is_placeholder_group_name(raw_name, unique_keys[0]):
            chosen_name = raw_name
            chosen_source = default_source
        elif raw_label and not is_placeholder_group_name(raw_label, unique_keys[0]):
            chosen_name = raw_label
            chosen_source = default_source
        elif raw_clan and not is_placeholder_group_name(raw_clan, unique_keys[0]):
            chosen_name = raw_clan
            chosen_source = "clan_name"
        elif raw_name or raw_label:
            chosen_name = raw_name or raw_label
            chosen_source = "fallback"
        if not chosen_name:
            continue
        for key in unique_keys:
            out.append(("group", key, chosen_name, chosen_source))
    return out


async def upsert_directory_entries(
    db: ManagementDatabase,
    entries: list[tuple[str, str, str, str]],
) -> int:
    """Upsert (kind, identifier, display_name, source) respecting source precedence."""
    if not entries:
        return 0
    # Deduplicate batch keeping highest priority per (kind, identifier).
    dedup: dict[tuple[str, str], tuple[str, str]] = {}
    for kind, identifier, display_name, source in entries:
        if kind not in {"group", "user"}:
            continue
        key = _clean_text(identifier)
        name = _clean_text(display_name)
        if not key or not name:
            continue
        if kind == "group" and is_placeholder_group_name(name, key):
            source = "fallback"
        prio = _SOURCE_PRIORITY.get(source, 0)
        existing = dedup.get((kind, key))
        if existing is None or prio >= _SOURCE_PRIORITY.get(existing[1], 0):
            dedup[(kind, key)] = (name, source)

    if not dedup:
        return 0

    now = utcnow()
    changed = 0
    async with db.session() as session:
        for (kind, key), (name, source) in dedup.items():
            incoming_prio = _SOURCE_PRIORITY.get(source, 0)
            row = await session.get(WebDirectoryEntry, (kind, key))
            if row is None:
                session.add(
                    WebDirectoryEntry(
                        kind=kind,
                        identifier=key,
                        display_name=name,
                        source=source,
                        updated_at=now,
                    )
                )
                changed += 1
                continue
            current_prio = _SOURCE_PRIORITY.get(row.source, 0)
            if incoming_prio < current_prio:
                continue
            if row.display_name != name or row.source != source:
                row.display_name = name
                row.source = source
                row.updated_at = now
                changed += 1
        if changed:
            await session.commit()
    return changed


async def ingest_snapshot_directory(
    db: ManagementDatabase,
    items: list[dict[str, Any]],
) -> int:
    entries: list[tuple[str, str, str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        module = item.get("module")
        resource_key = item.get("resource_key")
        payload = item.get("payload")
        if not isinstance(payload, dict):
            continue
        if module == "permissions" and resource_key == "groups":
            entries.extend(_extract_group_entries(payload.get("groups")))
        elif module == "permissions" and resource_key == "overview":
            entries.extend(_extract_group_entries(payload.get("groups")))
        elif module == "tournament" and resource_key == "list":
            entries.extend(_extract_group_entries(payload.get("groups")))
        elif module == "permissions" and resource_key == "directory":
            raw_groups = payload.get("groups")
            if isinstance(raw_groups, dict):
                for key, name in raw_groups.items():
                    clean_key = _clean_text(key)
                    clean_name = _clean_text(name)
                    if clean_key and clean_name:
                        entries.append(("group", clean_key, clean_name, "bot_group"))
            raw_users = payload.get("users")
            if isinstance(raw_users, dict):
                for key, name in raw_users.items():
                    clean_key = _clean_text(key)
                    clean_name = _clean_text(name)
                    if clean_key and clean_name:
                        entries.append(("user", clean_key, clean_name, "bot_user"))
    return await upsert_directory_entries(db, entries)


async def ingest_clanbattle_groups(
    db: ManagementDatabase,
    groups: list[dict[str, Any]],
) -> int:
    return await upsert_directory_entries(db, _extract_group_entries(groups))


async def read_directory(
    db: ManagementDatabase,
    *,
    is_superuser: bool,
    allowed_group_ids: set[str] | None = None,
    own_user_keys: set[str] | None = None,
    include_all_users: bool = False,
) -> dict[str, dict[str, str]]:
    groups_map: dict[str, str] = {}
    users_map: dict[str, str] = {}

    async with db.session() as session:
        rows = (
            await session.execute(
                select(
                    WebDirectoryEntry.kind,
                    WebDirectoryEntry.identifier,
                    WebDirectoryEntry.display_name,
                )
            )
        ).all()
        for kind, identifier, display_name in rows:
            if kind == "group":
                if is_superuser or (allowed_group_ids is not None and identifier in allowed_group_ids):
                    groups_map[identifier] = display_name
            elif kind == "user":
                if (
                    is_superuser
                    or include_all_users
                    or (own_user_keys is not None and identifier in own_user_keys)
                ):
                    users_map[identifier] = display_name

        # Merge live WebUser display_name / username over Bot-side directory nicknames.
        if is_superuser or include_all_users or own_user_keys:
            user_rows = (
                await session.execute(
                    select(
                        WebUser.display_name,
                        WebUser.username,
                        WebIdentityBinding.subject_uuid,
                        WebIdentityBinding.legacy_qq,
                        WebIdentityBinding.platform_id,
                    ).join(WebIdentityBinding, WebIdentityBinding.user_id == WebUser.id)
                )
            ).all()
            for display_name, username, subject_uuid, legacy_qq, platform_id in user_rows:
                label = _clean_text(display_name) or _clean_text(username)
                if not label:
                    continue
                keys = [
                    _clean_text(v)
                    for v in (subject_uuid, legacy_qq, platform_id)
                    if _clean_text(v)
                ]
                if not is_superuser and not include_all_users:
                    if not own_user_keys or not any(k in own_user_keys for k in keys):
                        continue
                for key in keys:
                    users_map[key] = label

    return {"groups": groups_map, "users": users_map}
