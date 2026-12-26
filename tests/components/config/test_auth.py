"""Test config entries API."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.common import (
    CLIENT_ID,
    MockGroup,
    MockUser,
    async_capture_events,
)
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator

from homeassistant.auth import models as auth_models
from homeassistant.components.config import auth as auth_config
from homeassistant.core import HomeAssistant


@pytest.fixture(autouse=True)
async def setup_config(
    hass: HomeAssistant, aiohttp_client: ClientSessionGenerator
) -> None:
    """Fixture that sets up the auth provider homeassistant module."""
    auth_config.async_setup(hass)


async def test_list_requires_admin(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
) -> None:
    """Test get users requires auth."""
    client = await hass_ws_client(hass, hass_read_only_access_token)

    await client.send_json({"id": 5, "type": "config/auth/list"})

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "unauthorized"


async def test_list(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_admin_user: MockUser
) -> None:
    """Test get users."""
    group = MockGroup().add_to_hass(hass)

    owner = MockUser(
        id="abc", name="Test Owner", is_owner=True, groups=[group]
    ).add_to_hass(hass)

    owner.credentials.append(
        auth_models.Credentials(
            auth_provider_type="homeassistant",
            auth_provider_id=None,
            data={"username": "test-owner"},
        )
    )

    system = MockUser(id="efg", name="Test Hass.io", system_generated=True).add_to_hass(
        hass
    )

    inactive = MockUser(
        id="hij", name="Inactive User", is_active=False, groups=[group]
    ).add_to_hass(hass)

    refresh_token = await hass.auth.async_create_refresh_token(
        owner, CLIENT_ID, credential=owner.credentials[0]
    )
    access_token = hass.auth.async_create_access_token(refresh_token)

    client = await hass_ws_client(hass, access_token)
    await client.send_json({"id": 5, "type": "config/auth/list"})

    result = await client.receive_json()
    assert result["success"], result
    data = result["result"]
    assert len(data) == 5
    assert data[0] == {
        "id": hass_admin_user.id,
        "username": "admin",
        "name": "Mock User",
        "is_owner": False,
        "is_active": True,
        "local_only": False,
        "system_generated": False,
        "group_ids": [group.id for group in hass_admin_user.groups],
        "credentials": [{"type": "homeassistant"}],
    }
    assert data[1] == {
        "id": owner.id,
        "username": "test-owner",
        "name": "Test Owner",
        "is_owner": True,
        "is_active": True,
        "local_only": False,
        "system_generated": False,
        "group_ids": [group.id for group in owner.groups],
        "credentials": [{"type": "homeassistant"}],
    }
    assert data[2] == {
        "id": system.id,
        "username": None,
        "name": "Test Hass.io",
        "is_owner": False,
        "is_active": True,
        "local_only": False,
        "system_generated": True,
        "group_ids": [],
        "credentials": [],
    }
    assert data[3] == {
        "id": inactive.id,
        "username": None,
        "name": "Inactive User",
        "is_owner": False,
        "is_active": False,
        "local_only": False,
        "system_generated": False,
        "group_ids": [group.id for group in inactive.groups],
        "credentials": [],
    }


async def test_delete_requires_admin(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
) -> None:
    """Test delete command requires an admin."""
    client = await hass_ws_client(hass, hass_read_only_access_token)

    await client.send_json({"id": 5, "type": "config/auth/delete", "user_id": "abcd"})

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "unauthorized"


async def test_delete_unable_self_account(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_access_token: str
) -> None:
    """Test we cannot delete our own account."""
    client = await hass_ws_client(hass, hass_access_token)
    refresh_token = hass.auth.async_validate_access_token(hass_access_token)

    await client.send_json(
        {"id": 5, "type": "config/auth/delete", "user_id": refresh_token.user.id}
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "no_delete_self"


async def test_delete_unknown_user(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_access_token: str
) -> None:
    """Test we cannot delete an unknown user."""
    client = await hass_ws_client(hass, hass_access_token)

    await client.send_json({"id": 5, "type": "config/auth/delete", "user_id": "abcd"})

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "not_found"


async def test_delete_owner(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test that the owner cannot be deleted."""
    owner = MockUser(id="abc", name="Test Owner", is_owner=True).add_to_hass(hass)

    client = await hass_ws_client(hass)
    await client.send_json({"id": 5, "type": "config/auth/delete", "user_id": owner.id})

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "cannot_delete_owner"
    assert await hass.auth.async_get_user(owner.id) is owner


