"""Maintenance commands through real QQ and OneBot matchers."""

import json

import pytest

from tests.conftest import load_nonebot_plugin
from tests.fixtures.qq import qq_message
from tests.nonebot.test_arcade_queries import _group_event
from tests.nonebot.test_binding_only_groups import onebot_wire
from tests.nonebot.test_priconne_reports import _legacy_matcher


@pytest.mark.parametrize(("group", "superusers", "allowed"), [
    (False, {"qq:test-app:000123"}, True),
    (False, {"qq:other-app:000123", "000123"}, False),
    (True, {"qq:test-app:member-A", "member-A"}, False),
])
async def test_update_status_is_available_to_the_current_app_in_friend_chat(
    app, loaded_chiffon_bot, qq_transport, monkeypatch, group, superusers, allowed,
):
    # Arrange a status query, which never starts a refresh.
    bot, requests = qq_transport
    monkeypatch.setattr(bot.config, "superusers", superusers)
    event = qq_message(group, "/admin update status")
    if group:
        event.author.member_role = "owner"

    # Act.
    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(bot, event)

    # Assert that group ownership and other apps do not grant access.
    replies = [(path, body["content"]) for path, body in requests if path.endswith("/messages")]
    if allowed:
        [reply] = replies
        assert reply[0] == "/v2/users/000123/messages"
        assert reply[1] == "还没有曲库同步结果。"
    else:
        assert replies == []


@pytest.mark.parametrize(("argument", "expected"), [
    ("pending", "暂无待审核搜索候选。"),
    ("import no-such-file.jsonl", "官方私聊只开放只读搜索诊断"),
])
async def test_search_admin_exposes_only_read_only_actions_in_qq(
    app, loaded_chiffon_bot, qq_transport, monkeypatch, tmp_path, argument, expected,
):
    # Arrange an empty audit file and a valid official application operator.
    bot, requests = qq_transport
    monkeypatch.setattr(bot.config, "superusers", {"qq:test-app:000123"})
    monkeypatch.setenv("SONG_SEARCH_AUDIT_PATH", str(tmp_path / "empty.jsonl"))
    event = qq_message(False, f"/admin.search {argument}")

    # Act.
    async with app.test_matcher(list(loaded_chiffon_bot.matcher)) as ctx:
        ctx.receive_event(bot, event)

    # Assert the response uses the private conversation and reports the right action.
    [(path, body)] = requests
    assert path == "/v2/users/000123/messages"
    text = body["markdown"]["content"] if body.get("msg_type") == 2 else body["content"]
    assert expected in text


async def test_official_admin_can_query_wiki_status_without_starting_a_download(app, qq_transport, monkeypatch):
    # Arrange an app-scoped admin asking about a fresh process.
    bot, requests = qq_transport
    monkeypatch.setattr(bot.config, "superusers", {"qq:test-app:000123"})
    plugin = load_nonebot_plugin("src.plugins.kanna_note", "kanna_note")

    # Act.
    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(bot, qq_message(False, "wiki更新状态"))

    # Assert.
    [(path, body)] = requests
    assert path == "/v2/users/000123/messages"
    assert body["content"] == "还没有 Wiki 更新结果。"


async def test_official_admin_can_export_a_monitor_snapshot(app, qq_transport, uuid_storage, tmp_path, monkeypatch):
    from src.platform_identity import ProviderKey, resolve
    from src.plugins.priconne import clanbattle, monitor_accounts

    # Arrange a known monitor in an isolated store and an authorized friend chat.
    bot, requests = qq_transport
    monkeypatch.setattr(bot.config, "superusers", {"qq:test-app:000123"})
    monkeypatch.setattr(clanbattle, "run_path", str(tmp_path / "rungroup.json"))
    async with uuid_storage.begin() as db:
        room = await resolve(db, ProviderKey.onebot("group", "456"))
        owner = await resolve(db, ProviderKey.onebot("user", "123"))
    monkeypatch.setenv("PRICONNE_CREDENTIAL_KEY", "test-key")
    await monitor_accounts.bind(owner, {}, "901", "fixture-access-token")
    await monitor_accounts.configure(room, owner, 42, "10000")

    # Act.
    async with app.test_matcher(_legacy_matcher(clanbattle.cache_run_groups)) as ctx:
        ctx.receive_event(bot, qq_message(False, "缓存运行群"))

    # Assert the export is local and contains the same monitor and period.
    [(path, body)] = requests
    assert path == "/v2/users/000123/messages"
    assert "已导出 1 个群的监控快照" in body["content"]
    export = json.loads((tmp_path / "rungroup-uuid.json").read_text())
    assert set(export) == {room} and export[room]["period"] == 42
    assert export[room]["owner"] == owner and export[room]["wanted"] is True


