from time import monotonic

SCREENSHOT_TIMEOUT = 60
RequestKey = tuple[str, str, str | None, str]
_requests: dict[RequestKey, float] = {}


def remember_request(key: RequestKey):
    now = monotonic()
    for expired in [key for key, end in _requests.items() if end <= now]:
        del _requests[expired]
    _requests[key] = now + SCREENSHOT_TIMEOUT


def has_requests() -> bool:
    now = monotonic()
    return any(end > now for end in _requests.values())


def pop_request(key: RequestKey) -> bool:
    end = _requests.pop(key, None)
    return end is not None and end > monotonic()
