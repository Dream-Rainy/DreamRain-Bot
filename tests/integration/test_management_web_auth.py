from __future__ import annotations

import json
import queue
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from src.management_web.app import create_management_app


TOKEN = "management-test-token-0123456789abcdef"
PUBLIC_URL = "https://manage.test"
WRITE_HEADERS = {
    "Origin": PUBLIC_URL,
    "X-Requested-With": "fetch",
}
COOKIE_NAME = "dr_manage_session"


@pytest.fixture
def management_client(tmp_path: Path):
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'management.db'}"
    app = create_management_app(token=TOKEN, public_url=PUBLIC_URL, db_url=db_url)
    with TestClient(app, base_url=PUBLIC_URL) as client:
        yield app, client


def _api(
    client: TestClient,
    method: str,
    path: str,
    *,
    token: str | None = None,
    json_body: dict | None = None,
    write: bool = False,
    params: dict | None = None,
):
    client.cookies.clear()
    headers = {}
    if token is not None:
        headers["Cookie"] = f"{COOKIE_NAME}={token}"
    if write:
        headers.update(WRITE_HEADERS)
    return client.request(method, path, json=json_body, headers=headers, params=params)


def _session_token(response) -> str:
    token = response.cookies.get(COOKIE_NAME)
    assert token, response.text
    return token


def _register(
    client: TestClient,
    username: str,
    *,
    password: str = "StrongPass1",
    display_name: str | None = None,
):
    payload = {"username": username, "password": password}
    if display_name is not None:
        payload["display_name"] = display_name
    response = _api(client, "POST", "/manage/api/auth/register", json_body=payload, write=True)
    assert response.status_code == 201, response.text
    return _session_token(response), response.json()


class UplinkBot:
    def __init__(
        self,
        client: TestClient,
        *,
        token: str = TOKEN,
        on_rpc: Callable[[dict[str, Any]], tuple[int, dict[str, Any]]] | None = None,
    ):
        self._client = client
        self._session = client.websocket_connect(
            "/manage/internal/uplink",
            headers={"X-Management-Token": token},
        )
        self._ws = self._session.__enter__()
        hello = self._ws.receive_json()
        assert hello == {"type": "hello_ack", "status": "ok"}
        self._on_rpc = on_rpc or (lambda _frame: (200, {}))
        self._send_lock = threading.Lock()
        self._acks: dict[str, queue.Queue[dict[str, Any]]] = {}
        self.rpcs: list[dict[str, Any]] = []
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._read_loop, daemon=True)
        self._thread.start()
        self._closed = False

    def _send(self, frame: dict[str, Any]) -> None:
        with self._send_lock:
            self._ws.send_json(frame)

    def _read_loop(self) -> None:
        try:
            while not self._stopped.is_set():
                frame = self._ws.receive_json()
                frame_type = frame.get("type")
                if frame_type == "rpc":
                    self.rpcs.append(frame)
                    try:
                        status, data = self._on_rpc(frame)
                    except Exception as exc:  # pragma: no cover - diagnostic fallback
                        status, data = 500, {"detail": str(exc)}
                    self._send(
                        {
                            "type": "rpc_result",
                            "id": frame["id"],
                            "status": status,
                            "data": data,
                        }
                    )
                elif frame_type == "event_ack":
                    waiter = self._acks.get(frame.get("id"))
                    if waiter is not None:
                        waiter.put(frame)
        except Exception:
            pass

    def send_event(self, event: str, payload: dict[str, Any]) -> dict[str, Any]:
        event_id = f"evt-{uuid.uuid4().hex}"
        waiter: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
        self._acks[event_id] = waiter
        self._send({"type": "event", "id": event_id, "event": event, "payload": payload})
        try:
            ack = waiter.get(timeout=3)
        finally:
            self._acks.pop(event_id, None)
        assert ack["id"] == event_id
        return ack

    def rpcs_for(self, action: str) -> list[dict[str, Any]]:
        return [frame for frame in self.rpcs if frame.get("action") == action]

    def close(self, app) -> None:
        if self._closed:
            return
        self._closed = True
        app.state.uplink.connected
        self._client.portal.call(app.state.uplink.close)
        self._stopped.set()
        self._thread.join(timeout=3)
        self._session.__exit__(None, None, None)


