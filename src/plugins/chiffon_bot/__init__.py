from __future__ import annotations

import sys
from pathlib import Path

_SRC_ROOT = Path(__file__).resolve().parents[2]
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

from nonebot import get_plugin_config, get_driver, CommandGroup, logger
from nonebot.plugin import PluginMetadata

from .config import Config
from .integrations.lxns.plugin_data import plugin_data

# 确保 DomainAdapter 在命令注册前完成注册
from .domains.maimai import maimai_adapter as _  # noqa: F401
from .domains.chunithm import chunithm_adapter as _  # noqa: F401

from .app.commands.account import register_account_commands
from .app.commands.admin import register_admin_commands
from .app.commands.arcade import register_arcade_commands
from .app.commands.alias import register_alias_commands
from .app.web import register_alias_web
from .app.commands.maimai import register_maimai_commands
from .app.commands.chunithm import register_chunithm_commands
from .app.commands.event import register_suspended_event_commands
from .app.commands.natural_language import register_natural_language_commands
from .integrations.lxns.client import lxns_client
from .shared.search import timing as _timing  # noqa: F401

from .infra.db.connect import init as init_db, close as close_db
from .infra.html_render import _close_render_pages
from .infra.render_warmup import start_render_warmup, stop_render_warmup

__plugin_meta__ = PluginMetadata(
    name="src/plugins/chiffon_bot",
    description="",
    usage="",
    config=Config,
)

plugin_config = get_plugin_config(Config)

plugin_data.headers = {
    'Authorization': plugin_config.lxns_api_key,
}

maimai_group = CommandGroup("mai", prefix_aliases=True, priority=5)
register_maimai_commands(maimai_group)

chuni_group = CommandGroup("chuni", prefix_aliases=True, priority=5)
register_chunithm_commands(chuni_group)

account_group = CommandGroup("acc", prefix_aliases=True, priority=5)
register_account_commands(account_group)

admin_group = CommandGroup("admin", prefix_aliases=True, priority=5)
register_admin_commands(admin_group)

arcade_group = CommandGroup("arcade", prefix_aliases=True, priority=5, block=True)
register_arcade_commands(arcade_group)
register_alias_commands(arcade_group, admin_group)
alias_portal = register_alias_web(arcade_group, plugin_config)

event_group = CommandGroup("event", prefix_aliases=True, priority=5)
register_suspended_event_commands(event_group)

register_natural_language_commands()
driver = get_driver()


@driver.on_startup
async def init():
    await init_db()
    await lxns_client.data.lifecycle.start()
    logger.info("开始初始化乐曲数据...")
    is_updated, msg = await lxns_client.catalog.refresh_song_data(
        defer_if_local_available=True
    )
    lxns_client.catalog.start_auto_sync()
    start_render_warmup()
    if is_updated:
        logger.info(f"乐曲数据初始化完成: {msg}")
    else:
        logger.warning(f"乐曲数据初始化未加载到本地数据: {msg}")


@driver.on_shutdown
async def close():
    if alias_portal:
        await alias_portal.close()
    await stop_render_warmup()
    await _close_render_pages()
    await lxns_client.catalog.stop_auto_sync()
    await lxns_client.sse.stop()
    await lxns_client.data.lifecycle.stop()
    await close_db()
