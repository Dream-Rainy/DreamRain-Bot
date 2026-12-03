"""Durable business notifications. Producers and claimants lock the canonical target first."""
from nonebot import require

require("nonebot_plugin_orm")
from nonebot_plugin_orm import Model
from sqlalchemy import BigInteger, ForeignKey, Index, JSON, String, Text, UniqueConstraint, func, select, update
from sqlalchemy.orm import Mapped, mapped_column

from src.platform_identity import active, register_merge_handler
from . import identity

MAX_ATTEMPTS = 3
RETRY_SECONDS = 15


class Delivery(Model):
    __tablename__ = "bot_delivery"
    __bind_key__ = "priconne"
    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(40))
    event_key: Mapped[str] = mapped_column(String(180))
    target_kind: Mapped[str] = mapped_column(String(8))
    target_uuid: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), index=True)
    payload: Mapped[dict] = mapped_column(JSON)
    expires_at: Mapped[int] = mapped_column(BigInteger)
    ready_at: Mapped[int | None] = mapped_column(BigInteger)
    __table_args__ = (UniqueConstraint("source", "event_key", "target_kind", "target_uuid"),
                      Index("ix_bot_delivery_due", "source", "ready_at", "expires_at"))


class DeliveryAttempt(Model):
    __tablename__ = "bot_delivery_attempt"
    __bind_key__ = "priconne"
    id: Mapped[int] = mapped_column(primary_key=True)
    delivery_id: Mapped[int] = mapped_column(ForeignKey("bot_delivery.id"), index=True)
    attempted_at: Mapped[int] = mapped_column(BigInteger)
    sender: Mapped[str] = mapped_column(String(100))
    state: Mapped[str] = mapped_column(String(12))
    message_id: Mapped[str | None] = mapped_column(Text)


TABLES = (Delivery.__table__, DeliveryAttempt.__table__)


async def _history(db, delivery_id):
    rows = await db.execute(select(DeliveryAttempt.state, func.count()).where(
        DeliveryAttempt.delivery_id == delivery_id).group_by(DeliveryAttempt.state))
    return dict(rows.all())


async def merge_deliveries(db, old, new, kind):
    for row in (await db.scalars(select(Delivery).filter_by(target_kind=kind, target_uuid=old))).all():
        target = await db.scalar(select(Delivery).filter_by(source=row.source, event_key=row.event_key,
                                  target_kind=kind, target_uuid=new))
        if target is None:
            row.target_uuid = new
            continue
        if "audience" in row.payload:
            # Two groups or two users can become the same pending notification target.
            audience = dict(target.payload["audience"])
            for owner, mention in row.payload["audience"].items():
                audience[owner] = audience.get(owner, False) or mention
            target.payload = {**target.payload, "audience": audience}
        # An in-flight sender still holds its attempt ID and can settle it after this merge.
        await db.execute(update(DeliveryAttempt).where(DeliveryAttempt.delivery_id == row.id).values(delivery_id=target.id))
        history = await _history(db, target.id)
        if history.keys() - {"retry"} or sum(history.values()) >= MAX_ATTEMPTS:
            target.ready_at = None
        elif target.ready_at is None or (row.ready_at is not None and row.ready_at > target.ready_at):
            target.ready_at = row.ready_at
        await db.delete(row)


register_merge_handler((Delivery.__table__,), merge_deliveries)


async def enqueue(db, room, source, key, payload, now, expires_at, *, kind="group"):
    """The caller holds the canonical target lock for the entire producer batch."""
    fields = dict(source=source, event_key=key, target_kind=kind, target_uuid=room)
    row = await db.scalar(select(Delivery).filter_by(**fields))
    if row is None:
        db.add(Delivery(**fields, payload=payload, ready_at=now, expires_at=expires_at))
    elif row.expires_at != expires_at:
        # An administrator moved an unsent daily slot on the same Shanghai date.
        history = await _history(db, row.id)
        if not (history.keys() - {"retry"}) and sum(history.values()) < MAX_ATTEMPTS:
            row.payload, row.ready_at, row.expires_at = payload, now, expires_at


def due(source, now, *, kind="group"):
    query = select(Delivery).where(Delivery.source == source, Delivery.ready_at <= now, Delivery.expires_at > now)
    return query.filter_by(target_kind=kind) if kind else query


async def due_groups(source, now):
    async with identity.get_session() as db:
        query = due(source, now).with_only_columns(Delivery.target_uuid).distinct()
        return (await db.scalars(query)).all()


async def _schedule_retry(db, row, now):
    history = await _history(db, row.id)
    count = sum(history.values())
    retry_at = now + RETRY_SECONDS * count
    if not (history.keys() - {"retry"}) and count < MAX_ATTEMPTS and retry_at < row.expires_at:
        row.ready_at = retry_at


async def claim(db, rows, sender, now, outcome):
    attempts = []
    for row in rows:
        row.ready_at = None
        state = "uncertain" if outcome == "send" else outcome
        attempt = DeliveryAttempt(delivery_id=row.id, attempted_at=now, sender=sender, state=state)
        db.add(attempt)
        attempts.append(attempt)
    await db.flush()
    if outcome == "retry":
        for row in rows:
            await _schedule_retry(db, row, now)
    return [attempt.id for attempt in attempts] if outcome == "send" else []


async def settle(room, attempts, state, message_id, now, *, kind="group"):
    async with identity.get_session() as db, db.begin():
        await active(db, room, kind)
        rows = await db.scalars(select(DeliveryAttempt).where(DeliveryAttempt.id.in_(attempts),
                                 DeliveryAttempt.state == "uncertain").order_by(DeliveryAttempt.id))
        for attempt in rows:
            attempt.state, attempt.message_id = state, message_id
            if state == "retry":
                await db.flush()
                delivery = await db.get(Delivery, attempt.delivery_id)
                await _schedule_retry(db, delivery, now)
