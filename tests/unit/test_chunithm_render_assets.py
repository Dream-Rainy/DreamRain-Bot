from __future__ import annotations

from pathlib import Path
from typing import Any


def test_build_chuni_jacket_image_name_branches(loaded_chiffon_bot) -> None:
    from arcade_helper.games.chunithm.data_fetcher import (
        build_chuni_jacket_image_name,
    )

    assert (
        build_chuni_jacket_image_name(8270, "CHU_UI_Jacket_2450.dds")
        == "jacket/CHU_UI_Jacket_2450.png"
    )
    assert (
        build_chuni_jacket_image_name(8270, "jacket/CHU_UI_Jacket_2450.png")
        == "jacket/CHU_UI_Jacket_2450.png"
    )
    assert (
        build_chuni_jacket_image_name(8270)
        == "https://assets2.lxns.net/chunithm/jacket/8270.png"
    )
    assert (
        build_chuni_jacket_image_name(8270, remote_assets_base_url="https://example.test/chuni")
        == "https://example.test/chuni/jacket/8270.png"
    )
    assert build_chuni_jacket_image_name(None) == ""


def test_chuni_music_xml_parser_reads_jaket_file(tmp_path: Path) -> None:
    from arcade_helper.games.chunithm.music_xml_parser import parse_music_xml

    music_xml = tmp_path / "Music.xml"
    music_xml.write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<MusicData>
  <name><id>8270</id><str>Test Song</str></name>
  <jaketFile><path>CHU_UI_Jacket_2450.dds</path></jaketFile>
</MusicData>
""",
        encoding="utf-8",
    )

    parsed = parse_music_xml(music_xml)

    assert parsed is not None
    assert parsed["id"] == 8270
    assert parsed["image_name"] == "jacket/CHU_UI_Jacket_2450.png"


async def test_chuni_song_info_render_uses_chuni_data_asset_root(
    loaded_chiffon_bot,
    monkeypatch,
    tmp_path,
) -> None:
    from arcade_helper.games.chunithm.schemas import ChuniSongData
    from src.plugins.chiffon_bot.domains.chunithm.views import chuni_bg_draw
    from src.plugins.chiffon_bot.infra import html_render

    captured: dict[str, Any] = {}
    monkeypatch.setattr(html_render, '_background_epochs', {})
    monkeypatch.setattr(html_render, '_BACKGROUND_CACHE_DIR', tmp_path / 'backgrounds')

    async def background(root, path, width, height):
        assert root == chuni_bg_draw._CHUNI_ASSETS_DIR
        assert path == "bg_html/X-VERSE-X/X-VERSE-X.html"
        epoch = html_render._background_epoch(root.resolve().as_uri())
        return f"file:///background-{epoch}-{width}x{height}.png"

    async def fake_template_to_pic(**kwargs: Any) -> bytes:
        captured.update(kwargs)
        return kwargs["templates"]["song_info"]["title"].encode()

    monkeypatch.setattr(chuni_bg_draw, "_background_image_uri", background)
    chuni_bg_draw.clear_chuni_song_info_img_cache()
    monkeypatch.setattr(chuni_bg_draw, "template_to_pic", fake_template_to_pic)

    song_data = ChuniSongData(
        id=8270,
        title="セガサターン起動音[H.][Remix]",
        artist="Hiro",
        genre="VARIETY",
        bpm=120,
        version=16,
        image_name="jacket/CHU_UI_Jacket_2450.png",
        difficulties={
            "standard": [
                {
                    "type": "std",
                    "difficulty": "basic",
                    "level": "3",
                    "noteCounts": {"total": 411},
                },
                {
                    "type": "std",
                    "difficulty": "master",
                    "level": "13+",
                    "noteCounts": {"total": 1770},
                },
            ],
            "ultima": [
                {
                    "type": "std",
                    "difficulty": "ultima",
                    "level": "15",
                    "noteCounts": {"total": 2475},
                }
            ],
            "we": [
                {
                    "type": "we",
                    "difficulty": "舞",
                    "level": "☆4",
                    "noteCounts": {"total": 100},
                }
            ]
        },
    )

    img = await chuni_bg_draw.render_chuni_song_info_img(song_data)

    assert img == song_data.title.encode()
    initial_background = captured['templates']['bg_image_url']
    assert captured["template_name"] == "chuni_song_info.html"
    assert captured["pages"]["base_url"] == chuni_bg_draw._template_base_uri
    assert Path(captured["templates"]["base_url"]) == chuni_bg_draw._CHUNI_ASSETS_DIR
    assert captured["templates"]["bg_page_url"] == "bg_html/X-VERSE-X/X-VERSE-X.html"
    assert captured["templates"]["song_info"]["image_name"] == "jacket/CHU_UI_Jacket_2450.png"
    assert [
        chart["difficulty"]
        for chart in captured["templates"]["standard_charts"]
    ] == ["basic", "master", "ultima"]
    assert "jacket_url" not in captured["templates"]["song_info"]
    changed = song_data.model_dump()
    changed['title'] = 'Updated title'
    chuni_bg_draw.clear_chuni_song_info_img_cache()
    assert await chuni_bg_draw.render_chuni_song_info_img(changed) == b'Updated title'
    assert captured['templates']['bg_image_url'] == initial_background
    changed["difficulties"]["standard"] *= 3
    changed["difficulties"]["we"] *= 2
    chuni_bg_draw.clear_chuni_song_info_img_cache()
    assert await chuni_bg_draw.render_chuni_song_info_img(changed) == b'Updated title'
    assert captured['templates']['bg_image_url'] == initial_background.replace('916', '1084')
    assert captured["pages"]["viewport"] == {"width": 1100, "height": 1084}


async def test_should_render_catalog_details_without_a_cover_and_keep_a_same_number_native_card(
    loaded_chiffon_bot, tmp_path, monkeypatch,
):
    from diskcache import Cache
    import re
    from html import unescape
    from arcade_helper.core.song import SongData, SongSheet
    from src.plugins.chiffon_bot.domains.chunithm.views import chuni_bg_draw
    from src.plugins.chiffon_bot.infra import html_render

    # Arrange two distinct songs with the same numeric identifier.
    native = SongData(id=17511, title="本地同号曲")
    catalog = SongData(id=17511, title="1", artist="MOB CHOIR", category="POPS & ANIME",
                       bpm=168, catalog_only=True, difficulties={"standard": [
                           SongSheet(type="standard", difficulty="master", level="13", internalLevelValue=13.2),
                       ]})
    async def browser(*, html, **kwargs):
        return html.encode()

    with Cache(tmp_path / "cards") as cache:
        monkeypatch.setattr(chuni_bg_draw, "_chuni_song_info_img_cache", cache)
        monkeypatch.setattr(html_render, "html_to_pic", browser)
        # Act through the real template and card cache, substituting only the browser.
        native_card = await chuni_bg_draw.render_chuni_song_info_img(native)
        catalog_card = await chuni_bg_draw.render_chuni_song_info_img(catalog)
        native_again = await chuni_bg_draw.render_chuni_song_info_img(native)

    # Assert the identifiers, available difficulty and explicit missing cover on the displayed card.
    html = catalog_card.decode()
    visible = unescape(re.sub(r"<[^>]*>", " ", html))
    assert native_card == native_again and "本地同号曲" in native_card.decode()
    assert "catalog:17511" in visible and "#17511" not in visible
    assert "MOB CHOIR" in visible and "13.2" in visible and "暂无原生 ID" in visible
    assert "暂无封面" in visible and not re.search(r'<img\b[^>]*class="song-jacket"[^>]*src=""', html)
