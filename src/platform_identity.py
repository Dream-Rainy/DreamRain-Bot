"""Bot-owned subjects and scoped provider aliases. Callers own the database transaction."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import json
from uuid import UUID, uuid4

from nonebot import require

require("nonebot_plugin_orm")
from nonebot_plugin_orm import Model
from sqlalchemy import ForeignKey, String, Table, UniqueConstraint, false, inspect, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column


class IdentityConflict(ValueError):
    """A verified association cannot be applied without losing existing data."""


class Subject(Model):
    __tablename__ = "bot_subject"
    __bind_key__ = "priconne"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(8))
    redirect: Mapped[str | None] = mapped_column(ForeignKey("bot_subject.id"))


class ProviderAlias(Model):
    __tablename__ = "bot_provider_alias"
    __bind_key__ = "priconne"
    kind: Mapped[str] = mapped_column(String(8), primary_key=True)
    provider: Mapped[str] = mapped_column(String(48), primary_key=True)
    scope: Mapped[str] = mapped_column(String(180), primary_key=True)
    external: Mapped[str] = mapped_column(String(128), primary_key=True)
    subject: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), index=True)
    __table_args__ = (UniqueConstraint("subject", "provider", "scope"),)


TABLES = (Subject.__table__, ProviderAlias.__table__)


@dataclass(frozen=True)
class ProviderKey:
    kind: str
    provider: str
    scope: str
    external: str

    def __post_init__(self):
        if self.kind not in {"user", "group"} or not self.provider or not self.external:
            raise ValueError("身份标识不完整")

    @classmethod
    def onebot(cls, kind, number):
        return cls(kind, "onebot", "", str(number))

    @staticmethod
    def official_user_scope(app, group):
        parts = [app, "group", group] if group else [app, "c2c"]
        return json.dumps(parts, ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def official_group_scope(app):
        return json.dumps([app, "room"], ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def official(cls, who, kind):
        if kind == "group":
            if who.group is None:
                raise ValueError("当前会话没有群身份")
            scope = cls.official_group_scope(who.app)
            return cls(kind, "qq", scope, who.group)
        return cls(kind, "qq", cls.official_user_scope(who.app, who.group), who.member)


async def serialize_sqlite(session):
    # SQLite ignores FOR UPDATE. Take its writer reservation before reading an identity to mutate.
    connection = await session.connection(bind_arguments={"mapper": Subject})
    transaction = session.sync_session.get_transaction()
    if connection.dialect.name == "sqlite" and session.info.get("bot_subject_tx") is not transaction:
        await session.execute(update(Subject).where(false()).values(redirect=None))
        session.info["bot_subject_tx"] = transaction


async def active(session, subject, kind, *, lock=True):
    if lock:
        await serialize_sqlite(session)
    uid = str(UUID(str(subject)))
    while True:
        query = select(Subject.kind, Subject.redirect).where(Subject.id == uid)
        found = (await session.execute(query.with_for_update() if lock else query)).one_or_none()
        if found is None or found.kind != kind:
            raise IdentityConflict("找不到对应类型的内部身份")
        if found.redirect is None:
            return uid
        uid = found.redirect


async def resolve(session, key, *, lock=True):
    await serialize_sqlite(session)
    criteria = dict(kind=key.kind, provider=key.provider, scope=key.scope, external=key.external)
    lookup = select(ProviderAlias.subject).filter_by(**criteria)
    uid = await session.scalar(lookup)
    if uid is None:
        try:
            async with session.begin_nested():
                uid = str(uuid4())
                session.add(Subject(id=uid, kind=key.kind))
                await session.flush()
                session.add(ProviderAlias(subject=uid, **criteria))
                await session.flush()
        except IntegrityError:
            uid = await session.scalar(lookup)
            if uid is None:
                raise
    return await active(session, uid, key.kind, lock=lock)


# Domains register alongside their ORM models. The database can outlive a disabled plugin.
MergeHandler = Callable[[AsyncSession, str, str, str], Awaitable[None]]
_merge_handlers: dict[str, tuple[bool, MergeHandler]] = {}


def register_merge_handler(tables: tuple[Table, ...], handler: MergeHandler, *, locks_other_subjects=False) -> None:
    """Handlers acquiring more subject locks run before those locking shared domain state."""
    for table in tables:
        _merge_handlers[table.name] = (locks_other_subjects, handler)


def _handlers_for_database(connection):
    foreign_keys = inspect(connection).get_multi_foreign_keys()
    owners = sorted(
        table for (_, table), constraints in foreign_keys.items()
        if table not in {Subject.__tablename__, ProviderAlias.__tablename__}
        and any(fk["referred_table"] == Subject.__tablename__ for fk in constraints)
    )
    missing = [name for name in owners if name not in _merge_handlers]
    if missing:
        raise IdentityConflict("身份关联的数据模块未加载：" + ", ".join(missing))
    handlers = dict.fromkeys(_merge_handlers[table] for table in owners)
    return [handler for _, handler in sorted(handlers, key=lambda entry: not entry[0])]


async def merge_verified(session, source, target):
    """Call only with two provider keys whose association has already been verified."""
    if source.kind != target.kind:
        raise IdentityConflict("用户和群不能合并")
    keys = sorted((source, target), key=lambda key: (key.provider, key.scope, key.external))
    subjects = {key: await resolve(session, key, lock=False) for key in keys}
    a, b = subjects[source], subjects[target]
    while a != b:
        locked = dict(
            (
                await session.execute(
                    select(Subject.id, Subject.redirect)
                    .where(Subject.id.in_([a, b]))
                    .order_by(Subject.id)
                    .with_for_update()
                )
            ).all()
        )
        if locked[a] is None and locked[b] is None:
            break
        a, b = (
            await active(session, a, source.kind, lock=False),
            await active(session, b, target.kind, lock=False),
        )
    if a == b:
        return b
    aliases = (
        await session.execute(
            select(ProviderAlias.subject, ProviderAlias.provider, ProviderAlias.scope).where(
                ProviderAlias.subject.in_([a, b])
            )
        )
    ).all()
    if {(p, s) for owner, p, s in aliases if owner == a} & {(p, s) for owner, p, s in aliases if owner == b}:
        raise IdentityConflict("同一 provider 作用域已有其他身份")
    connection = await session.connection(bind_arguments={"mapper": Subject})
    handlers = await connection.run_sync(_handlers_for_database)
    async with session.begin_nested():
        for handler in handlers:
            await handler(session, a, b, source.kind)
        await session.execute(update(ProviderAlias).where(ProviderAlias.subject == a).values(subject=b))
        await session.execute(update(Subject).where(Subject.id == a).values(redirect=b))
        await session.flush()
    return b
