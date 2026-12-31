"""Test config entries API."""

import asyncio
from collections.abc import Generator
from typing import Any
from unittest.mock import patch

from aiohttp import WSMsgType
import pytest
from pytest_homeassistant.common import CLIENT_ID, MockUser
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.auth.models import Credentials
from homeassistant.auth.providers import homeassistant as prov_ha
from homeassistant.components.config import auth_provider_homeassistant as auth_ha
from homeassistant.core import HomeAssistant


@pytest.fixture(autouse=True)
async def setup_config(
    hass: HomeAssistant, local_auth: prov_ha.HassAuthProvider
) -> None:
    """Fixture that sets up the auth provider ."""
    auth_ha.async_setup(hass)


@pytest.fixture
async def auth_provider(
    local_auth: prov_ha.HassAuthProvider,
) -> prov_ha.HassAuthProvider:
    """Hass auth provider."""
    return local_auth


@pytest.fixture
async def owner_access_token(hass: HomeAssistant, hass_owner_user: MockUser) -> str:
    """Access token for owner user."""
    refresh_token = await hass.auth.async_create_refresh_token(
        hass_owner_user, CLIENT_ID
    )
    return hass.auth.async_create_access_token(refresh_token)


@pytest.fixture
async def hass_admin_credential(
    hass: HomeAssistant, auth_provider: prov_ha.HassAuthProvider
):
    """Overload credentials to admin user."""
    await hass.async_add_executor_job(
        auth_provider.data.add_auth, "test-user", "test-pass"
    )

    return await auth_provider.async_get_or_create_credentials(
        {"username": "test-user"}
    )


async def test_create_auth_system_generated_user(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test we can't add auth to system generated users."""
    system_user = MockUser(system_generated=True).add_to_hass(hass)
    client = await hass_ws_client(hass)

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth_provider/homeassistant/create",
            "user_id": system_user.id,
            "username": "test-user",
            "password": "test-pass",
        }
    )

    result = await client.receive_json()

    assert not result["success"], result
    assert result["error"]["code"] == "system_generated"


async def test_create_auth_user_already_credentials(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    auth_provider: prov_ha.HassAuthProvider,
) -> None:
    """Test we can't create auth for user with pre-existing credentials."""
    client = await hass_ws_client(hass)
    user = MockUser().add_to_hass(hass)

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth_provider/homeassistant/create",
            "user_id": user.id,
            "username": "test-user2",
            "password": "test-pass",
        }
    )
    result = await client.receive_json()
    assert result["success"], result

    await client.send_json(
        {
            "id": 6,
            "type": "config/auth_provider/homeassistant/create",
            "user_id": user.id,
            "username": "test-user3",
            "password": "test-pass",
        }
    )
    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "credentials_exist"
    assert len(user.credentials) == 1

    with pytest.raises(prov_ha.InvalidAuth):
        await auth_provider.async_validate_login("test-user3", "test-pass")


async def test_create_auth_link_fails(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    auth_provider: prov_ha.HassAuthProvider,
) -> None:
    """Test a password that can't be linked doesn't stay behind as a login."""
    client = await hass_ws_client(hass)
    user = MockUser().add_to_hass(hass)

    with patch.object(
        hass.auth, "async_link_user", side_effect=RuntimeError("Link failed")
    ):
        await client.send_json(
            {
                "id": 5,
                "type": "config/auth_provider/homeassistant/create",
                "user_id": user.id,
                "username": "test-user2",
                "password": "test-pass",
            }
        )
        result = await client.receive_json()

    assert not result["success"], result
    assert user.credentials == []
    with pytest.raises(prov_ha.InvalidAuth):
        await auth_provider.async_validate_login("test-user2", "test-pass")


async def test_create_auth_password_unusable_until_linked(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    auth_provider: prov_ha.HassAuthProvider,
) -> None:
    """Test the new password can't sign in before its credentials are linked."""
    client = await hass_ws_client(hass)
    user = MockUser().add_to_hass(hass)
    link_user = hass.auth.async_link_user

    async def link_after_trying_to_sign_in(
        user: MockUser, credentials: Credentials
    ) -> None:
        with pytest.raises(prov_ha.InvalidAuth):
            await auth_provider.async_validate_login("test-user2", "test-pass")
        await link_user(user, credentials)

    with patch.object(hass.auth, "async_link_user", link_after_trying_to_sign_in):
        await client.send_json(
            {
                "id": 5,
                "type": "config/auth_provider/homeassistant/create",
                "user_id": user.id,
                "username": "test-user2",
                "password": "test-pass",
            }
        )
        result = await client.receive_json()

    assert result["success"], result
    await auth_provider.async_validate_login("test-user2", "test-pass")


