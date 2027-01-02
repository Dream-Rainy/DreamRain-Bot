from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.plugins.tournament.catalog_bridge import (
    TaskCatalogMetadata,
    build_song_charts,
    resolve_song_jacket_url,
    resolve_task_catalog_metadata,
    song_lookup_command,
)
from src.plugins.tournament.domain.schema import ChartRefSpec, TaskSpec


def test_should_resolve_jacket_urls_for_maimai_chunithm_and_arcade_songs():
    # Arrange
    sites = [
        {
            "gameCode": "sdvx",
            "dataSourceUrl": "https://d12345.cloudfront.net",
        }
    ]

    # Act & Assert
    assert (
        resolve_song_jacket_url("maimai", 10834, "jacket/UI_Jacket_000834.png")
        == "https://assets2.lxns.net/maimai/jacket/834.png"
    )
    assert (
        resolve_song_jacket_url("chunithm", 42, "jacket/0042.png")
        == "https://assets2.lxns.net/chunithm/jacket/42.png"
    )
    assert (
        resolve_song_jacket_url(
            "chunithm", 42, "https://cdn.example/custom.png"
        )
        == "https://cdn.example/custom.png"
    )
    assert (
        resolve_song_jacket_url("sdvx", 55, "cover_55.png", arcade_sites=sites)
        == "https://d12345.cloudfront.net/img/cover/cover_55.png"
    )


def test_should_build_song_charts_and_lookup_command_across_games():
    # Arrange
    song = SimpleNamespace(
        id=834,
        title="テオ",
        artist="Omoi",
        difficulties={
            "dx": [
                SimpleNamespace(
                    type="dx",
                    difficulty="expert",
                    level="12+",
                    level_value=12.7,
                    internal_level_value=12.8,
                    internal_level_value_new=None,
                    note_designer="A",
                ),
                SimpleNamespace(
                    type="dx",
                    difficulty="master",
                    level="14",
                    level_value=14.0,
                    internal_level_value=14.2,
                    internal_level_value_new=14.3,
                    note_designer="B",
                ),
            ]
        },
    )

    # Act
    charts = build_song_charts("maimai", "834", song)

    # Assert
    assert len(charts) == 2
    assert charts[1]["chart_type"] == "dx"
    assert charts[1]["level_index"] == 1
    assert charts[1]["difficulty"] == "MASTER"
    assert charts[1]["level"] == "14"
    assert charts[1]["internal_level"] == 14.3
    assert charts[1]["label"] == "DX MASTER 14 (14.3)"
    assert charts[1]["chart_ref"] == {
        "game_code": "maimai",
        "song_id": "834",
        "chart_type": "dx",
        "level_index": 1,
    }
    assert song_lookup_command("maimai", "834") == "/mai.song 834"
    assert song_lookup_command("chunithm", "12") == "/chuni.song 12"
    assert song_lookup_command("sdvx", "55") == "/arcade.song sdvx 55"


