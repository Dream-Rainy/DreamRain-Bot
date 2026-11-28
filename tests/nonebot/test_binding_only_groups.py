from types import SimpleNamespace

import nonebot
import pytest
from nonebot.adapters.onebot.v11 import Adapter, Bot, GroupDecreaseNoticeEvent, GroupMessageEvent, Message, PrivateMessageEvent

from tests.nonebot.test_arcade_queries import _group_event


@pytest.fixture
def onebot_wire(app, monkeypatch):
    from src.bootstrap import OnebotAdapter

    bot = Bot(OnebotAdapter(nonebot.get_driver()), "10000")
    members = {456: [123, 22222], 457: [123]}
    sent = []

    async def transport(adapter, caller, api, **data):
        if api == "get_group_member_list":
            return [{"user_id": member} for member in members[int(data["group_id"])]]
        if api.startswith("send_"):
            sent.append((api, data))
            return {"message_id": 72}
        raise NotImplementedError(api)

    monkeypatch.setattr(Adapter, "_call_api", transport)
    monkeypatch.setattr(bot.config, "openid_official_uins", {"app": "22222"}, raising=False)
    return SimpleNamespace(bot=bot, members=members, sent=sent)


async def test_should_run_legacy_handlers_only_in_groups_served_by_onebot(app, seeded_song_db, onebot_wire):
    from src.qq_identity import GroupBinding

    # Arrange a late-registered plugin, an unverified shared group and an explicit OneBot route.
    processed = []
    legacy = nonebot.on_message(priority=1)

    @legacy.handle()
    async def handle(event: GroupMessageEvent):
        processed.append(event.group_id)

    await GroupBinding.create(app_id="app", group_openid="official", legacy_group="458", delivery="qq")
    await GroupBinding.create(app_id="app", group_openid="manual", legacy_group="459", delivery="onebot")
    onebot_wire.members[459] = [22222]
    try:
        async with app.test_matcher(legacy) as ctx:
            for room in (456, 457, 458, 459):
                event = _group_event("ordinary", room)
                event.group_id = room
                ctx.receive_event(onebot_wire.bot, event)
        assert processed == [457, 459]
        assert await GroupBinding.filter(legacy_group="456").count() == 0
    finally:
        legacy.destroy()


async def test_shared_group_allows_a_group_binding_request_without_running_other_handlers(
    app, seeded_song_db, loaded_openid, onebot_wire,
):
    import re
    from src.qq_identity import OfficialIdentity

    room = OfficialIdentity("app", "member", "official").room
    event = _group_event("/openid group-bind " + room, 27)
    event.sender.role = "admin"
    other_results = []
    other = nonebot.on_message(priority=1)

    @other.handle()
    async def ordinary():
        other_results.append("ran")

    try:
        async with app.test_matcher([other, *loaded_openid.matcher]) as ctx:
            ctx.receive_event(onebot_wire.bot, event)
        (api, response), = onebot_wire.sent
        assert (api, response["group_id"], other_results) == ("send_msg", 456, [])
        assert re.fullmatch(r"请在原群向官方 Bot 发送 /openid group-confirm [A-Za-z0-9_-]{24}，并原生 @ 旧 Bot。", str(response["message"]))
    finally:
        other.destroy()


async def test_should_resume_ordinary_sends_after_the_pinned_official_leaves(app, seeded_song_db, onebot_wire):
    from src.plugins.platform_adapter.sender import PushDisabled

    bot = onebot_wire.bot
    with pytest.raises(PushDisabled):
        await bot.send_msg(message_type="group", group_id=456, message="scheduled")
    onebot_wire.members[456].remove(22222)
    notice = GroupDecreaseNoticeEvent(time=1, self_id=10000, post_type="notice", notice_type="group_decrease",
                                     sub_type="leave", group_id=456, operator_id=22222, user_id=22222)

    async with app.test_matcher([]) as ctx:
        ctx.receive_event(bot, notice)
    receipt = await bot.send_group_msg(group_id=456, message="scheduled")

    assert receipt == {"message_id": 72}
    assert onebot_wire.sent == [("send_group_msg", {"group_id": 456, "message": "scheduled"})]