async def test_create_auth_unlinks_when_the_password_isnt_saved(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    auth_provider: prov_ha.HassAuthProvider,
) -> None:
    """Test a password that can't be saved leaves nothing behind, so a retry works."""
    client = await hass_ws_client(hass)
    user = MockUser().add_to_hass(hass)
    create = {
        "type": "config/auth_provider/homeassistant/create",
        "user_id": user.id,
        "username": "test-user2",
        "password": "test-pass",
    }

    # Every save fails, also the one that would remove the password again.
    with patch.object(
        prov_ha.Data, "async_save", side_effect=PermissionError("Storage denied")
    ):
        await client.send_json({"id": 5, **create})
        result = await client.receive_json()

    assert not result["success"], result
    assert user.credentials == []
    with pytest.raises(prov_ha.InvalidAuth):
        await auth_provider.async_validate_login("test-user2", "test-pass")

    await client.send_json({"id": 6, **create})
    result = await client.receive_json()
    assert result["success"], result
    await auth_provider.async_validate_login("test-user2", "test-pass")


async def test_create_auth_cancelled_while_saving(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    auth_provider: prov_ha.HassAuthProvider,
) -> None:
    """Test a create cancelled while saving the password leaves nothing behind."""
    client = await hass_ws_client(hass)
    user = MockUser().add_to_hass(hass)

    cancelled = asyncio.Event()

    async def cancel_first_save(data: prov_ha.Data) -> None:
        if not cancelled.is_set():
            cancelled.set()
            # Like Home Assistant stopping while the password is saved.
            raise asyncio.CancelledError

    with patch.object(prov_ha.Data, "async_save", cancel_first_save):
        await client.send_json(
            {
                "id": 5,
                "type": "config/auth_provider/homeassistant/create",
                "user_id": user.id,
                "username": "test-user2",
                "password": "test-pass",
            }
        )
        await cancelled.wait()
        await hass.async_block_till_done(wait_background_tasks=True)

    assert user.credentials == []
    with pytest.raises(prov_ha.InvalidAuth):
        await auth_provider.async_validate_login("test-user2", "test-pass")


async def test_create_auth_concurrent(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    auth_provider: prov_ha.HassAuthProvider,
) -> None:
    """Test concurrent creates for the same user attach only one credential."""
    client = await hass_ws_client(hass)
    user = MockUser().add_to_hass(hass)
    stored: list[str] = []
    add_hashed_auth = auth_provider.async_add_hashed_auth

    async def record_add_hashed_auth(username: str, hashed_password: bytes) -> None:
        stored.append(username)
        await add_hashed_auth(username, hashed_password)

    with patch.object(auth_provider, "async_add_hashed_auth", record_add_hashed_auth):
        for msg_id, username in ((5, "test-user2"), (6, "test-user3")):
            await client.send_json(
                {
                    "id": msg_id,
                    "type": "config/auth_provider/homeassistant/create",
                    "user_id": user.id,
                    "username": username,
                    "password": "test-pass",
                }
            )

        results = {
            result["id"]: result
            for result in (await client.receive_json(), await client.receive_json())
        }
    # The first request takes the change lock before the second one arrives.
    assert results[5]["success"], results[5]
    assert not results[6]["success"], results[6]
    assert results[6]["error"]["code"] == "credentials_exist"
    assert [credential.data["username"] for credential in user.credentials] == [
        "test-user2"
    ]
    # The password that lost was never stored, so it couldn't log in meanwhile.
    assert stored == ["test-user2"]
    with pytest.raises(prov_ha.InvalidAuth):
        await auth_provider.async_validate_login("test-user3", "test-pass")


