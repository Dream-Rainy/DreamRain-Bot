"""Roster refresh accepts data files and preserves a previously published roster on failure."""

import pytest
import pytest_asyncio


OLD = '''"""Previously downloaded roster"""
UnavailableChara = {1100}
"""Character aliases"""
CHARA_NAME = {1000: ["未知角色"], 1100: ["旧别称"]}
CHARA_PROFILE = {1100: {"name": "旧别称"}}
'''
NEW = '''"""Downloaded roster"""
UnavailableChara = {1100}
"""Character aliases"""
CHARA_NAME = {1000: ["未知角色"], 1100: ["旧别称"], 1109: ["新别称"]}
CHARA_PROFILE = {1109: {"name": "新别称"}}
'''


@pytest_asyncio.fixture
async def roster_store(uuid_storage, tmp_path, monkeypatch):
    from src.plugins.priconne import _pcr_data, chara, pcr_data_runtime, pcr_data_updater

    path = tmp_path / "_pcr_data.py"
    path.write_text(OLD, encoding="utf-8")
    monkeypatch.setattr(pcr_data_runtime, "PCR_DATA_FILE", path)
    monkeypatch.setattr(pcr_data_updater, "PCR_DATA_FILE", path)
    for name, empty in (("CHARA_NAME", {}), ("CHARA_PROFILE", {}), ("UnavailableChara", set())):
        monkeypatch.setattr(_pcr_data, name, empty)
    monkeypatch.setattr(chara, "roster", chara.roster)
    assert pcr_data_runtime.apply_pcr_data_override()
    chara.roster = chara.Roster()
    return chara, pcr_data_updater, path


@pytest.mark.parametrize(("contents", "accepted"), [
    (NEW, True),
    (NEW.replace('"新别称"]', '"新" + "别称"]'), False),
    ("CHARA_NAME = {}", False),
])
async def test_roster_refresh_publishes_only_validated_data(roster_store, monkeypatch, contents, accepted):
    # Arrange a real previous roster and a simulated upstream file.
    from requests import Response
    from src.plugins.priconne.compat.aiorequests import AsyncResponse
    chara, updater, path = roster_store

    async def download(*args, **kwargs):
        reply = Response()
        reply.status_code = 200
        reply.encoding = "utf-8"
        reply._content = contents.encode()
        return AsyncResponse(reply)

    monkeypatch.setattr(updater.aiorequests, "get", download)

    # Act through the same refresh entry used by scheduled updates.
    await updater.pull_chara()

    # Assert aliases and persisted data belong to the same validated roster.
    assert chara.name2id("旧别称") == 1100
    assert chara.name2id("新别称") == (1109 if accepted else 1000)
    assert path.read_text(encoding="utf-8") == (NEW if accepted else OLD)
