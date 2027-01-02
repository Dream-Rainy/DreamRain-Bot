"""Tournament plugin configuration."""

from __future__ import annotations

from pydantic import BaseModel, Field


class TournamentConfig(BaseModel):
    tournament_enabled: bool = True
    tournament_default_timezone: str = "Asia/Shanghai"
    tournament_sync_scheduler_enabled: bool = True
    tournament_sync_poll_interval_seconds: int = Field(default=30, ge=1)


def get_tournament_config() -> TournamentConfig:
    try:
        from nonebot import get_plugin_config

        return get_plugin_config(TournamentConfig)
    except (ValueError, RuntimeError):
        return TournamentConfig()
