from __future__ import annotations

import sys
from pathlib import Path

import nonebot
from src.qq_markdown import MarkdownQQAdapter as QQAdapter
from nonebot.adapters.qq.config import Config as QQConfig
from nonebot.drivers import Driver
from nonebot.plugin import Plugin

from src.onebot_routing import GroupRoutedAdapter as OnebotAdapter
from src.plugin_routing import Protocol, RoutingConfig, register_feature, restrict_legacy_matchers
from src.request_timing import install_loop_monitor

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_SRC_ROOT = _PROJECT_ROOT / "src"
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))


# Patched protocol boundaries share the installed wheels' engines, assets and migrations.
_ADAPTER_PACKAGES = _SRC_ROOT / "plugin_adapters" / "upstream"
if str(_ADAPTER_PACKAGES) not in sys.path:
    sys.path.insert(0, str(_ADAPTER_PACKAGES))


def register_configured_adapters(driver: Driver) -> set[Protocol]:
    configured = nonebot.get_plugin_config(RoutingConfig).bot_adapters
    if configured is None:
        selected: set[Protocol] = {"onebot.v11"}
        if nonebot.get_plugin_config(QQConfig).qq_bots:
            selected.add("qq")
    else:
        selected = set(configured)
        if "qq" in selected and not nonebot.get_plugin_config(QQConfig).qq_bots:
            raise ValueError("BOT_ADAPTERS 启用了 qq，请配置 QQ_BOTS")
    if "onebot.v11" in selected:
        driver.register_adapter(OnebotAdapter)
    if "qq" in selected:
        driver.register_adapter(QQAdapter)
    return selected


def load_whateat_plugin() -> Plugin | None:
    name = "nonebot_plugin_whateat_pic"
    plugin = nonebot.get_plugin(name) or nonebot.load_plugin(name)
    if plugin is not None:
        from nonebot_plugin_whateat_pic.matcher import drink_pic_matcher, eat_pic_matcher

        for matcher, name in ((eat_pic_matcher, "今天吃什么"), (drink_pic_matcher, "今天喝什么")):
            for start in nonebot.get_driver().config.command_start - {""}:
                matcher.shortcut(start + name, command=name, fuzzy=False)
        for matcher in plugin.matcher:
            register_feature(matcher, "whateat.eat", native=True)
    return plugin


def init_nonebot_app():
    nonebot.init()

    driver = nonebot.get_driver()
    install_loop_monitor(driver)

    protocols = register_configured_adapters(driver)
    # 先注册协议，让依赖库可以发现所有已启用的适配器。
    nonebot.load_plugin("nonebot_plugin_saa")

    nonebot.load_plugins("src/plugins")
    nonebot.load_plugin("nonebot_plugin_analysis_bilibili")
    load_whateat_plugin()
    for name, feature in (("nonebot_plugin_memes", "memes"), ("nonebot_plugin_wordcloud", "wordcloud"),
                          ("nonebot_plugin_guess_song", "guess_song")):
        plugin = nonebot.load_plugin(name)
        if plugin:
            for matcher in plugin.matcher:
                register_feature(matcher, feature, native=True, passive=getattr(matcher, "ordinary_group_message", False))
    if "qq" in protocols:
        from src.plugin_adapters.uninfo import install_group_supplier
        install_group_supplier()
    if "qq" in protocols:
        restrict_legacy_matchers(nonebot.get_loaded_plugins())

    from src.plugins import management

    management.register_startup(driver)

    return driver
