"""Claim a daily entertainment send before contacting the selected group bot."""
import time

from src.platform_identity import active
from src.plugin_routing import ENTERTAINMENT_PLUGINS
from src.plugins.permission_admin.store import is_allowed
from src.plugins.platform_adapter import delivery, identity, sender


async def push_once(room, feature, key, message):
    now = int(time.time())
    async with identity.get_session() as db, db.begin():
        room = await active(db, room, "group")
        if not await is_allowed(db, ENTERTAINMENT_PLUGINS[feature], group=room):
            return
        try:
            address = await sender.group_address(db, room)
            destination = await sender.group_destination(address, feature=feature)
        except (sender.PushUnavailable, sender.PushDisabled):
            return
        await delivery.enqueue(db, room, feature, key, {}, now, now + 3600)
        await db.flush()
        row = await db.scalar(delivery.due(feature, now).filter_by(target_uuid=room, event_key=key))
        if row is None:
            return
        attempt = await delivery.claim(db, [row], destination.sender, now, "send")
    state = await destination.proactive_state()
    if state == "send":
        state, receipt = await destination.send_with_receipt(message)
    else:
        receipt = None
    await delivery.settle(room, attempt, state, receipt, now)
