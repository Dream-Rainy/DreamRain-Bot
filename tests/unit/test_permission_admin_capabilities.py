import json

import pytest


@pytest.fixture
def manager(app, tmp_path, monkeypatch):
    from src.plugins.permission_admin import core

    store = tmp_path / "permissions.json"
    monkeypatch.setattr(core, "_store_path", lambda: store)
    return core.PermissionManager()


def test_should_persist_normalized_capabilities_when_granted_and_reloaded(manager, tmp_path):
    # Arrange
    store = tmp_path / "permissions.json"

    # Act
    manager.grant_capability("  Tournament.Admin ", 1002)
    manager.grant_capability("tournament.admin", 1001)
    manager.grant_capability("tournament.admin", 1002)
    reloaded = type(manager)()
    reloaded.load_from_disk()

    # Assert
    expected = {"tournament.admin": [1001, 1002]}
    assert manager.list_capabilities() == expected
    assert reloaded.list_capabilities() == expected
    assert reloaded.list_user_capabilities(1002) == ["tournament.admin"]
    payload = json.loads(store.read_text(encoding="utf-8"))
    assert payload["version"] == 4
    assert payload["capabilities"] == expected


def test_should_remove_empty_capability_when_last_user_is_revoked(manager, tmp_path):
    # Arrange
    store = tmp_path / "permissions.json"
    manager.grant_capability("tournament.admin", 1001)

    # Act
    manager.revoke_capability("TOURNAMENT.ADMIN", 1001)

    # Assert
    assert manager.list_capabilities() == {}
    assert manager.list_capabilities("tournament.admin") == {}
    assert manager.list_user_capabilities(1001) == []
    payload = json.loads(store.read_text(encoding="utf-8"))
    assert payload.get("capabilities", {}) == {}


def test_should_follow_blacklist_superuser_and_grant_precedence(manager):
    # Arrange
    manager.grant_capability("tournament.admin", 1001)
    manager.grant_capability("tournament.admin", 1002)
    manager.add_to_blacklist(1001)
    manager.add_to_blacklist(1003)

    # Act
    blacklisted_grantee = manager.has_capability(1001, "tournament.admin", is_superuser=True)
    superuser_without_grant = manager.has_capability(2002, "tournament.admin", is_superuser=True)
    anonymous_superuser = manager.has_capability(None, "tournament.admin", is_superuser=True)
    granted = manager.has_capability(1002, "Tournament.Admin")
    ungranted = manager.has_capability(1004, "tournament.admin")
    anonymous = manager.has_capability(None, "tournament.admin")
    blacklisted = manager.has_capability(1003, "tournament.admin")

    # Assert
    assert blacklisted_grantee is False
    assert superuser_without_grant is True
    assert anonymous_superuser is True
    assert granted is True
    assert ungranted is False
    assert anonymous is False
    assert blacklisted is False


def test_should_reject_empty_capability_names(manager):
    # Arrange
    # Act / Assert
    with pytest.raises(ValueError):
        manager.grant_capability("  ", 1001)
    with pytest.raises(ValueError):
        manager.revoke_capability("", 1001)
    with pytest.raises(ValueError):
        manager.has_capability(1001, "\t")
    with pytest.raises(ValueError):
        manager.list_capabilities(" ")


def test_should_load_legacy_v3_file_and_clear_stale_capabilities(manager, tmp_path):
    # Arrange
    store = tmp_path / "permissions.json"
    manager.grant_capability("tournament.admin", 1001)
    store.write_text(
        json.dumps(
            {
                "version": 3,
                "plugins": {},
                "global": {"blacklist": [9], "whitelist": []},
            }
        ),
        encoding="utf-8",
    )

    # Act
    manager.load_from_disk()
    manager.grant_capability("tournament.admin", 1002)

    # Assert
    assert manager.list_capabilities() == {"tournament.admin": [1002]}
    assert manager.has_capability(1001, "tournament.admin") is False
    assert manager.has_capability(1002, "tournament.admin") is True
    assert json.loads(store.read_text(encoding="utf-8"))["version"] == 4


def test_should_skip_corrupted_capability_entries_when_loading(manager, tmp_path):
    # Arrange
    store = tmp_path / "permissions.json"
    store.write_text(
        json.dumps(
            {
                "version": 4,
                "plugins": {},
                "global": {"blacklist": [], "whitelist": []},
                "capabilities": {
                    " Tournament.Admin ": [1001, "invalid", None, 1002],
                    "": [1003],
                    "broken": "not-a-list",
                    "other.cap": [1004],
                },
            }
        ),
        encoding="utf-8",
    )

    # Act
    manager.load_from_disk()

    # Assert
    assert manager.list_capabilities() == {
        "tournament.admin": [1001, 1002],
        "other.cap": [1004],
    }