async def test_delete_system_generated(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test that system generated users cannot be deleted."""
    user = MockUser(id="abc", name="System", system_generated=True).add_to_hass(hass)

    client = await hass_ws_client(hass)
    await client.send_json({"id": 5, "type": "config/auth/delete", "user_id": user.id})

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "cannot_modify_system_generated"
    assert await hass.auth.async_get_user(user.id) is user


async def test_delete(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_access_token: str
) -> None:
    """Test delete command works."""
    client = await hass_ws_client(hass, hass_access_token)
    test_user = MockUser(id="efg").add_to_hass(hass)

    cur_users = len(await hass.auth.async_get_users())

    await client.send_json(
        {"id": 5, "type": "config/auth/delete", "user_id": test_user.id}
    )

    result = await client.receive_json()
    assert result["success"], result
    assert len(await hass.auth.async_get_users()) == cur_users - 1


async def test_create(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_access_token: str
) -> None:
    """Test create command works."""
    client = await hass_ws_client(hass, hass_access_token)

    cur_users = len(await hass.auth.async_get_users())

    await client.send_json({"id": 5, "type": "config/auth/create", "name": "Paulus"})

    result = await client.receive_json()
    assert result["success"], result
    assert len(await hass.auth.async_get_users()) == cur_users + 1
    data_user = result["result"]["user"]
    user = await hass.auth.async_get_user(data_user["id"])
    assert user is not None
    assert user.name == data_user["name"]
    assert user.is_active
    assert user.groups == []
    assert not user.is_admin
    assert not user.is_owner
    assert not user.system_generated


async def test_create_user_group(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_access_token: str
) -> None:
    """Test create user with a group."""
    client = await hass_ws_client(hass, hass_access_token)

    cur_users = len(await hass.auth.async_get_users())

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth/create",
            "name": "Paulus",
            "group_ids": ["system-admin"],
        }
    )

    result = await client.receive_json()
    assert result["success"], result
    assert len(await hass.auth.async_get_users()) == cur_users + 1
    data_user = result["result"]["user"]
    user = await hass.auth.async_get_user(data_user["id"])
    assert user is not None
    assert user.name == data_user["name"]
    assert user.is_active
    assert user.groups[0].id == "system-admin"
    assert user.is_admin
    assert not user.is_owner
    assert not user.system_generated


async def test_create_requires_admin(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
) -> None:
    """Test create command requires an admin."""
    client = await hass_ws_client(hass, hass_read_only_access_token)

    await client.send_json({"id": 5, "type": "config/auth/create", "name": "YO"})

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "unauthorized"


async def test_update(hass: HomeAssistant, hass_ws_client: WebSocketGenerator) -> None:
    """Test update command works."""
    client = await hass_ws_client(hass)

    user = await hass.auth.async_create_user("Test user")

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth/update",
            "user_id": user.id,
            "name": "Updated name",
            "group_ids": ["system-read-only"],
        }
    )

    result = await client.receive_json()
    assert result["success"], result
    data_user = result["result"]["user"]

    assert user.name == "Updated name"
    assert data_user["name"] == "Updated name"
    assert len(user.groups) == 1
    assert user.groups[0].id == "system-read-only"
    assert data_user["group_ids"] == ["system-read-only"]


async def test_update_requires_admin(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
) -> None:
    """Test update command requires an admin."""
    client = await hass_ws_client(hass, hass_read_only_access_token)

    user = await hass.auth.async_create_user("Test user")

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth/update",
            "user_id": user.id,
            "name": "Updated name",
        }
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "unauthorized"
    assert user.name == "Test user"


async def test_update_system_generated(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test update command cannot update a system generated."""
    client = await hass_ws_client(hass)

    user = await hass.auth.async_create_system_user("Test user")

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth/update",
            "user_id": user.id,
            "name": "Updated name",
        }
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "cannot_modify_system_generated"
    assert user.name == "Test user"