@pytest.mark.parametrize("command", ["启用肃正协议", "update_device_id", "priconne.captcha"])
async def test_legacy_sensitive_maintenance_requires_superuser(
    app, onebot_wire, uuid_storage, monkeypatch, tmp_path, command,
):
    from src.plugins.priconne import pcrclient

    # Arrange isolated database and device storage for the existing legacy matchers.
    bot = onebot_wire.bot
    monkeypatch.setattr(bot.config, "superusers", {"99999"})
    device_file = tmp_path / "device.json"
    monkeypatch.setattr(pcrclient, "DEVICE_FILE", device_file)
    event = _group_event(command, 71)
    event.group_id = 457  # This group's OneBot handles business commands.

    # Act.
    async with app.test_matcher() as ctx:
        ctx.receive_event(bot, event)

    # Assert an ordinary member cannot invoke the operation.
    assert onebot_wire.sent == [] and not device_file.exists()



@pytest.mark.parametrize(("group", "superusers", "allowed"), [
    (False, {"qq:test-app:000123"}, True),
    (False, {"qq:other-app:000123", "000123"}, False),
    (True, {"qq:test-app:member-A", "member-A"}, False),
])
async def test_roster_status_requires_an_app_superuser_in_friend_chat(
    app, arena_storage, seeded_song_db, qq_transport, monkeypatch, group, superusers, allowed,
):
    # Arrange an official friend or group event with the configured role.
    bot, requests = qq_transport
    monkeypatch.setattr(bot.config, "superusers", superusers)
    event = qq_message(group, "/花名册更新状态")
    if group:
        event.author.member_role = "owner"

    # Act.
    async with app.test_matcher() as ctx:
        ctx.receive_event(bot, event)

    # Assert the first status request returns only to the authorized friend.
    observed = [(path, body["content"]) for path, body in requests if path.endswith("/messages")]
    assert observed == ([("/v2/users/000123/messages", "还没有角色花名册更新结果。")] if allowed else [])


@pytest.fixture
def maintenance_chat(app, qq_transport, onebot_wire, monkeypatch):
    from nonebot.adapters.onebot.v11 import Message, PrivateMessageEvent

    qq, requests = qq_transport
    old = onebot_wire.bot
    monkeypatch.setattr(qq.config, "superusers", {"qq:test-app:000123", "qq:test-app:000124", "123", "124"})

    async def send(command, *, protocol="qq", user=123, kind="friend"):
        if protocol == "qq":
            bot = qq
            event = qq_message(kind == "group", command)
            if kind == "group":
                event.author.member_role = "owner"
            else:
                event.author.user_openid = f"{user:06d}"
            before = len(requests)
        else:
            bot = old
            if kind == "group":
                event = _group_event(command, 71)
                event.group_id = 457
                event.sender.role = "owner"
            else:
                event = PrivateMessageEvent(time=1, self_id=10000, post_type="message", sub_type=kind,
                                            user_id=user, message_type="private", message_id=71, message=Message(command),
                                            raw_message=command, font=0, sender={"user_id": user})
            before = len(onebot_wire.sent)
        async with app.test_matcher() as ctx:
            ctx.receive_event(bot, event)
        if protocol == "qq":
            return [body["content"] for path, body in requests[before:] if path.endswith("/messages")]
        return [str(body["message"]) for _, body in onebot_wire.sent[before:] if body.get("message_type") == "private"]

    return send


