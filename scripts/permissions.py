"""Offline import, export and reload of UUID permissions using the configured ORM bind."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path, document, *, create_only):
    if path.exists():
        if create_only:
            return
        current = _read(path)
        if not isinstance(current, dict) or current.get("version") != 4:
            raise ValueError(f"目标不是 v4 快照，已保留原文件：{path}")
    temporary = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=path.name + ".", delete=False)
    tmp = Path(temporary.name)
    try:
        with temporary:
            json.dump(document, temporary, ensure_ascii=False, indent=2)
            temporary.write("\n")
        if create_only:
            try:
                os.link(tmp, path)
            except FileExistsError:
                pass  # A concurrent import has already published the snapshot.
        else:
            tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


async def run_command(command, path, sessions):
    from src.plugins.permission_admin import store

    async def export(target, *, create_only=False):
        async with sessions() as db, db.begin():
            _write(target, await store.snapshot(db), create_only=create_only)
        return target

    if command == "export-v4":
        return await export(path)
    document = _read(path)
    target = path
    try:
        async with sessions() as db, db.begin():
            if command == "import-v3":
                await store.import_v3(db, document)
                target = path.with_suffix(".v4.json")
            elif command == "reload-v4":
                await store.reload_v4(db, document)
            else:
                raise ValueError("未知权限操作")
    except store.StaleSnapshot as exc:
        current = await export(path.with_suffix(".current.json"))
        raise store.StaleSnapshot(f"{exc}；已另存当前快照至 {current}") from exc

    try:
        return await export(target, create_only=command == "import-v3")
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"数据库已提交，快照写入失败。使用 export-v4 重新导出到新路径：{target}") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("import-v3", "export-v4", "reload-v4"))
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    from src.bootstrap import init_nonebot_app
    init_nonebot_app()
    from nonebot_plugin_orm import get_session

    try:
        target = asyncio.run(run_command(args.command, args.path, get_session))
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"{exc}\n")
    print(target)


if __name__ == "__main__":
    main()