def _bind_user(
    client: TestClient,
    bot: UplinkBot,
    session_token: str,
    *,
    subject_uuid: str,
    adapter: str = "qq",
    bot_id: str = "bot-1",
    platform_id: str = "qq-platform-1",
    legacy_qq: str | None = "123456789",
    display_name: str = "绑定昵称",
    external_label: str = "群名片",
    confirm: bool = True,
):
    start = _api(
        client,
        "POST",
        "/manage/api/account/bind/start",
        token=session_token,
        json_body={},
        write=True,
    )
    assert start.status_code == 200, start.text
    code = start.json()["code"]
    ack = bot.send_event(
        "bind.submit",
        {
            "code": code.replace("-", "").lower(),
            "subject_uuid": subject_uuid,
            "adapter": adapter,
            "bot_id": bot_id,
            "platform_id": platform_id,
            "legacy_qq": legacy_qq,
            "display_name": display_name,
            "external_label": external_label,
        },
    )
    assert ack["ok"] is True, ack
    if not confirm:
        return code
    response = _api(
        client,
        "POST",
        "/manage/api/account/bind/confirm",
        token=session_token,
        json_body={"code": code},
        write=True,
    )
    assert response.status_code == 200, response.text
    return code, response.json()


def test_register_auto_login_and_unbound_user_is_blocked_locally(management_client):
    app, client = management_client
    bot = UplinkBot(client, on_rpc=lambda _frame: (200, {}))
    try:
        # Arrange / Act
        response = _api(
            client,
            "POST",
            "/manage/api/auth/register",
            json_body={"username": "Alice", "password": "StrongPass1", "display_name": "Alice"},
            write=True,
        )

        # Assert
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["bound"] is False
        assert body["modules"] == []
        assert set(body["user"]) == {"id", "username", "display_name"}
        assert len(body["user"]["id"]) == 36
        assert body["user"]["username"] == "Alice"
        assert body["user"]["display_name"] == "Alice"
        cookie_header = response.headers["set-cookie"]
        assert f"{COOKIE_NAME}={_session_token(response)}" in cookie_header
        assert "HttpOnly" in cookie_header
        assert "SameSite=lax" in cookie_header
        assert "Path=/manage" in cookie_header
        assert "Secure" in cookie_header

        duplicate = _api(
            client,
            "POST",
            "/manage/api/auth/register",
            json_body={"username": "alice", "password": "StrongPass1"},
            write=True,
        )
        assert duplicate.status_code == 409

        token = _session_token(response)
        me = _api(client, "GET", "/manage/api/me", token=token)
        assert me.status_code == 200, me.text
        assert me.json() == {
            "authenticated": True,
            "bot_online": True,
            "user": {"id": body["user"]["id"], "username": "Alice", "display_name": "Alice"},
            "bound": False,
            "binding": None,
            "admin": False,
            "capabilities": [],
            "modules": [],
            "clanbattle_groups": [],
        }

        blocked = _api(client, "GET", "/manage/api/tournament/events", token=token)
        assert blocked.status_code == 403
        assert blocked.json()["detail"] == "请先绑定 QQ 身份"
        assert bot.rpcs_for("module.dispatch") == []
    finally:
        bot.close(app)


