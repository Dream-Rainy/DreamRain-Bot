from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

import nonebot
import pytest
import pytest_asyncio
from dotenv import dotenv_values
from nonebug import NONEBOT_INIT_KWARGS
from nonebot.plugin import get_plugin
from nonebot.adapters.qq import Adapter as QQAdapter, Bot as QQBot
from nonebot.adapters.qq.config import BotInfo
from nonebot.adapters.qq.models import User
from nonebot.drivers import Request, Response
from tortoise import Tortoise

from arcade_helper.storage.tortoise import (
    MODEL_MODULE as ARCADE_HELPER_MODEL_MODULE,
    CATALOG_MODEL_MODULE, ALIAS_MODEL_MODULE,
    initialize_catalog_storage, migrate_catalog_identities,
)
from tests.fixtures.song_seed import seed_song_data


BOT_MODEL_MODULE = "src.plugins.chiffon_bot.infra.db.models"


@pytest.fixture
def upstream_qq_transport(app, monkeypatch):
    """Record the raw QQ SDK wire format for external-plugin compatibility checks."""
    adapter = QQAdapter(nonebot.get_driver())
    bot = QQBot(adapter, "test-app", BotInfo(id="test-app", secret="fixture", use_websocket=False))
    bot.self_info = User(id="bot-openid")
    requests = []

    async def request(req: Request) -> Response:
        if req.url.path == "/app/getAppAccessToken":
            return Response(200, content=b'{"access_token":"fixture","expires_in":7200}')
        requests.append((req.url.path, req.content if req.method == "PUT" else req.json))
        if req.url.path == "/v2/media-images/prepare":
            key = req.json["md5"]
            return Response(200, content=json.dumps({"upload_id": key, "presigned_url": "https://fixture.cos.test/" + key}).encode())
        if req.url.host == "fixture.cos.test":
            return Response(200, headers={"ETag": req.url.path[1:]})
        if req.url.path == "/v2/media-images/complete":
            key = req.json["upload_id"]
            return Response(200, content=json.dumps({"image_id": key, "url": "qqbot-media://image/v1/" + key}).encode())
        if req.url.path.endswith("/files"):
            return Response(200, content=b'{"file_info":"uploaded-song-card"}')
        return Response(200, content=b'{"id":"reply-1"}')

    monkeypatch.setattr(adapter, "request", request)
    return bot, requests


@pytest.fixture
def qq_transport(upstream_qq_transport):
    from src.qq_markdown import enable_qq_markdown

    bot, requests = upstream_qq_transport
    enable_qq_markdown(bot)  # NoneBug constructs its Bot without a gateway connection.
    return bot, requests


def _drop_imported_module_tree(module_name: str) -> None:
    for name in list(sys.modules):
        if name == module_name or name.startswith(f"{module_name}."):
            del sys.modules[name]


def load_nonebot_plugin(module_name: str, plugin_name: str):
    plugin = get_plugin(plugin_name)
    if plugin is not None:
        return plugin

    _drop_imported_module_tree(module_name)
    plugin = nonebot.load_plugin(module_name)
    assert plugin is not None
    return plugin


def load_saa_plugin():
    return load_nonebot_plugin("nonebot_plugin_saa", "nonebot_plugin_saa")


def load_chiffon_bot_plugin():
    load_saa_plugin()
    return load_nonebot_plugin("src.plugins.chiffon_bot", "chiffon_bot")


def pytest_configure(config: pytest.Config) -> None:
    # NoneBot merges application mappings from dotenv. Use only test-enrolled accounts.
    settings = pytest.MonkeyPatch()
    settings.setenv("OPENID_OFFICIAL_UINS", "{}")
    settings.setenv("OPENID_FIRST_COMMAND_USERS", "{}")
    settings.setenv("OPENID_AUTO_BIND_GROUPS", "[]")
    settings.setenv("OPENID_AUTO_BIND_ALL", "false")
    config.add_cleanup(settings.undo)
    example = dotenv_values(PROJECT_ROOT / ".env.example", interpolate=False)
    config.stash[NONEBOT_INIT_KWARGS] = {
        "driver": "~fastapi+~httpx",
        "command_start": json.loads(example["COMMAND_START"]),
        "command_sep": json.loads(example["COMMAND_SEP"]),
        "host": "127.0.0.1",
        "port": 18080,
        "superusers": {"test_superuser"},
        "lxns_api_key": "test",
        "lxns_client_id": "test",
        "lxns_client_secret": "test",
        "db_engine": "sqlite",
        "db_url": "data/test.sqlite3",
        "permission_admin_path": "data/test-permissions.json",
    }


@pytest.fixture()
def loaded_chiffon_bot(app):
    return load_chiffon_bot_plugin()


@pytest.fixture()
def loaded_openid(app):
    return load_nonebot_plugin("src.plugins.openid", "openid")


@pytest.fixture(scope="session")
def sqlite_templates(tmp_path_factory) -> Path:
    return tmp_path_factory.mktemp("sqlite-templates")


