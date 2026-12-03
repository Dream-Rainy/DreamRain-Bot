"""Store and look up B-server battles recorded in the current group."""

import time
from collections.abc import Sequence

from sqlalchemy import select

from src.platform_identity import active
from src.plugins.platform_adapter import identity

from ..orm.arena import Homework
from .screenshot import BattleLineup


def _lineup_key(team: Sequence[int]) -> str:
    return "".join(map(str, sorted(team)))


async def save_homework(group_uuid: str, records: list[BattleLineup]) -> int:
    """Record each distinct lineup and result once, including across protocol deliveries."""
    added = 0
    async with identity.get_session() as db, db.begin():
        room = await active(db, group_uuid, "group")
        for battle in records:
            defense = _lineup_key(battle.defense)
            attack = _lineup_key(battle.attack)
            key = (room, 2, defense, attack, battle.result)
            if await db.get(Homework, key) is None:
                db.add(Homework(group_uuid=room, region=2, defense=defense, attack=attack,
                                result=battle.result, recorded_at=int(time.time())))
                added += 1
    return added


async def find_homework(group_uuid: str, defense: Sequence[int]) -> list[tuple[int, ...]]:
    async with identity.get_session() as db:
        room = await active(db, group_uuid, "group", lock=False)
        winners = await db.scalars(
            select(Homework.attack).filter_by(group_uuid=room, region=2, result="win",
                                               defense=_lineup_key(defense))
            .order_by(Homework.recorded_at.desc(), Homework.attack).limit(10)
        )
        return [tuple(int(team[i:i + 4]) for i in range(0, len(team), 4)) for team in winners]
