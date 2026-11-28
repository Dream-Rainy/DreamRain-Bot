"""Store calendar settings by canonical group and import the old file without rewriting it."""
from dataclasses import dataclass, field

from sqlalchemy import select

from src import qq_identity as proof
from src.platform_identity import active
from src.plugins.platform_adapter import identity
from src.plugins.priconne.orm.models import CalendarSubscription as Subscription
from . import util


def configuration(row):
    if row is None:
        return {**util.DEFAULT_GROUP_CONFIG, "server_list": []}
    return dict(server_list=list(row.servers), hour=row.hour, minute=row.minute, expire_remind=row.expire_remind)


async def settings(room):
    async with identity.get_session() as db:
        owner = await active(db, room, "group", lock=False)
        return configuration(await db.get(Subscription, owner))


async def configure(room, *, server=None, hour=None, minute=None, enabled=None, expire=None):
    async with identity.get_session() as db, db.begin():
        owner = await active(db, room, "group")
        row = await db.get(Subscription, owner)
        if row is None:
            row = Subscription(group_uuid=owner, servers=[], hour=8, minute=0, expire_remind=False)
            db.add(row)
        if server is not None:
            row.hour, row.minute = hour, minute
            if server not in row.servers:
                row.servers = [*row.servers, server]
        if enabled is False:
            row.servers = []
        if expire is not None:
            row.expire_remind = expire
        row.legacy_key = None


@dataclass
class ImportReport:
    shadowed: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    waiting_for_store: bool = False


async def import_legacy():
    report = ImportReport()
    # Native keys used to win over number keys, independent of file iteration order.
    configs = util.load_data()
    report.waiting_for_store = bool(configs) and not proof.store_ready()
    for key in sorted(configs, key=lambda key: (not key.startswith("g:"), key)):
        number = who = None
        if key.isascii() and key.isdecimal():
            number = key
        elif key.startswith("g:") and key[2:].isascii() and key[2:].isdecimal() and proof.store_ready():
            route = await proof.GroupBinding.get_or_none(id=int(key[2:]))
            if route:
                who = proof.OfficialIdentity(route.app_id, "", route.group_openid)
        if number is None and who is None:
            report.unresolved.append(key)
            continue
        config = {**util.DEFAULT_GROUP_CONFIG, **configs[key]}
        async with identity.get_session() as db, db.begin():
            room = await identity.verified_group(db, number=number, who=who)
            room = await active(db, room, "group")
            current = await db.get(Subscription, room)
            if current is not None:
                if current.legacy_key == key:
                    continue
                if current.priority >= int(who is not None):
                    report.shadowed.append(key)
                    continue
                report.shadowed.append(current.legacy_key)
            else:
                current = Subscription(group_uuid=room)
                db.add(current)
            current.servers, current.hour, current.minute = config["server_list"], config["hour"], config["minute"]
            current.expire_remind, current.legacy_key = config["expire_remind"], key
    return report


async def subscribed_groups(*, hour=None, minute=None):
    query = select(Subscription)
    if hour is None:
        query = query.where(Subscription.expire_remind.is_(True))
    else:
        query = query.filter_by(hour=hour, minute=minute)
    async with identity.get_session() as db:
        return [(row.group_uuid, row.servers) for row in await db.scalars(query) if row.servers]
