"""Exercise the external wheel's own matcher and QQ upload/send contract."""

from base64 import b64decode
from io import BytesIO
from pathlib import Path

import nonebot
import pytest
from nonebot.adapters.qq.models.payload import Dispatch
from PIL import Image, ImageFont

from tests.fixtures.qq import qq_message
from tests.nonebot.test_arcade_queries import _group_event
from tests.nonebot.test_binding_only_groups import onebot_wire


@pytest.fixture
def food_plugin(app, tmp_path, monkeypatch, uuid_storage):
    from src.bootstrap import load_whateat_plugin

    config = nonebot.get_driver().config
    food_dir = tmp_path / "eat_pic"
    food_dir.mkdir()
    drink_dir = tmp_path / "drink_pic"
    drink_dir.mkdir()
    photo = food_dir / "炒饭.png"
    Image.new("RGB", (2, 2), "green").save(photo)
    (drink_dir / "炒饭.png").write_bytes(photo.read_bytes())
    monkeypatch.setattr(config, "whatpic_res_path", str(tmp_path), raising=False)
    plugin = load_whateat_plugin()
    from nonebot_plugin_whateat_pic.config import config as food_config
    from nonebot_plugin_whateat_pic import check_user_data

    monkeypatch.setattr(food_config, "whatpic_res_path", str(tmp_path))
    monkeypatch.setattr(check_user_data, "cd", 0)
    return plugin, photo.read_bytes()


@pytest.mark.parametrize(("kind", "command", "destination"), [
    ("GROUP_AT_MESSAGE_CREATE", "今天吃什么", "groups/group-007"),
    ("C2C_MESSAGE_CREATE", "今天吃什么", "users/000123"),
    ("GROUP_MESSAGE_CREATE", "/今天吃什么", "groups/group-007"),
    ("GROUP_MESSAGE_CREATE", "/今天喝什么", "groups/group-007"),
    ("GROUP_MESSAGE_CREATE", "今天吃什么", "groups/group-007"),
])
async def test_food_order_replies_with_the_menu_photo_in_the_originating_chat(
    app, upstream_qq_transport, food_plugin, kind, command, destination,
):
    # Preserve the third-party wheel's native QQ contract before applying our Markdown adapter.
    bot, requests = upstream_qq_transport
    plugin, photo = food_plugin
    data = qq_message(kind != "C2C_MESSAGE_CREATE", command).model_dump(exclude={"group_id"})
    event = bot.adapter.payload_to_event(Dispatch.model_validate({"op": 0, "t": kind, "d": data}))

    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(bot, event)

    (upload_path, upload), (send_path, reply) = requests
    assert (upload_path, send_path) == (f"/v2/{destination}/files", f"/v2/{destination}/messages")
    assert b64decode(upload["file_data"]) == photo
    assert (reply["msg_id"], reply["msg_type"], reply["media"]["file_info"]) == (
        event.id, 7, "uploaded-song-card",
    )
    assert reply["content"].endswith("\n炒饭")


@pytest.mark.parametrize(("group", "destination"), [(True, "groups/group-007"), (False, "users/000123")])
async def test_should_send_the_menu_photo_and_dish_name_in_one_official_message(
    app, qq_transport, food_plugin, group, destination,
):
    # Arrange a menu with one known picture.
    bot, requests = qq_transport
    plugin, photo = food_plugin
    event = qq_message(group, "今天吃什么")

    # Act through the installed wheel's matcher with the application's QQ adapter.
    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(bot, event)

    # Assert the original bytes, the dish name and a single passive Markdown receipt.
    (prepare_path, prepare), (_, uploaded), (complete_path, _), (send_path, reply), (delete_path, _) = requests
    assert uploaded == photo
    assert (prepare_path, complete_path, send_path) == (
        "/v2/media-images/prepare", "/v2/media-images/complete", f"/v2/{destination}/messages",
    )
    assert (reply["msg_id"], reply["msg_type"], reply["msg_seq"]) == (event.id, 2, 1)
    identifier = prepare["md5"]
    assert f"](qqbot-media://image/v1/{identifier})" in reply["markdown"]["content"]
    assert "炒饭" in reply["markdown"]["content"]
    assert delete_path == f"/v2/media-images/{identifier}/delete"