def _save_sqlite_template(database: Path, template: Path) -> None:
    # Back up committed data, including WAL pages, and publish the finished file.
    with TemporaryDirectory(dir=template.parent) as directory:
        snapshot = Path(directory) / template.name
        with (
            closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as source,
            closing(sqlite3.connect(snapshot)) as destination,
        ):
            source.backup(destination)
        snapshot.replace(template)


@pytest_asyncio.fixture()
async def seeded_song_db(tmp_path: Path, loaded_chiffon_bot, uuid_storage, monkeypatch, sqlite_templates: Path):
    db_path = tmp_path / "songs.sqlite3"
    template = sqlite_templates / db_path.name
    restored = template.is_file()
    if restored:
        copyfile(template, db_path)

    await Tortoise.init(
        {
            "connections": {
                "default": {
                    "engine": "tortoise.backends.sqlite",
                    "credentials": {"file_path": str(db_path)},
                }
            },
            "apps": {
                "models": {
                    "models": [ARCADE_HELPER_MODEL_MODULE, BOT_MODEL_MODULE, CATALOG_MODEL_MODULE, ALIAS_MODEL_MODULE],
                    "default_connection": "default",
                }
            },
        }
    )
    try:
        if restored:
            # Open the connection before tests can start concurrent transactions.
            await Tortoise.get_connection("default").execute_query("SELECT 1")
        else:
            await Tortoise.generate_schemas()
            await seed_song_data()

        from src.plugins.chiffon_bot.integrations.lxns.client import lxns_client

        async def fixture_sites(**kwargs):
            return []

        # Each DB-backed test owns its source scope; do not import live catalogs.
        monkeypatch.setattr(lxns_client.data.catalog.arcade_songs, "sites", fixture_sites)
        lxns_client.data.catalog._catalog_games = None
        lxns_client.identities._song_cache.clear()
        lxns_client.catalog.search.invalidate_alias_cache()
        lxns_client.data.catalog.search.invalidate_alias_cache()
        if not restored:
            await initialize_catalog_storage()
            await migrate_catalog_identities(store=lxns_client.identities, dry_run=False)
            _save_sqlite_template(db_path, template)

        await lxns_client.data.lifecycle.start()
        yield
    finally:
        from tortoise.connection import connections

        await Tortoise.close_connections()
        await Tortoise._reset_apps()
        Tortoise._inited = False
        if connections._db_config:
            connections._db_config.clear()


@pytest.fixture()
def song_indexes(seeded_song_db):
    from src.plugins.chiffon_bot.integrations.lxns.plugin_data import plugin_data
    from tests.fixtures.song_seed import (
        CHUNI_SONG_ID,
        CHUNI_SONG_TITLE,
        MAI_SONG_ID,
        MAI_SONG_TITLE,
    )

    plugin_data.mai_song_index = {MAI_SONG_ID: MAI_SONG_TITLE}
    plugin_data.chuni_song_index = {CHUNI_SONG_ID: CHUNI_SONG_TITLE}
    plugin_data.mai_song_data = {}
    plugin_data.chuni_song_data = {}
    return plugin_data


@pytest_asyncio.fixture
async def uuid_storage(app, tmp_path: Path, monkeypatch, sqlite_templates: Path):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from src.plugins.platform_adapter import identity
    from src.plugins.priconne.clanbattle import sql
    from tests.fixtures.clanbattle import create_battle_tables

    db_path = tmp_path / "identity.sqlite"
    template = sqlite_templates / db_path.name
    restored = template.is_file()
    if restored:
        copyfile(template, db_path)

    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(sql, "get_session", sessions)
    monkeypatch.setattr(identity, "get_session", sessions)
    try:
        if not restored:
            async with engine.begin() as connection:
                await connection.run_sync(create_battle_tables)
                from src.plugins.permission_admin import store
                for table in store.TABLES:
                    await connection.run_sync(table.create)
            _save_sqlite_template(db_path, template)
        yield sessions
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def calendar_storage(uuid_storage):
    from src.plugins.platform_adapter import delivery
    from src.plugins.priconne.orm.models import CalendarSubscription

    async with uuid_storage.begin() as db:
        conn = await db.connection()
        for table in (CalendarSubscription.__table__, *delivery.TABLES):
            await conn.run_sync(table.create)
    return uuid_storage


@pytest_asyncio.fixture
async def arena_storage(uuid_storage):
    from src.plugins.platform_adapter import delivery
    from src.plugins.priconne.orm.arena import TABLES
    async with uuid_storage.begin() as db:
        connection = await db.connection()
        for table in (*delivery.TABLES, *TABLES):
            await connection.run_sync(table.create)
    return uuid_storage


@pytest.fixture
def qq_mailbox(app, monkeypatch):
    """Capture only the SMTP transport. The bot builds and addresses the real message."""
    import smtplib
    from unittest.mock import MagicMock

    smtp = MagicMock()
    monkeypatch.setattr(smtplib, "SMTP_SSL", smtp)
    monkeypatch.setattr(nonebot.get_driver().config, "openid_mail", {
        "host": "localhost", "port": 2465, "sender": "bot@example.test",
        "password": "fixture-password", "code_key": "k" * 32,
    }, raising=False)
    messages = []
    smtp.return_value.__enter__.return_value.send_message.side_effect = messages.append
    return messages
