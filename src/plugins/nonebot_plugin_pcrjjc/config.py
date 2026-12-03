from os.path import join

from pydantic import BaseModel, field_validator

from nonebot import get_plugin_config
from src.plugins.permission_admin.core import normalize_group_whitelist


class AccountInfo(BaseModel):
    """账号信息"""
    account: str 
    """登录账号"""
    password: str 
    """账号密码"""


class Config(BaseModel):
    """插件配置"""
    apscheduler_log_level: int = 30
    data_path: str = join("data", "pcrjjc") 
    """数据存储目录"""
    superusers: list[str]  
    """超级用户列表，首个数字 QQ 号接收旧端私聊推送启用通知"""
    pcrjjc_group: int = 0
    """允许 OneBot 超管处理查询账号人工验证的管理群"""
    max_pri: int = 0  
    """最大私聊人数"""
    max_pcrid: int = 8  
    """每位用户最多新增至此数量的游戏 UID"""
    max_history: int = 50  
    """一次展示的最多排名记录"""
    notice_cd_min: int = 10  
    """上线推送频率"""
    refresh_second: int = 3
    """刷新频率，可按自身服务器性能输入其他数值，可支持整数、小数"""
    pcrjjc_accounts: list[AccountInfo] = []
    """登录账号"""
    pcrjjc_group_whitelist: list[int] = []
    """允许使用 pcrjjc 指令的群聊白名单，留空表示不启用白名单"""
    font_download_url: str = "https://github.com/reine-ishyanami/nonebot-plugin-pcrjjc/releases/download/font/SourceHanSansCN-Medium.otf"
    """默认字体下载地址"""

    @property
    def onebot_admin(self) -> int:
        return next((int(uid) for uid in self.superusers if uid.isdecimal()), 0)

    @field_validator("pcrjjc_group_whitelist", mode="before")
    @classmethod
    def _parse_group_whitelist(cls, value):
        return sorted(normalize_group_whitelist(value))

config = get_plugin_config(Config)
