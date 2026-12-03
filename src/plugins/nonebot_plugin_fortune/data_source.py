import json
import random
from datetime import date, datetime

from .config import FortuneThemesDict, fortune_config
from .utils import theme_flag_check


class FortuneManager:
    def __init__(self):
        self._specific_rules = {}
        self._specific_rules_file = fortune_config.fortune_path / "specific_rules.json"

    def specific_check(self, charac: str) -> str | None:
        """
        检测是否有该签底规则
        检查指定规则的签底所对应主题是否开启或路径是否存在
        """
        self._load_specific_rules()

        if not self._specific_rules.get(charac, False):
            return None

        spec_path: str = random.choice(self._specific_rules[charac])
        for theme in FortuneThemesDict:
            if theme in spec_path:
                return spec_path if theme_flag_check(theme) else None

        return None

    @staticmethod
    def clean_out_pics() -> None:
        """
        Clean all the pictures saved at yesterday.
        """
        dirPath: Path = fortune_config.fortune_path / "out"
        if not dirPath.is_dir():
            return
        for pic in dirPath.iterdir():
            # Rendering can overlap the cron boundary. Keep files produced today.
            try:
                if pic.is_file() and datetime.fromtimestamp(pic.stat().st_mtime).date() < date.today():
                    pic.unlink(missing_ok=True)
            except FileNotFoundError:
                continue

    @staticmethod
    def get_available_themes() -> str:
        """
        获取可设置的抽签主题
        """
        msg: str = "可选抽签主题"
        for theme in FortuneThemesDict:
            if theme != "random" and theme_flag_check(theme):
                msg += f"\n{FortuneThemesDict[theme][0]}"

        return msg

    @staticmethod
    def theme_enable_check(_theme: str) -> bool:
        """
        Check whether a theme is enable
        """
        return _theme == "random" or theme_flag_check(_theme)

    def _load_specific_rules(self) -> None:
        """
        读取签底指定规则 READ ONLY
        """
        with open(self._specific_rules_file, "r", encoding="utf-8") as f:
            self._specific_rules = json.load(f)


fortune_manager = FortuneManager()