def test_qq_bind_unlocks_only_bot_authorized_modules_and_proxies_dispatch(management_client):
    app, client = management_client
    dispatched: list[dict[str, Any]] = []

    def on_rpc(frame: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if frame["action"] == "auth.resolve_permissions":
            return 200, {
                "is_superuser": False,
                "blocked": False,
                "capabilities": ["tournament.admin"],
                "modules": ["tournament"],
                "clanbattle_groups": [],
            }
        if frame["action"] == "module.dispatch":
            dispatched.append(frame["payload"])
            return 200, {
                "items": [{"id": "event-1"}],
                "method": frame["payload"]["method"],
                "path": frame["payload"]["path"],
            }
        return 404, {"detail": "unknown action"}

    bot = UplinkBot(client, on_rpc=on_rpc)
    try:
        # Arrange
        token, registered = _register(client, "Alice", display_name="Alice")
        user_id = registered["user"]["id"]

        # Act: two-step bind (submit via Bot -> inspect pending candidate -> confirm on web)
        bind_code = _bind_user(
            client,
            bot,
            token,
            subject_uuid="subject-alice",
            adapter="qq",
            bot_id="bot-1",
            platform_id="qq-platform-1",
            legacy_qq="123456789",
            display_name="Alice QQ",
            external_label="群名片 Alice",
            confirm=False,
        )

        # Assert: candidate-safe status before confirmation
        status = _api(client, "GET", "/manage/api/account/bind/status", token=token)
        assert status.status_code == 200
        status_body = status.json()
        assert status_body["code"] == bind_code
        assert status_body["status"] == "bot_verified"
        assert status_body["candidate"] == {
            "adapter": "qq",
            "display_name": "Alice QQ",
            "external_label": "群名片 Alice",
            "legacy_qq": "123456789",
        }

        confirm_resp = _api(
            client,
            "POST",
            "/manage/api/account/bind/confirm",
            token=token,
            json_body={"code": bind_code},
            write=True,
        )
        assert confirm_resp.status_code == 200, confirm_resp.text
        bind_profile = confirm_resp.json()

        # Assert: binding response and cleared active bind challenge
        assert bind_profile["bound"] is True
        assert bind_profile["admin"] is False
        assert bind_profile["capabilities"] == ["tournament.admin"]
        assert bind_profile["modules"] == ["tournament"]
        assert bind_profile["permissions_stale"] is False
        assert bind_profile["bot_online"] is True
        assert bind_profile["binding"]["subject_uuid"] == "subject-alice"
        assert bind_profile["binding"]["primary_adapter"] == "qq"
        assert bind_profile["binding"]["external_label"] == "群名片 Alice"
        assert bind_profile["binding"]["legacy_qq"] == "123456789"
        assert bind_profile["binding"]["bound_at"]

        cleared = _api(client, "GET", "/manage/api/account/bind/status", token=token)
        assert cleared.status_code == 200
        assert cleared.json()["code"] is None

        resolve_calls = bot.rpcs_for("auth.resolve_permissions")
        assert len(resolve_calls) == 1
        assert resolve_calls[0]["payload"] == {
            "subject_uuid": "subject-alice",
            "adapter": "qq",
            "bot_id": "bot-1",
            "platform_id": "qq-platform-1",
            "legacy_qq": "123456789",
        }

        me = _api(client, "GET", "/manage/api/me", token=token)
        assert me.status_code == 200
        assert me.json()["modules"] == ["tournament"]
        assert len(bot.rpcs_for("auth.resolve_permissions")) == 1

        # Act: authorized module proxy
        allowed = _api(client, "GET", "/manage/api/tournament/events", token=token)
        assert allowed.status_code == 200, allowed.text
        assert allowed.json() == {
            "items": [{"id": "event-1"}],
            "method": "GET",
            "path": "events",
        }
        assert len(dispatched) == 1
        assert dispatched[0] == {
            "module": "tournament",
            "method": "GET",
            "path": "events",
            "query": {},
            "body": None,
            "actor": {
                "user_id": user_id,
                "username": "Alice",
                "display_name": "Alice",
                "subject_uuid": "subject-alice",
                "adapter": "qq",
                "bot_id": "bot-1",
                "platform_id": "qq-platform-1",
                "legacy_qq": "123456789",
            },
        }

        # Assert: unauthorized modules never reach Bot dispatch
        for module in ("aliases", "permissions"):
            denied = _api(client, "GET", f"/manage/api/{module}/status", token=token)
            assert denied.status_code == 403
            assert denied.json()["detail"] == "没有该模块的访问权限"
        assert len(dispatched) == 1
    finally:
        bot.close(app)


def test_rejecting_bind_and_duplicate_subject_are_rejected(management_client):
    app, client = management_client
    bot = UplinkBot(client, on_rpc=lambda _frame: (200, {"is_superuser": False, "blocked": False, "capabilities": [], "modules": [], "clanbattle_groups": []}))
    try:
        alice_token, _ = _register(client, "Alice")
        bob_token, _ = _register(client, "Bob")

        # Arrange / Act: reject Alice's first challenge
        start = _api(
            client,
            "POST",
            "/manage/api/account/bind/start",
            token=alice_token,
            json_body={},
            write=True,
        )
        rejected_code = start.json()["code"]
        reject = _api(
            client,
            "POST",
            "/manage/api/account/bind/reject",
            token=alice_token,
            json_body={"code": rejected_code},
            write=True,
        )
        assert reject.status_code == 200
        assert reject.json() == {"ok": True}
        alice_me = _api(client, "GET", "/manage/api/me", token=alice_token)
        assert alice_me.json()["bound"] is False
        assert alice_me.json()["binding"] is None

        # Arrange: Alice owns shared-subject
        _bind_user(client, bot, alice_token, subject_uuid="shared-subject")

        # Act: Bob submits the same QQ subject
        bob_start = _api(
            client,
            "POST",
            "/manage/api/account/bind/start",
            token=bob_token,
            json_body={},
            write=True,
        )
        bob_code = bob_start.json()["code"]
        ack = bot.send_event(
            "bind.submit",
            {
                "code": bob_code,
                "subject_uuid": "shared-subject",
                "adapter": "qq",
                "bot_id": "bot-1",
                "platform_id": "qq-bob",
                "legacy_qq": "222222",
                "display_name": "Bob QQ",
                "external_label": "Bob",
            },
        )

        # Assert: duplicate binding is blocked before verification and confirmation
        assert ack["ok"] is False
        assert ack["detail"] == "该 QQ 身份已绑定其他管理账号，请先解绑"
        bob_status = _api(client, "GET", "/manage/api/account/bind/status", token=bob_token)
        assert bob_status.json()["status"] == "pending"
        assert bob_status.json()["code"] == bob_code

        confirm = _api(
            client,
            "POST",
            "/manage/api/account/bind/confirm",
            token=bob_token,
            json_body={"code": bob_code},
            write=True,
        )
        assert confirm.status_code == 409
        bob_me = _api(client, "GET", "/manage/api/me", token=bob_token)
        assert bob_me.json()["bound"] is False
    finally:
        bot.close(app)


def test_password_reset_requires_bound_subject_and_revokes_all_sessions(management_client):
    app, client = management_client

    def on_rpc(frame: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if frame["action"] == "auth.resolve_permissions":
            return 200, {
                "is_superuser": False,
                "blocked": False,
                "capabilities": [],
                "modules": [],
                "clanbattle_groups": [],
            }
        return 404, {"detail": "unknown action"}

    bot = UplinkBot(client, on_rpc=on_rpc)
    try:
        # Arrange
        first_token, _ = _register(client, "Alice", password="OldPassword1")
        _bind_user(client, bot, first_token, subject_uuid="subject-alice")

        login = _api(
            client,
            "POST",
            "/manage/api/auth/login",
            json_body={"username": "Alice", "password": "OldPassword1"},
            write=True,
        )
        assert login.status_code == 200, login.text
        second_token = _session_token(login)

        unknown = _api(
            client,
            "POST",
            "/manage/api/auth/reset/start",
            json_body={"username": "nobody"},
            write=True,
        )
        assert unknown.status_code == 400
        assert unknown.json()["detail"] == "该账号未绑定 QQ 身份或不存在，无法自助重置密码"

        start = _api(
            client,
            "POST",
            "/manage/api/auth/reset/start",
            json_body={"username": "Alice"},
            write=True,
        )
        assert start.status_code == 200, start.text
        code = start.json()["code"]
        assert start.json()["bound"] is True
        assert start.json()["expires_in"] == 600

        # Act: wrong QQ subject is rejected
        wrong = bot.send_event(
            "reset.submit",
            {"code": code, "subject_uuid": "not-alice-subject"},
        )
        assert wrong["ok"] is False
        assert wrong["detail"] == "请使用该账号已绑定的 QQ 身份进行验证"
        status = _api(client, "GET", "/manage/api/auth/reset/status", params={"code": code})
        assert status.status_code == 200
        assert status.json()["status"] == "pending"

        # Act: matching subject verifies, then password completion consumes challenge
        verified = bot.send_event(
            "reset.submit",
            {"code": code.lower().replace("-", " "), "subject_uuid": "subject-alice"},
        )
        assert verified["ok"] is True
        assert verified["data"] == {"username": "Alice"}
        status = _api(client, "GET", "/manage/api/auth/reset/status", params={"code": code})
        assert status.json()["status"] == "bot_verified"
        assert 0 < status.json()["expires_in"] <= 600

        complete = _api(
            client,
            "POST",
            "/manage/api/auth/reset/complete",
            json_body={"code": code, "new_password": "NewPassword2"},
            write=True,
        )
        assert complete.status_code == 200, complete.text
        assert complete.json() == {"ok": True}

        # Assert: all existing sessions are revoked and only the new password works
        for old_token in (first_token, second_token):
            me = _api(client, "GET", "/manage/api/me", token=old_token)
            assert me.status_code == 401

        old_login = _api(
            client,
            "POST",
            "/manage/api/auth/login",
            json_body={"username": "Alice", "password": "OldPassword1"},
            write=True,
        )
        assert old_login.status_code == 401
        assert old_login.json()["detail"] == "用户名或密码错误"

        new_login = _api(
            client,
            "POST",
            "/manage/api/auth/login",
            json_body={"username": "Alice", "password": "NewPassword2"},
            write=True,
        )
        assert new_login.status_code == 200, new_login.text
        assert _session_token(new_login)
    finally:
        bot.close(app)


def test_superuser_account_management_and_offline_module_dispatch(management_client):
    app, client = management_client
    root_subject = "root-subject"
    normal_subject = "normal-subject"

    def on_rpc(frame: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if frame["action"] == "auth.resolve_permissions":
            if frame["payload"]["subject_uuid"] == root_subject:
                return 200, {
                    "is_superuser": True,
                    "blocked": False,
                    "capabilities": ["*"],
                    "modules": ["clanbattle", "aliases", "tournament", "permissions"],
                    "clanbattle_groups": [],
                }
            return 200, {
                "is_superuser": False,
                "blocked": False,
                "capabilities": [],
                "modules": ["tournament"],
                "clanbattle_groups": [],
            }
        if frame["action"] == "module.dispatch":
            return 200, {"events": [], "path": frame["payload"]["path"]}
        return 404, {"detail": "unknown action"}

    bot = UplinkBot(client, on_rpc=on_rpc)
    try:
        # Arrange
        root_token, root_registered = _register(client, "Root", display_name="Root")
        _bind_user(client, bot, root_token, subject_uuid=root_subject)
        normal_token, normal_registered = _register(client, "Normal", display_name="Normal")
        _bind_user(client, bot, normal_token, subject_uuid=normal_subject)
        normal_id = normal_registered["user"]["id"]
        root_id = root_registered["user"]["id"]

        normal_login = _api(
            client,
            "POST",
            "/manage/api/auth/login",
            json_body={"username": "Normal", "password": "StrongPass1"},
            write=True,
        )
        assert normal_login.status_code == 200
        normal_login_token = _session_token(normal_login)

        # Act: non-superuser cannot list accounts
        denied = _api(client, "GET", "/manage/api/admin/users", token=normal_login_token)

        # Assert
        assert denied.status_code == 403

        users = _api(client, "GET", "/manage/api/admin/users", token=root_token)
        assert users.status_code == 200, users.text
        users_body = users.json()["users"]
        normal_row = next(row for row in users_body if row["id"] == normal_id)
        assert normal_row["username"] == "Normal"
        assert normal_row["is_disabled"] is False
        assert normal_row["subject_uuid"] == normal_subject
        assert normal_row["primary_adapter"] == "qq"
        assert normal_row["external_label"] == "群名片"
        assert normal_row["legacy_qq"] == "123456789"
        assert normal_row["bound_at"]
        assert normal_row["created_at"]
        assert normal_row["last_login_at"]
        assert normal_row["active_sessions"] == 2

        # Act: disable revokes sessions and blocks login
        disabled = _api(
            client,
            "POST",
            f"/manage/api/admin/users/{normal_id}/disable",
            token=root_token,
            json_body={"disabled": True},
            write=True,
        )
        assert disabled.status_code == 200
        assert disabled.json() == {"ok": True}
        assert _api(client, "GET", "/manage/api/me", token=normal_login_token).status_code == 401
        disabled_login = _api(
            client,
            "POST",
            "/manage/api/auth/login",
            json_body={"username": "Normal", "password": "StrongPass1"},
            write=True,
        )
        assert disabled_login.status_code == 403
        assert disabled_login.json()["detail"] == "账号已被禁用"

        # Arrange: re-enable, log in, then force logout
        reenabled = _api(
            client,
            "POST",
            f"/manage/api/admin/users/{normal_id}/disable",
            token=root_token,
            json_body={"disabled": False},
            write=True,
        )
        assert reenabled.status_code == 200
        relogin = _api(
            client,
            "POST",
            "/manage/api/auth/login",
            json_body={"username": "Normal", "password": "StrongPass1"},
            write=True,
        )
        assert relogin.status_code == 200
        relogin_token = _session_token(relogin)

        # Act: force logout
        forced = _api(
            client,
            "POST",
            f"/manage/api/admin/users/{normal_id}/force-logout",
            token=root_token,
            write=True,
        )
        assert forced.status_code == 200
        assert forced.json() == {"ok": True}
        assert _api(client, "GET", "/manage/api/me", token=relogin_token).status_code == 401

        # Arrange: fresh session for unbind test
        relogin2 = _api(
            client,
            "POST",
            "/manage/api/auth/login",
            json_body={"username": "Normal", "password": "StrongPass1"},
            write=True,
        )
        assert relogin2.status_code == 200
        relogin2_token = _session_token(relogin2)

        # Act: admin unbind removes binding and local permissions
        unbound = _api(
            client,
            "POST",
            f"/manage/api/admin/users/{normal_id}/unbind",
            token=root_token,
            write=True,
        )
        assert unbound.status_code == 200
        assert unbound.json() == {"ok": True}
        normal_me = _api(client, "GET", "/manage/api/me", token=relogin2_token)
        assert normal_me.status_code == 200
        assert normal_me.json()["bound"] is False
        assert normal_me.json()["binding"] is None
        assert normal_me.json()["modules"] == []

        self_disable = _api(
            client,
            "POST",
            f"/manage/api/admin/users/{root_id}/disable",
            token=root_token,
            json_body={"disabled": True},
            write=True,
        )
        assert self_disable.status_code == 400

        # Act: Bot offline while permissions are fresh still returns 503 on dispatch
        bot.close(app)
        offline_dispatch = _api(
            client,
            "GET",
            "/manage/api/tournament/events",
            token=root_token,
        )
        assert offline_dispatch.status_code == 503
        assert offline_dispatch.json()["detail"] == "Bot 当前离线，请稍后重试"

        # Act: stale superuser cache plus offline Bot returns 503 on admin writes
        second_bot = UplinkBot(client, on_rpc=on_rpc)
        try:
            invalidated = second_bot.send_event(
                "permissions.invalidated",
                {"subject_uuid": root_subject},
            )
            assert invalidated["ok"] is True
            second_bot.close(app)
            offline_write = _api(
                client,
                "POST",
                f"/manage/api/admin/users/{normal_id}/disable",
                token=root_token,
                json_body={"disabled": True},
                write=True,
            )
            assert offline_write.status_code == 503
            assert offline_write.json()["detail"] == "Bot 当前离线，请稍后重试"
        finally:
            second_bot.close(app)
    finally:
        bot.close(app)


def test_management_relay_keeps_arcade_channels_and_exposes_management_auth(tmp_path: Path):
    from scripts.management_relay import create_app

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'relay.db'}"
    app = create_app(token=TOKEN, public_url=PUBLIC_URL, db_url=db_url)
    with TestClient(app, base_url=PUBLIC_URL) as client:
        me = _api(client, "GET", "/manage/api/me")
        assert me.status_code == 401
        assert me.json()["detail"] == "请先登录"

        assert _api(client, "GET", "/manage/clanbattle/").status_code == 200
        assert _api(client, "GET", "/arcade/aliases/").status_code == 200

        channel = client.post(
            "/arcade/aliases/api/channels",
            headers={"x-relay-token": TOKEN},
        )
        assert channel.status_code == 201, channel.text
        channel_id = channel.json()["id"]
        assert channel_id in app.state.channels


def test_uplink_rejects_invalid_token(management_client):
    _, client = management_client
    with pytest.raises(WebSocketDisconnect) as error:
        with client.websocket_connect(
            "/manage/internal/uplink",
            headers={"X-Management-Token": "wrong-" + "x" * 32},
        ) as websocket:
            websocket.receive_json()
    assert error.value.code == 1008


def test_multi_scope_subject_uuids_match_existing_binding_across_reset_status_unbind_and_conflict(
    management_client,
):
    app, client = management_client
    bot = UplinkBot(
        client,
        on_rpc=lambda _frame: (
            200,
            {
                "is_superuser": False,
                "blocked": False,
                "capabilities": [],
                "modules": [],
                "clanbattle_groups": [],
            },
        ),
    )
    try:
        # Arrange: Alice binds her account from group A (subject-group-a)
        alice_token, _ = _register(client, "AliceMulti", password="OldPassword1")
        bob_token, _ = _register(client, "BobMulti", password="OldPassword1")
        _bind_user(
            client,
            bot,
            alice_token,
            subject_uuid="subject-group-a",
            adapter="qq",
            bot_id="app-1",
            platform_id="OPENID-ALICE",
            legacy_qq=None,
        )

        # Act 1: Alice checks /web status from C2C (subject-c2c), with linked subject_uuids
        status_ack = bot.send_event(
            "bind.status",
            {
                "subject_uuid": "subject-c2c",
                "subject_uuids": ["subject-c2c", "subject-group-a"],
            },
        )

        # Act 2: Bob tries to bind the same OpenID from group B (subject-group-b)
        bob_start = _api(
            client,
            "POST",
            "/manage/api/account/bind/start",
            token=bob_token,
            json_body={},
            write=True,
        )
        bob_conflict = bot.send_event(
            "bind.submit",
            {
                "code": bob_start.json()["code"],
                "subject_uuid": "subject-group-b",
                "subject_uuids": ["subject-group-b", "subject-group-a"],
                "adapter": "qq",
                "bot_id": "app-1",
                "platform_id": "OPENID-ALICE",
                "legacy_qq": None,
                "display_name": "Alice QQ",
                "external_label": "qq:OPENID-ALICE",
            },
        )

        # Act 3: Alice starts password reset and verifies from C2C (subject-c2c)
        reset_start = _api(
            client,
            "POST",
            "/manage/api/auth/reset/start",
            json_body={"username": "AliceMulti"},
            write=True,
        )
        assert reset_start.status_code == 200, reset_start.text
        reset_ack = bot.send_event(
            "reset.submit",
            {
                "code": reset_start.json()["code"],
                "subject_uuid": "subject-c2c",
                "subject_uuids": ["subject-c2c", "subject-group-a"],
            },
        )

        # Act 4: Alice unbinds from C2C (subject-c2c)
        unbind_ack = bot.send_event(
            "bind.unbind",
            {
                "subject_uuid": "subject-c2c",
                "subject_uuids": ["subject-c2c", "subject-group-a"],
            },
        )

        # Assert
        assert status_ack["ok"] is True
        assert status_ack["data"]["bound"] is True
        assert status_ack["data"]["username"] == "AliceMulti"

        assert bob_conflict["ok"] is False
        assert bob_conflict["detail"] == "该 QQ 身份已绑定其他管理账号，请先解绑"

        assert reset_ack["ok"] is True
        assert reset_ack["data"] == {"username": "AliceMulti"}

        assert unbind_ack["ok"] is True
        assert unbind_ack["data"] == {"unbound": True, "username": "AliceMulti"}
    finally:
        bot.close(app)
