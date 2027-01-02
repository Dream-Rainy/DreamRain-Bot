"""Security primitives for the independent management web backend."""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import re
import secrets
import time
from collections import OrderedDict, deque
from collections.abc import Callable

from fastapi import HTTPException, Request


_USERNAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{2,31}$")
_CHALLENGE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32


def validate_username(username: str) -> str:
    if not isinstance(username, str):
        raise ValueError("用户名格式不正确")
    value = username.strip()
    if not _USERNAME_PATTERN.fullmatch(value):
        raise ValueError("用户名需为 3-32 位，以字母开头，仅含字母、数字、下划线、点和连字符")
    return value


def validate_password(password: str) -> str:
    if not isinstance(password, str) or not 8 <= len(password) <= 128:
        raise ValueError("密码长度需为 8-128 个字符")
    return password


def hash_password(password: str) -> str:
    if not isinstance(password, str):
        raise ValueError("密码格式不正确")
    salt = os.urandom(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return (
        f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}$"
        f"{base64.b64encode(salt).decode('ascii')}$"
        f"{base64.b64encode(digest).decode('ascii')}"
    )


def verify_password(password: str, stored: str) -> bool:
    if not isinstance(password, str) or not isinstance(stored, str):
        return False
    parts = stored.split("$")
    if (
        len(parts) != 6
        or parts[0] != "scrypt"
        or parts[1:4] != [str(_SCRYPT_N), str(_SCRYPT_R), str(_SCRYPT_P)]
    ):
        return False
    try:
        salt = base64.b64decode(parts[4], validate=True)
        expected = base64.b64decode(parts[5], validate=True)
        if len(salt) != 16 or len(expected) != _SCRYPT_DKLEN:
            return False
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=_SCRYPT_N,
            r=_SCRYPT_R,
            p=_SCRYPT_P,
            dklen=_SCRYPT_DKLEN,
        )
    except (ValueError, binascii.Error, UnicodeError):
        return False
    return hmac.compare_digest(actual, expected)


def generate_session_token() -> tuple[str, str]:
    raw_token = secrets.token_urlsafe(32)
    return raw_token, hash_session_token(raw_token)


def hash_session_token(raw_token: str) -> str:
    if not isinstance(raw_token, str):
        raise ValueError("会话令牌格式不正确")
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_challenge_code() -> str:
    characters = "".join(secrets.choice(_CHALLENGE_ALPHABET) for _ in range(8))
    return f"{characters[:4]}-{characters[4:]}"


def normalize_challenge_code(raw: str) -> str:
    if not isinstance(raw, str):
        raise ValueError("验证码格式不正确")
    compact = "".join(raw.strip().upper().split()).replace("-", "")
    if len(compact) != 8:
        raise ValueError("验证码格式不正确")
    return f"{compact[:4]}-{compact[4:]}"


class RateLimiter:
    """Bounded in-memory sliding-window rate limiter."""

    def __init__(self, *, max_keys: int = 4096, clock: Callable[[], float] = time.monotonic):
        self._max_keys = max_keys
        self._clock = clock
        self._windows: OrderedDict[str, deque[float]] = OrderedDict()

    def check(self, bucket: str, key: str, limit: int, window_seconds: int) -> None:
        now = self._clock()
        window_key = f"{bucket}\0{key}"
        events = self._windows.pop(window_key, None)
        if events is None:
            if len(self._windows) >= self._max_keys:
                self._windows.popitem(last=False)
            events = deque()

        cutoff = now - window_seconds
        while events and events[0] <= cutoff:
            events.popleft()

        if len(events) >= limit:
            self._windows[window_key] = events
            raise HTTPException(
                status_code=429,
                detail="操作过于频繁，请稍后再试",
                headers={"Retry-After": str(window_seconds)},
            )

        events.append(now)
        self._windows[window_key] = events


def verify_write_origin(request: Request, expected_origin: str) -> None:
    if request.headers.get("x-requested-with", "").lower() != "fetch":
        raise HTTPException(403, "跨站请求被拒绝")

    expected = expected_origin.rstrip("/")
    origin = request.headers.get("origin")
    if origin is not None:
        if origin.rstrip("/") != expected:
            raise HTTPException(403, "跨站请求被拒绝")
        return

    referer = request.headers.get("referer")
    if referer and (referer == expected or referer.startswith(expected + "/")):
        return

    raise HTTPException(403, "跨站请求被拒绝")
