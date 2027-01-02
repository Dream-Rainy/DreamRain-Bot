from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest


def test_should_cache_embedding_status_until_file_changes(tmp_path, monkeypatch):
    from src.plugins.chiffon_bot.shared.search import embedding_cache

    # Arrange
    target = tmp_path / "embeddings.jsonl"
    target.write_text(
        json.dumps({"game": "maimai", "song_id": 1, "model": "m1", "vector": [0.1, 0.2]}) + "\n",
        encoding="utf-8",
    )
    read_calls = 0
    original_iter = embedding_cache._iter_lines

    def counting_iter(path):
        nonlocal read_calls
        read_calls += 1
        return original_iter(path)

    monkeypatch.setattr(embedding_cache, "_iter_lines", counting_iter)

    # Act 1: First call reads file; second call hits cache
    first = embedding_cache.embedding_status(target)
    second = embedding_cache.embedding_status(target)

    # Assert 1
    assert first["songs"] == {"maimai": 1}
    assert second == first
    assert read_calls == 1

    # Act 2: File changes -> cache invalidates and re-reads
    target.write_text(
        json.dumps({"game": "maimai", "song_id": 1, "model": "m1", "vector": [0.1, 0.2]}) + "\n"
        + json.dumps({"game": "chunithm", "song_id": 2, "model": "m1", "vector": [0.3, 0.4]}) + "\n",
        encoding="utf-8",
    )
    third = embedding_cache.embedding_status(target)

    # Assert 2
    assert third["songs"] == {"chunithm": 1, "maimai": 1}
    assert read_calls == 2


@pytest.mark.asyncio
async def test_should_coalesce_concurrent_and_timeout_slow_fetch_qq_group_info():
    from src import qq_group_members

    # Arrange: slow/valid bot that records call count
    qq_group_members.clear_cache()
    calls = 0

    class _CoalescedBot:
        self_id = "app-coalesce"

        async def get_group_info(self, *, group_id: str):
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.05)
            return SimpleNamespace(group_name="并发群", group_member_num=42)

    bot = _CoalescedBot()

    # Act 1: 5 concurrent calls for same group -> single upstream call
    results = await asyncio.gather(
        *(qq_group_members.fetch_qq_group_info(bot, "ROOM_1") for _ in range(5))
    )

    # Assert 1
    assert calls == 1
    assert all(r == {"group_name": "并发群", "member_count": 42} for r in results)

    # Act 2: Hanging bot times out cleanly instead of blocking
    class _SlowBot:
        self_id = "app-slow"

        async def get_group_info(self, *, group_id: str):
            await asyncio.sleep(5)
            return SimpleNamespace(group_name="太慢了", group_member_num=1)

    slow_result = await qq_group_members.fetch_qq_group_info(
        _SlowBot(), "ROOM_SLOW", timeout_seconds=0.05
    )

    # Assert 2
    assert slow_result is None


@pytest.mark.asyncio
async def test_should_respect_per_module_periodic_interval_in_snapshot_sync():
    from src.plugins.management.snapshot_sync import SnapshotSync

    # Arrange
    pushed: list[str] = []

    class _Uplink:
        connected = True

        async def push_snapshots(self, items):
            pushed.extend(item["module"] for item in items)
            return True

    sync = SnapshotSync(lambda: _Uplink(), periodic_interval=60.0)
    sync.register_provider(
        "fast",
        lambda _scope: asyncio.sleep(0, result=[{"module": "fast", "resource_key": "k", "payload": {}}]),
        periodic=True,
        periodic_interval=10.0,
    )
    sync.register_provider(
        "slow",
        lambda _scope: asyncio.sleep(0, result=[{"module": "slow", "resource_key": "k", "payload": {}}]),
        periodic=True,
        periodic_interval=300.0,
    )

    # Act: tick at t=15 (only fast is due), then t=320 (both are due)
    await sync.run_due_periodic(now=15.0)
    first_round = list(pushed)
    pushed.clear()
    await sync.run_due_periodic(now=320.0)
    second_round = list(pushed)

    # Assert
    assert first_round == ["fast"]
    assert sorted(second_round) == ["fast", "slow"]


def test_should_throttle_clanbattle_heartbeat_only_snapshot_sync():
    from src.plugins.priconne import clanbattle

    # Arrange
    base = {
        "time": 1000,
        "rank": 50,
        "boss": "1周目 1王",
        "bosses": [{"hp": 6000000}],
        "clan_battle_id": 1080,
        "records_synced_at": 990,
        "record_sync_ok": True,
        "monitor_name": "监控号",
    }
    heartbeat_only = {**base, "time": 1020}
    boss_changed = {**base, "time": 1025, "bosses": [{"hp": 4500000}]}

    # Act & Assert
    assert clanbattle._monitor_snapshot_changed(base, heartbeat_only) is False
    assert clanbattle._monitor_snapshot_changed(base, boss_changed) is True