def confirmation_code(reply):
    import re

    (text,) = reply
    return re.search(r" 确认 ([A-Za-z0-9_-]{8,})$", text)[1]


@pytest.mark.parametrize("protocol", ["qq", "onebot"])
async def test_should_update_device_only_after_same_superuser_confirms_in_friend_chat(
    maintenance_chat, uuid_storage, tmp_path, monkeypatch, protocol,
):
    from src.plugins.priconne import pcrclient

    # Arrange an existing device file outside the running instance.
    path = tmp_path / "device.json"
    path.write_text('{"DEVICE-ID":"fixture-previous","other":"keep"}')
    monkeypatch.setattr(pcrclient, "DEVICE_FILE", path)
    original = path.read_bytes()

    # Act through the group, the private preview, another superuser and the original session.
    await maintenance_chat("update_device_id", protocol="onebot", kind="group")
    assert path.read_bytes() == original
    code = confirmation_code(await maintenance_chat("update_device_id", protocol=protocol))
    assert path.read_bytes() == original
    command = f"update_device_id 确认 {code}"
    wrong = await maintenance_chat(command, protocol=protocol, user=124)
    assert path.read_bytes() == original
    outcome = await maintenance_chat(command, protocol=protocol)
    changed = json.loads(path.read_text())
    replay = await maintenance_chat(command, protocol=protocol)

    # Assert the file was updated once and the operation still takes effect on startup.
    assert wrong == replay == ["确认码无效或已过期，请重新预览。"]
    assert outcome == ["自动报刀更新设备id成功！重启bot生效新设备id"]
    assert changed["DEVICE-ID"] != "fixture-previous" and changed["other"] == "keep"
    assert json.loads(path.read_text()) == changed


async def test_should_clear_only_the_confirmed_group_after_its_monitor_is_stopped(
    maintenance_chat, seeded_song_db, uuid_storage, monkeypatch,
):
    from sqlalchemy import select

    from src.platform_identity import ProviderKey, merge_verified, resolve
    from src.qq_identity import OfficialIdentity
    from src.plugins.priconne import monitor_accounts as accounts
    from src.plugins.priconne.orm.models import Record, Subscribe

    # Arrange one target group, including a late legacy row, and one unrelated group.
    monkeypatch.setenv("PRICONNE_CREDENTIAL_KEY", "fixture")
    async with uuid_storage.begin() as db:
        old_key = ProviderKey.onebot("group", "778899")
        room = await merge_verified(db, old_key, ProviderKey.official(OfficialIdentity("test-app", "", "group-007"), "group"))
        other = await resolve(db, ProviderKey.onebot("group", "990011"))
        owner = await resolve(db, ProviderKey.onebot("user", "123"))
        for key in (room, "778899", other):
            fields = {column.name: 0 for column in Record.__table__.columns if column.name != "id"}
            fields.update(group_id=key, name="测试成员", boss="1", settlement=None)
            db.add(Record(**fields))
        for key in (room, other):
            db.add(Subscribe(group_uuid=key, user_uuid=owner, boss=1, lap=2, text="测试预约"))
    await accounts.bind(owner, {}, "101", "fixture")
    await accounts.configure(room, owner, 42, "10000")
    command = f"启用肃正协议 {room}"

    # Act, requiring an inactive monitor and a fresh preview when new records appear.
    denied = await maintenance_chat(command)
    await accounts.cancel(room, owner, admin=True)
    code = confirmation_code(await maintenance_chat(command))
    async with uuid_storage.begin() as db:
        db.add(Subscribe(group_uuid=room, user_uuid=owner, boss=2, lap=2, text="新预约"))
    stale = await maintenance_chat(f"{command} 确认 {code}")
    async with uuid_storage() as db:
        before = sorted(await db.scalars(select(Record.group_id)))
    code = confirmation_code(await maintenance_chat(command))
    result = await maintenance_chat(f"{command} 确认 {code}")

    # Assert the confirmed scope includes both storage formats and only this group.
    assert denied == ["该群出刀监控仍处于启用状态。请先停止监控再预览。"]
    assert stale == ["会战数据范围已变化，请重新预览。"]
    assert before == sorted([room, "778899", other])
    assert result == ["已清理指定群的会战数据。"]
    async with uuid_storage() as db:
        assert list(await db.scalars(select(Record.group_id))) == [other]
        assert list(await db.scalars(select(Subscribe.group_uuid))) == [other]


