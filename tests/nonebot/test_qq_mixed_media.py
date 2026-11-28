"""QQ group and C2C wire contracts for Markdown messages."""
import asyncio
import hashlib
import json
from io import BytesIO

import pytest
from nonebot.adapters.qq import Message, MessageSegment as Segment
from nonebot.adapters.qq.exception import ActionFailed, AuditException
from nonebot.drivers import Response
from nonebot.matcher import current_bot, current_event
from PIL import Image

from tests.fixtures.qq import qq_message


async def test_uses_one_http_connection_for_qq_upload_and_message_submit(app):
    from nonebot import get_driver
    from nonebot.config import Config, Env
    from nonebot.adapters.qq.config import BotInfo
    from nonebot.drivers import Request
    from yarl import URL
    from src.qq_markdown import MarkdownQQAdapter

    # Arrange a genuine keep-alive peer that records the connection serving each API call.
    connections, requests = [], []

    async def handle(reader, writer):
        connection = len(connections)
        connections.append(connection)
        try:
            while line := await reader.readline():
                method, path, _ = line.decode().split()
                headers = {}
                while (line := await reader.readline()) not in (b"\r\n", b""):
                    key, value = line.decode().split(":", 1)
                    headers[key.lower()] = value.strip()
                payload = json.loads(await reader.readexactly(int(headers["content-length"])))
                requests.append((connection, method, path, payload, headers.get("x-union-appid")))
                body = b'{"id":"accepted"}'
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: " +
                             str(len(body)).encode() + b"\r\n\r\n" + body)
                await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    base = URL(f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}")

    class LocalQQ(MarkdownQQAdapter):
        def get_api_base(self):
            return base

    driver = type(get_driver())(Env(), Config())
    adapter = LocalQQ(driver)
    adapter.qq_config.qq_bots = [BotInfo(id="test-app", secret="fixture", use_websocket=False)]
    headers = {"X-Union-Appid": "test-app"}
    try:
        # Act through the adapter's actual HTTP client and lifecycle.
        await adapter.startup()
        upload = await adapter.request(Request("POST", base / "v2/groups/g/files", headers=headers,
                                               json={"file_type": 1}))
        submit = await adapter.request(Request("POST", base / "v2/groups/g/messages", headers=headers,
                                               json={"msg_id": "test-inbound"}))
    finally:
        await adapter.shutdown()
        server.close()
        await server.wait_closed()

    # Assert both requests carry their data over the same socket before shutdown.
    assert (upload.status_code, submit.status_code) == (200, 200)
    assert requests == [
        (0, "POST", "/v2/groups/g/files", {"file_type": 1}, "test-app"),
        (0, "POST", "/v2/groups/g/messages", {"msg_id": "test-inbound"}, "test-app"),
    ]


def test_image_receipt_does_not_wait_for_history_and_shutdown_drains_the_record():
    from tests.nonebot.test_plugin_smoke import _run_clean_nonebot_script

    # The real recorder registers global hooks. Run it with an isolated driver and database.
    _run_clean_nonebot_script("""
import asyncio

import nonebot
from nonebot.adapters.qq import Bot, MessageSegment
from nonebot.adapters.qq.config import BotInfo
from nonebot.drivers import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.qq_markdown import MarkdownQQAdapter, enable_qq_markdown
from tests.fixtures.qq import qq_message

nonebot.init(driver="~fastapi+~httpx", chatrecorder_record_send_msg=True)
driver = nonebot.get_driver()
driver.register_adapter(MarkdownQQAdapter)
nonebot.require("nonebot_plugin_chatrecorder")

from nonebot_plugin_chatrecorder import MessageRecord
from nonebot_plugin_chatrecorder.adapters import qq as recorder
from nonebot_plugin_uninfo import orm

async def main():
    # Arrange a slow commit at the real record store and a successful QQ exchange.
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as connection:
        models = (orm.BotModel, orm.SceneModel, orm.UserModel, orm.SessionModel, MessageRecord)
        for model in models:
            await connection.run_sync(model.__table__.create)

    write_started = asyncio.Event()
    release_write = asyncio.Event()

    class SlowHistorySession(AsyncSession):
        async def commit(self):
            if any(isinstance(row, MessageRecord) for row in self.new):
                write_started.set()
                await release_write.wait()
            await super().commit()

    sessions = async_sessionmaker(engine, class_=SlowHistorySession, expire_on_commit=False)
    recorder.get_session = orm.get_session = sessions
    adapter = nonebot.get_adapter(MarkdownQQAdapter)
    config = BotInfo(id="recording-test", secret="fixture", use_websocket=False)
    adapter.qq_config.qq_bots = [config]
    bot = Bot(adapter, config.id, config)
    enable_qq_markdown(bot)

    async def request(req):
        if req.url.path.endswith("/getAppAccessToken"):
            return Response(200, content=b'{"access_token":"fixture","expires_in":7200}')
        if req.url.path.endswith("/files"):
            return Response(200, content=b'{"file_info":"uploaded"}')
        assert req.url.path == "/v2/groups/group-007/messages"
        assert (req.json["msg_type"], req.json["msg_id"], req.json["msg_seq"]) == (7, "msg-0007", 1)
        return Response(200, content=b'{"id":"accepted-image"}')

    adapter.request = request
    await adapter.startup()

    # Act through the actual SDK. Hold the write until the caller receives the receipt.
    outbound = asyncio.create_task(bot.send(qq_message(True, "状态"), MessageSegment.file_image(b"image")))
    stopping = None
    try:
        await asyncio.wait_for(write_started.wait(), timeout=3)
        try:
            receipt = await asyncio.wait_for(asyncio.shield(outbound), timeout=1)
        except TimeoutError as error:
            raise AssertionError("The receipt waited for the history commit") from error
        stopping = asyncio.create_task(adapter.shutdown())
        completed, _ = await asyncio.wait({stopping}, timeout=0.05)

        # Assert the acknowledgement arrived and graceful shutdown is waiting for the write.
        assert receipt.id == "accepted-image"
        assert not completed
    finally:
        release_write.set()
        await asyncio.gather(outbound, return_exceptions=True)
        if stopping is None:
            await adapter.shutdown()
        else:
            await stopping

    async with sessions() as db:
        rows = (await db.execute(select(MessageRecord.message_id, MessageRecord.type, MessageRecord.plain_text))).all()
    await engine.dispose()
    assert rows == [("accepted-image", "message_sent", "")]

asyncio.run(main())
""")