@pytest.fixture
def pause_and_fail_first_write(
    local_auth: prov_ha.HassAuthProvider,
) -> Generator[tuple[asyncio.Event, asyncio.Event]]:
    """Make the first write of the passwords fail once it is told to finish."""
    io = local_auth.data._store._io
    write = io.async_write
    writing = asyncio.Event()
    finish_write = asyncio.Event()

    async def first_write_fails(mode: str, json_data: str | bytes) -> None:
        if not writing.is_set():
            writing.set()
            await finish_write.wait()
            raise OSError("Disk full")
        await write(mode, json_data)

    with patch.object(io, "async_write", first_write_fails):
        yield writing, finish_write


async def test_other_commands_wait_for_create(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    local_auth: prov_ha.HassAuthProvider,
    hass_admin_user: MockUser,
    owner_access_token: str,
    pause_and_fail_first_write: tuple[asyncio.Event, asyncio.Event],
) -> None:
    """Test a failed create only undoes itself, not a command sent meanwhile."""
    writing, finish_write = pause_and_fail_first_write
    client = await hass_ws_client(hass, owner_access_token)
    user = MockUser().add_to_hass(hass)

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth_provider/homeassistant/create",
            "user_id": user.id,
            "username": "new-user",
            "password": "new-pass",
        }
    )
    await writing.wait()
    await client.send_json(
        {
            "id": 6,
            "type": "config/auth_provider/homeassistant/admin_change_password",
            "user_id": user.id,
            "password": "changed-pass",
        }
    )
    await client.send_json(
        {
            "id": 7,
            "type": "config/auth_provider/homeassistant/delete",
            "username": "new-user",
        }
    )
    await client.send_json(
        {
            "id": 8,
            "type": "config/auth_provider/homeassistant/admin_change_username",
            "user_id": hass_admin_user.id,
            "username": "new-user",
        }
    )
    # Commands start in order, so the others have run as far as they can by the
    # time the ping is answered.
    await client.send_json({"id": 9, "type": "ping"})
    assert await client.receive_json() == {"id": 9, "type": "pong"}
    finish_write.set()
    results = {
        result["id"]: result
        for result in [await client.receive_json() for _ in range(4)]
    }
    await hass.async_block_till_done()

    assert not results[5]["success"], results[5]
    # Only looks up the credentials once the create has removed them again.
    assert not results[6]["success"], results[6]
    assert results[6]["error"]["code"] == "credentials_not_found"
    assert not results[7]["success"], results[7]
    assert results[8]["success"], results[8]
    await local_auth.async_validate_login("new-user", "test-pass")
    for password in ("new-pass", "changed-pass"):
        with pytest.raises(prov_ha.InvalidAuth):
            await local_auth.async_validate_login("new-user", password)


async def test_failed_create_keeps_username_added_meanwhile(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    local_auth: prov_ha.HassAuthProvider,
    pause_and_fail_first_write: tuple[asyncio.Event, asyncio.Event],
) -> None:
    """Test a failed create of a removed user keeps a login that took its username."""
    writing, finish_write = pause_and_fail_first_write
    client = await hass_ws_client(hass)
    user = MockUser().add_to_hass(hass)

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth_provider/homeassistant/create",
            "user_id": user.id,
            "username": "new-user",
            "password": "new-pass",
        }
    )
    await writing.wait()
    remove_user = hass.async_create_task(hass.auth.async_remove_user(user))
    # Like onboarding, which adds its username without a command.
    add_auth = hass.async_create_task(
        local_auth.async_add_auth("new-user", "other-pass")
    )
    finish_write.set()
    result = await client.receive_json()
    await remove_user
    await add_auth

    assert not result["success"], result
    await local_auth.async_validate_login("new-user", "other-pass")


async def test_create_auth_owner_not_owner(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_owner_user: MockUser,
    auth_provider: prov_ha.HassAuthProvider,
) -> None:
    """Test an admin that is not the owner can't add credentials to the owner."""
    client = await hass_ws_client(hass)

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth_provider/homeassistant/create",
            "user_id": hass_owner_user.id,
            "username": "test-user2",
            "password": "test-pass",
        }
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "unauthorized"
    assert len(hass_owner_user.credentials) == 0

    with pytest.raises(prov_ha.InvalidAuth):
        await auth_provider.async_validate_login("test-user2", "test-pass")


