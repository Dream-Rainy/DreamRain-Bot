from unittest.mock import AsyncMock, Mock

import nonebot
import pytest
from nonebot.adapters.onebot.v11 import Bot as OneBot
from nonebot.adapters.qq import Bot as QQBot

from tests.conftest import load_nonebot_plugin


@pytest.mark.parametrize("onebot_online", [False, True])
async def test_arena_refresh_uses_only_connected_onebot_friends(app, arena_storage, monkeypatch, tmp_path, onebot_online):
    import json
    from src.platform_identity import ProviderKey, resolve
    config = nonebot.get_driver().config
    monkeypatch.setattr(config, "superusers", {"12345"})
    monkeypatch.setattr(config, "data_path", str(tmp_path), raising=False)
    load_nonebot_plugin("src.plugins.nonebot_plugin_pcrjjc", "nonebot_plugin_pcrjjc")
    from src.plugins.nonebot_plugin_pcrjjc import main as arena

    qq = Mock(spec=QQBot, self_id="90001", get_friend_list=AsyncMock(return_value=[]))
    legacy = Mock(spec=OneBot, self_id="90002", get_friend_list=AsyncMock(return_value=[{"user_id": 12345}]))
    bots = nonebot.get_bots()
    monkeypatch.setitem(bots, qq.self_id, qq)
    if onebot_online:
        monkeypatch.setitem(bots, legacy.self_id, legacy)
    from src.plugins.nonebot_plugin_pcrjjc import subscriptions
    path = tmp_path / "binds.json"
    path.write_text(json.dumps({"arena_bind": {"12345": dict(notice_on=True, private=True, gid=0,
                    pcrid=[1000000000001], noticeType=[11010], pcrName=["昵称"])}}))
    await subscriptions.import_legacy(path)
    async with arena_storage.begin() as db:
        owner = await resolve(db, ProviderKey.onebot("user", "12345"))

    await arena.renew_friend_list()

    qq.get_friend_list.assert_not_awaited()
    assert legacy.get_friend_list.await_count == int(onebot_online)
    assert (await subscriptions.view(owner)).enabled is True
