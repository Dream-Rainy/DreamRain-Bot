"""Send QQ mixed-media replies and group member mentions as Markdown."""
import hashlib
import json
import re
from collections.abc import Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass
from html import escape
from io import BytesIO
from itertools import groupby
from urllib.parse import quote, urlsplit

from nonebot import logger
from nonebot.adapters.qq import Adapter, Bot, Message, MessageSegment
from nonebot.adapters.qq.exception import ActionFailed, AuditException
from nonebot.drivers import HTTPClientSession, HTTPVersion, Request, Response
from PIL import Image

from src.plugin_adapters.qq_chatrecorder import defer_group_media_records
from src.request_timing import timed_stage


_IMAGE_TYPES = {"image", "file_image"}
_TEXT_TYPES = {"text", "emoji", "mention_user", "mention_everyone", "mention_channel"}
_MARKDOWN_TYPES = {"markdown"}
_EXTRAS = {"reference", "keyboard"}
_MAX_BYTES = 10 * 1024 * 1024
_API_STAGES = {"post_group_files": "qq_upload", "post_group_messages": "qq_submit"}


async def _material_api(bot, method, *path, data=None):
    url = bot.adapter.get_api_base().joinpath("v2", "media-images", *path)
    headers = await bot.get_authorization_header()
    response = await bot.adapter.request(Request(method, url, headers=headers, json=data, timeout=15))
    if not 200 <= response.status_code < 300:
        raise ActionFailed(response)
    result = json.loads(response.content) if response.content else {}
    if result.get("code"):
        raise ActionFailed(response)
    return result


async def _release(bot, image_id):
    try:
        with timed_stage("qq_material_release"):
            await _material_api(bot, "DELETE", image_id, "delete")
    except Exception as error:
        # Cleanup must not turn an acknowledged group message into a send failure.
        logger.warning("QQ 临时图片释放失败，image_id={}，错误类型={}", image_id, type(error).__name__)


async def _upload(bot, data, cleanup):
    if len(data) > _MAX_BYTES:
        raise ValueError("QQ Markdown 的单张图片不能超过 10 MB。")
    with Image.open(BytesIO(data)) as image:
        fmt, width, height = image.format, image.width, image.height
    if fmt not in {"PNG", "JPEG", "GIF", "WEBP"}:
        raise ValueError("QQ Markdown 图片需要使用 PNG、JPEG、GIF 或 WebP。")
    ext = fmt.lower()
    digest = hashlib.md5(data).hexdigest()
    mime = f"image/{ext}"
    prepared = await _material_api(bot, "POST", "prepare", data={
        "file_name": f"{digest}.{ext}", "file_size": len(data), "content_type": mime,
        "md5": digest, "sha1": hashlib.sha1(data).hexdigest(),
    })
    transfer = prepared["presigned_url"]
    if urlsplit(transfer).scheme != "https":
        raise ValueError("QQ 返回的图片上传地址缺少 HTTPS。")
    # The pre-signed storage URL takes only the MIME header, never the Bot token.
    put = await bot.adapter.request(Request("PUT", transfer, content=data, headers={"Content-Type": mime}, timeout=45))
    if not 200 <= put.status_code < 300:
        raise RuntimeError(f"QQ 素材直传失败，HTTP {put.status_code}。")
    uploaded_md5 = put.headers["ETag"].strip('"')
    uploaded = await _material_api(bot, "POST", "complete", data={"upload_id": prepared["upload_id"], "md5": uploaded_md5})
    cleanup.push_async_callback(_release, bot, uploaded["image_id"])
    ref = uploaded["url"]
    if not ref.startswith("qqbot-media://image/v1/"):
        raise ValueError("QQ 未返回有效的 Markdown 素材引用。")
    return f"![图片 #{width}px #{height}px]({ref})"


def markdown_text(text):
    plain = re.sub(r"([\\\x60*_~|])", r"\\\1", escape(text, quote=False))
    plain = re.sub(r"(?m)^([ ]{0,3})(#+)(?=[ \t])", r"\1\\\2", plain)
    # QQ displays backslashes on standalone brackets and renders \(…\) as math.
    # Break only Markdown link/image syntax. Keep native segments separate from player text.
    plain = re.sub(r"\](?=[(\[:])", "]\u200b", plain)
    return re.sub(r"\[CQ:([^\]\n]+)\]", r"\\[CQ:\1\\]", plain)


