"""Wiki refresh validation against small local SQLite downloads."""

import sqlite3
from contextlib import closing
from types import SimpleNamespace

import brotli
import pytest


def _wiki_db(path, unit):
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE unit_data (unit_id INTEGER PRIMARY KEY);
            CREATE TABLE unit_skill_data (unit_id INTEGER PRIMARY KEY);
            CREATE TABLE skill_data (skill_id INTEGER PRIMARY KEY);
            CREATE TABLE redeem_unit (unit_id INTEGER PRIMARY KEY);
            CREATE TABLE unique_equipment_enhance_data (equip_slot INTEGER, enhance_level INTEGER);
            CREATE TABLE clan_battle_schedule (clan_battle_id INTEGER, start_time TEXT);
        """)
        db.execute("INSERT INTO unit_data VALUES (?)", (unit,))


@pytest.mark.parametrize("bad_download", ["cn", "jp_supplement"])
async def test_invalid_wiki_download_keeps_previous_region_online(app, tmp_path, monkeypatch, bad_download):
    from src.plugins.kanna_note import download
    from src.plugins.kanna_note.database import PCRDatabase

    # Arrange live databases plus a remote snapshot, with one corrupt download.
    regions = ("cn", "tw", "jp")
    paths = {code: tmp_path / f"{code}.db" for code in (*regions, "jp_supplement", "temp")}
    for path in paths.values():
        if path.stem != "temp":
            _wiki_db(path, 101)
    before = {code: paths[code].read_bytes() for code in regions}
    remote = tmp_path / "remote.db"
    _wiki_db(remote, 202)
    sources = {
        getattr(download.FetchUrl, f"{code}_url").value: (
            b"invalid sqlite" if code == bad_download else remote.read_bytes()
        )
        for code in (*regions, "jp_supplement")
    }
    live = {code: PCRDatabase(str(paths[code])) for code in regions}
    monkeypatch.setattr(download, "FilePath", SimpleNamespace(**{
        f"{code}_db": SimpleNamespace(value=path) for code, path in paths.items()
    }))
    for code, data in live.items():
        monkeypatch.setattr(download, f"{code}_data", data, raising=False)

    async def stream(url):
        yield brotli.compress(sources[url])

    monkeypatch.setattr(download, "download_stream", stream)

    # Act while a reader has already loaded the old version of each database.
    try:
        for data in live.values():
            assert await data.get_all_units_list() == [101]
        await download.update_pcr_database()

        # Assert the failed region stays available and the others switch to the new version.
        failed_region = "jp" if bad_download == "jp_supplement" else bad_download
        assert paths[failed_region].read_bytes() == before[failed_region]
        for code, data in live.items():
            assert await data.get_all_units_list() == ([101] if code == failed_region else [202])
    finally:
        for data in live.values():
            await data.engine.dispose()