@pytest.fixture
def material_api(qq_transport, monkeypatch):
    bot, _ = qq_transport
    records = []
    wire = {"message_status": 200, "delete_status": 200}
    transfer = "https://test.cos.ap-guangzhou.myqcloud.com/staged/card"
    ref = "qqbot-media://image/v1/fixture"
    buf = BytesIO()
    Image.new("RGB", (4, 7), "white").save(buf, format="PNG")
    picture = buf.getvalue()
    digest = hashlib.md5(picture).hexdigest()
    prior = bot.adapter.request

    async def request(req):
        path = req.url.path
        if path.endswith("getAppAccessToken") or path.endswith("/files"):
            return await prior(req)
        records.append((req.method, path, req))
        if path.endswith("/prepare"):
            assert req.json["file_name"].endswith(".png")
            assert (req.json["file_size"], req.json["content_type"], req.json["md5"], req.json["sha1"]) == (
                len(picture), "image/png", digest, hashlib.sha1(picture).hexdigest(),
            )
            return Response(200, content=json.dumps({"upload_id": "up", "presigned_url": transfer, "expires_in": 60}).encode())
        if str(req.url) == transfer:
            assert "Authorization" not in req.headers and req.headers["Content-Type"] == "image/png"
            assert req.content == picture
            return Response(200, headers={"ETag": '"' + digest + '"'})
        if path.endswith("/complete"):
            assert req.json == {"upload_id": "up", "md5": digest}
            return Response(200, content=json.dumps({"image_id": "mine", "url": ref, "ttl": 7776000}).encode())
        if path.endswith("/delete"):
            return Response(wire["delete_status"], content=b"{}")
        assert path.endswith("/messages")
        return Response(wire["message_status"], content=wire.get("message_body", b'{"id":"reply-1"}'))

    monkeypatch.setattr(bot.adapter, "request", request)
    return bot, picture, ref, records, wire


@pytest.mark.parametrize(("group", "target"), [(True, "groups/group-007"), (False, "users/000123")])
async def test_should_send_one_markdown_reply_with_text_picture_and_suffix(material_api, group, target):
    from src.plugins.chiffon_bot.app.commands._response import send_with
    from src.plugins.chiffon_bot.shared.bot_response import BotResponse

    # Arrange a song result that has text on both sides of its local cover.
    bot, picture, ref, calls, _ = material_api
    event_token = current_event.set(qq_message(group, "chuni song 1"))
    bot_token = current_bot.set(bot)
    try:
        # Act through the same response path as the song matcher.
        await send_with(BotResponse(text="曲目资料", image=picture, suffix="匹配提示"))
    finally:
        current_event.reset(event_token)
        current_bot.reset(bot_token)

    # Assert one passive message, with the temporary material released after the receipt.
    assert [(method, path) for method, path, _ in calls] == [
        ("POST", "/v2/media-images/prepare"), ("PUT", "/staged/card"),
        ("POST", "/v2/media-images/complete"), ("POST", f"/v2/{target}/messages"),
        ("DELETE", "/v2/media-images/mine/delete"),
    ]
    reply = calls[3][2].json
    assert (reply["msg_type"], reply["msg_id"], reply["msg_seq"]) == (2, "msg-0007", 1)
    content = reply["markdown"]["content"]
    assert content.index("曲目资料") < content.index(ref) < content.index("匹配提示")
    assert f"]({ref})" in content


