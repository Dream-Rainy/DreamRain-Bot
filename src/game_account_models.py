"""UUID-owned game records shared by the battle and remote AutoPCR plugins."""
from nonebot_plugin_orm import Model
from sqlalchemy import BigInteger, ForeignKey, JSON, String, Text, UniqueConstraint, select, update
from sqlalchemy.orm import Mapped, mapped_column

from src.platform_identity import IdentityConflict, register_merge_handler


class GameCredential(Model):
    __tablename__ = "pcr_game_credential"
    __bind_key__ = "priconne"
    ref: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), index=True)
    uid: Mapped[str] = mapped_column(String(128))
    name: Mapped[str] = mapped_column(String(128))
    preferred: Mapped[bool]
    payload: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (UniqueConstraint("owner", "uid"),)


class ImportedCredential(Model):
    __tablename__ = "pcr_credential_import"
    __bind_key__ = "priconne"
    number: Mapped[str] = mapped_column(String(32), primary_key=True)


class GameMonitor(Model):
    __tablename__ = "pcr_game_monitor"
    __bind_key__ = "priconne"
    room: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), primary_key=True)
    owner: Mapped[str | None] = mapped_column(ForeignKey("bot_subject.id"))
    credential: Mapped[str | None] = mapped_column(ForeignKey("pcr_game_credential.ref"))
    period: Mapped[int | None]
    wanted: Mapped[bool]
    token: Mapped[str | None] = mapped_column(String(36))
    deadline: Mapped[int] = mapped_column(BigInteger)
    reason: Mapped[str] = mapped_column(Text)
    snapshot: Mapped[dict] = mapped_column(JSON)
    summary: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    sender: Mapped[str | None] = mapped_column(String(64))


class LoginChallenge(Model):
    __tablename__ = "pcr_login_challenge"
    __bind_key__ = "priconne"
    token: Mapped[str] = mapped_column(String(32), primary_key=True)
    owner: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), index=True)
    scope: Mapped[str] = mapped_column(String(200))
    attempt: Mapped[str] = mapped_column(String(36))
    url: Mapped[str] = mapped_column(Text)
    expires: Mapped[int] = mapped_column(BigInteger)
    answer: Mapped[str | None] = mapped_column(Text)


class RemoteOperation(Model):
    __tablename__ = "pcr_remote_operation"
    __bind_key__ = "priconne"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    actor: Mapped[str] = mapped_column(ForeignKey("bot_subject.id"), index=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[int] = mapped_column(BigInteger)
    remote_path: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(String(16))
    job: Mapped[str | None] = mapped_column(String(160))


class RemoteInvocation(Model):
    __tablename__ = "pcr_remote_invocation"
    __bind_key__ = "priconne"
    event: Mapped[str] = mapped_column(String(64), primary_key=True)
    operation_id: Mapped[str] = mapped_column(ForeignKey("pcr_remote_operation.id"))


TABLES = tuple(model.__table__ for model in (GameCredential, ImportedCredential, GameMonitor, LoginChallenge, RemoteOperation, RemoteInvocation))


async def merge_game_accounts(db, old, new, kind):
    if kind == "group":
        source = await db.get(GameMonitor, old, with_for_update=True)
        if source is None:
            return
        target = await db.get(GameMonitor, new, with_for_update=True)
        if target is None:
            source.room = new
            source.token = None
            return
        if source.wanted and target.wanted and (source.credential, source.period) != (target.credential, target.period):
            raise IdentityConflict("两个群的监控账号或期次冲突，请先取消一个监控。")
        if source.wanted and not target.wanted:
            target.owner, target.credential, target.period = source.owner, source.credential, source.period
            target.wanted, target.reason, target.sender = True, source.reason, source.sender
        if source.snapshot.get("time", 0) > target.snapshot.get("time", 0):
            target.snapshot = source.snapshot
        if source.summary and (not target.summary or source.summary["period_id"] > target.summary["period_id"]):
            target.summary = source.summary
        await db.delete(source)
        return

    rows = list(await db.scalars(select(GameCredential).where(GameCredential.owner.in_([old, new])).with_for_update()))
    defaults = {row.uid for row in rows if row.preferred}
    by_uid = {row.uid: row for row in rows if row.owner == new}
    for row in rows:
        row.preferred = row.uid in defaults and len(defaults) == 1
        if row.owner == old:
            if kept := by_uid.get(row.uid):
                await db.execute(update(GameMonitor).where(GameMonitor.credential == row.ref).values(credential=kept.ref, token=None))
                await db.delete(row)
            else:
                row.owner = new
    await db.execute(update(GameMonitor).where(GameMonitor.owner == old).values(owner=new))
    await db.execute(update(LoginChallenge).where(LoginChallenge.owner == old).values(owner=new))
    pending = select(RemoteOperation.fingerprint).filter_by(actor=new).where(RemoteOperation.state != "done")
    conflict = await db.scalar(select(RemoteOperation.id).filter_by(actor=old).where(
        RemoteOperation.state != "done", RemoteOperation.fingerprint.in_(pending)).limit(1))
    if conflict:
        raise IdentityConflict("同一个远端操作有两条待核对记录，请先核对原任务。")
    await db.execute(update(RemoteOperation).where(RemoteOperation.actor == old).values(actor=new))


register_merge_handler(TABLES, merge_game_accounts)
