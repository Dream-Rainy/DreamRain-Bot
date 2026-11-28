import asyncio
import sqlite3
import tempfile
from contextlib import closing
from io import BytesIO

from pathlib import Path

import brotli
import httpx
from loguru import logger

from .base import FetchUrl, FilePath
from .database import PCRDatabase, cn_data, jp_data, tw_data
from .util import download_stream


async def download_brotli_db(url: str, path: Path, max_retries: int = 3):
    path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(max_retries):
        try:
            decompressor = brotli.Decompressor()
            with path.open("wb") as f:
                async for chunk in download_stream(url):
                    f.write(decompressor.process(chunk))
            if not decompressor.is_finished():
                raise ValueError("Wiki 数据库下载不完整")
            return
        except (httpx.ConnectError, httpx.TimeoutException, httpx.RemoteProtocolError):
            if attempt == max_retries - 1:
                raise
            await asyncio.sleep(2 ** attempt)


def _validate_sqlite(path: Path, *, require_schedule: bool = False):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise ValueError("Wiki SQLite 体检失败")
        if require_schedule:
            db.execute("SELECT clan_battle_id, start_time FROM clan_battle_schedule LIMIT 1").fetchone()


async def _refresh_region(region: str, url: str, data: PCRDatabase):
    path = Path(data.db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".wiki-update-", dir=path.parent) as directory:
        staged = Path(directory) / path.name
        await download_brotli_db(url, staged)
        await asyncio.to_thread(_validate_sqlite, staged, require_schedule=region == "cn")
        supplement = None
        if region == "jp":
            supplement = Path(directory) / "supplement.db"
            await download_brotli_db(FetchUrl.jp_supplement_url.value, supplement)
            await asyncio.to_thread(_validate_sqlite, supplement)
            await asyncio.to_thread(PCRDatabase.merge_supplement_sync, staged, supplement)

        candidate = PCRDatabase(str(staged))
        try:
            if not await candidate.has_required_tables():
                raise ValueError("Wiki 数据库缺少角色或技能表")
            await candidate.init()
        finally:
            await candidate.engine.dispose()

        # Reopen pooled readers against the new file and publish the matching in-memory index.
        await data.engine.dispose()
        if supplement is not None:
            supplement.replace(FilePath.jp_supplement_db.value)
        staged.replace(path)
        data.all_chaeacters = candidate.all_chaeacters
        data.ex_character = candidate.ex_character
        data.max_unique_equip_lv = candidate.max_unique_equip_lv


async def update_pcr_database() -> dict[str, bool]:
    results = {}
    for region, url, data in (
        ("jp", FetchUrl.jp_url.value, jp_data),
        ("tw", FetchUrl.tw_url.value, tw_data),
        ("cn", FetchUrl.cn_url.value, cn_data),
    ):
        try:
            await _refresh_region(region, url, data)
        except Exception:
            logger.exception(f"Wiki {region} 更新失败")
            results[region] = False
        else:
            logger.info(f"Wiki {region} 更新完成")
            results[region] = True
    return results


def generate_pcr_fullcard(id_, star):
    return (
        f"{FetchUrl.fullcard_url.value}/{id_}{star}1.webp",
        FilePath.fullcard.value / f"fullcard_unit_{id_}{star}1.png",
    )


async def cache_download(url, save_path):
    save_path.parent.mkdir(parents=True, exist_ok=True)
    temp = BytesIO()
    async for chunk in download_stream(url):
        temp.write(chunk)
    with open(save_path, "wb") as f:  # 写入文件,防止出错
        f.write(temp.getvalue())


async def get_pcr_fullcard(id_):
    url, save_path = generate_pcr_fullcard(id_, 6)
    if save_path.exists():
        return save_path
    try:
        await cache_download(url, save_path)
        return save_path
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            url, save_path = generate_pcr_fullcard(id_, 3)
            if save_path.exists():
                return save_path
            if not save_path.exists():
                try:
                    await cache_download(url, save_path)
                    return save_path
                except httpx.HTTPStatusError as e:
                    if e.response.status_code == 404:
                        raise ValueError(f"暂无id为{id_}的全卡数据") from e


async def get_skill_icon(skill_icon_id):
    url = f"{FetchUrl.skill_icon_url.value}/{skill_icon_id}.webp"
    save_path = FilePath.skill_icon.value / f"{skill_icon_id}.png"
    if save_path.exists():
        return save_path
    try:
        await cache_download(url, save_path)
        return save_path
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            raise ValueError(f"暂无id为{skill_icon_id}的技能图标") from e


async def get_equipment_icon(equipment_icon_id):
    url = f"{FetchUrl.equipment_url.value}/{equipment_icon_id}.webp"
    save_path = FilePath.equipment.value / f"{equipment_icon_id}.png"
    if save_path.exists():
        return save_path
    try:
        await cache_download(url, save_path)
        return save_path
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            raise ValueError(f"暂无id为{equipment_icon_id}的装备图标") from e


async def get_enemy_icon(enemy_id):
    url = f"{FetchUrl.enemy_icon_url.value}/{enemy_id}.webp"
    save_path = FilePath.enemy.value / f"{enemy_id}.png"
    if save_path.exists():
        return save_path
    try:
        await cache_download(url, save_path)
        return save_path
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            return FilePath.icon.value / "kailu.png"  # 默认图标


async def get_teaser_icon(teaser_id, type_):
    utl = f"{FetchUrl.teaser_url.value.format(type_)}/{teaser_id}.webp"
    save_path = FilePath.teaser.value / f"{teaser_id}.png"
    if save_path.exists():
        return save_path
    try:
        await cache_download(utl, save_path)
        return save_path
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            raise ValueError(f"暂无id为{teaser_id}的预告图标") from e
