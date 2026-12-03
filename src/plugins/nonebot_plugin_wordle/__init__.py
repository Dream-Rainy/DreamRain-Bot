import asyncio
import re
from asyncio import TimerHandle
from typing import Annotated, Any

from nonebot import on_regex, require
from nonebot.adapters import Bot, Event
from nonebot.adapters.qq.event import QQMessageEvent
from nonebot.log import logger
from nonebot.matcher import Matcher
from nonebot.params import Depends, EventToMe, RegexDict
from nonebot.plugin import PluginMetadata, inherit_supported_adapters
from nonebot.utils import run_sync
from src.plugin_routing import register_feature
from src.plugins.platform_adapter.identity import dispatch_subjects

require("nonebot_plugin_alconna")

from nonebot_plugin_alconna import (
    AlcMatches,
    Alconna,
    AlconnaQuery,
    Args,
    Image,
    Option,
    Query,
    Text,
    UniMessage,
    on_alconna,
)
from .data_source import GuessResult, Wordle
from .utils import dic_list, random_word

__plugin_meta__ = PluginMetadata(
    name="猜单词",
    description="wordle猜单词游戏",
    usage=(
        "@我 + “猜单词”开始游戏；\n"
        "答案为指定长度单词，发送对应长度单词即可；\n"
        "绿色块代表此单词中有此字母且位置正确；\n"
        "黄色块代表此单词中有此字母，但该字母所处位置不对；\n"
        "灰色块代表此单词中没有此字母；\n"
        "猜出单词或用光次数则游戏结束；\n"
        "发送“结束”结束游戏；发送“提示”查看提示；\n"
        "可使用 -l/--length 指定单词长度，默认为5；\n"
        "可使用 -d/--dictionary 指定词典，默认为CET4\n"
        f"支持的词典：{'、'.join(dic_list)}"
    ),
    type="application",
    homepage="https://github.com/noneplugin/nonebot-plugin-wordle",
    supported_adapters=inherit_supported_adapters("nonebot_plugin_alconna"),
    extra={
        "example": "@我 猜单词 -l 6 -d CET6",
    },
)


games: dict[str, Wordle] = {}
timers: dict[str, TimerHandle] = {}

async def game_scope(bot: Bot, event: Event) -> str:
    subjects = await dispatch_subjects(bot, event)
    return subjects.group or subjects.user


GameScope = Annotated[str, Depends(game_scope)]


wordle_alc = Alconna(
    "wordle",
    Option("-l|--length", Args["length", int], help_text="单词长度"),
    Option("-d|--dictionary", Args["dictionary", str], help_text="词典"),
)

matcher_wordle = on_alconna(
    wordle_alc,
    aliases=("猜单词",),
    use_cmd_start=True,
    block=True,
    priority=13,
)
matcher_hint = on_alconna(
    "提示",
    use_cmd_start=True,
    block=True,
    priority=13,
)
matcher_stop = on_alconna(
    "结束",
    aliases=("结束游戏", "结束猜单词"),
    use_cmd_start=True,
    block=True,
    priority=13,
)
for command_matcher in (matcher_wordle, matcher_hint, matcher_stop):
    command_matcher.prefilter_qq_group_text = True
    register_feature(command_matcher, "wordle", native=True)

word_pattern = re.compile(r"^(?P<word>[a-zA-Z]{3,8})$")
matcher_word = on_regex(word_pattern.pattern, block=False, priority=14)
register_feature(matcher_word, "wordle", passive=True, stateless=True,
                 message_match=lambda text: bool(games) and word_pattern.fullmatch(text) is not None)


def stop_game(scope: str):
    if timer := timers.pop(scope, None):
        timer.cancel()
    games.pop(scope, None)


async def stop_game_timeout(matcher: Matcher, scope: str):
    game = games.get(scope)
    stop_game(scope)
    if game:
        msg = "猜单词超时，游戏结束"
        if len(game.guessed_words) >= 1:
            msg += f"\n{game.result}"
        await matcher.send(msg)


def set_timeout(matcher: Matcher, scope: str, timeout: float = 300):
    if timer := timers.get(scope):
        timer.cancel()
    loop = asyncio.get_running_loop()
    timers[scope] = loop.call_later(
        timeout, lambda: asyncio.create_task(stop_game_timeout(matcher, scope))
    )


@matcher_wordle.handle()
async def _(
    matcher: Matcher,
    event: Event,
    scope: GameScope,
    alc_matches: AlcMatches,
    to_me: bool = EventToMe(),
    length: Query[int] = AlconnaQuery("length", 5),
    dictionary: Query[str] = AlconnaQuery("dictionary", "CET4"),
):
    header_match = str(alc_matches.header_match.result)
    command = str(wordle_alc.command)
    if scope in games or not (isinstance(event, QQMessageEvent) or to_me or header_match != command):
        logger.debug("Not to me, ignore")
        matcher.block = False
        await matcher.finish()

    if length.result < 3 or length.result > 8:
        await matcher.finish("单词长度应在3~8之间")

    if dictionary.result not in dic_list:
        await matcher.finish("支持的词典：" + ", ".join(dic_list))

    word, meaning = random_word(dictionary.result, length.result)
    game = Wordle(word, meaning)

    games[scope] = game
    set_timeout(matcher, scope)

    msg = Text(
        f"你有{game.rows}次机会猜出单词，单词长度为{game.length}，请发送单词"
    ) + Image(raw=await run_sync(game.draw)())
    await msg.send()


@matcher_hint.handle()
async def _(matcher: Matcher, scope: GameScope):
    if (game := games.get(scope)) is None:
        matcher.block = False
        return
    set_timeout(matcher, scope)

    hint = game.get_hint()
    if not hint.replace("*", ""):
        await matcher.finish("你还没有猜对过一个字母哦~再猜猜吧~")

    await UniMessage.image(raw=await run_sync(game.draw_hint)(hint)).send()


@matcher_stop.handle()
async def _(matcher: Matcher, scope: GameScope):
    if (game := games.get(scope)) is None:
        matcher.block = False
        return
    stop_game(scope)

    msg = "游戏已结束"
    if len(game.guessed_words) >= 1:
        msg += f"\n{game.result}"
    await matcher.finish(msg)


@matcher_word.handle()
async def handle_word(matcher: Matcher, scope: GameScope, matched: dict[str, Any] = RegexDict()):
    word = str(matched["word"])
    game = games.get(scope)
    if game is None or len(word) != game.length:
        return
    matcher.block = True
    set_timeout(matcher, scope)
    result = game.guess(word)

    if result in [GuessResult.WIN, GuessResult.LOSS]:
        stop_game(scope)
        msg = Text(
            (
                "恭喜你猜出了单词！"
                if result == GuessResult.WIN
                else "很遗憾，没有人猜出来呢"
            )
            + f"\n{game.result}"
        ) + Image(raw=await run_sync(game.draw)())
        await msg.send()

    elif result == GuessResult.DUPLICATE:
        await matcher.finish("你已经猜过这个单词了呢")

    elif result == GuessResult.ILLEGAL:
        await matcher.finish(f"你确定 {word} 是一个合法的单词吗？")

    else:
        await UniMessage.image(raw=await run_sync(game.draw)()).send()
