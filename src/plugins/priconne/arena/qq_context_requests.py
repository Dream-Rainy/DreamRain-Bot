from enum import IntEnum, unique
from time import monotonic

@unique
class RegionEnum(IntEnum):
    Unknown = 1
    Bilibili = 1 << 1
    Taiwan = 1 << 2
    Japan = 1 << 3
    All = 1 << 4

SCREENSHOT_TIMEOUT = 60
RequestKey = tuple[str, str, str | None, str]
_requests: dict[RequestKey, tuple[float, RegionEnum]] = {}


def remember_request(key: RequestKey, region: RegionEnum):
    now = monotonic()
    for expired in [key for key, (end, _) in _requests.items() if end <= now]:
        del _requests[expired]
    _requests[key] = now + SCREENSHOT_TIMEOUT, region


def has_requests() -> bool:
    return any(end > monotonic() for end, _ in _requests.values())


def pop_request(key: RequestKey) -> RegionEnum | None:
    request = _requests.pop(key, None)
    if request and request[0] > monotonic():
        return request[1]
