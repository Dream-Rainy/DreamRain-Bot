"""Map the meme plugin's historical uninfo scenes to verified subjects."""
import json
from dataclasses import dataclass
from datetime import datetime, timezone

from nonebot.matcher import current_bot, current_event
from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError
from src.platform_identity import active
from src.plugins.platform_adapter import identity
from .storage import MemeUse, MemeModeRule, MemeSceneRule, subject_keys


async def scene_keys(db, subject, kind, existing):
    uuids, aliases = await subject_keys(db, subject, kind)
    keys = set(uuids)
    for a in aliases:
        if a.provider == "onebot":
            suffix = "_" + a.external
            keys.update(key for key in existing if key.startswith("QQClient_") and key.endswith(suffix)
                        and key[len("QQClient_"):-len(suffix)].isdecimal())
        elif a.provider == "qq":
            scope = json.loads(a.scope)
            if kind == "group" or scope[1] == "c2c":
                keys.add(f"QQAPI_{scope[0]}_{a.external}")
    return keys


@dataclass(frozen=True)
class ScenePolicy:
    subject: str
    kind: str
    keys: set[str]
    modes: dict[str, int]
    access: dict[tuple[str, int], bool]


async def scene_policy(db, subject, kind, existing):
    subject = await active(db, subject, kind, lock=False)
    keys = await scene_keys(db, subject, kind, existing)
    modes = dict((await db.execute(select(MemeModeRule.meme_key, MemeModeRule.mode))).all())
    rules = await db.scalars(select(MemeSceneRule).filter_by(subject=subject))
    return ScenePolicy(subject, kind, keys, modes, {(r.meme_key, r.mode): r.allowed for r in rules})


async def set_access(scene, key, legacy_mode, allowed):
    async with identity.get_session() as db, db.begin():
        subject = await active(db, scene.subject, scene.kind)
        setting = await db.get(MemeModeRule, key)
        mode = setting.mode if setting else int(legacy_mode)
        await db.merge(MemeSceneRule(subject=subject, meme_key=key, mode=mode, allowed=allowed))


async def change_mode(key, mode):
    async with identity.get_session() as db, db.begin():
        row = await db.get(MemeModeRule, key, with_for_update=True)
        if row:
            row.mode = int(mode)
            return
        try:
            async with db.begin_nested():
                db.add(MemeModeRule(meme_key=key, mode=int(mode)))
                await db.flush()
        except IntegrityError:
            await db.execute(update(MemeModeRule).filter_by(meme_key=key).values(mode=int(mode)))


async def policy_subject(bot, event, manager):
    subjects = await identity.dispatch_subjects(bot, event)
    subject = subjects.group or subjects.user
    async with identity.get_session() as db:
        return await scene_policy(db, subject, "group" if subjects.group else "user", manager.configured_scenes())


async def record(key):
    bot = current_bot.get()
    subjects = await identity.dispatch_subjects(bot, current_event.get())
    async with identity.get_session() as db, db.begin():
        room = await active(db, subjects.group, "group") if subjects.group else None
        owner = await active(db, subjects.user, "user")
        db.add(MemeUse(room=room, owner=owner, bot=bot.self_id, adapter=bot.adapter.get_name(), at=datetime.now(timezone.utc).replace(tzinfo=None), meme_key=key))


async def history(session, id_type, meme_key, start, stop):
    from nonebot_plugin_memes.recorder import MemeGenerationRecord, MemeRecord, SessionIdType
    from nonebot_plugin_memes.utils import remove_timezone
    from nonebot_plugin_orm import get_session
    from nonebot_plugin_uninfo.orm import BotModel, SceneModel, SessionModel, UserModel

    bot = current_bot.get()
    subjects = await identity.dispatch_subjects(bot, current_event.get())
    by_room = id_type in {SessionIdType.GROUP, SessionIdType.GROUP_USER}
    by_user = id_type in {SessionIdType.USER, SessionIdType.GROUP_USER} or (by_room and not subjects.group)
    new = select(MemeUse.at, MemeUse.meme_key)
    old = (select(MemeGenerationRecord.time, MemeGenerationRecord.meme_key)
           .join(SessionModel, SessionModel.id == MemeGenerationRecord.session_persist_id)
           .join(BotModel, BotModel.id == SessionModel.bot_persist_id)
           .join(SceneModel, SceneModel.id == SessionModel.scene_persist_id)
           .join(UserModel, UserModel.id == SessionModel.user_persist_id))
    async with identity.get_session() as db:
        if id_type == SessionIdType.GLOBAL:
            new = new.where(MemeUse.bot == bot.self_id, MemeUse.adapter == bot.adapter.get_name())
            old = old.where(BotModel.self_id == bot.self_id, BotModel.adapter == bot.adapter.get_name())
        if by_room and subjects.group:
            room_ids, aliases = await subject_keys(db, subjects.group, "group")
            new = new.where(MemeUse.room.in_(room_ids))
            old = old.where(SceneModel.scene_type == 1, provider_filter(aliases, BotModel, SceneModel, UserModel))
        if by_room and not subjects.group:
            new = new.where(MemeUse.room.is_(None))
            old = old.where(SceneModel.scene_type == 0)
        if by_user:
            user_ids, aliases = await subject_keys(db, subjects.user, "user")
            new = new.where(MemeUse.owner.in_(user_ids))
            old = old.where(provider_filter(aliases, BotModel, SceneModel, UserModel))
        if meme_key:
            new, old = new.where(MemeUse.meme_key == meme_key), old.where(MemeGenerationRecord.meme_key == meme_key)
        if start:
            new, old = new.where(MemeUse.at >= remove_timezone(start)), old.where(MemeGenerationRecord.time >= remove_timezone(start))
        if stop:
            new, old = new.where(MemeUse.at <= remove_timezone(stop)), old.where(MemeGenerationRecord.time <= remove_timezone(stop))
        data = (await db.execute(new)).all()
    async with get_session() as db:
        data.extend((await db.execute(old)).all())
    return [MemeRecord(at, key) for at, key in data]


def provider_filter(aliases, bots, scenes, users):
    from sqlalchemy import false
    choices = []
    for a in aliases:
        field = scenes.scene_id if a.kind == "group" else users.user_id
        if a.provider == "onebot":
            choices.append(and_(bots.adapter == "OneBot V11", field == a.external))
        elif a.provider == "qq":
            scope = json.loads(a.scope)
            tests = [bots.adapter == "QQ", bots.self_id == scope[0], field == a.external]
            if a.kind == "user":
                tests.append(scenes.scene_type == (1 if scope[1] == "group" else 0))
                if scope[1] == "group":
                    tests.append(scenes.scene_id == scope[2])
            choices.append(and_(*tests))
    return or_(false(), *choices)