@pytest.mark.asyncio
async def test_should_enrich_task_metadata_from_chart_ref(monkeypatch):
    # Arrange
    from src.plugins.tournament import catalog_bridge

    fake_song = SimpleNamespace(
        id=834,
        title="テオ",
        artist="Omoi",
        bpm=180,
        image_name="jacket/UI_Jacket_000834.png",
        difficulties={
            "dx": [
                SimpleNamespace(
                    type="dx",
                    difficulty="basic",
                    level="6",
                    level_value=6.0,
                    internal_level_value=6.0,
                    internal_level_value_new=None,
                    note_designer=None,
                ),
                SimpleNamespace(
                    type="dx",
                    difficulty="advanced",
                    level="9",
                    level_value=9.0,
                    internal_level_value=9.0,
                    internal_level_value_new=None,
                    note_designer=None,
                ),
                SimpleNamespace(
                    type="dx",
                    difficulty="expert",
                    level="12+",
                    level_value=12.7,
                    internal_level_value=12.8,
                    internal_level_value_new=None,
                    note_designer="A",
                ),
                SimpleNamespace(
                    type="dx",
                    difficulty="master",
                    level="14+",
                    level_value=14.6,
                    internal_level_value=14.7,
                    internal_level_value_new=None,
                    note_designer="B",
                ),
            ]
        },
    )

    async def fake_fetch_songs(refs):
        return {("maimai", "834"): (fake_song, [])}

    monkeypatch.setattr(catalog_bridge, "_fetch_songs_for_refs", fake_fetch_songs)
    task = TaskSpec(
        task_id="t1",
        title="テオ",
        chart_ref=ChartRefSpec(
            game_code="maimai", song_id="834", chart_type="dx", level_index=3
        ),
    )

    # Act
    meta_map = await resolve_task_catalog_metadata([task])

    # Assert
    meta = meta_map["t1"]
    assert isinstance(meta, TaskCatalogMetadata)
    assert meta.title == "テオ"
    assert meta.artist == "Omoi"
    assert meta.chart_label == "DX MASTER 14+ (14.7)"
    assert meta.jacket_url == "https://assets2.lxns.net/maimai/jacket/834.png"
    assert meta.lookup_command == "/mai.song 834"


def test_should_use_arcade_songs_jacket_for_catalog_only_chunithm_and_maimai_songs():
    # Arrange
    sites = [
        {
            "gameCode": "chunithm",
            "dataSourceUrl": "https://d12345.cloudfront.net",
        },
        {
            "gameCode": "maimai",
            "dataSourceUrl": "https://d99999.cloudfront.net",
        },
    ]

    # Act & Assert: catalog_only / catalog:<id> must use arcade-songs CDN, never assets2.lxns.net
    chuni_url = resolve_song_jacket_url(
        "chunithm",
        "catalog:999",
        "jp_cover_999.jpg",
        arcade_sites=sites,
        catalog_only=True,
    )
    assert chuni_url == "https://d12345.cloudfront.net/img/cover/jp_cover_999.jpg"
    assert "assets2.lxns.net" not in (chuni_url or "")

    # Even if catalog_only flag wasn't passed, catalog:<id> prefix alone must never hit LXNS CDN
    chuni_missing = resolve_song_jacket_url(
        "chunithm",
        "catalog:999",
        "",
        arcade_sites=sites,
    )
    assert chuni_missing is None

    maimai_url = resolve_song_jacket_url(
        "maimai",
        "catalog:888",
        "intl_888.png",
        arcade_sites=sites,
        catalog_only=True,
    )
    assert maimai_url == "https://d99999.cloudfront.net/img/cover/intl_888.png"


