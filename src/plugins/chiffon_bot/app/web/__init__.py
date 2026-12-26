"""Register the alias management portal and redirect command."""
from __future__ import annotations

from fastapi import HTTPException
from nonebot import get_driver, logger

from src.plugin_routing import register_feature
from ...integrations.lxns.client import lxns_client
from ...shared.bot_response import BotResponse
from ..commands._response import finish_with
from .alias_portal import API_PATH, BASE, AliasPortal
from .session import EditorSessions


def register_alias_web(group, config):
    if not config.alias_web_enabled:
        return None
    driver = get_driver()
    sessions = EditorSessions(superusers=lambda: driver.config.superusers)
    portal = AliasPortal(lxns_client, sessions)
    _register_management(portal)
    editor = group.command("editor")
    register_feature(editor, "aliases", native=True)

    @editor.handle()
    async def _arcade_editor():
        from src.plugins.management import config as management_config

        relay_url = (getattr(management_config, "management_web_relay_url", "") or "").rstrip("/")
        if relay_url:
            message = (
                f"别名工作台已迁移至统一管理后台：{relay_url}/manage/aliases/\n"
                "请在网页登录后按 /web help 完成身份绑定并使用。"
            )
        else:
            message = "别名工作台已迁移至统一管理后台，当前尚未配置 management_web_relay_url，请联系管理员。"
        await finish_with(BotResponse(text=message))

    return portal


def _register_management(alias):
    from src.plugins.management import portal as management
    if "aliases" in management.modules:
        return
    from src.plugins.management.portal import Module

    members = {}
    previous_portal = None

    def active_portal():
        from src.plugins.chiffon_bot import alias_portal
        return alias_portal

    async def authorize(member):
        if active_portal() is None or member.adapter not in {"onebot", "qq", "telegram", "discord", "kaiheila"}:
            return False
        from src.plugins.management.portal import member_has_capability
        return management.sessions.admin(member) or await member_has_capability(
            member,
            "aliases.submit",
            "aliases.review",
            "aliases.manage",
        )

    async def dispatch(member, method, path, query, body):
        nonlocal previous_portal
        alias = active_portal()
        if previous_portal is not alias:
            old, previous_portal = previous_portal, alias
            if old is not None:
                await old._close_internal_client()
        if not API_PATH.fullmatch(path):
            raise HTTPException(404, "别名接口不存在")
        linked = members.get(member.key)
        if linked is None or not alias.sessions.live(linked):
            if member.subject:
                user_id = await member.arcade_user()
            else:
                platform = "qq" if member.adapter in {"onebot", "qq"} else member.adapter
                user_id = (await alias.client.data.users.from_platform(platform, member.business_id)).user_id
            linked = alias.sessions.issue(user_id=user_id, platform_id=member.platform_id, subject=member.subject,
                adapter=member.adapter, label=member.label, bot_id=member.bot_id, legacy_qq=member.legacy_qq,
                ttl=max(1, member.expires - management.sessions.clock()))
            members[member.key] = linked
            def cleanup():
                members.pop(member.key, None)
                alias.sessions.revoke(linked.key)
            member.cleanup.append(cleanup)
        from src.plugins.management.portal import member_capabilities
        caps = set(await member_capabilities(member))
        is_super = management.sessions.admin(member)
        linked.can_manage = is_super or "aliases.manage" in caps
        linked.can_review = linked.can_manage or "aliases.review" in caps
        if path == "logout":
            raise HTTPException(403, "请使用后台的退出按钮")
        response = await alias.internal_client().request(method, BASE + "/api/" + path, params=query,
            headers={"Authorization": f"Bearer {linked.key}"}, json=body if method == "POST" else None)
        if response.status_code >= 400:
            raise HTTPException(response.status_code, response.json().get("detail", "操作失败"))
        data = response.json()
        if method == "POST":
            from src.plugins.management import schedule_snapshot_sync

            schedule_snapshot_sync("aliases", delay=0.5)
        return data

    async def build_snapshots(scope: str | None = None) -> list[dict]:
        alias = active_portal()
        if alias is None:
            return []
        from arcade_helper.aliases import AliasService
        from arcade_helper.storage.tortoise.catalog_models import CatalogImport, GameSong

        items: list[dict] = []
        try:
            games = sorted(set(await GameSong.filter(active=True).values_list("game_code", flat=True)))
            items.append({"module": "aliases", "resource_key": "games", "payload": games})
        except Exception as exc:
            logger.debug(f"Aliases games snapshot skipped: {type(exc).__name__}")

        try:
            rows = await CatalogImport.filter(provider="arcade_songs").values(
                "id", "provider", "namespace", "game_code", "sync_version", "report", "updated_at"
            )
            serialized_imports = []
            for row in rows:
                report = row.pop("report") or {}
                row["pending"] = len(report.get("pending", []))
                row["available"] = report.get("available_song_count", 0)
                row["outcome"] = report.get("outcome", "complete")
                if row.get("updated_at") is not None and hasattr(row["updated_at"], "isoformat"):
                    row["updated_at"] = row["updated_at"].isoformat()
                serialized_imports.append(row)
            items.append({"module": "aliases", "resource_key": "imports", "payload": serialized_imports})
        except Exception as exc:
            logger.debug(f"Aliases imports snapshot skipped: {type(exc).__name__}")

        try:
            class _SnapshotPolicy:
                def is_reviewer(self, _actor_id: int) -> bool:
                    return True

                def is_admin(self, _actor_id: int) -> bool:
                    return True

                def can_view_all(self, _actor_id: int) -> bool:
                    return True

            old = alias.client.data.aliases
            service = AliasService(
                old.catalog_store,
                policy=_SnapshotPolicy(),
                daily_limit=old.daily_limit,
                pending_limit=old.pending_limit,
            )
            review_page = await service.list_requests(
                actor_id=1, status="pending", after_id=0, limit=30, include_details=False
            )
            sanitized_items = [
                {**item, "can_withdraw": False} if isinstance(item, dict) else item
                for item in (review_page.get("items") or ())
            ]
            items.append(
                {
                    "module": "aliases",
                    "resource_key": "requests:review:pending",
                    "payload": {**review_page, "items": sanitized_items},
                }
            )
            cand_rows = await service.list_candidates(actor_id=1, after_id=0, limit=30)
            metadata = await alias.songs([sid for row in cand_rows for sid in row["song_ids"]])
            for row in cand_rows:
                row["songs"] = [metadata.get(sid) for sid in row["song_ids"]]
                row["stale"] = {str(s["id"]): s["version"] for s in row["songs"] if s} != row["target_versions"]
            items.append(
                {
                    "module": "aliases",
                    "resource_key": "candidates:0",
                    "payload": {
                        "items": cand_rows,
                        "next_cursor": cand_rows[-1]["id"] if cand_rows else 0,
                        "has_more": len(cand_rows) == 30,
                    },
                }
            )
        except Exception as exc:
            logger.debug(f"Aliases review/candidates snapshot skipped: {type(exc).__name__}")
        return items

    from src.plugins.management import snapshot_sync

    snapshot_sync.register_provider("aliases", build_snapshots)
    management.register(Module("aliases", "别名审批", "chiffon_bot", dispatch, authorize))
