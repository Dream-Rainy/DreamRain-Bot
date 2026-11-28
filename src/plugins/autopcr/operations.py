"""Remember accepted remote job IDs across matcher lifetimes and transport failures."""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import time
from uuid import uuid4

from sqlalchemy import select, update

from src.platform_identity import active
from src.plugins.platform_adapter import identity
from src.game_account_models import RemoteInvocation, RemoteOperation


current = ContextVar("autopcr_operation", default=None)


@contextmanager
def for_event(actor, scope, event):
    token = current.set((actor, scope, str(event)))
    try:
        yield
    finally:
        current.reset(token)


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


async def begin(path, body):
    actor, scope, message_id = current.get()
    # Current roles are rechecked by the matcher. A role change does not create a new game operation.
    payload = {k: v for k, v in body.items() if k not in {"context", "raw_text"}}
    fingerprint = _digest([path, payload])
    event = _digest([scope, message_id])
    async with identity.get_session() as db, db.begin():
        actor = await active(db, actor, "user")
        previous = await db.scalar(select(RemoteOperation).join(RemoteInvocation).where(
            RemoteInvocation.event == event, RemoteOperation.actor == actor))
        if previous:
            return previous.id, previous.state, previous.job
        op = await db.scalar(select(RemoteOperation).filter_by(actor=actor, fingerprint=fingerprint)
                             .where(RemoteOperation.state != "done").with_for_update())
        action = op.state if op else "submit"
        if op is None:
            op = RemoteOperation(id=str(uuid4()), actor=actor, fingerprint=fingerprint, state="uncertain",
                                 remote_path=path, created_at=int(time.time()))
            db.add(op)
            await db.flush()
        db.add(RemoteInvocation(event=event, operation_id=op.id))
        return op.id, action, op.job


async def record(identifier, state, job=None):
    async with identity.get_session() as db, db.begin():
        await db.execute(update(RemoteOperation).where(RemoteOperation.id == identifier).values(state=state, job=job))
