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
