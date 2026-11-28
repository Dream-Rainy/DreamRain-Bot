"""Load the supported literal fields from an installed or downloaded character roster."""
import ast

from nonebot import logger

from .storage import PCR_DATA_FILE

_FIELDS = {"CHARA_NAME", "UnavailableChara", "CHARA_PROFILE"}
_MAX_SOURCE_LENGTH = 1_000_000


def parse_pcr_data(text: str) -> dict:
    if len(text) > _MAX_SOURCE_LENGTH:
        raise ValueError("角色名册文件过大")
    try:
        tree = ast.parse(text)
        data = {}
        for node in tree.body:
            # LandosolRoster labels its data sections with standalone strings.
            if (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
                    and isinstance(node.value.value, str)):
                continue
            if not isinstance(node, ast.Assign) or len(node.targets) != 1:
                raise ValueError("角色名册只接受字面量字段")
            target = node.targets[0]
            if not isinstance(target, ast.Name) or target.id not in _FIELDS or target.id in data:
                raise ValueError("角色名册包含未知或重复字段")
            data[target.id] = ast.literal_eval(node.value)
    except (SyntaxError, TypeError, ValueError, RecursionError) as exc:
        raise ValueError("无法解析角色名册的字面量数据") from exc

    names = data.get("CHARA_NAME")
    if not isinstance(names, dict) or 1000 not in names or len(names) < 2:
        raise ValueError("角色名册缺少角色或默认条目")
    if any(
        type(unit) is not int or unit < 1 or not isinstance(aliases, list) or not aliases
        or not all(isinstance(alias, str) for alias in aliases) or not aliases[0].strip()
        for unit, aliases in names.items()
    ):
        raise ValueError("角色名册的 ID 或别称格式有误")
    unavailable = data.get("UnavailableChara", set())
    if not isinstance(unavailable, set) or any(type(unit) is not int or unit < 1 for unit in unavailable):
        raise ValueError("角色名册的未实装角色格式有误")
    profiles = data.get("CHARA_PROFILE", {})
    if not isinstance(profiles, dict) or any(
        type(unit) is not int or unit < 1 or not isinstance(profile, dict)
        for unit, profile in profiles.items()
    ):
        raise ValueError("角色名册的资料格式有误")
    return data


def publish_pcr_data(data: dict) -> None:
    from . import _pcr_data

    # Several report renderers hold references to the original role-name mapping.
    for key, value in data.items():
        current = getattr(_pcr_data, key)
        current.clear()
        current.update(value)


def apply_pcr_data_override() -> bool:
    try:
        data = parse_pcr_data(PCR_DATA_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except (OSError, UnicodeError, ValueError) as exc:
        logger.warning(f"无法加载本地角色名册，沿用可用数据：{exc}")
        return False
    publish_pcr_data(data)
    return True