async def test_create_auth_owner(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_owner_user: MockUser,
    owner_access_token: str,
) -> None:
    """Test the owner can add credentials to itself."""
    client = await hass_ws_client(hass, owner_access_token)

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth_provider/homeassistant/create",
            "user_id": hass_owner_user.id,
            "username": "test-user2",
            "password": "test-pass",
        }
    )

    result = await client.receive_json()
    assert result["success"], result
    assert len(hass_owner_user.credentials) == 1


async def test_create_auth_unknown_user(
    hass_ws_client: WebSocketGenerator, hass: HomeAssistant
) -> None:
    """Test create pointing at unknown user."""
    client = await hass_ws_client(hass)

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth_provider/homeassistant/create",
            "user_id": "test-id",
            "username": "test-user",
            "password": "test-pass",
        }
    )

    result = await client.receive_json()

    assert not result["success"], result
    assert result["error"]["code"] == "not_found"


async def test_create_auth_requires_admin(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
) -> None:
    """Test create requires admin to call API."""
    client = await hass_ws_client(hass, hass_read_only_access_token)

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth_provider/homeassistant/create",
            "user_id": "test-id",
            "username": "test-user",
            "password": "test-pass",
        }
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "unauthorized"


async def test_create_auth(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
) -> None:
    """Test create auth command works."""
    client = await hass_ws_client(hass)
    user = MockUser().add_to_hass(hass)

    assert len(user.credentials) == 0

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth_provider/homeassistant/create",
            "user_id": user.id,
            "username": "test-user2",
            "password": "test-pass",
        }
    )

    result = await client.receive_json()
    assert result["success"], result
    assert len(user.credentials) == 1
    creds = user.credentials[0]
    assert creds.auth_provider_type == "homeassistant"
    assert creds.auth_provider_id is None
    assert creds.data == {"username": "test-user2"}
    assert prov_ha.STORAGE_KEY in hass_storage
    entry = hass_storage[prov_ha.STORAGE_KEY]["data"]["users"][1]
    assert entry["username"] == "test-user2"


async def test_create_auth_duplicate_username(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_storage: dict[str, Any],
) -> None:
    """Test we can't create auth with a duplicate username."""
    client = await hass_ws_client(hass)
    user = MockUser().add_to_hass(hass)

    hass_storage[prov_ha.STORAGE_KEY] = {
        "version": 1,
        "data": {"users": [{"username": "test-user"}]},
    }

    with patch.object(prov_ha.Data, "hash_password") as hash_password:
        await client.send_json(
            {
                "id": 5,
                "type": "config/auth_provider/homeassistant/create",
                "user_id": user.id,
                "username": "test-user",
                "password": "test-pass",
            }
        )
        result = await client.receive_json()

    hash_password.assert_not_called()
    assert user.credentials == []
    assert not result["success"], result
    assert result["error"] == {
        "code": "home_assistant_error",
        "message": "username_already_exists",
        "translation_key": "username_already_exists",
        "translation_placeholders": {"username": "test-user"},
        "translation_domain": "auth",
    }


async def test_delete_removes_just_auth(
    hass_ws_client: WebSocketGenerator,
    hass: HomeAssistant,
    auth_provider: prov_ha.HassAuthProvider,
) -> None:
    """Test deleting an auth without being connected to a user."""
    client = await hass_ws_client(hass)
    await auth_provider.async_add_auth("unlinked-user", "test-pass")

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth_provider/homeassistant/delete",
            "username": "unlinked-user",
        }
    )

    result = await client.receive_json()
    assert result["success"], result
    assert auth_provider.data is not None
    assert [user["username"] for user in auth_provider.data.users] == ["test-user"]


async def test_delete_own_credentials_replies_before_logging_out(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
    auth_provider: prov_ha.HassAuthProvider,
) -> None:
    """Test deleting the password of this session replies before it is closed."""
    client = await hass_ws_client(hass)

    with patch(
        "homeassistant.components.websocket_api.connection.AUTH_CLOSE_DELAY", 0.001
    ):
        await client.send_json(
            {
                "id": 5,
                "type": "config/auth_provider/homeassistant/delete",
                "username": "test-user",
            }
        )

        result = await client.receive_json()
        assert result["success"], result
        assert (await client.receive()).type is WSMsgType.CLOSE

    assert hass_admin_user.credentials == []
    assert hass_admin_user.refresh_tokens == {}
    assert auth_provider.data is not None
    assert auth_provider.data.users == []


