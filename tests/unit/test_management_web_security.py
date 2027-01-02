import base64
import re

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from src.management_web.security import (
    RateLimiter,
    generate_challenge_code,
    hash_password,
    normalize_challenge_code,
    validate_password,
    validate_username,
    verify_password,
    verify_write_origin,
)


def _request(headers: dict[str, str]) -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/manage/api/auth/login",
            "headers": [(key.lower().encode(), value.encode()) for key, value in headers.items()],
        }
    )


def test_password_hash_uses_scrypt_and_verifies_matching_password():
    # Arrange
    password = "Correct-Horse-42"

    # Act
    stored = hash_password(password)

    # Assert
    parts = stored.split("$")
    assert parts[:4] == ["scrypt", "16384", "8", "1"]
    assert len(parts) == 6
    assert len(base64.b64decode(parts[4], validate=True)) == 16
    assert len(base64.b64decode(parts[5], validate=True)) == 32
    assert verify_password(password, stored) is True


def test_verify_password_rejects_wrong_password_and_malformed_hashes():
    # Arrange
    stored = hash_password("Correct-Horse-42")

    # Act & Assert
    assert verify_password("wrong-password", stored) is False
    for malformed in (
        "",
        "plain-text",
        "scrypt$16384$8$1$bad",
        "bcrypt$16384$8$1$c2FsdA==$aGFzaA==",
        "scrypt$16384$8$1$!!!$???",
    ):
        assert verify_password("Correct-Horse-42", malformed) is False


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Al", None),
        ("Abc", "Abc"),
        ("  Alice_01.test-2  ", "Alice_01.test-2"),
        ("A" * 32, "A" * 32),
    ],
)
def test_validate_username_enforces_contract_and_strips_whitespace(raw, expected):
    if expected is None:
        with pytest.raises(ValueError):
            validate_username(raw)
    else:
        assert validate_username(raw) == expected


@pytest.mark.parametrize("raw", ["", "ab", "1abc", "abc def", "A" * 33, "用户abc"])
def test_validate_username_rejects_invalid_values(raw):
    with pytest.raises(ValueError):
        validate_username(raw)


def test_validate_password_enforces_8_to_128_character_bounds():
    assert validate_password("12345678") == "12345678"
    assert validate_password("a" * 128) == "a" * 128
    for invalid in ("1234567", "a" * 129):
        with pytest.raises(ValueError):
            validate_password(invalid)


def test_generate_challenge_code_uses_unambiguous_alphabet_and_layout():
    codes = [generate_challenge_code() for _ in range(16)]
    for code in codes:
        assert re.fullmatch(r"[ABCDEFGHJKLMNPQRSTUVWXYZ23456789]{4}-[ABCDEFGHJKLMNPQRSTUVWXYZ23456789]{4}", code)


def test_normalize_challenge_code_accepts_case_spaces_and_hyphens():
    assert normalize_challenge_code("  abcd-23ef ") == "ABCD-23EF"
    assert normalize_challenge_code("abcd 23ef") == "ABCD-23EF"
    assert normalize_challenge_code("ABCD23EF") == "ABCD-23EF"

    for invalid in ("ABC-123", "ABCD-23EFA"):
        with pytest.raises(ValueError, match="验证码格式不正确"):
            normalize_challenge_code(invalid)


def test_rate_limiter_raises_429_after_limit_and_isolates_bucket_and_key():
    # Arrange
    limiter = RateLimiter()
    limiter.check("login", "127.0.0.1", limit=2, window_seconds=60)
    limiter.check("login", "127.0.0.1", limit=2, window_seconds=60)

    # Act & Assert
    with pytest.raises(HTTPException) as error:
        limiter.check("login", "127.0.0.1", limit=2, window_seconds=60)
    assert error.value.status_code == 429
    assert error.value.detail == "操作过于频繁，请稍后再试"
    assert error.value.headers == {"Retry-After": "60"}

    limiter.check("login", "127.0.0.2", limit=2, window_seconds=60)
    limiter.check("register", "127.0.0.1", limit=2, window_seconds=60)


def test_verify_write_origin_accepts_matching_origin_or_referer():
    verify_write_origin(
        _request({"x-requested-with": "fetch", "origin": "https://manage.test"}),
        "https://manage.test",
    )
    verify_write_origin(
        _request({"x-requested-with": "fetch", "referer": "https://manage.test/login/"}),
        "https://manage.test",
    )


def test_verify_write_origin_rejects_missing_or_cross_site_headers():
    for headers in (
        {"x-requested-with": "fetch"},
        {"x-requested-with": "fetch", "origin": "https://evil.test"},
        {"x-requested-with": "fetch", "referer": "https://manage.test.evil/"},
        {"origin": "https://manage.test"},
    ):
        with pytest.raises(HTTPException) as error:
            verify_write_origin(_request(headers), "https://manage.test")
        assert error.value.status_code == 403
        assert error.value.detail == "跨站请求被拒绝"
