"""Check PicStatus image selection through the provider and browser routes."""

import json
import os
from pathlib import Path
import subprocess
import sys

from PIL import Image
import pytest


ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "src/plugins/nonebot_plugin_picstatus/res/assets"

# Run in a fresh process so plugin configuration and route registration match startup.
CHECK_IMAGES = """
import asyncio
from io import BytesIO
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import nonebot
from PIL import Image

settings = json.loads(sys.argv[1])
expected_background, expected_avatar = map(Path, sys.argv[2:])
nonebot.init(driver="~fastapi+~httpx", _env_file=[], **settings)
assert nonebot.load_plugin("src.plugins.nonebot_plugin_picstatus")

from src.plugins.nonebot_plugin_picstatus.bg_provider import fetch_bg
from src.plugins.nonebot_plugin_picstatus.templates.pw_render import ROUTE_URL, base_router_group

async def main():
    # Arrange an HTTP boundary and the Playwright route used for the bot avatar.
    external_requests = []
    avatar_responses = []

    def respond(request):
        external_requests.append(str(request.url))
        return httpx.Response(200, content=b"external image", headers={"Content-Type": "image/webp"})

    def http_client(**kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(respond), **kwargs)

    routes = {}

    async def register_route(pattern, handler):
        routes[pattern] = handler

    async def fulfill(**kwargs):
        avatar_responses.append(kwargs["body"])

    await base_router_group.apply(SimpleNamespace(route=register_route))
    request = SimpleNamespace(url=f"{ROUTE_URL}/api/bot_avatar/example-bot")

    # Act through the normal rendering inputs.
    with patch("src.plugins.nonebot_plugin_picstatus.bg_provider.AsyncClient", side_effect=http_client):
        background = await fetch_bg()
    await routes[f"{ROUTE_URL}/api/bot_avatar/*"](SimpleNamespace(fulfill=fulfill), request)

    # Assert the selected images and that the local background never contacts a provider.
    assert external_requests == [], f"Unexpected remote background request: {external_requests}"
    assert (background.mime, background.data) == ("image/webp", expected_background.read_bytes())
    assert avatar_responses == [expected_avatar.read_bytes()]
    for image_bytes in (background.data, avatar_responses[0]):
        with Image.open(BytesIO(image_bytes)) as image:
            assert image.format == "WEBP"
            image.verify()

asyncio.run(main())
"""


@pytest.mark.parametrize("case", ["defaults", "custom-file", "custom-directory", "missing-path"])
def test_should_select_local_picstatus_images_when_using_the_default_background(tmp_path, case):
    # Arrange existing local files or unavailable paths as a deployment would configure them.
    settings = {}
    background = ASSETS / "default_bg.webp"
    avatar = ASSETS / "default_avatar.webp"
    if case in {"custom-file", "custom-directory"}:
        folder = tmp_path / "backgrounds"
        folder.mkdir()
        background = folder / "custom.webp"
        avatar = tmp_path / "avatar.webp"
        Image.new("RGB", (45, 67), "#7e5a96").save(background)
        Image.new("RGB", (38, 38), "#067a68").save(avatar)
        settings["ps_bg_local_path"] = str(folder if case == "custom-directory" else background)
        settings["ps_default_avatar"] = str(avatar)
    elif case == "missing-path":
        settings["ps_bg_local_path"] = str(tmp_path / "missing")
        settings["ps_default_avatar"] = str(tmp_path / "missing-avatar.webp")
    env = {name: value for name, value in os.environ.items() if not name.lower().startswith("ps_")}
    env["PYTHONPATH"] = str(ROOT)

    # Act through isolated plugin startup and check the public image response.
    result = subprocess.run(
        [sys.executable, "-B", "-c", CHECK_IMAGES, json.dumps(settings), str(background), str(avatar)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=40,
    )

    # Assert that all provider and avatar response checks succeeded.
    assert result.returncode == 0, result.stdout + result.stderr
