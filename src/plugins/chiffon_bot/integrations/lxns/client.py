"""Bot-side LXNS integration facade."""

from __future__ import annotations

from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from nonebot import get_plugin_config, logger
from pydantic import BaseModel
from nonebot.permission import SUPERUSER
from nonebot.adapters.qq import C2CMessageCreateEvent, GroupMessageCreateEvent
from arcade_helper.core.errors import AccountConflictError
from arcade_helper.storage.tortoise.models import ProviderAccount, User, UserAccount
from tortoise.expressions import Q
from tortoise.transactions import in_transaction
from src.qq_identity import LxnsDefaultChoice, account_identity, official_superuser

from arcade_helper import ArcadeHelperClient
from arcade_helper.integrations.lxns.oauth_client import OauthClient
from arcade_helper.integrations.lxns.sse import SseRelayClient
from arcade_helper.storage.tortoise import TortoiseAccountStore, TortoiseSongStore, TortoiseCatalogStore

from ...config import Config
from ...infra.http import http_client
from .catalog import BotCatalogClient


async def _get_json(*args, **kwargs):
    return await http_client.get_json(*args, **kwargs)


async def _post_json(*args, **kwargs):
    return await http_client.post_json(*args, **kwargs)


class BoundAccountStore(TortoiseAccountStore):
    _oauth_owner = ContextVar("lxns_oauth_owner", default=None)

    @asynccontextmanager
    async def oauth_owner(self, identity):
        """Pin the arcade owner across the external OAuth exchange."""
        if identity.platform not in {"uuid", "qq_official"}:
            yield
            return
        alias = await UserAccount.get(platform=identity.platform, account_key=identity.account_key)
        token = self._oauth_owner.set((alias.account_key, alias.user_id))
        try:
            yield
        finally:
            self._oauth_owner.reset(token)

    async def upsert_provider_account(self, *, identity_platform, identity_account_key,
                                      provider, account_key, account_json, account_name):
        async with in_transaction() as db:
            if identity_platform in {"uuid", "qq_official"}:
                alias = await UserAccount.filter(platform=identity_platform, account_key=identity_account_key).using_db(db).select_for_update().first()
                if not alias:
                    raise AccountConflictError("身份未建档，请重新发起绑定。")
                uid = alias.user_id
                expected = self._oauth_owner.get()
                if expected is not None and expected != (identity_account_key, uid):
                    raise AccountConflictError("授权期间账号归属已改变，请重新发起绑定。")
                if account_name == f"lxns_user_{identity_account_key}":
                    account_name = f"lxns_user_{uid}"
            else:
                uid = await self.ensure_user_for_platform(platform=identity_platform, account_key=identity_account_key)
            await User.filter(id=uid).using_db(db).select_for_update().get()
            # Historic OAuth keys can be token-derived. Match the game and its code
            # before choosing the row that will receive the credentials.
            if provider == "lxns":
                match = Q(account_key=account_key)
                for game in ("maimai", "chunithm"):
                    field = f"{game}_friend_code"
                    if code := account_json.get(field):
                        match |= Q(account_key=f"{game}:{code}") | Q(**{f"game_profile__{field}": str(code)})
                keys = await ProviderAccount.filter(match, provider=provider).using_db(db).values_list("account_key", flat=True)
                if len(keys) > 1:
                    raise AccountConflictError("游戏资料对应多个旧 LXNS 账号，请联系管理员核验。")
                if keys:
                    account_key = keys[0]
            accounts = ProviderAccount.filter(user_id=uid, provider=provider).using_db(db)
            choose_default = provider == "lxns" and await LxnsDefaultChoice.filter(owner_id=uid).using_db(db).exists()
            row, _ = await ProviderAccount.get_or_create(
                provider=provider, account_key=account_key, using_db=db,
                defaults={"user_id": uid, "account_name": account_name, "account_json": {}, "is_default": False},
            )
            if row.user_id != uid:
                raise AccountConflictError("该 LXNS 账号已绑定其他用户。")
            result = await super().upsert_provider_account(identity_platform=identity_platform,
                identity_account_key=identity_account_key, provider=provider, account_key=account_key,
                account_json=account_json, account_name=account_name)
            if choose_default:
                await accounts.filter(is_default=True).update(is_default=False)
                from dataclasses import replace
                return replace(result, is_default=False)
            return result

    async def _default_provider_account_for_identity(self, *, identity_platform, identity_account_key, provider):
        owner = await UserAccount.get_or_none(platform=identity_platform, account_key=identity_account_key)
        if provider == "lxns" and owner and await LxnsDefaultChoice.filter(owner_id=owner.user_id).exists():
            raise AccountConflictError("有多个待选择的游戏账号，请用 /acc.list 查看，再用 /acc.default set <账号> 确认。")
        return await super()._default_provider_account_for_identity(identity_platform=identity_platform,
            identity_account_key=identity_account_key, provider=provider)

    async def set_default_provider_account(self, *, identity_platform, identity_account_key, provider, account_key):
        async with in_transaction() as db:
            alias = await UserAccount.filter(platform=identity_platform, account_key=identity_account_key).using_db(db).select_for_update().first()
            if alias:
                await User.filter(id=alias.user_id).using_db(db).select_for_update().get()
            if not alias or not await ProviderAccount.filter(user_id=alias.user_id, provider=provider, account_key=account_key).using_db(db).exists():
                raise AccountConflictError("请选择 /acc.list 中属于自己的账号。")
            await super().set_default_provider_account(identity_platform=identity_platform, identity_account_key=identity_account_key,
                provider=provider, account_key=account_key)
            if provider == "lxns":
                await LxnsDefaultChoice.filter(owner_id=alias.user_id).using_db(db).delete()

    async def delete_provider_accounts(self, *, identity_platform, identity_account_key, provider):
        async with in_transaction() as db:
            alias = await UserAccount.filter(platform=identity_platform, account_key=identity_account_key).using_db(db).select_for_update().first()
            if alias:
                await User.filter(id=alias.user_id).using_db(db).select_for_update().get()
                if provider == "lxns":
                    await LxnsDefaultChoice.filter(owner_id=alias.user_id).using_db(db).delete()
            return await super().delete_provider_accounts(identity_platform=identity_platform,
                identity_account_key=identity_account_key, provider=provider)

    async def pending_choices(self, identity):
        alias = await UserAccount.get(platform=identity.platform, account_key=identity.account_key)
        if not await LxnsDefaultChoice.filter(owner_id=alias.user_id).exists():
            return []
        return await ProviderAccount.filter(user_id=alias.user_id, provider="lxns").order_by("id").values_list(
            "account_key", "game_profile__maimai_friend_code")