async def test_should_keep_song_punctuation_literal_and_preserve_only_structured_images_and_mentions(material_api):
    # Arrange text from a song and a member, next to trusted QQ message segments.
    bot, _, _, calls, _ = material_api
    detail = "[chunithm] 曲目详情\n曲名: 1 (catalog:17511)\n定数 (STANDARD): 3.0 / 5.0 / 10.0 / 13.2"
    image = "https://example.org/jacket.png"
    parts = Message([Segment.text(detail + "\n![备注]"), Segment.text('(https://example.org/note) <qqbot-at-user id="other" />'),
                     Segment.mention_user("member"), Segment.image(image)])

    # Act
    await bot.send_to_group("group-007", parts)

    # Assert against the user-visible text and the active Markdown constructs on the wire.
    (request,) = [req.json for _, path, req in calls if path.endswith("/messages")]
    content = request["markdown"]["content"]
    assert request["msg_type"] == 2 and content.startswith(detail + "\n")
    assert "](https://example.org/note)" not in content and "备注" in content
    assert content.count("<qqbot-at-user") == 1 and '<qqbot-at-user id="member" />' in content
    assert content.count(f"]({image})") == 1


@pytest.mark.parametrize("with_text", [True, False], ids=["reminder", "mention-only"])
async def test_should_send_a_proactive_group_mention_as_markdown(material_api, with_text):
    # Arrange
    bot, _, _, calls, _ = material_api
    mention = Segment.mention_user("member")
    message = Segment.text("到王提醒 ") + mention if with_text else mention

    # Act
    receipt = await bot.send_to_group("group-007", message)

    # Assert exactly one proactive message reaches QQ in a format that renders the mention.
    [(method, path, request)] = calls
    assert (receipt.id, method, path) == ("reply-1", "POST", "/v2/groups/group-007/messages")
    assert request.json["msg_type"] == 2 and request.json.get("msg_id") is None
    assert request.json["markdown"]["content"] == (
        ("到王提醒 " if with_text else "") + '<qqbot-at-user id="member" />'
    )


async def test_should_keep_a_literal_old_mention_in_plain_group_text(material_api):
    # Arrange
    bot, _, _, calls, _ = material_api
    text = "旧消息的写法是 <@member>"

    # Act
    await bot.send_to_group("group-007", Message(Segment.text(text)))

    # Assert a text segment containing angle brackets stays a text payload.
    [(method, path, request)] = calls
    assert (method, path) == ("POST", "/v2/groups/group-007/messages")
    assert (request.json["msg_type"], request.json["content"]) == (0, text)


async def test_should_preserve_public_images_and_text_order_for_a_direct_group_push(material_api):
    # Arrange a third-party style send bypassing the project reply helpers.
    bot, _, _, calls, _ = material_api
    url = "https://example.org/cover.png"
    parts = Message([Segment.image(url), Segment.text("中间段落"), Segment.image(url)])

    # Act
    receipt = await bot.send_to_group(group_openid="group-007", message=parts)

    # Assert
    assert [(method, path) for method, path, _ in calls] == [("POST", "/v2/groups/group-007/messages")]
    body = calls[0][2].json
    assert receipt.id == "reply-1" and body["msg_type"] == 2
    content = body["markdown"]["content"]
    assert content.count(f"]({url})") == 2 and content.index(url) < content.index("中间段落") < content.rindex(url)


async def test_should_keep_the_picture_available_when_qq_accepts_a_message_for_review(material_api):
    # Arrange the adapter's documented asynchronous review response.
    bot, picture, _, calls, wire = material_api
    wire.update(message_status=202, message_body=b'{"data":{"message_audit":{"audit_id":"review"}}}')
    parts = Message([Segment.text("审核中的战报"), Segment.file_image(picture)])

    # Act
    with pytest.raises(AuditException) as review:
        await bot.send_to_group("group-007", parts)

    # Assert the pending message keeps its reference and is not posted twice.
    assert review.value.audit_id == "review"
    assert [(method, path) for method, path, _ in calls if path.endswith(("/messages", "/delete"))] == [
        ("POST", "/v2/groups/group-007/messages"),
    ]


async def test_should_release_own_material_and_report_a_rejected_send_once(material_api):
    # Arrange
    bot, picture, _, calls, wire = material_api
    wire["message_status"] = 403
    parts = Message([Segment.text("战报"), Segment.file_image(picture)])

    # Act
    with pytest.raises(ActionFailed) as failed:
        await bot.send_to_c2c("member", parts)

    # Assert
    assert failed.value.status_code == 403
    assert [(method, path) for method, path, _ in calls if path.endswith(("/messages", "/delete"))] == [
        ("POST", "/v2/users/member/messages"), ("DELETE", "/v2/media-images/mine/delete"),
    ]