def markdown_command_choice(command: str, label: str, *, group: bool) -> str:
    """Build a QQ text action. Only the registered command and the song key are executable."""
    label = " ".join(label.splitlines())
    if len(command) > 100:
        return f"{markdown_text(label)}　{markdown_text(command)}"
    value = quote(command, safe="")
    if not group:
        return f'{markdown_text(label)}　<qqbot-cmd-enter text="{value}" />'
    # QQ limits both attributes to 100 characters before URL encoding.
    short = len(label) <= 100
    show = quote(label if short else "选择", safe="")
    tag = f'<qqbot-cmd-input text="{value}" show="{show}" />'
    return tag if short else f"{markdown_text(label)}　{tag}"


@dataclass(frozen=True)
class HelpItem:
    command: str
    description: str = ""
    label: str | None = None
    auto_send: bool = False


def markdown_command_action(
    command: str,
    label: str | None = None,
    *,
    group: bool,
    auto_send: bool = False,
) -> str:
    """Build a clickable QQ Markdown command link for help menus."""
    display = " ".join((label or command).splitlines()).strip() or command
    if len(command) > 100:
        return markdown_text(display)
    value = quote(command, safe="")
    if auto_send and not group:
        tag = f'<qqbot-cmd-enter text="{value}" />'
        if label and label.strip() and label.strip() != command.strip():
            return f"{markdown_text(display)}　{tag}"
        return tag
    short = len(display) <= 100
    show = quote(display if short else command[:100], safe="")
    return f'<qqbot-cmd-input text="{value}" show="{show}" />'


def render_help_markdown(
    title: str,
    items: Sequence[HelpItem | str],
    *,
    group: bool,
    intro: str = "",
    footer: str = "",
) -> str:
    lines = [f"## {markdown_text(title)}"]
    if intro:
        lines.append(markdown_text(intro))
    for item in items:
        if isinstance(item, str):
            if item.startswith("##"):
                lines.append(item)
            else:
                lines.append(markdown_text(item))
            continue
        action = markdown_command_action(
            item.command,
            item.label,
            group=group,
            auto_send=item.auto_send,
        )
        if item.description:
            lines.append(f"- {action} — {markdown_text(item.description)}")
        else:
            lines.append(f"- {action}")
    if footer:
        lines.append(markdown_text(footer))
    return "\n".join(lines)


def _join_text_segments(message):
    for kind, parts in groupby(message, key=lambda part: part.type):
        if kind == "text":
            yield MessageSegment.text("".join(part.data["text"] for part in parts))
        else:
            yield from parts


async def _send(bot, send, target, message, *args, group=False, **kwargs):
    if isinstance(message, str):
        return await send(target, message, *args, **kwargs)
    if isinstance(message, MessageSegment):
        message = Message(message)
    kinds = {part.type for part in message}
    group_mention = group and "mention_user" in kinds
    mixed_images = bool(kinds & _IMAGE_TYPES) and (
        bool(kinds & (_TEXT_TYPES | _MARKDOWN_TYPES))
        or sum(part.type in _IMAGE_TYPES for part in message) >= 2
    )
    if not (group_mention or mixed_images) or kinds - (_IMAGE_TYPES | _TEXT_TYPES | _MARKDOWN_TYPES | _EXTRAS):
        return await send(target, message, *args, **kwargs)

    async with AsyncExitStack() as cleanup:
        lines = []
        extras = Message()
        for part in _join_text_segments(message):
            if part.type in _EXTRAS:
                extras.append(part)
            elif part.type == "file_image":
                with timed_stage("qq_upload"):
                    image = await _upload(bot, part.data["content"], cleanup)
                lines.append("\n\n" + image + "\n\n")
            elif part.type == "image":
                url = str(part.data["url"])
                address = urlsplit(url)
                if address.scheme not in {"http", "https"} or not address.netloc:
                    raise ValueError("QQ Markdown 图片需要公网 HTTP(S) 地址。")
                url = quote(url, safe=":/?#[]@!$&'*+,;=%")
                lines.append(f"\n\n![图片]({url})\n\n")
            elif part.type == "text":
                lines.append(markdown_text(part.data["text"]))
            elif part.type == "markdown":
                md = part.data.get("markdown")
                content = md.content if hasattr(md, "content") else (md.get("content") if isinstance(md, dict) else "")
                if content:
                    lines.append(str(content))
            elif part.type == "mention_user":
                member = escape(part.data["user_id"], quote=True)
                lines.append(f'<qqbot-at-user id="{member}" />')
            elif part.type == "mention_everyone":
                lines.append("<qqbot-at-everyone />")
            else:
                lines.append(str(part))
        outgoing = Message(MessageSegment.markdown("".join(lines).strip("\n"))) + extras
        try:
            return await send(target, outgoing, *args, **kwargs)
        except (ActionFailed, AuditException) as error:
            if isinstance(error, AuditException) or error.status_code in {201, 202}:
                # QQ may still review and copy this image after the HTTP response.
                cleanup.pop_all()
            raise


