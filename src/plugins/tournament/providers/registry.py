"""Thread-safe registry for external score sync providers."""

from __future__ import annotations

import threading

from .contracts import ScoreSyncProvider


class ScoreProviderRegistry:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._providers: dict[str, ScoreSyncProvider] = {}

    def register(
        self, provider: ScoreSyncProvider, *, replace: bool = False
    ) -> None:
        provider_id = getattr(provider, "provider_id", None)
        if not isinstance(provider_id, str) or not provider_id.strip():
            raise ValueError("provider_id 必须是非空字符串")
        key = provider_id.strip()
        with self._lock:
            if key in self._providers and not replace:
                raise ValueError(f"拉分插件已注册: {key}")
            self._providers[key] = provider

    def unregister(self, provider_id: str) -> bool:
        key = provider_id.strip()
        with self._lock:
            return self._providers.pop(key, None) is not None

    def get(self, provider_id: str) -> ScoreSyncProvider | None:
        with self._lock:
            return self._providers.get(provider_id.strip())

    def list(self) -> list[ScoreSyncProvider]:
        with self._lock:
            return [self._providers[key] for key in sorted(self._providers)]

    def clear(self) -> None:
        with self._lock:
            self._providers.clear()


_default_registry = ScoreProviderRegistry()


def register_score_provider(
    provider: ScoreSyncProvider, *, replace: bool = False
) -> None:
    _default_registry.register(provider, replace=replace)


def unregister_score_provider(provider_id: str) -> bool:
    return _default_registry.unregister(provider_id)


def get_score_provider(provider_id: str) -> ScoreSyncProvider | None:
    return _default_registry.get(provider_id)


def list_score_providers() -> list[ScoreSyncProvider]:
    return _default_registry.list()


def clear_score_providers() -> None:
    _default_registry.clear()
