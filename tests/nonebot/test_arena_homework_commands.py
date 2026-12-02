from io import BytesIO

import httpx
import numpy as np
import pytest
from PIL import Image, ImageDraw
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.adapters.onebot.v11.event import Reply
from nonebot.adapters.qq.models import Attachment, QQReplyMessage
from nonebot.matcher import matchers
from sqlalchemy import text

from src.plugin_routing import RoutedPermission
from tests.nonebot.test_arcade_queries import _group_event
from tests.nonebot.test_binding_only_groups import onebot_wire
from tests.nonebot.test_entertainment import full_group


LEFT = (1358, 1103, 1134, 1371, 1033)
RIGHT = (1186, 1320, 1122, 1371, 1005)
IMAGE_URL = "https://qq-media.invalid/arena.png"


@pytest.fixture
def battle_screenshot(tmp_path, monkeypatch):
    from src.plugins.priconne import chara, storage

    # Prepare two five-member lineups using synthetic portraits at the on-disk icon boundary.
    icons = tmp_path / "icons"
    icons.mkdir()
    image = Image.new("RGB", (880, 420), "white")
    draw = ImageDraw.Draw(image)
    for ids, x0, color in ((LEFT, 60, (236, 171, 35)), (RIGHT, 430, (48, 146, 204))):
        draw.rectangle((x0 + 5, 137, x0 + 49, 157), fill=color)
        for col, unit in enumerate(ids):
            pixels = np.random.default_rng(unit).integers(32, 162, (16, 16), dtype=np.uint8)
            portrait = Image.fromarray(pixels).convert("RGB").resize((52, 52))
            x = x0 + 60 * col
            draw.rectangle((x, 164, x+55, 219), fill=(107, 37, 65))
            image.paste(portrait, (x+2, 166))
            original = portrait.resize((128, 128), Image.Resampling.LANCZOS)
            if col % 2:
                original.save(icons / f"icon_unit_{unit}31.png")
            else:
                original.save(icons / f"{unit}31.webp", lossless=True)

    # An empty index from an older installation must not hide the available portraits.
    legacy_index = tmp_path / "dic.npy"
    np.save(legacy_index, {})
    monkeypatch.setattr(storage, "ARENA_DIC_FILE", legacy_index, raising=False)
    monkeypatch.setattr(chara, "ICON_CACHE_DIR", icons)

    def png(frame):
        buffer = BytesIO()
        frame.save(buffer, format="PNG")
        return buffer.getvalue()

    incomplete = image.copy()
    ImageDraw.Draw(incomplete).rectangle((670, 164, 725, 219), fill="white")
    return png(image), png(incomplete)


def arena_matchers():
    return [
        matcher for group in matchers.values() for matcher in group
        if isinstance(matcher.permission, RoutedPermission) and matcher.permission.feature == "arena"
    ]


def official_image(bot, command, id_, quoted):
    event = full_group(bot, command, id_)
    attachment = Attachment(content_type="image/png", url=IMAGE_URL)
    if quoted:
        event.get_message()  # The adapter has already removed the quote mention from the message.
        event.content = f"<@original-author> {command}"
        event.reply = QQReplyMessage(content="", attachments=[attachment])
    else:
        event.attachments = [attachment]
    return event


def onebot_image(command, id_, quoted):
    event = _group_event(command, id_)
    image = MessageSegment("image", {"file": "arena.png", "url": IMAGE_URL})
    if quoted:
        event.reply = Reply(time=1, message_type="group", message_id=1, real_id=1,
                            sender={"user_id": 55}, message=Message(image))
    else:
        event.message.append(image)
    return event


def official_replies(requests):
    return [body.get("content") or body["markdown"]["content"]
            for path, body in requests if path.endswith("/messages")]


