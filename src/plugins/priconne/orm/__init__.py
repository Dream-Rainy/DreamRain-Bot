"""priconne ORM - 依赖 nonebot-plugin-orm"""

from nonebot import require

require("nonebot_plugin_orm")

from nonebot_plugin_orm import get_session

# Register notification ownership even in workers that only load the PCR identity models.
from src.plugins.platform_adapter import delivery  # noqa: F401
from .models import WinRecord, SL, Subscribe, Tree, Apply, Record
from src.plugin_adapters import storage as entertainment_storage  # Registers UUID merge handlers.
from src import game_account_models  # Register shared game ownership in identity-only workers.
from src import qq_group_members  # noqa: F401
from . import arena

__all__ = [
    "get_session",
    "WinRecord",
    "SL",
    "Subscribe",
    "Tree",
    "Apply",
    "Record",
]
