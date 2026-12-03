from enum import IntEnum
from pathlib import Path
from typing import Any, Optional

import yaml
from meme_generator import Meme, get_memes, search_memes
from nonebot.compat import PYDANTIC_V2, type_validate_python
from src.plugin_adapters import memes as policy
from nonebot.log import logger
from nonebot_plugin_localstore import get_config_file
from pydantic import BaseModel

from .config import memes_config

config_path = get_config_file("nonebot_plugin_memes", "meme_manager.yml")


class MemeMode(IntEnum):
    BLACK = 0
    WHITE = 1


class MemeConfig(BaseModel):
    mode: MemeMode = MemeMode.BLACK
    white_list: list[str] = []
    black_list: list[str] = []

    if PYDANTIC_V2:
        from pydantic import field_serializer

        @field_serializer("mode")
        def get_eunm_value(self, v: MemeMode, info) -> int:
            return v.value
    else:

        class Config:
            use_enum_values = True


class MemeManager:
    def __init__(self, path: Path = config_path):
        self.__path = path
        self.__meme_config: dict[str, MemeConfig] = {}
        self.__meme_dict = {
            meme.key: meme
            for meme in filter(
                lambda meme: meme.key not in memes_config.memes_disabled_list,
                sorted(get_memes(), key=lambda meme: meme.key),
            )
        }
        self.__meme_names: dict[str, list[Meme]] = {}
        self.__load()
        self.__refresh_names()

    def get_meme(self, meme_key: str) -> Optional[Meme]:
        return self.__meme_dict.get(meme_key, None)

    def get_memes(self) -> list[Meme]:
        return list(self.__meme_dict.values())

    def configured_scenes(self):
        return {scene for config in self.__meme_config.values()
                for scene in (*config.black_list, *config.white_list)}

    async def set_access(self, scene, meme_key, allowed):
        await policy.set_access(scene, meme_key, self.__meme_config[meme_key].mode, allowed)

    async def change_mode(self, mode, meme_key):
        await policy.change_mode(meme_key, mode)

    def find(self, meme_name: str) -> list[Meme]:
        meme_name = meme_name.lower()
        if meme_name in self.__meme_names:
            return self.__meme_names[meme_name]
        return []

    def search(self, meme_name: str, include_tags: bool = False) -> list[Meme]:
        meme_keys = search_memes(meme_name, include_tags=include_tags)
        meme_keys = [key for key in meme_keys if key in self.__meme_dict]
        return [self.__meme_dict[key] for key in meme_keys]

    def check(self, scene, meme_key: str) -> bool:
        config = self.__meme_config.get(meme_key)
        if config is None:
            return False
        mode = scene.modes.get(meme_key, config.mode)
        override = scene.access.get((meme_key, mode))
        if override is not None:
            return override
        if mode == MemeMode.BLACK:
            return scene.keys.isdisjoint(config.black_list)
        return not scene.keys.isdisjoint(config.white_list)

    def __load(self):
        self.__meme_config = {key: MemeConfig() for key in self.__meme_dict}
        if self.__path.is_file():
            with self.__path.open(encoding="utf-8") as f:
                saved = yaml.safe_load(f) or {}
            self.__meme_config.update({key: type_validate_python(MemeConfig, value) for key, value in saved.items()})

    def __refresh_names(self):
        self.__meme_names = {}
        for meme in self.__meme_dict.values():
            names = set()
            names.add(meme.key.lower())
            for keyword in meme.info.keywords:
                names.add(keyword.lower())
            for shortcut in meme.info.shortcuts:
                names.add(shortcut.pattern.lower())
                if shortcut.humanized:
                    names.add(shortcut.humanized.lower())
            for name in names:
                if name not in self.__meme_names:
                    self.__meme_names[name] = []
                self.__meme_names[name].append(meme)


meme_manager = MemeManager()
