from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from nonebot_plugin_orm import Model
from nonebot_plugin_uninfo import Session
from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column


class MemeGenerationRecord(Model):
    """表情调用记录"""

    __tablename__ = "nonebot_plugin_memes_memegenerationrecord_v2"
    __table_args__ = {"extend_existing": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    session_persist_id: Mapped[int]
    """ 会话持久化id """
    time: Mapped[datetime]
    """ 调用时间\n\n存放 UTC 时间 """
    meme_key: Mapped[str] = mapped_column(String(64))
    """ 表情名 """


@dataclass
class MemeRecord:
    time: datetime
    meme_key: str


async def record_meme_generation(session: Session, meme_key: str):
    from src.plugin_adapters.memes import record
    await record(meme_key)


class SessionIdType(Enum):
    GLOBAL = 0
    USER = 1
    GROUP = 2
    GROUP_USER = 3


async def get_meme_generation_records(session, id_type, *, meme_key=None, time_start=None, time_stop=None):
    from src.plugin_adapters.memes import history
    return await history(session, id_type, meme_key, time_start, time_stop)


async def get_meme_generation_times(session, id_type, *, meme_key=None, time_start=None, time_stop=None):
    return [r.time for r in await get_meme_generation_records(
        session, id_type, meme_key=meme_key, time_start=time_start, time_stop=time_stop)]


async def get_meme_generation_keys(session, id_type, *, time_start=None, time_stop=None):
    return [r.meme_key for r in await get_meme_generation_records(
        session, id_type, time_start=time_start, time_stop=time_stop)]
