import traceback
from nonebot.log import logger
from tortoise import Tortoise

from arcade_helper.storage.tortoise import (
    MODEL_MODULE as ARCADE_HELPER_MODEL_MODULE,
    CATALOG_MODEL_MODULE,
    ALIAS_MODEL_MODULE,
    initialize_catalog_storage,
    upgrade_catalog_schema,
    migrate_catalog_identities,
    TortoiseCatalogStore,
    migrate_tortoise_account_store_v2,
)


BOT_MODEL_MODULE = "src.plugins.chiffon_bot.infra.db.models"

_ENGINE_BACKENDS: dict[str, str] = {
    "sqlite": "tortoise.backends.sqlite",
    "postgres": "tortoise.backends.asyncpg",
    "mysql": "tortoise.backends.mysql",
}


def _resolve_db_settings(*, db_url: str | None, db_settings: dict | None) -> dict:
    if db_settings is not None:
        return db_settings

    try:
        from ... import plugin_config

        engine = (plugin_config.db_engine or "sqlite").lower()
        backend = _ENGINE_BACKENDS.get(engine)
        if backend is None:
            raise ValueError(f"Unsupported db_engine: {engine}")

        credentials = dict(plugin_config.db_credentials or {})
        if engine == "sqlite":
            file_path = db_url or plugin_config.db_url or "data/chiffon_bot/db.sqlite3"
            credentials = {"file_path": file_path} | credentials

        return {"engine": backend, "credentials": credentials}
    except Exception as e:
        traceback.print_exc()
        print(f"Warning: Failed to load plugin_config (fallback to sqlite): {e}")
        file_path = db_url or "data/chiffon_bot/db.sqlite3"
        return {"engine": _ENGINE_BACKENDS["sqlite"], "credentials": {"file_path": file_path}}

async def init(*, db_url: str | None = None, db_settings: dict | None = None):
    db_settings = _resolve_db_settings(db_url=db_url, db_settings=db_settings)

    config = {
        "connections": {"default": db_settings},
        "apps": {
            "models": {
                "models": [ARCADE_HELPER_MODEL_MODULE, BOT_MODEL_MODULE, CATALOG_MODEL_MODULE, ALIAS_MODEL_MODULE],
                "default_connection": "default",
            }
        },
    }
    # 先初始化 Tortoise 连接（但不生成 schema）
    await Tortoise.init(config)
    
    from .migrations import auto_migrate
    if not await auto_migrate(silent=True):
        await Tortoise.generate_schemas()

    await migrate_tortoise_account_store_v2()
    # A partial S1 installation may lack catalog_imports, which the additive
    # upgrader also uses. Create missing tables, then upgrade existing columns;
    # neither failure is swallowed and no alias service starts before both pass.
    await initialize_catalog_storage()
    await upgrade_catalog_schema(dry_run=False)
    reports = await migrate_catalog_identities(store=TortoiseCatalogStore(enable_aliases=True), dry_run=False)
    for game, report in reports.items():
        if report.invalid:
            logger.warning(
                f"[{game}] 旧曲库身份回填跳过 {len(report.invalid)} 条无效记录（旧数据保留）："
                + "；".join(report.invalid)
            )


async def close():
    from tortoise.connection import connections

    if not Tortoise._inited:
        return
    await Tortoise.close_connections()
    await Tortoise._reset_apps()
    Tortoise._inited = False
    if connections._db_config:
        connections._db_config.clear()