async def test_should_stop_and_notify_only_the_previewed_monitors_that_remain_offline(
    maintenance_chat, seeded_song_db, uuid_storage, onebot_wire, monkeypatch,
):
    import time
    import nonebot

    from src.platform_identity import ProviderKey, resolve
    from src.plugins.priconne import monitor_accounts as accounts

    # Arrange an expired monitor and a second still-leased monitor.
    monkeypatch.setenv("PRICONNE_CREDENTIAL_KEY", "fixture")
    monkeypatch.setitem(nonebot.get_bots(), onebot_wire.bot.self_id, onebot_wire.bot)
    async with uuid_storage.begin() as db:
        owner = await resolve(db, ProviderKey.onebot("user", "123"))
        expired, active = [await resolve(db, ProviderKey.onebot("group", number)) for number in ("457", "458")]
    await accounts.bind(owner, {}, "101", "fixture")
    for room in (expired, active):
        await accounts.configure(room, owner, 42, onebot_wire.bot.self_id)
    await accounts.claim(expired, 42, now=1)
    await accounts.claim(active, 42, now=int(time.time()))

    # Act. The first target recovers before confirmation. Make the next preview after it expires again.
    code = confirmation_code(await maintenance_chat("提醒掉线"))
    assert (await accounts.monitor_for(expired)).wanted and onebot_wire.sent == []
    recovered = await accounts.claim(expired, 42, now=int(time.time()))
    stale = await maintenance_chat(f"提醒掉线 确认 {code}")
    await accounts.cancel(expired, owner, admin=True)
    await accounts.configure(expired, owner, 42, onebot_wire.bot.self_id)
    code = confirmation_code(await maintenance_chat("提醒掉线"))
    result = await maintenance_chat(f"提醒掉线 确认 {code}")

    # Assert stale confirmation leaves the active worker intact and the fresh one sends once.
    assert recovered is not None and stale == ["过期监控范围已变化，请重新预览。"]
    assert result == ["已停止 1 个过期监控，已通知 1 个群。"]
    assert (await accounts.monitor_for(expired)).wanted is False
    assert (await accounts.monitor_for(active)).wanted is True
    assert [body["group_id"] for _, body in onebot_wire.sent] == [457]


async def test_should_delete_only_the_previewed_arena_subscriptions_after_confirmation(
    maintenance_chat, arena_storage, seeded_song_db,
):
    from src.platform_identity import ProviderKey, resolve
    load_nonebot_plugin("src.plugins.nonebot_plugin_pcrjjc", "nonebot_plugin_pcrjjc")
    from src.plugins.nonebot_plugin_pcrjjc import subscriptions as store

    # Arrange two owners in the existing UUID store.
    async with arena_storage.begin() as db:
        room = await resolve(db, ProviderKey.onebot("group", "789"))
        target, other = [await resolve(db, ProviderKey.onebot("user", number)) for number in ("123456", "234567")]
    await store.add(target, room, 1000000000001, "测试甲", limit=2)
    await store.add(other, room, 1000000000002, "测试乙", limit=2)

    # Act using the known old account, then refresh the preview using its UUID.
    old_command = "pcrjjc删除绑定 123456"
    code = confirmation_code(await maintenance_chat(old_command))
    assert len((await store.view(target)).entries) == 1
    await store.rename(target, 1, "已更新")
    stale = await maintenance_chat(f"{old_command} 确认 {code}")
    assert len((await store.view(target)).entries) == 1
    command = f"pcrjjc删除绑定 {target}"
    code = confirmation_code(await maintenance_chat(command))
    result = await maintenance_chat(f"{command} 确认 {code}")

    # Assert only the confirmed user's current subscriptions are deleted.
    assert stale == ["竞技场订阅已变化，请重新预览。"]
    assert result == ["删除成功！已删除 1 条竞技场订阅。"]
    assert await store.view(target) is None
    assert [entry.uid for entry in (await store.view(other)).entries] == [1000000000002]


