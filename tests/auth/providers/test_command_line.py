"""Tests for the command_line auth provider."""

import asyncio
from contextlib import AbstractContextManager, nullcontext as does_not_raise
import os
from unittest.mock import AsyncMock, Mock, patch
import uuid

import pytest

from homeassistant import data_entry_flow
from homeassistant.auth import AuthManager, auth_store, models as auth_models
from homeassistant.auth.providers import command_line
from homeassistant.const import CONF_TYPE
from homeassistant.core import HomeAssistant


@pytest.fixture
async def store(hass: HomeAssistant) -> auth_store.AuthStore:
    """Mock store."""
    store = auth_store.AuthStore(hass)
    await store.async_load()
    return store


@pytest.fixture
def provider(
    hass: HomeAssistant, store: auth_store.AuthStore
) -> command_line.CommandLineAuthProvider:
    """Mock provider."""
    return command_line.CommandLineAuthProvider(
        hass,
        store,
        {
            CONF_TYPE: "command_line",
            command_line.CONF_COMMAND: os.path.join(
                os.path.dirname(__file__), "test_command_line_cmd.sh"
            ),
            command_line.CONF_ARGS: [],
            command_line.CONF_META: False,
        },
    )


@pytest.fixture
def manager(
    hass: HomeAssistant,
    store: auth_store.AuthStore,
    provider: command_line.CommandLineAuthProvider,
) -> AuthManager:
    """Mock manager."""
    return AuthManager(hass, store, {(provider.type, provider.id): provider}, {})


async def test_create_new_credential(
    manager: AuthManager, provider: command_line.CommandLineAuthProvider
) -> None:
    """Test that we create a new credential."""
    credentials = await provider.async_get_or_create_credentials(
        {"username": "good-user", "password": "good-pass"}
    )
    assert credentials.is_new is True

    user = await manager.async_get_or_create_user(credentials)
    assert user.is_active
    assert len(user.groups) == 1
    assert user.groups[0].id == "system-admin"
    assert not user.local_only


async def test_match_existing_credentials(
    provider: command_line.CommandLineAuthProvider,
) -> None:
    """See if we match existing users."""
    existing = auth_models.Credentials(
        id=uuid.uuid4(),
        auth_provider_type="command_line",
        auth_provider_id=None,
        data={"username": "good-user"},
        is_new=False,
    )
    provider.async_credentials = AsyncMock(return_value=[existing])
    credentials = await provider.async_get_or_create_credentials(
        {"username": "good-user", "password": "irrelevant"}
    )
    assert credentials is existing


async def test_invalid_username(provider: command_line.CommandLineAuthProvider) -> None:
    """Test we raise if incorrect user specified."""
    with pytest.raises(command_line.InvalidAuthError):
        await provider.async_validate_login("bad-user", "good-pass")


async def test_invalid_password(provider: command_line.CommandLineAuthProvider) -> None:
    """Test we raise if incorrect password specified."""
    with pytest.raises(command_line.InvalidAuthError):
        await provider.async_validate_login("good-user", "bad-pass")


async def test_good_auth(provider: command_line.CommandLineAuthProvider) -> None:
    """Test nothing is raised with good credentials."""
    await provider.async_validate_login("good-user", "good-pass")


async def test_good_auth_with_meta(
    manager: AuthManager, provider: command_line.CommandLineAuthProvider
) -> None:
    """Test metadata is added upon successful authentication."""
    provider.config[command_line.CONF_ARGS] = ["--with-meta"]
    provider.config[command_line.CONF_META] = True

    await provider.async_validate_login("good-user", "good-pass")

    credentials = await provider.async_get_or_create_credentials(
        {"username": "good-user", "password": "good-pass"}
    )
    assert credentials.is_new is True

    user = await manager.async_get_or_create_user(credentials)
    assert user.name == "Bob"
    assert user.is_active
    assert len(user.groups) == 1
    assert user.groups[0].id == "system-users"
    assert user.local_only


async def test_sign_ins_share_new_credentials(
    manager: AuthManager, provider: command_line.CommandLineAuthProvider
) -> None:
    """Test sign ins before the first one gets a user share its new credentials."""
    first = await provider.async_get_or_create_credentials({"username": "good-user"})
    second = await provider.async_get_or_create_credentials({"username": "good-user"})
    assert first is second

    user = await manager.async_get_or_create_user(first)
    await manager.async_remove_user(user)

    # The code of the second sign in now holds removed credentials.
    assert not second.is_new
    assert await manager.async_get_user_by_credentials(second) is None
    third = await provider.async_get_or_create_credentials({"username": "good-user"})
    assert third.is_new
    assert third is not first


@pytest.mark.parametrize(
    ("removed_username", "expectation"),
    [
        pytest.param(
            "good-user", pytest.raises(command_line.InvalidAuthError), id="same_login"
        ),
        pytest.param("other-user", does_not_raise(), id="other_login"),
    ],
)
async def test_credentials_removed_while_checked(
    hass: HomeAssistant,
    manager: AuthManager,
    provider: command_line.CommandLineAuthProvider,
    removed_username: str,
    expectation: AbstractContextManager[object],
) -> None:
    """Test a login whose credentials are removed while the command runs is refused."""
    credentials = await provider.async_get_or_create_credentials(
        {"username": removed_username}
    )
    await manager.async_get_or_create_user(credentials)
    running = asyncio.Event()
    removed = asyncio.Event()

    async def communicate() -> tuple[bytes, bytes]:
        running.set()
        await removed.wait()
        return b"", b""

    with patch(
        "homeassistant.auth.providers.command_line.asyncio.create_subprocess_exec",
        return_value=Mock(communicate=communicate, returncode=0),
    ):
        validate = hass.async_create_task(
            provider.async_validate_login("good-user", "good-pass")
        )
        await running.wait()
        await manager.async_remove_credentials(credentials)
        removed.set()
        with expectation:
            await validate


async def test_utf_8_username_password(
    provider: command_line.CommandLineAuthProvider,
) -> None:
    """Test that we create a new credential."""
    credentials = await provider.async_get_or_create_credentials(
        {"username": "ßßß", "password": "äöü"}
    )
    assert credentials.is_new is True


async def test_login_flow_validates(
    provider: command_line.CommandLineAuthProvider,
) -> None:
    """Test login flow."""
    flow = await provider.async_login_flow({})
    result = await flow.async_step_init()
    assert result["type"] is data_entry_flow.FlowResultType.FORM

    result = await flow.async_step_init(
        {"username": "bad-user", "password": "bad-pass"}
    )
    assert result["type"] is data_entry_flow.FlowResultType.FORM
    assert result["errors"]["base"] == "invalid_auth"

    result = await flow.async_step_init(
        {"username": "good-user", "password": "good-pass"}
    )
    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert result["data"].data["username"] == "good-user"


async def test_strip_username(provider: command_line.CommandLineAuthProvider) -> None:
    """Test authentication works with username with whitespace around."""
    flow = await provider.async_login_flow({})
    result = await flow.async_step_init(
        {"username": "\t\ngood-user ", "password": "good-pass"}
    )
    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert result["data"].data["username"] == "good-user"
