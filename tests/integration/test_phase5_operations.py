import httpx
import pytest


async def test_should_resume_an_accepted_daily_by_its_original_job_id_after_disconnect(uuid_storage, monkeypatch):
    from src.plugins.autopcr import operations
    from src.plugins.autopcr.remote import AutopcrRemoteClient, AutopcrRemoteError
    from src.plugins.autopcr.config import Config
    from src.platform_identity import ProviderKey, resolve

    async with uuid_storage.begin() as db:
        actor = await resolve(db, ProviderKey.onebot("user", "12345"))
    calls = []
    offline = True
    async def transport(method, path, **kwargs):
        calls.append((method, path))
        if method == "POST":
            return httpx.Response(202, json={"job_id": "original-job"})
        if offline:
            raise AutopcrRemoteError("连接中断")
        if path.endswith("/result"):
            return httpx.Response(200, json={"messages": [{"type": "text", "text": "已完成"}]})
        return httpx.Response(200, json={"status": "finished"})
    client = AutopcrRemoteClient(Config())
    monkeypatch.setattr(client, "_send", transport)
    async def daily(event):
        with operations.for_event(actor, "qq:friend", event):
            return await client.run_daily(qq="12345", alias=None, context={})

    with pytest.raises(AutopcrRemoteError, match="连接中断"):
        await daily("first")
    offline = False
    result = await daily("retry")

    assert result.messages[0].text == "已完成"
    assert calls == [("POST", "bot/users/12345/accounts/_default/daily"), ("GET", "bot/jobs/original-job"),
                     ("GET", "bot/jobs/original-job"), ("GET", "bot/jobs/original-job/result")]


@pytest.mark.parametrize("missing_job", [False, True])
async def test_should_keep_an_unknown_submission_for_reconciliation_instead_of_reposting(uuid_storage, monkeypatch, missing_job):
    from src.plugins.autopcr import operations
    from src.plugins.autopcr.remote import AutopcrRemoteClient, AutopcrRemoteError
    from src.plugins.autopcr.config import Config
    from src.platform_identity import ProviderKey, resolve

    async with uuid_storage.begin() as db:
        actor = await resolve(db, ProviderKey.onebot("user", "12345"))
    calls = []
    async def dropped_response(method, path, **kwargs):
        calls.append((method, path))
        if missing_job:
            return httpx.Response(202, json={})
        raise AutopcrRemoteError("连接中断")
    client = AutopcrRemoteClient(Config())
    monkeypatch.setattr(client, "_send", dropped_response)

    receipts = []
    for event in ("first", "retry"):
        with operations.for_event(actor, "qq:friend", event), pytest.raises(AutopcrRemoteError, match="本地回执号") as error:
            await client.run_daily(qq="12345", alias=None, context={})
        receipts.append(str(error.value).split("本地回执号 ")[1])

    from src.game_account_models import RemoteOperation
    async with uuid_storage() as db:
        entry = await db.get_one(RemoteOperation, receipts[0])
        assert (entry.state, entry.job, entry.remote_path) == ("uncertain", None, "bot/users/12345/accounts/_default/daily")
        assert entry.created_at > 0
    assert receipts[1] == receipts[0]
    assert calls == [("POST", "bot/users/12345/accounts/_default/daily")]


async def test_should_release_a_manual_challenge_only_to_its_owner_in_the_original_conversation(uuid_storage):
    from src.platform_identity import ProviderKey, resolve
    from src.plugins.priconne import monitor_accounts as accounts

    async with uuid_storage.begin() as db:
        actor = await resolve(db, ProviderKey.onebot("user", "12345"))
        other = await resolve(db, ProviderKey.onebot("user", "54321"))
    token = await accounts.open_challenge(actor, "qq:friend-1", "login-attempt", "https://example.test/check", ttl=90)
    assert await accounts.pending_challenges(other, "qq:friend-1") == []
    assert await accounts.pending_challenges(actor, "qq:friend-2") == []
    with pytest.raises(ValueError, match="验证码"):
        await accounts.answer_challenge(other, "qq:friend-1", token, "denied")

    await accounts.answer_challenge(actor, "qq:friend-1", token, "approved")

    assert await accounts.challenge_answer(token, "different-login") is None
    assert await accounts.challenge_answer(token, "login-attempt") == "approved"
    with pytest.raises(ValueError, match="验证码"):
        await accounts.answer_challenge(actor, "qq:friend-1", token, "replay")


async def test_should_reconcile_the_same_write_across_bots_and_suppress_replayed_messages(uuid_storage):
    from src.platform_identity import ProviderKey, resolve
    from src.plugins.autopcr import operations

    async with uuid_storage.begin() as db:
        actor = await resolve(db, ProviderKey.onebot("user", "12345"))
    async def command(scope, event):
        with operations.for_event(actor, scope, event):
            return await operations.begin("bot/users/12345/daily", {})
    first, _, _ = await command("qq:private", "a")
    await operations.record(first, "accepted", "game-job")
    via_other_bot = await command("onebot:private", "b")
    await operations.record(first, "done", "game-job")
    second, action, _ = await command("qq:private", "c")
    await operations.record(second, "done", "next-job")

    assert via_other_bot == (first, "accepted", "game-job")
    assert second != first and action == "submit"
    assert await command("qq:private", "a") == (first, "done", "game-job")
    assert await command("onebot:private", "b") == (first, "done", "game-job")