@pytest.mark.parametrize("protocol", ["qq", "onebot"])
async def test_should_render_a_menu_without_the_wheel_assets(
    app, qq_transport, onebot_wire, food_plugin, monkeypatch, protocol,
):
    # Arrange a nonempty menu with neither of the legacy wheel assets available.
    plugin, _ = food_plugin
    open_image = Image.open
    open_font = ImageFont.truetype

    def without_background(file, *args, **kwargs):
        if isinstance(file, (str, Path)) and Path(file).name == "menu_bg.jpg":
            raise FileNotFoundError(file)
        return open_image(file, *args, **kwargs)

    def without_original_font(font, *args, **kwargs):
        if isinstance(font, (str, Path)) and Path(font).name == "FZSJ-QINGCRJ.TTF":
            raise FileNotFoundError(font)
        return open_font(font, *args, **kwargs)

    monkeypatch.setattr(Image, "open", without_background)
    monkeypatch.setattr(ImageFont, "truetype", without_original_font)
    command = "/查看菜单 菜单"
    if protocol == "qq":
        bot, requests = qq_transport
        event = qq_message(True, command)
    else:
        onebot_wire.members[456].remove(22222)
        bot = onebot_wire.bot
        event = _group_event(command, 52)

    # Act through the public command and the selected adapter.
    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(bot, event)

    # Assert that the response contains one readable, nonempty menu image.
    if protocol == "qq":
        [reply] = [data for path, data in requests if path == "/v2/groups/group-007/messages"]
        assert "菜单如下：" in reply["markdown"]["content"]
        [image_data] = [data for path, data in requests if isinstance(data, bytes)]
    else:
        [(api, reply)] = onebot_wire.sent
        assert (api, reply["group_id"]) == ("send_msg", 456)
        assert reply["message"].extract_plain_text() == "菜单如下："
        [image] = reply["message"]["image"]
        image_data = b64decode(image.data["file"].removeprefix("base64://"))
    with Image.open(BytesIO(image_data)) as image:
        assert image.format == "JPEG"
        darkest, lightest = image.convert("L").getextrema()
        assert darkest < 100 and lightest > 220


@pytest.mark.parametrize("text", ["今天吃什么", "今天喝什么"])
async def test_full_group_only_opens_the_explicit_food_command(app, qq_transport, food_plugin, text, monkeypatch):
    bot, requests = qq_transport
    monkeypatch.setattr(bot.config, "command_start", {"/"})
    plugin, _ = food_plugin
    data = qq_message(True, text).model_dump(exclude={"group_id"})
    event = bot.adapter.payload_to_event(Dispatch.model_validate({"op": 0, "t": "GROUP_MESSAGE_CREATE", "d": data}))

    async with app.test_matcher(list(plugin.matcher)) as ctx:
        ctx.receive_event(bot, event)

    assert requests == []


async def test_disabling_food_on_qq_leaves_other_qq_commands_available(
    app, qq_transport, monkeypatch, loaded_chiffon_bot, seeded_song_db,
):
    from src.bootstrap import load_whateat_plugin

    bot, requests = qq_transport
    monkeypatch.setattr(nonebot.get_driver().config, "plugin_adapters",
                        {"whateat.eat": ["onebot.v11"]}, raising=False)
    plugin = load_whateat_plugin()

    async with app.test_matcher([*plugin.matcher, *loaded_chiffon_bot.matcher]) as ctx:
        ctx.receive_event(bot, qq_message(False, "今天吃什么"))
        ctx.receive_event(bot, qq_message(False, "/mai.song 987654321"))

    (path, reply), = requests
    assert (path, reply["content"]) == ("/v2/users/000123/messages", "未找到该 maimai 乐曲")