async def test_delete_removes_credential(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    auth_provider: prov_ha.HassAuthProvider,
) -> None:
    """Test deleting auth that is connected to a user."""
    client = await hass_ws_client(hass)

    user = MockUser().add_to_hass(hass)
    await hass.async_add_executor_job(
        auth_provider.data.add_auth, "other-user", "other-pass"
    )
    credential = await auth_provider.async_get_or_create_credentials(
        {"username": "other-user"}
    )
    await hass.auth.async_link_user(user, credential)

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth_provider/homeassistant/delete",
            "username": "other-user",
        }
    )

    result = await client.receive_json()
    assert result["success"], result
    assert user.credentials == []
    assert not any(
        entry["username"] == "other-user" for entry in auth_provider.data.users
    )


async def test_delete_owner_credentials(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    auth_provider: prov_ha.HassAuthProvider,
) -> None:
    """Test deleting auth that is connected to the owner is refused."""
    client = await hass_ws_client(hass)

    owner = MockUser(is_owner=True).add_to_hass(hass)
    await hass.async_add_executor_job(
        auth_provider.data.add_auth, "owner-user", "owner-pass"
    )
    credential = await auth_provider.async_get_or_create_credentials(
        {"username": "owner-user"}
    )
    await hass.auth.async_link_user(owner, credential)

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth_provider/homeassistant/delete",
            "username": "owner-user",
        }
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "cannot_delete_owner_credentials"
    assert owner.credentials == [credential]
    assert any(entry["username"] == "owner-user" for entry in auth_provider.data.users)


async def test_delete_requires_admin(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
) -> None:
    """Test delete requires admin."""
    client = await hass_ws_client(hass, hass_read_only_access_token)

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth_provider/homeassistant/delete",
            "username": "test-user",
        }
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "unauthorized"


async def test_delete_unknown_auth(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator
) -> None:
    """Test trying to delete an unknown auth username."""
    client = await hass_ws_client(hass)

    await client.send_json(
        {
            "id": 5,
            "type": "config/auth_provider/homeassistant/delete",
            "username": "test-user2",
        }
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"] == {
        "code": "home_assistant_error",
        "message": "user_not_found",
        "translation_key": "user_not_found",
        "translation_placeholders": None,
        "translation_domain": "auth",
    }


async def test_change_password(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    auth_provider: prov_ha.HassAuthProvider,
) -> None:
    """Test that change password succeeds with valid password."""
    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 6,
            "type": "config/auth_provider/homeassistant/change_password",
            "current_password": "test-pass",
            "new_password": "new-pass",
        }
    )

    result = await client.receive_json()
    assert result["success"], result
    await auth_provider.async_validate_login("test-user", "new-pass")


async def test_change_password_from_an_empty_password(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    auth_provider: prov_ha.HassAuthProvider,
) -> None:
    """Test a user with an empty password can change it to a real one."""
    await auth_provider.async_change_password("test-user", "")
    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 6,
            "type": "config/auth_provider/homeassistant/change_password",
            "current_password": "",
            "new_password": "new-pass",
        }
    )

    result = await client.receive_json()
    assert result["success"], result
    await auth_provider.async_validate_login("test-user", "new-pass")


async def test_change_password_wrong_pw(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
    auth_provider: prov_ha.HassAuthProvider,
) -> None:
    """Test that change password fails with invalid password."""

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 6,
            "type": "config/auth_provider/homeassistant/change_password",
            "current_password": "wrong-pass",
            "new_password": "new-pass",
        }
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "invalid_current_password"
    with pytest.raises(prov_ha.InvalidAuth):
        await auth_provider.async_validate_login("test-user", "new-pass")