async def test_should_block_external_forward_but_deliver_the_private_binding_challenge(
    app, seeded_song_db, loaded_openid, onebot_wire,
):
    from src.plugins.platform_adapter.sender import PushDisabled
    from src.qq_identity import GroupBinding, OfficialIdentity

    bot = onebot_wire.bot
    member = OfficialIdentity("app", "member", "official")
    await GroupBinding.create(app_id=member.app, group_openid=member.group, legacy_group="456",
                              legacy_bot=bot.self_id, legacy_member="old-member", delivery="qq")
    command = "/openid auto " + member.key
    private = PrivateMessageEvent(time=1, self_id=10000, post_type="message", sub_type="friend",
                                  user_id=12345, message_type="private", message_id=20, message=Message(command),
                                  raw_message=command, font=0, sender={"user_id": 12345})

    with pytest.raises(PushDisabled):
        await bot.send_group_forward_msg(group_id=456, messages=[])
    async with app.test_matcher(list(loaded_openid.matcher)) as ctx:
        ctx.receive_event(bot, private)

    (group_api, challenge), (private_api, receipt) = onebot_wire.sent
    assert (group_api, challenge["group_id"], challenge["message"]["at"][0].data["qq"]) == (
        "send_group_msg", 456, "12345",
    )
    assert "DR-OPENID-MEMBER " in str(challenge["message"])
    assert (private_api, receipt["user_id"], str(receipt["message"])) == (
        "send_msg", 12345, "已在核验群原生 @ 你，可在官方 Bot 用 /openid status 查看结果。",
    )


@pytest.mark.parametrize("source", ["qq", "onebot"])
async def test_bound_group_replies_and_pushes_follow_robot_membership(
    app, seeded_song_db, qq_transport, onebot_wire, monkeypatch, source,
):
    from datetime import datetime, timezone
    import time

    from nonebot.adapters.onebot.v11 import GroupIncreaseNoticeEvent
    from nonebot.adapters.qq.models.payload import Dispatch
    from nonebot.drivers import Response

    from src.plugin_routing import register_feature
    from src.plugins.platform_adapter import sender
    from src.qq_identity import GroupBinding
    from tests.nonebot.test_entertainment import full_group

    # Arrange a verified group and a real routed matcher with fake provider transports.
    qq, replies = qq_transport
    old = onebot_wire.bot
    monkeypatch.setattr(old.config, "openid_official_uins", {qq.self_id: "22222"}, raising=False)
    monkeypatch.setattr(sender, "get_bots", lambda: {old.self_id: old, qq.self_id: qq})
    await GroupBinding.create(app_id=qq.self_id, group_openid="group-007", legacy_group="456",
                              legacy_bot=old.self_id if source == "onebot" else "", delivery="qq")
    request = qq.adapter.request

    async def qq_api(req):
        if req.url.path.endswith("/bot_state"):
            return Response(200, content=b'{"member_openid":"bot","joined_at":"2026-01-01T00:00:00Z",'
                                         b'"allow_proactive_msg":true,"recv_msg_setting":"all","member_role":"member"}')
        return await request(req)

    monkeypatch.setattr(qq.adapter, "request", qq_api)
    probe = nonebot.on_fullmatch("确认回复端")
    register_feature(probe, "picstatus", stateless=True)

    @probe.handle()
    async def answer():
        await probe.finish("已回复")

    now = int(time.time())

    async def membership(joined, stamp):
        if source == "qq":
            kind = "GROUP_ADD_ROBOT" if joined else "GROUP_DEL_ROBOT"
            event = qq.adapter.payload_to_event(Dispatch.model_validate({
                "op": 0, "t": kind, "d": {
                    "timestamp": datetime.fromtimestamp(stamp, timezone.utc).isoformat(),
                    "group_openid": "group-007", "op_member_openid": "fixture",
                },
            }))
            bot = qq
        else:
            cls = GroupIncreaseNoticeEvent if joined else GroupDecreaseNoticeEvent
            event = cls(time=stamp, self_id=10000, post_type="notice",
                        notice_type="group_increase" if joined else "group_decrease",
                        sub_type="invite" if joined else "kick", user_id=22222, group_id=456, operator_id=123)
            bot = old
        async with app.test_matcher([]) as ctx:
            ctx.receive_event(bot, event)

    async def exercise(mid):
        qq_start, old_start = len(replies), len(onebot_wire.sent)
        async with app.test_matcher(probe) as ctx:
            ctx.receive_event(old, _group_event("确认回复端", mid))
            ctx.receive_event(qq, full_group(qq, "确认回复端", str(mid)))
        await sender.send_bound_group(456, "到达提醒", preferred=qq.self_id)
        return (
            [body["content"] for path, body in replies[qq_start:] if path.endswith("/messages")],
            [str(body["message"]) for _, body in onebot_wire.sent[old_start:]],
        )

    # Act through the join/leave notices on each gateway, including a delayed duplicate.
    try:
        initial = await exercise(81)
        onebot_wire.members[456].remove(22222)
        await membership(False, now)
        departed = await exercise(82)
        onebot_wire.members[456].append(22222)
        await membership(True, now + 2)
        await membership(False, now)
        returned = await exercise(83)
    finally:
        probe.destroy()

    # Assert both the passive reply and proactive delivery select one account.
    assert initial == returned == (["已回复", "到达提醒"], [])
    assert departed == ([], ["已回复", "到达提醒"])
    assert (await GroupBinding.get(legacy_group="456")).delivery == "qq"
