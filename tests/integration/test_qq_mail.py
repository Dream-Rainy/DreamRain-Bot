import asyncio
from datetime import datetime, timedelta, timezone
import re
import smtplib
from unittest.mock import patch

import pytest

from src.qq_identity import BindingError, OfficialIdentity, legacy_user


def email_code(message):
    return re.search(r"/openid confirm ([0-9]{6})\b", message.get_content())[1]


async def test_should_consume_once_in_the_requesting_app_and_private_identity(seeded_song_db, qq_mailbox):
    from src.qq_mail import confirm_email, request_email

    who = OfficialIdentity("app", "member")
    await request_email(who, "12345")
    code = email_code(qq_mailbox[0])
    for other in (OfficialIdentity("another", "member"), OfficialIdentity("app", "another"),
                  OfficialIdentity("app", "member", "room")):
        with pytest.raises(BindingError):
            await confirm_email(other, code)

    results = await asyncio.gather(confirm_email(who, code), confirm_email(who, code), return_exceptions=True)

    assert sum(r is None for r in results) == sum(isinstance(r, BindingError) for r in results) == 1
    assert await legacy_user(who) == "12345"


async def test_should_commit_failed_attempts_and_lock_the_fifth_guess(seeded_song_db, qq_mailbox):
    from src.qq_mail import confirm_email, request_email

    who = OfficialIdentity("app", "member")
    await request_email(who, "12345")
    code = email_code(qq_mailbox[0])
    wrong = f"{(int(code) + 1) % 1000000:06d}"

    for _ in range(5):
        with pytest.raises(BindingError):
            await confirm_email(who, wrong)
    with pytest.raises(BindingError):
        await confirm_email(who, code)

    assert await legacy_user(who) is None


async def test_should_replace_an_old_code_and_expire_at_ten_minutes(seeded_song_db, qq_mailbox):
    from src.qq_mail import confirm_email, request_email

    who = OfficialIdentity("app", "member")
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with patch("src.qq_mail.datetime", wraps=datetime) as clock:
        clock.now.return_value = start
        await request_email(who, "12345")
        clock.now.return_value = start + timedelta(seconds=61)
        await request_email(who, "45678")

        with pytest.raises(BindingError):
            await confirm_email(who, email_code(qq_mailbox[0]))
        clock.now.return_value += timedelta(minutes=10)
        with pytest.raises(BindingError):
            await confirm_email(who, email_code(qq_mailbox[1]))

    assert await legacy_user(who) is None


async def test_should_limit_both_sender_and_mailbox_even_for_concurrent_requests(seeded_song_db, qq_mailbox):
    from src.qq_mail import request_email

    first = OfficialIdentity("app", "first")
    second = OfficialIdentity("other", "second")

    outcomes = await asyncio.gather(*(request_email(first, "12345") for _ in range(3)), return_exceptions=True)
    for who, qq in ((first, "23456"), (second, "12345")):
        with pytest.raises(BindingError, match="频繁"):
            await request_email(who, qq)
    with pytest.raises(BindingError):
        await request_email(second, "23456@example.org")

    assert sum(isinstance(result, BindingError) for result in outcomes) == 2
    assert [str(message["To"]) for message in qq_mailbox] == ["12345@qq.com"]


async def test_should_leave_no_usable_confirmation_when_smtp_refuses_delivery(seeded_song_db, qq_mailbox):
    from src.qq_mail import confirm_email, request_email

    who = OfficialIdentity("app", "member")
    client = smtplib.SMTP_SSL.return_value.__enter__.return_value

    def refuse(message):
        qq_mailbox.append(message)
        raise smtplib.SMTPDataError(550, b"rejected")

    client.send_message.side_effect = refuse

    with pytest.raises(BindingError, match="发送失败"):
        await request_email(who, "12345")
    with pytest.raises(BindingError):
        await confirm_email(who, email_code(qq_mailbox[0]))

    assert await legacy_user(who) is None


async def test_should_preserve_another_owners_binding_on_email_conflict(seeded_song_db, qq_mailbox):
    from src.qq_identity import confirm_account, issue_account
    from src.qq_mail import confirm_email, request_email

    owner, applicant = OfficialIdentity("app", "owner"), OfficialIdentity("app", "applicant")
    await confirm_account(await issue_account("12345", owner), owner)
    await request_email(applicant, "12345")

    with pytest.raises(BindingError, match="关联"):
        await confirm_email(applicant, email_code(qq_mailbox[0]))

    assert [await legacy_user(person) for person in (owner, applicant)] == ["12345", None]


async def test_should_reopen_the_daily_quota_after_24_hours(seeded_song_db, qq_mailbox):
    from src.qq_mail import request_email

    who = OfficialIdentity("app", "member")
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with patch("src.qq_mail.datetime", wraps=datetime) as clock:
        for minute in range(5):
            clock.now.return_value = start + timedelta(minutes=minute)
            await request_email(who, "12345")

        clock.now.return_value = start + timedelta(minutes=5)
        with pytest.raises(BindingError, match="频繁"):
            await request_email(who, "12345")
        clock.now.return_value = start + timedelta(days=1)
        await request_email(who, "12345")

    assert len(qq_mailbox) == 6


async def test_should_upgrade_v5_for_mail_recovery_without_changing_verified_bindings(seeded_song_db, qq_mailbox):
    from tortoise import Tortoise
    from src.qq_identity import confirm_account, issue_account
    from src.plugins.chiffon_bot.infra.db.migrations import auto_migrate
    from src.plugins.chiffon_bot.infra.db.migrations.version_manager import (
        create_version_table, get_db_version, set_db_version,
    )

    db = Tortoise.get_connection("default")
    who = OfficialIdentity("app", "already-linked")
    await confirm_account(await issue_account("23456", who), who)
    await db.execute_script("DROP TABLE IF EXISTS qq_mail_challenges; DROP TABLE IF EXISTS qq_mail_limits;")
    await create_version_table(db, "sqlite")
    await set_db_version(db, 5, "fixture")

    await auto_migrate(silent=True)

    assert await get_db_version(db) == 8
    assert await legacy_user(who) == "23456"
    from src.qq_mail import request_email
    await request_email(OfficialIdentity("app", "new"), "34567")
    assert [str(message["To"]) for message in qq_mailbox] == ["34567@qq.com"]
