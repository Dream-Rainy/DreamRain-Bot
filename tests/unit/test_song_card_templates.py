from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader


@pytest.mark.parametrize(("game", "template", "charts"), [
    ("maimai", "song_info.html", "sd_charts"),
    ("chunithm", "chuni_song_info.html", "standard_charts"),
])
def test_song_card_shows_the_current_constant_when_there_is_no_new_constant(game, template, charts):
    plugin = Path(__file__).resolve().parents[2] / "src/plugins/chiffon_bot"
    env = Environment(loader=FileSystemLoader([
        plugin / "domains" / game / "template", plugin / "shared/render_templates",
    ]))
    chart = {"difficulty": "master", "level": "13", "internalLevelValue": 13.3, "noteCounts": {"total": 420}}
    song = {"id": 1, "title": "Test song", "version": "PRiSM"}

    html = env.get_template(template).render(song_info=song, **{charts: [chart]})

    assert "Test song" in html
    assert ">13.3<" in html