async def test_change_password_verified_after_waiting(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    auth_provider: prov_ha.HassAuthProvider,
) -> None:
    """Test the old password can't overwrite a reset that ran first."""
    client = await hass_ws_client(hass)

    async with auth_provider.change_lock:
        await client.send_json(
            {
                "id": 6,
                "type": "config/auth_provider/homeassistant/change_password",
                "current_password": "test-pass",
                "new_password": "new-pass",
            }
        )
        # The command has run as far as it can once the ping is answered and
        # any password check it started is done.
        await client.send_json({"id": 7, "type": "ping"})
        assert await client.receive_json() == {"id": 7, "type": "pong"}
        await hass.async_block_till_done()
        await auth_provider.async_change_password_locked("test-user", "reset-pass")

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "invalid_current_password"
    await auth_provider.async_validate_login("test-user", "reset-pass")


async def test_change_password_no_creds(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, hass_admin_user: MockUser
) -> None:
    """Test that change password fails with no credentials."""
    hass_admin_user.credentials.clear()
    client = await hass_ws_client(hass)

    await client.send_json(
        {
            "id": 6,
            "type": "config/auth_provider/homeassistant/change_password",
            "current_password": "test-pass",
            "new_password": "new-pass",
        }
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "credentials_not_found"


async def test_admin_change_password_not_owner(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    auth_provider: prov_ha.HassAuthProvider,
) -> None:
    """Test that change password fails when not owner."""
    client = await hass_ws_client(hass)

    await client.send_json(
        {
            "id": 6,
            "type": "config/auth_provider/homeassistant/admin_change_password",
            "user_id": "test-user",
            "password": "new-pass",
        }
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "unauthorized"

    # Validate old login still works
    await auth_provider.async_validate_login("test-user", "test-pass")


async def test_admin_change_password_no_user(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, owner_access_token: str
) -> None:
    """Test that change password fails with unknown user."""
    client = await hass_ws_client(hass, owner_access_token)

    await client.send_json(
        {
            "id": 6,
            "type": "config/auth_provider/homeassistant/admin_change_password",
            "user_id": "non-existing",
            "password": "new-pass",
        }
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "user_not_found"


async def test_admin_change_password_no_cred(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    owner_access_token: str,
    hass_admin_user: MockUser,
) -> None:
    """Test that change password fails with unknown credential."""

    hass_admin_user.credentials.clear()
    client = await hass_ws_client(hass, owner_access_token)

    await client.send_json(
        {
            "id": 6,
            "type": "config/auth_provider/homeassistant/admin_change_password",
            "user_id": hass_admin_user.id,
            "password": "new-pass",
        }
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "credentials_not_found"


async def test_admin_change_password(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    owner_access_token: str,
    auth_provider: prov_ha.HassAuthProvider,
    hass_admin_user: MockUser,
) -> None:
    """Test that owners can change any password."""
    client = await hass_ws_client(hass, owner_access_token)

    await client.send_json(
        {
            "id": 6,
            "type": "config/auth_provider/homeassistant/admin_change_password",
            "user_id": hass_admin_user.id,
            "password": "new-pass",
        }
    )

    result = await client.receive_json()
    assert result["success"], result

    await auth_provider.async_validate_login("test-user", "new-pass")


async def test_admin_change_password_renamed_while_waiting(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
    owner_access_token: str,
    auth_provider: prov_ha.HassAuthProvider,
) -> None:
    """Test a waiting change follows the user, not the username it had."""
    client = await hass_ws_client(hass, owner_access_token)

    async with auth_provider.change_lock:
        await client.send_json(
            {
                "id": 6,
                "type": "config/auth_provider/homeassistant/admin_change_password",
                "user_id": hass_admin_user.id,
                "password": "new-pass",
            }
        )
        # The command has run as far as it can once the ping is answered.
        await client.send_json({"id": 7, "type": "ping"})
        assert await client.receive_json() == {"id": 7, "type": "pong"}
        await auth_provider.async_change_username(
            hass_admin_user.credentials[0], "renamed-user"
        )
        await auth_provider.async_add_hashed_auth(
            "test-user", await auth_provider.async_hash_password("other-pass")
        )

    result = await client.receive_json()
    assert result["success"], result
    await auth_provider.async_validate_login("renamed-user", "new-pass")
    await auth_provider.async_validate_login("test-user", "other-pass")


def _assert_username(
    local_auth: prov_ha.HassAuthProvider, username: str, *, should_exist: bool
) -> None:
    if any(user["username"] == username for user in local_auth.data.users):
        if should_exist:
            return  # found

        pytest.fail(f"Found user with username {username} when not expected")

    if should_exist:
        pytest.fail(f"Did not find user with username {username}")


async def _test_admin_change_username(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    local_auth: prov_ha.HassAuthProvider,
    hass_admin_user: MockUser,
    owner_access_token: str,
    new_username: str,
) -> dict[str, Any]:
    """Test admin change username ws endpoint."""
    client = await hass_ws_client(hass, owner_access_token)
    current_username_user = hass_admin_user.credentials[0].data["username"]
    _assert_username(local_auth, current_username_user, should_exist=True)

    await client.send_json_auto_id(
        {
            "type": "config/auth_provider/homeassistant/admin_change_username",
            "user_id": hass_admin_user.id,
            "username": new_username,
        }
    )
    return await client.receive_json()


async def test_admin_change_username_success(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    local_auth: prov_ha.HassAuthProvider,
    hass_admin_user: MockUser,
    owner_access_token: str,
) -> None:
    """Test that change username succeeds."""
    current_username = hass_admin_user.credentials[0].data["username"]
    new_username = "blabla"

    result = await _test_admin_change_username(
        hass,
        hass_ws_client,
        local_auth,
        hass_admin_user,
        owner_access_token,
        new_username,
    )

    assert result["success"], result
    _assert_username(local_auth, current_username, should_exist=False)
    _assert_username(local_auth, new_username, should_exist=True)
    assert hass_admin_user.credentials[0].data["username"] == new_username
    # Validate new login works
    await local_auth.async_validate_login(new_username, "test-pass")
    with pytest.raises(prov_ha.InvalidAuth):
        # Verify old login does not work
        await local_auth.async_validate_login(current_username, "test-pass")


@pytest.mark.parametrize("new_username", [" bla", "bla ", "BlA"])
async def test_admin_change_username_error_not_normalized(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    local_auth: prov_ha.HassAuthProvider,
    hass_admin_user: MockUser,
    owner_access_token: str,
    new_username: str,
) -> None:
    """Test that change username raises error."""
    current_username = hass_admin_user.credentials[0].data["username"]

    result = await _test_admin_change_username(
        hass,
        hass_ws_client,
        local_auth,
        hass_admin_user,
        owner_access_token,
        new_username,
    )
    assert not result["success"], result
    assert result["error"] == {
        "code": "home_assistant_error",
        "message": "username_not_normalized",
        "translation_key": "username_not_normalized",
        "translation_placeholders": {"new_username": new_username},
        "translation_domain": "auth",
    }
    _assert_username(local_auth, current_username, should_exist=True)
    _assert_username(local_auth, new_username, should_exist=False)
    assert hass_admin_user.credentials[0].data["username"] == current_username
    # Validate old login still works
    await local_auth.async_validate_login(current_username, "test-pass")


async def test_admin_change_username_not_owner(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, auth_provider
) -> None:
    """Test that change username fails when not owner."""
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {
            "type": "config/auth_provider/homeassistant/admin_change_username",
            "user_id": "test-user",
            "username": "new-user",
        }
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "unauthorized"

    # Validate old login still works
    await auth_provider.async_validate_login("test-user", "test-pass")


async def test_admin_change_username_no_user(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, owner_access_token
) -> None:
    """Test that change username fails with unknown user."""
    client = await hass_ws_client(hass, owner_access_token)

    await client.send_json_auto_id(
        {
            "type": "config/auth_provider/homeassistant/admin_change_username",
            "user_id": "non-existing",
            "username": "new-username",
        }
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "user_not_found"


async def test_admin_change_username_no_cred(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    owner_access_token,
    hass_admin_user: MockUser,
) -> None:
    """Test that change username fails with unknown credential."""

    hass_admin_user.credentials.clear()
    client = await hass_ws_client(hass, owner_access_token)

    await client.send_json_auto_id(
        {
            "type": "config/auth_provider/homeassistant/admin_change_username",
            "user_id": hass_admin_user.id,
            "username": "new-username",
        }
    )

    result = await client.receive_json()
    assert not result["success"], result
    assert result["error"]["code"] == "credentials_not_found"
