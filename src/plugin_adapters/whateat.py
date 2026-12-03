"""Shared eight-o'clock allowance for the two menu commands."""
from datetime import datetime, timedelta

from sqlalchemy import delete
from nonebot_plugin_apscheduler import scheduler

from src.plugins.platform_adapter import identity
from .storage import MealQuota, take_meal


async def at_limit(bot, event, limit):
    if not limit:
        return False
    subjects = await identity.dispatch_subjects(bot, event)
    async with identity.get_session() as db, db.begin():
        return not await take_meal(db, subjects.user, limit, datetime.now(scheduler.timezone))


async def clear_expired():
    today = (datetime.now(scheduler.timezone) - timedelta(hours=8)).date()
    async with identity.get_session() as db, db.begin():
        await db.execute(delete(MealQuota).where(MealQuota.day < today))
