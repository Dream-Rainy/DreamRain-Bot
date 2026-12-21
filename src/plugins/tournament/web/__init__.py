"""Tournament web management module."""

from __future__ import annotations

from ..commands.handlers import (
    TourRuntime,
    configure_runtime,
    get_runtime,
    reset_runtime,
)
from .adapter import authorize, dispatch, register

configure_web_runtime = configure_runtime

__all__ = [
    "TourRuntime",
    "authorize",
    "configure_runtime",
    "configure_web_runtime",
    "dispatch",
    "get_runtime",
    "register",
    "reset_runtime",
]