@pytest.mark.parametrize(("delivery", "quoted"), [("qq", False), ("qq", True), ("onebot", False), ("onebot", True)])
async def test_should_record_once_and_find_homework_with_bjjc(
    app, seeded_song_db, arena_storage, qq_transport, onebot_wire, battle_screenshot, monkeypatch,
    delivery, quoted,
):
    from src.plugins.priconne import arena, chara
    from src.qq_identity import GroupBinding

    # Arrange a room served by both bots and an identifiable victory for the attacking side.
    official, requests = qq_transport
    route = await GroupBinding.create(legacy_group="456", app_id=official.self_id,
                                      group_openid="group-007", delivery=delivery)
    downloads = []

    async def download(self, request, **kwargs):
        assert str(request.url) == IMAGE_URL
        downloads.append(str(request.url))
        return httpx.Response(200, content=battle_screenshot[0], request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", download)
    commands = arena_matchers()
    query = "bjjc " + " ".join(chara.fromid(unit).name for unit in RIGHT)

    try:
        # Act through the same registered handler with both providers receiving the message.
        async with app.test_matcher(commands) as ctx:
            ctx.receive_event(official, official_image(official, "记一下", "upload", quoted))
            ctx.receive_event(onebot_wire.bot, onebot_image("记一下", 91, quoted))

        # Assert one receipt, one download and one complete database row.
        sent = official_replies(requests) if delivery == "qq" else [str(body["message"]) for _, body in onebot_wire.sent]
        [receipt] = sent
        assert "已录入 1 场" in receipt and "进攻胜利" in receipt
        assert all(chara.fromid(unit).name in receipt for unit in {*LEFT, *RIGHT})
        assert downloads == [IMAGE_URL]
        assert (not onebot_wire.sent) if delivery == "qq" else (not official_replies(requests))
        async with arena_storage() as db:
            [(attack, defense, result)] = (await db.execute(text(
                "SELECT attack, defense, result FROM pcr_arena_homework"
            ))).all()
        assert (attack, defense, result) == (
            "".join(map(str, sorted(LEFT))), "".join(map(str, sorted(RIGHT))), "win",
        )

        # Act through the unchanged public lookup command.
        requests.clear()
        onebot_wire.sent.clear()
        async with app.test_matcher(commands) as ctx:
            ctx.receive_event(official, full_group(official, query, "lookup"))
            ctx.receive_event(onebot_wire.bot, _group_event(query, 92))

        # Assert local data was preferred and the same route sent the attack lineup with an image.
        [found] = (official_replies(requests) if delivery == "qq"
                   else [str(body["message"]) for _, body in onebot_wire.sent])
        assert "本群录入" in found
        assert downloads == [IMAGE_URL]
        if delivery == "qq":
            assert onebot_wire.sent == []
            assert any(path == "/v2/media-images/complete" for path, _ in requests)
        else:
            assert official_replies(requests) == []
            assert "[CQ:image" in found
    finally:
        await route.delete()


async def test_should_report_no_local_homework_on_a_group_miss(
    app, seeded_song_db, arena_storage, qq_transport, battle_screenshot, monkeypatch,
):
    from nonebot_plugin_htmlrender import browser
    from src.platform_identity import ProviderKey, resolve
    from src.plugins.priconne import chara
    from src.plugins.priconne.arena.arena import save_homework
    from src.plugins.priconne.arena.screenshot import BattleLineup

    # Arrange a winning match in another group and an offline browser boundary.
    official, requests = qq_transport
    async with arena_storage.begin() as db:
        other_room = await resolve(db, ProviderKey.onebot("group", 457))
    await save_homework(other_room, [BattleLineup(LEFT, RIGHT, "win")])

    async def unexpected_browser(*args, **kwargs):
        raise AssertionError("本群无作业时仍然启动了外部查作业浏览器")

    monkeypatch.setattr(browser, "init_browser", unexpected_browser)
    query = "bjjc " + " ".join(chara.fromid(unit).name for unit in RIGHT)

    # Act through the public lookup command.
    async with app.test_matcher(arena_matchers()) as ctx:
        ctx.receive_event(official, full_group(official, query, "local-miss"))

    # Assert that another group's winning team is not returned.
    [reply] = official_replies(requests)
    assert "本群暂无匹配的进攻胜利战报。" in reply


async def test_should_store_the_right_side_as_the_attacker_when_requested(
    app, seeded_song_db, arena_storage, qq_transport, battle_screenshot, monkeypatch,
):
    from src.plugins.priconne import arena

    # Arrange a full battle where the right side lost.
    official, requests = qq_transport

    async def download(self, request, **kwargs):
        assert str(request.url) == IMAGE_URL
        return httpx.Response(200, content=battle_screenshot[0], request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", download)

    # Act through the public command with a quoted battle screenshot.
    async with app.test_matcher(arena_matchers()) as ctx:
        ctx.receive_event(official, official_image(official, "记一下 右攻", "right-attack", True))

    # Assert the loss is recorded for the requested attacker.
    [reply] = official_replies(requests)
    assert "已录入 1 场" in reply and "进攻失败" in reply
    async with arena_storage() as db:
        [result] = (await db.execute(text(
            "SELECT attack, defense, result FROM pcr_arena_homework"
        ))).all()
    assert result == ("".join(map(str, sorted(RIGHT))), "".join(map(str, sorted(LEFT))), "loss")


@pytest.mark.parametrize("quoted", [False, True], ids=["defense-crop", "quoted-battle"])
async def test_should_find_local_wins_from_a_defense_image(
    app, seeded_song_db, arena_storage, qq_transport, battle_screenshot, monkeypatch, quoted,
):
    from src.plugins.platform_adapter import identity
    from src.plugins.priconne.arena.arena import save_homework
    from src.plugins.priconne.arena.screenshot import BattleLineup
    from src.qq_identity import OfficialIdentity

    # Arrange one local win and a defense screenshot or quoted full battle.
    official, requests = qq_transport
    event = official_image(official, "bjjc", "defense-image", quoted)
    who = OfficialIdentity.from_event(official, event)
    async with arena_storage.begin() as db:
        room = await identity.verified_group(db, who=who)
    await save_homework(room, [BattleLineup(LEFT, RIGHT, "win")])
    content = battle_screenshot[0]
    if not quoted:
        with Image.open(BytesIO(content)) as image:
            out = BytesIO()
            image.crop((416, 148, 744, 237)).save(out, format="PNG")
            content = out.getvalue()

    async def download(self, request, **kwargs):
        assert str(request.url) == IMAGE_URL
        return httpx.Response(200, content=content, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", download)

    # Act using the public query command and image.
    async with app.test_matcher(arena_matchers()) as ctx:
        ctx.receive_event(official, event)

    # Assert a single result for the recorded winning team.
    [reply] = official_replies(requests)
    assert "本群录入 · 进攻胜利" in reply
    assert any(path == "/v2/media-images/complete" for path, _ in requests)


@pytest.mark.parametrize("command, expected", [
    ("记一下", "未识别到完整的攻防阵容"),
    ("记一下这首歌", None),
])
async def test_should_not_record_an_incomplete_or_unrequested_screenshot(
    app, seeded_song_db, arena_storage, qq_transport, battle_screenshot, monkeypatch, command, expected,
):
    from src.plugins.priconne import arena

    # Arrange a screenshot missing one defending portrait.
    bot, requests = qq_transport
    requested = []

    async def download(self, request, **kwargs):
        requested.append(str(request.url))
        return httpx.Response(200, content=battle_screenshot[1], request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", download)

    # Act.
    async with app.test_matcher(arena_matchers()) as ctx:
        ctx.receive_event(bot, official_image(bot, command, "incomplete", False))

    # Assert only an explicit command tries to recognize the image, and no partial lineup is stored.
    messages = official_replies(requests)
    if expected:
        [reply] = messages
        assert expected in reply
        assert requested == [IMAGE_URL]
        async with arena_storage() as db:
            assert await db.scalar(text("SELECT count(*) FROM pcr_arena_homework")) == 0
    else:
        assert messages == requested == []