async def test_should_clear_render_cache_from_official_friend_chat(
    loaded_chiffon_bot, maintenance_chat, tmp_path, monkeypatch,
):
    from src.plugins.chiffon_bot.infra import html_render

    # Arrange a temporary home for the existing cache invalidation files.
    monkeypatch.setattr(html_render, "_BACKGROUND_CACHE_DIR", tmp_path)
    monkeypatch.chdir(tmp_path)

    # Act.
    replies = await maintenance_chat("/admin clean")

    # Assert that both game caches were invalidated and a receipt was sent.
    assert len(replies) == 1 and replies[0].startswith("已清除以下 domain 的图片缓存")
    assert len(list(tmp_path.iterdir())) == 2


async def test_should_control_existing_captcha_mode_from_official_friend_chat(maintenance_chat, uuid_storage):
    from src.plugins.priconne import captcha

    # Arrange the existing mode without running any login or external verifier.
    before = captcha.is_captcha_auto_enabled()
    captcha.set_captcha_auto(True)
    try:
        # Act.
        replies = await maintenance_chat("/priconne captcha 手动")
        status = await maintenance_chat("/priconne.captcha")
    finally:
        captcha.set_captcha_auto(before)

    # Assert both the action receipt and the new status.
    assert replies == [
        "旧登录入口已切换为手动。\n"
        "会战账号如需验证，请持有人前往管理后台「个人工具 → 公主连结会战」提交验证码，或在处理本次登录的 Bot 好友私聊发送 /priconne.validate。"
    ]
    assert status == [
        "旧登录入口过码模式为手动。\n"
        "当前 Bot 有 0 项会战账号待本人验证。\n"
        "会战账号如需验证，请持有人前往管理后台「个人工具 → 公主连结会战」提交验证码，或在处理本次登录的 Bot 好友私聊发送 /priconne.validate。"
    ]


async def test_should_count_only_current_bot_unanswered_active_captcha_tasks(
    maintenance_chat, uuid_storage,
):
    from src.platform_identity import ProviderKey, resolve
    from src.plugins.priconne import monitor_accounts as accounts

    # Arrange four tasks that differ in application, expiry or submission state.
    async with uuid_storage.begin() as db:
        owner = await resolve(db, ProviderKey.onebot("user", "123"))
    scope = "qq:test-app:private"
    link = "https://example.test/verification"
    active = await accounts.open_challenge(owner, scope, "active", link, ttl=120)
    await accounts.open_challenge(owner, "qq:other-app:private", "other-app", link, ttl=120)
    submitted = await accounts.open_challenge(owner, scope, "submitted", link, ttl=120)
    await accounts.answer_challenge(owner, scope, submitted, "fixture-proof")
    await accounts.open_challenge(owner, scope, "expired", link, ttl=0)

    # Act.
    [status] = await maintenance_chat("/priconne.captcha")

    # Assert.
    assert "当前 Bot 有 1 项会战账号待本人验证。" in status.splitlines()
    assert active not in status and link not in status


async def test_should_set_onebot_tarot_forwarding_from_official_friend_chat(
    maintenance_chat, seeded_song_db, monkeypatch,
):
    # Arrange the existing forwarding setting without rendering a spread.
    load_nonebot_plugin("src.plugins.nonebot_plugin_tarot", "nonebot_plugin_tarot")
    from src.plugins.nonebot_plugin_tarot.data_source import tarot_manager
    monkeypatch.setattr(tarot_manager, "is_chain_reply", False)

    # Act.
    replies = await maintenance_chat("开启群聊转发")

    # Assert the configured mode and confirmation of what it controls.
    assert replies == ["OneBot 占卜群聊转发模式已开启。"]
    assert tarot_manager.is_chain_reply is True