def enable_qq_markdown(bot: Bot):
    """Install on this connected Bot so direct plugin sends use the same QQ wire format."""
    async def group(group_openid, message, *args, **kwargs):
        with timed_stage("qq_group_send"):
            return await _send(bot, super_send_group, group_openid, message, *args, group=True, **kwargs)

    async def private(openid, message, *args, **kwargs):
        return await _send(bot, super_send_private, openid, message, *args, **kwargs)

    async def multipart_upload(*args, **kwargs):
        with timed_stage("qq_multipart_upload"):
            return await super_multipart_upload(*args, **kwargs)

    async def call_api(api, **data):
        if stage := _API_STAGES.get(api):
            with timed_stage(f"{stage}_call"):
                return await super_call_api(api, **data)
        return await super_call_api(api, **data)

    # adapter-qq constructs Bot directly on both websocket and webhook connections.
    super_send_group = Bot.send_to_group.__get__(bot)
    super_send_private = Bot.send_to_c2c.__get__(bot)
    super_multipart_upload = Bot.post_group_upload.__get__(bot)
    super_call_api = Bot.call_api.__get__(bot)
    bot.call_api = call_api
    bot.send_to_group = group
    bot.send_to_c2c = private
    bot.post_group_upload = multipart_upload


class MarkdownQQAdapter(Adapter):
    def __init__(self, driver, **kwargs):
        super().__init__(driver, **kwargs)
        self._api_sessions: dict[str, HTTPClientSession] = {}
        self._resources: AsyncExitStack | None = None

    async def startup(self) -> None:
        async with AsyncExitStack() as resources:
            sessions = {}
            for bot in self.qq_config.qq_bots:
                sessions[bot.id] = await resources.enter_async_context(self.driver.get_session())
            self._api_sessions = sessions
            try:
                await resources.enter_async_context(defer_group_media_records(self))
                await super().startup()
            except BaseException:
                self._api_sessions.clear()
                raise
            self._resources = resources.pop_all()

    async def shutdown(self) -> None:
        try:
            await super().shutdown()
        finally:
            self._api_sessions.clear()
            resources, self._resources = self._resources, None
            if resources is not None:
                await resources.aclose()

    async def request(self, setup: Request) -> Response:
        session = self._api_sessions.get(setup.headers.get("X-Union-Appid", ""))
        if (session is None or setup.proxy is not None or setup.version != HTTPVersion.H11
                or not setup.url.is_absolute() or setup.url.origin() != self.get_api_base().origin()):
            return await super().request(setup)

        path = setup.url.path
        if path.startswith("/v2/groups/"):
            if setup.method == "POST" and path.endswith("/files"):
                with timed_stage("qq_upload_http"):
                    return await session.request(setup)
            if setup.method == "POST" and path.endswith("/messages"):
                with timed_stage("qq_submit_http"):
                    return await session.request(setup)
            if setup.method == "GET" and "/members/" in path:
                with timed_stage("qq_member_http"):
                    return await session.request(setup)
        return await session.request(setup)

    def bot_connect(self, bot: Bot):
        enable_qq_markdown(bot)
        super().bot_connect(bot)

    async def _call_api(self, bot: Bot, api: str, **data):
        if name := _API_STAGES.get(api):
            with timed_stage(name):
                return await super()._call_api(bot, api, **data)
        return await super()._call_api(bot, api, **data)
