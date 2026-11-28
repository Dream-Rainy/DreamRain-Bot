"""Reuse the current day's signature by all proven names, including legacy files."""
import json

from src.platform_identity import active
from .storage import FortuneTheme, subject_keys


def read_rules(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


async def _file_keys(db, uid, kind):
    uuids, aliases = await subject_keys(db, uid, kind)
    return uuids + [a.external for a in aliases if a.provider == "onebot" and not a.scope]


async def existing_slip(db, root, room, owner, day):
    groups = await _file_keys(db, room, "group")
    users = await _file_keys(db, owner, "user")
    previous = (read_rules(root / "fortune_data.json")
                if any(g.isdecimal() for g in groups) and any(u.isdecimal() for u in users) else {})
    for group in groups:
        for user in users:
            path = root / "out" / f"{day}_{group}_{user}.png"
            if path.is_file():
                return path
            if previous.get(group, {}).get(user, {}).get("last_sign_date") == str(day):
                path = root / "out" / f"{group}_{user}.png"
                if path.is_file():
                    return path
    return None


async def room_theme(db, root, room):
    keys = await _file_keys(db, room, "group")
    current = await db.get(FortuneTheme, keys[0])
    if current:
        return current.theme
    old = read_rules(root / "group_rules.json")
    return next((old[key] for key in keys if key in old), "random")


async def set_theme(db, room, theme):
    room = await active(db, room, "group")
    await db.merge(FortuneTheme(room=room, theme=theme))
