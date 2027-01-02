"""Command starts and registered text triggers used by the QQ migration observer."""
import re
from collections.abc import Callable, Iterable
from weakref import WeakKeyDictionary, WeakSet

from nonebot import get_driver
from nonebot.adapters.qq import GroupMessageCreateEvent
from nonebot.consts import CMD_KEY, PREFIX_KEY
from nonebot.rule import CommandRule, FullmatchRule, RegexRule, ShellCommandRule, StartswithRule, TrieRule


def command_start(text: str, starts: Iterable[str]) -> str | None:
    return max((start for start in starts if text.startswith(start)), key=len, default=None)


def strip_command_start(text: str) -> str:
    return text.removeprefix(command_start(text, get_driver().config.command_start) or "")


def command_names(*names: str) -> tuple[str, ...]:
    return tuple(start + name for start in get_driver().config.command_start | {""} for name in names)


def command_pattern(body: str) -> str:
    starts = sorted(get_driver().config.command_start - {""}, key=len, reverse=True)
    prefix = "(?:" + "|".join(map(re.escape, starts)) + ")?" if starts else ""
    return f"^{prefix}(?:{body})$"


def bare_command_matcher(
    *names: str,
    priority: int = 6,
    block: bool = True,
    permission=None,
):
    """Match only the bare parent command (allowing surrounding whitespace), never subcommands."""
    from nonebot import on_regex

    body = "|".join(re.escape(name) for name in names)
    inner = command_pattern(body).removeprefix("^").removesuffix("$")
    kwargs = {"flags": re.IGNORECASE, "priority": priority, "block": block}
    if permission is not None:
        kwargs["permission"] = permission
    return on_regex(rf"^\s*{inner}\s*$", **kwargs)


# Only inspect message syntax. Running a matcher rule here can start a game or send Alconna help.
_native = WeakKeyDictionary()
_text_rules = WeakKeyDictionary()
_background_link = WeakSet()
_group_checks = WeakKeyDictionary()
_command_rules = (CommandRule, ShellCommandRule)
_builtin_rules = (*_command_rules, FullmatchRule, StartswithRule, RegexRule)


def _alconna_trigger(command):
    from arclet.alconna import command_manager
    from arclet.alconna.exceptions import InvalidParam

    analyser = command_manager.require(command)
    header = analyser.command_header
    literals = header.content if isinstance(header.content, set) and not header.compact else None
    simple = (literals is not None and command.separators == (" ",)
              and all(" " not in key for key in literals))
    argv_type = type(command_manager.resolve(command))

    def matches(text):
        if simple:
            first, _, rest = text.partition(" ")
            if first in literals:
                return True
            if not command_manager.get_shortcut(command):
                return False
            words = [first, rest.lstrip()] if rest.strip() else [first]
        else:
            # Use a separate argv so a syntax probe never changes the live parser's state.
            argv = argv_type(command.meta, command.namespace_config, command.separators)
            argv.build(text)
            try:
                analyser.header_handler(header, argv)
                return True
            except InvalidParam as error:
                first = error.args[1]
                if not isinstance(first, str) or not first or not command_manager.get_shortcut(command):
                    return False
                words = [first, *argv.release(no_split=True)]
        try:
            command_manager.find_shortcut(command, words)
            return True
        except ValueError:
            return False

    return matches


def _text_trigger(rule):
    if isinstance(rule, FullmatchRule):
        names = frozenset(rule.msg)
        return (lambda text: text.casefold() in names) if rule.ignorecase else names.__contains__
    if isinstance(rule, StartswithRule):
        prefixes = tuple(re.escape(name) for name in rule.msg)
        return re.compile("(?:" + "|".join(prefixes) + ")", re.I if rule.ignorecase else 0).match
    if isinstance(rule, RegexRule):
        return re.compile(rule.regex, rule.flags).search
    return None


def _group_check(rule, text_trigger):
    if type(rule) in _command_rules:
        commands = frozenset(rule.cmds)

        def matches_command(event, state):
            prefix = state.get(PREFIX_KEY)
            return prefix is None or prefix[CMD_KEY] in commands

        return matches_command
    if type(rule) is RegexRule:
        # NoneBot's RegexRule checks the rendered message, including non-text segments.
        return lambda event, state: text_trigger(str(event.get_message()))
    if type(rule) in (FullmatchRule, StartswithRule):
        return lambda event, state: text_trigger(event.get_plaintext())
    return None


def _plain_alconna_group_check(text_trigger):
    def matches(event, _state):
        message = event.get_message()
        original = getattr(event, "original_message", None)
        # The QQ SDK keeps a copy even when neither a mention nor a reply changed the message.
        if (len(message) != 1 or not message[0].is_text() or event.reply
                or (original is not None and original != message)):
            return True
        text = message[0].data["text"].strip()
        # The lightweight shortcut probe uses literal space splitting for simple headers.
        if any(char in "\"'\\" or (char.isspace() and char != " ") for char in text):
            return True
        return text_trigger(text)

    return matches


def register_command_syntax(
    matcher, enabled: bool, trigger: Callable | None, *, observe: bool = True, wait_for_link: bool = True,
):
    _native.pop(matcher, None)
    _text_rules.pop(matcher, None)
    _background_link.discard(matcher)
    _group_checks.pop(matcher, None)
    if not enabled:
        return

    rule = next((dep.call for dep in matcher.rule.checkers if isinstance(dep.call, _builtin_rules)), None)
    text_trigger = _text_trigger(rule)
    if check := _group_check(rule, text_trigger):
        _group_checks[matcher] = check
    if not observe:
        return
    if not wait_for_link:
        _background_link.add(matcher)
    if trigger is not None:
        _text_rules[matcher] = trigger
    elif isinstance(rule, _command_rules):
        _native[matcher] = rule.cmds
    elif text_trigger is not None:
        _text_rules[matcher] = text_trigger
    elif hasattr(matcher, "command") and hasattr(matcher, "basepath"):
        text_trigger = _alconna_trigger(matcher.command())
        _text_rules[matcher] = text_trigger
        if getattr(matcher, "prefilter_qq_group_text", False):
            _group_checks[matcher] = _plain_alconna_group_check(text_trigger)


def group_candidate_matches(matcher, event, state) -> bool:
    if isinstance(event, GroupMessageCreateEvent) and matcher.expire_time is None:
        if check := _group_checks.get(matcher):
            return bool(check(event, state))
    return True


def registered_command(text: str) -> bool:
    match = TrieRule.prefix.longest_prefix(text)
    if match and any(match.value.command in commands for commands in _native.values()):
        return True
    return any(check(text) for check in _text_rules.values())


def may_reply_before_link(text: str) -> bool:
    """Allow a read-only lookup to reply while the gateways verify identities."""
    prefix = TrieRule.prefix.longest_prefix(text)
    if prefix:
        suffix = text[len(prefix.key):]
        if suffix and not suffix[0].isspace():
            return False
        native = {
            matcher for matcher, commands in _native.items()
            if prefix.value.command in commands
        }
        if not native or not native.issubset(_background_link):
            return False
    elif not any(check(text) for matcher, check in _text_rules.items() if matcher in _background_link):
        return False

    # One message can match a lookup and a separate business command.
    return not any(check(text) for matcher, check in _text_rules.items() if matcher not in _background_link)