def resolve_default_oauth_redirect_uri(
    *,
    explicit_redirect_uri: str,
    oauth_relay_url: str,
    management_enabled: bool,
    management_relay_url: str,
) -> str:
    """Resolve LXNS OAuth redirect_uri, falling back to management /callback when enabled."""
    explicit = str(explicit_redirect_uri or "").strip()
    if explicit:
        return explicit
    if str(oauth_relay_url or "").strip():
        return ""
    if not management_enabled:
        return ""
    parsed = urlsplit(str(management_relay_url or "").strip())
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return urlunsplit((parsed.scheme, parsed.netloc, "/callback", "", ""))
    return ""


class _ManagementOAuthFallbackConfig(BaseModel):
    management_web_enabled: bool = False
    management_web_relay_url: str = ""


class BotLxnsClient:
    """Single bot-wired entrypoint for LXNS data, OAuth, SSE, and storage."""

    def __init__(self) -> None:
        self._config = get_plugin_config(Config)
        try:
            mgmt_cfg = get_plugin_config(_ManagementOAuthFallbackConfig)
            mgmt_enabled = bool(mgmt_cfg.management_web_enabled)
            mgmt_relay_url = str(mgmt_cfg.management_web_relay_url or "")
        except Exception:
            mgmt_enabled = False
            mgmt_relay_url = ""
        resolved_redirect_uri = resolve_default_oauth_redirect_uri(
            explicit_redirect_uri=getattr(self._config, "lxns_oauth_redirect_uri", ""),
            oauth_relay_url=getattr(self._config, "lxns_oauth_relay_url", ""),
            management_enabled=mgmt_enabled,
            management_relay_url=mgmt_relay_url,
        )
        self.accounts = BoundAccountStore()
        self.songs = TortoiseSongStore(logger=logger)
        self.identities = TortoiseCatalogStore(enable_aliases=True)
        self._alias_grant = ContextVar('alias_event_grant', default=None)
        self.data = ArcadeHelperClient(
            http_get_json=_get_json,
            http_post_json=_post_json,
            ingame_data_base_dir=self._config.ingame_data_base_dir,
            lxns_base_url=getattr(self._config, "lxns_base_url", "https://maimai.lxns.net"),
            headers={},
            logger=logger,
            lxns_client_id=getattr(self._config, "lxns_client_id", ""),
            lxns_client_secret=getattr(self._config, "lxns_client_secret", ""),
            lxns_oauth_redirect_uri=resolved_redirect_uri,
            lxns_oauth_scope=getattr(self._config, "lxns_oauth_scope", ""),
            lxns_oauth_state_ttl_seconds=getattr(self._config, "lxns_oauth_state_ttl_seconds", 600),
            lxns_oauth_relay_url=getattr(self._config, "lxns_oauth_relay_url", ""),
            account_store=self.accounts,
            song_store=self.songs,
            catalog_store=self.identities,
            alias_policy=self._alias_policy,
            local_data_dir=Path("data") / "chiffon_bot" / "arcade-helper",
        )
        if self.data.lxns.oauth is None:
            raise RuntimeError("LXNS OAuth client was not initialized")

        self.lxns = self.data.lxns
        self.maimai = self.data.maimai
        self.chunithm = self.data.chunithm
        self.oauth: OauthClient = self.data.lxns.oauth
        self.sse = SseRelayClient(
            relay_url=getattr(self._config, "lxns_oauth_relay_url", ""),
            relay_token=getattr(self._config, "lxns_oauth_relay_token", ""),
            logger=logger,
        )
        self.catalog = BotCatalogClient(
            self.data,
            song_store=self.songs,
            logger=logger,
            auto_sync_enabled=getattr(self._config, "song_data_auto_sync_enabled", True),
            auto_sync_interval_seconds=getattr(self._config, "song_data_auto_sync_interval_seconds", 86400),
            auto_sync_startup_delay_seconds=getattr(
                self._config,
                "song_data_auto_sync_startup_delay_seconds",
                300,
            ),
        )

    def _alias_policy(self, user_id: int, action: str, game_code: str | None) -> bool:
        grant = self._alias_grant.get()
        return grant is not None and grant[0] == user_id and (action == "submit" or grant[1])

    async def alias_actor(self, bot, event) -> int:
        identity = await account_identity(bot, event)
        owner = await UserAccount.get(platform=identity.platform, account_key=identity.account_key)
        self._alias_grant.set((owner.user_id, await alias_admin(bot, event)))
        return owner.user_id


async def alias_admin(bot, event) -> bool:
    if isinstance(event, (GroupMessageCreateEvent, C2CMessageCreateEvent)):
        return official_superuser(bot, event)
    return bool(await SUPERUSER(bot, event))


lxns_client = BotLxnsClient()

__all__ = ["BotLxnsClient", "lxns_client"]