@pytest.mark.asyncio
async def test_should_fallback_to_lxns_jacket_normalize_std_chart_and_scope_metadata_by_stage_and_track(
    monkeypatch,
):
    from src.plugins.tournament import catalog_bridge

    # Arrange: arcade_sites only lists sdvx (no maimai/chunithm entry)
    other_sites = [{"gameCode": "sdvx", "dataSourceUrl": "https://cdn.example"}]
    song_a = SimpleNamespace(
        id=834,
        title="曲目A",
        artist="Artist A",
        image_name="cover_a.png",
        difficulties={
            "standard": [
                SimpleNamespace(
                    type="standard",
                    difficulty="master",
                    level="14",
                    level_value=14.0,
                    internal_level_value=14.2,
                    internal_level_value_new=None,
                    note_designer=None,
                )
            ]
        },
    )
    song_b = SimpleNamespace(
        id=999,
        title="曲目B",
        artist="Artist B",
        image_name="jacket/UI_Jacket_000999.png",
        difficulties={
            "dx": [
                SimpleNamespace(
                    type="dx",
                    difficulty="master",
                    level="13+",
                    level_value=13.7,
                    internal_level_value=13.8,
                    internal_level_value_new=None,
                    note_designer=None,
                )
            ]
        },
    )

    async def fake_fetch_songs(refs):
        return {
            ("maimai", "834"): (song_a, other_sites),
            ("maimai", "999"): (song_b, other_sites),
        }

    monkeypatch.setattr(catalog_bridge, "_fetch_songs_for_refs", fake_fetch_songs)
    task_a = TaskSpec(
        task_id="t1",
        title="A",
        chart_ref=ChartRefSpec(
            game_code="maimai", song_id="834", chart_type="std", level_index=0
        ),
    )
    task_b = TaskSpec(
        task_id="t1",
        title="B",
        chart_ref=ChartRefSpec(
            game_code="maimai", song_id="999", chart_type="dx", level_index=0
        ),
    )

    # Act
    scoped = await resolve_task_catalog_metadata(
        [("qual", "track_a", task_a), ("qual", "track_b", task_b)]
    )

    # Assert: jacket falls back to LXNS CDN, "std" matches "standard", and both tracks keep distinct metadata
    assert scoped[("qual", "track_a", "t1")].jacket_url == (
        "https://assets2.lxns.net/maimai/jacket/834.png"
    )
    assert scoped[("qual", "track_a", "t1")].chart_label == "STD MASTER 14 (14.2)"
    assert scoped[("qual", "track_b", "t1")].title == "曲目B"
    assert scoped[("qual", "track_b", "t1")].lookup_command == "/mai.song 999"


@pytest.mark.asyncio
async def test_should_preserve_hydrated_maimai_ids_when_public_song_ids_batch_fails(
    monkeypatch,
):
    from src.plugins.tournament import catalog_bridge

    # Arrange: public_song_ids raises, while hydrate_candidates returns true native/catalog_only IDs
    candidates = [
        SimpleNamespace(game_code="maimai", game_song_id=90001, title="Native Song", score=99.0),
        SimpleNamespace(game_code="maimai", game_song_id=90002, title="Intl Song", score=95.0),
    ]
    native_song = SimpleNamespace(
        id=834, title="Native Song", artist="A", image_name="jacket/UI_Jacket_000834.png",
        difficulties={}, catalog_only=False,
    )
    intl_song = SimpleNamespace(
        id=90002, title="Intl Song", artist="B", image_name="intl.png",
        difficulties={}, catalog_only=True,
    )

    class _FakeService:
        async def hydrate_candidates(self, hits):
            return [
                SimpleNamespace(song_id=834, title="Native Song", score=99.0, song_data=native_song),
                SimpleNamespace(song_id=90002, title="Intl Song", score=95.0, song_data=intl_song),
            ]

    class _FakeCatalog:
        service = _FakeService()

        async def search_all(self, q, game_code=None, allow_semantic=False):
            return SimpleNamespace(candidates=candidates, inferred_game="maimai")

        async def public_song_ids(self, pairs):
            raise RuntimeError("public_song_ids db failure")

        async def get_songs_by_ids(self, gc, ids):
            return {}

    fake_client = SimpleNamespace(
        catalog=_FakeCatalog(),
        data=SimpleNamespace(
            catalog=SimpleNamespace(
                arcade_songs=SimpleNamespace(
                    sites=lambda: _async_return(
                        [{"gameCode": "maimai", "dataSourceUrl": "https://cdn.example"}]
                    )
                )
            )
        ),
    )

    async def _async_return(val):
        return val

    monkeypatch.setattr(catalog_bridge, "_get_lxns_client", lambda: fake_client)

    # Act
    result = await catalog_bridge.search_catalog_songs("Song", game_code="maimai")

    # Assert: never leaks raw internal game_song_id 90001 as a native maimai song_id
    song_ids = [item["song_id"] for item in result["items"]]
    assert song_ids == ["834", "catalog:90002"]
    assert result["items"][0]["lookup_command"] == "/mai.song 834"
    assert result["items"][1]["jacket_url"] == "https://cdn.example/intl.png"

