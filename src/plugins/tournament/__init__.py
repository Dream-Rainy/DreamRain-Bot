"""General-purpose multi-game tournament plugin."""

from __future__ import annotations

from nonebot import get_driver
from nonebot.plugin import PluginMetadata

from .config import TournamentConfig, get_tournament_config

__plugin_meta__ = PluginMetadata(
    name="赛事系统",
    description="通用多游戏赛事：报名、选游戏、录分、榜单与外置拉分同步",
    usage="发送 /tour help 或 /赛事 help 查看指令",
    config=TournamentConfig,
    type="application",
)

try:
    _driver = get_driver()
except ValueError:
    # Submodules are importable in pure unit tests before NoneBot is initialized.
    _driver = None

if _driver is not None:
    from nonebot import require
    from nonebot.log import logger

    require("nonebot_plugin_orm")
    from .storage import models as _models  # noqa: F401

    if get_tournament_config().tournament_enabled:
        require("src.plugins.management")

        from .commands import handlers as _handlers  # noqa: F401
        from .service import SyncScheduler
        from .web import register as _register_web

        _register_web()

        _scheduler: SyncScheduler | None = None

        @_driver.on_startup
        async def _start_sync_scheduler() -> None:
            global _scheduler
            config = get_tournament_config()
            if (
                not config.tournament_enabled
                or not config.tournament_sync_scheduler_enabled
            ):
                return
            _scheduler = SyncScheduler(
                poll_interval_seconds=config.tournament_sync_poll_interval_seconds
            )
            _scheduler.start()
            logger.info("赛事同步调度器已启动")

        @_driver.on_shutdown
        async def _stop_sync_scheduler() -> None:
            global _scheduler
            if _scheduler is None:
                return
            await _scheduler.stop()
            _scheduler = None
    else:
        logger.info("赛事系统已禁用（tournament_enabled=False），跳过指令与管理端注册")
