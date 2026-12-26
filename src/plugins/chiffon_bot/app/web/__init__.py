"""Register the private command for the independent alias editor."""
from __future__ import annotations

from fastapi import HTTPException
from nonebot import get_driver, logger
from nonebot.adapters import Bot, Event, Message
from nonebot.params import CommandArg

from src.plugins.platform_adapter import PlatformContext
from src.plugins.platform_adapter.identity import subjects_for_event
from src.plugin_routing import register_feature
from ...integrations.lxns.client import lxns_client
from ...shared.bot_response import BotResponse
from ..commands._response import finish_with
from .alias_portal import AliasPortal
from .session import EditorSessions


def register_alias_web(group, config):
    if not config.alias_web_enabled:
        return None
    driver = get_driver()
    sessions = EditorSessions(superusers=lambda: driver.config.superusers)
    portal = AliasPortal(lxns_client, sessions)
    _register_management(portal)
    if config.alias_web_relay_url:
        from .relay_bridge import EditorBridge
        portal.relay = EditorBridge(portal, config.alias_web_relay_url, config.alias_web_relay_token)
    editor = group.command("editor")
    register_feature(editor, "aliases", native=True)

    @editor.handle()
    async def _arcade_editor(bot: Bot, event: Event, args: Message = CommandArg()):
        if not portal.relay:
            await finish_with(BotResponse(text="请先配置独立编辑器的 alias_web_relay_url 和 alias_web_relay_token。"))
            return
        context = PlatformContext.from_event(event, bot)
        if not context.is_private:
            await finish_with(BotResponse(text="请私聊机器人获取编辑链接，临时链接不能发在群里。"))
            return
        try:
            if args.extract_plain_text().strip():
                raise ValueError("直接发送 /arcade.editor 获取临时编辑链接，无需其他参数。")
            actor = await lxns_client.alias_actor(bot, event)
            adapter = bot.adapter.get_name().split(maxsplit=1)[0].lower()
            platform_id = event.get_user_id()
            sender = getattr(event, "sender", None)
            label = getattr(sender, "nickname", "") or f"{adapter} · {platform_id}"
            subject = (await subjects_for_event(bot, event)).user
            from src.plugins.management.portal import context_allowed
            identity = dict(user_id=actor, platform_id=platform_id, adapter=adapter, label=str(label)[:128],
                            bot_id=bot.self_id, subject=subject)
            probe = sessions.issue(**identity)
            try:
                if not await context_allowed("chiffon_bot", probe):
                    raise ValueError("别名工作台访问已被禁用")
            finally:
                sessions.revoke(probe.key)
            url = await portal.relay.open(**identity)
            message = f"临时编辑链接（最长一小时）：\n{url}\n打开即可使用。链接相当于你的临时凭证，请勿转发。"
        except (ValueError, HTTPException) as exc:
            message = str(exc.detail) if isinstance(exc, HTTPException) else str(exc)
        except Exception as exc:
            logger.warning(f"Independent editor failed: {type(exc).__name__}")
            message = "无法连接独立编辑器，请检查中继服务、地址和服务密钥。"
        await finish_with(BotResponse(text=message))

    return portal


def _register_management(alias):
    from src.plugins.management import portal as management
    if "aliases" in management.modules:
        return
    from arcade_helper.web import BASE
    from src.plugins.management.portal import Module
    from .relay_bridge import API_PATH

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
                alias.client.identities,
                policy=_SnapshotPolicy(),
                daily_limit=old.daily_limit,
                pending_limit=old.pending_limit,
            )
            review_page = await service.list_requests(
                actor_id=0, status="pending", after_id=0, limit=30, include_details=False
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
            cand_rows = await service.list_candidates(actor_id=0, after_id=0, limit=30)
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