async def test_update_invalid_group(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test update command with a group that does not exist."""
    client = await hass_ws_client(hass)

    user = await hass.auth.async_create_user("Test user")

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth/update",
            "user_id": user.id,
            "name": "Updated name",
            "group_ids": ["does-not-exist"],
        }
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "invalid_format"
    assert user.name == "Test user"
    assert user.groups == []


async def test_update_not_found(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test update command with an unknown user."""
    client = await hass_ws_client(hass)

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth/update",
            "user_id": "non-existing-user",
            "name": "Updated name",
        }
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "not_found"
    assert result["error"]["message"] == "User not found"


async def test_deactivate(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test deactivation and reactivation of regular user."""
    client = await hass_ws_client(hass)

    user = await hass.auth.async_create_user("Test user")
    assert user.is_active is True

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth/update",
            "user_id": user.id,
            "name": "Updated name",
            "is_active": False,
        }
    )

    result = await client.receive_json()
    assert result["success"], result
    data_user = result["result"]["user"]
    assert data_user["is_active"] is False

    await client.send_json(
        {
            "id": 6,
            "type": "config/auth/update",
            "user_id": user.id,
            "name": "Updated name",
            "is_active": True,
        }
    )

    result = await client.receive_json()
    assert result["success"], result
    data_user = result["result"]["user"]
    assert data_user["is_active"] is True


async def test_deactivate_owner(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test that owner cannot be deactivated."""
    user = MockUser(id="abc", name="Test Owner", is_owner=True).add_to_hass(hass)

    assert user.is_active is True
    assert user.is_owner is True

    client = await hass_ws_client(hass)
    await client.send_json(
        {"id": 5, "type": "config/auth/update", "user_id": user.id, "is_active": False}
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "cannot_deactivate_owner"


async def test_deactivate_system_generated(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test that owner cannot be deactivated."""
    client = await hass_ws_client(hass)

    user = await hass.auth.async_create_system_user("Test user")
    assert user.is_active is True
    assert user.system_generated is True
    assert user.is_owner is False

    await client.send_json(
        {"id": 5, "type": "config/auth/update", "user_id": user.id, "is_active": False}
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "cannot_modify_system_generated"


async def test_impersonate_requires_admin(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
) -> None:
    """Test impersonate command requires an admin."""
    client = await hass_ws_client(hass, hass_read_only_access_token)
    user = MockUser().add_to_hass(hass)

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth/impersonate",
            "user_id": user.id,
        }
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "unauthorized"


@pytest.mark.parametrize(
    ("user_kwargs", "error"),
    [
        ({"is_owner": True}, "cannot_impersonate_owner"),
        ({"system_generated": True}, "cannot_impersonate_system_generated"),
        ({"is_active": False}, "user_inactive"),
    ],
)
async def test_impersonate_invalid_user(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    user_kwargs: dict[str, bool],
    error: str,
) -> None:
    """Test impersonating users that are not allowed."""
    user = MockUser(**user_kwargs).add_to_hass(hass)
    client = await hass_ws_client(hass)

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth/impersonate",
            "user_id": user.id,
        }
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == error
    assert not user.refresh_tokens


async def test_impersonate_self_or_unknown(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_admin_user: MockUser
) -> None:
    """Test impersonating yourself or an unknown user."""
    client = await hass_ws_client(hass)

    for msg_id, user_id, error in (
        (5, hass_admin_user.id, "no_impersonate_self"),
        (6, "abcd", "not_found"),
    ):
        await client.send_json(
            {
                "id": msg_id,
                "type": "config/auth/impersonate",
                "user_id": user_id,
            }
        )
        result = await client.receive_json()
        assert not result["success"], result
        assert result["error"]["code"] == error


async def test_impersonate(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
    hass_admin_credential: auth_models.Credentials,
) -> None:
    """Test impersonating a user."""
    user = MockUser(name="Kid").add_to_hass(hass)
    events = async_capture_events(hass, auth_config.EVENT_USER_IMPERSONATED)
    ended = async_capture_events(hass, auth_config.EVENT_USER_IMPERSONATION_ENDED)
    client = await hass_ws_client(hass)

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth/impersonate",
            "user_id": user.id,
        }
    )

    result = await client.receive_json()
    assert result["success"], result
    data = result["result"]
    assert data["token_type"] == "Bearer"
    assert data["expires_in"] == 1800

    refresh_token = hass.auth.async_validate_access_token(data["access_token"])
    assert refresh_token.user is user
    assert refresh_token.token == data["refresh_token"]
    assert refresh_token.client_id == CLIENT_ID
    assert refresh_token.impersonator_user_id == hass_admin_user.id
    assert refresh_token.credential is hass_admin_credential

    event_data = {
        "user_id": user.id,
        "user_name": "Kid",
        "impersonator_user_id": hass_admin_user.id,
        "impersonator_name": hass_admin_user.name,
    }
    assert len(events) == 1
    assert events[0].data == event_data
    assert events[0].context.user_id == hass_admin_user.id
    assert not ended

    hass.auth.async_remove_refresh_token(refresh_token)
    await hass.async_block_till_done()
    assert len(ended) == 1
    assert ended[0].data == event_data
    assert ended[0].context.user_id == hass_admin_user.id


async def test_impersonate_local_only_user_remotely(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test impersonating a local only user is refused from a remote address."""
    user = MockUser().add_to_hass(hass)
    user.local_only = True
    client = await hass_ws_client(hass)

    with patch("homeassistant.components.http.auth_util.is_local", return_value=False):
        await client.send_json(
            {"id": 5, "type": "config/auth/impersonate", "user_id": user.id}
        )
        result = await client.receive_json()

    assert not result["success"], result
    assert result["error"]["code"] == "not_allowed"
    assert not user.refresh_tokens


async def test_impersonate_as_local_only_admin(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_admin_user: MockUser
) -> None:
    """Test a local only admin cannot impersonate a user with remote access."""
    user = MockUser().add_to_hass(hass)
    client = await hass_ws_client(hass)
    hass_admin_user.local_only = True

    await client.send_json(
        {"id": 5, "type": "config/auth/impersonate", "user_id": user.id}
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "not_allowed"
    assert not user.refresh_tokens


async def test_impersonation_ends_with_admin_session(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_access_token: str
) -> None:
    """Test revoking the session of the administrator ends the impersonation."""
    user = MockUser().add_to_hass(hass)
    ended = async_capture_events(hass, auth_config.EVENT_USER_IMPERSONATION_ENDED)
    client = await hass_ws_client(hass, hass_access_token)

    await client.send_json(
        {"id": 5, "type": "config/auth/impersonate", "user_id": user.id}
    )

    result = await client.receive_json()
    assert result["success"], result
    assert len(user.refresh_tokens) == 1

    hass.auth.async_remove_refresh_token(
        hass.auth.async_validate_access_token(hass_access_token)
    )
    await hass.async_block_till_done()
    assert not user.refresh_tokens
    assert len(ended) == 1


async def test_impersonate_requires_login_session(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_admin_user: MockUser
) -> None:
    """Test impersonating is not possible with a long-lived access token."""
    user = MockUser().add_to_hass(hass)
    refresh_token = await hass.auth.async_create_refresh_token(
        hass_admin_user,
        client_name="Script",
        token_type=auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN,
    )
    client = await hass_ws_client(
        hass, hass.auth.async_create_access_token(refresh_token)
    )

    await client.send_json(
        {"id": 5, "type": "config/auth/impersonate", "user_id": user.id}
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "not_allowed"
    assert not user.refresh_tokens


async def test_impersonate_while_impersonating(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_admin_user: MockUser
) -> None:
    """Test impersonating is not possible from an impersonated session."""
    admin = MockUser(name="Other admin").add_to_hass(hass)
    admin.groups = hass_admin_user.groups
    other = MockUser().add_to_hass(hass)
    refresh_token = await hass.auth.async_create_refresh_token(
        admin, CLIENT_ID, impersonator=hass_admin_user
    )
    client = await hass_ws_client(
        hass, hass.auth.async_create_access_token(refresh_token)
    )

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth/impersonate",
            "user_id": other.id,
        }
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "already_impersonating"
