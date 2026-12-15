"""Tests for the Home Assistant auth module."""

import asyncio
from datetime import timedelta
from ipaddress import IPv4Address, IPv6Network, ip_address, ip_network
from pathlib import Path
import time
from typing import Any
from unittest.mock import Mock, patch

from freezegun import freeze_time
from freezegun.api import FrozenDateTimeFactory
import jwt
import probatio
import pytest
from pytest_homeassistant.common import (
    CLIENT_ID,
    MockUser,
    async_capture_events,
    async_fire_time_changed,
    ensure_auth_manager_loaded,
    flush_store,
)

from homeassistant import auth, data_entry_flow
from homeassistant.auth import (
    EVENT_USER_UPDATED,
    DuplicateCredentialsError,
    InvalidAuthError,
    TooManyRequestsError,
    auth_store,
    const as auth_const,
    models as auth_models,
)
from homeassistant.auth.const import (
    GROUP_ID_ADMIN,
    LOGIN_FLOW_EVICTION_INTERVAL,
    MFA_SESSION_EXPIRATION,
)
from homeassistant.auth.models import AuthFlowContext, Credentials
from homeassistant.core import CoreState, HassJob, HassJobType, HomeAssistant, callback
from homeassistant.util import dt as dt_util

INVALID_SIGNING_KEY = b"invalid-signing-key-for-testing0"


@pytest.fixture
def mock_hass(hass: HomeAssistant) -> HomeAssistant:
    """Home Assistant mock with minimum amount of data set to make it work with auth."""
    return hass


async def test_auth_manager_from_config_validates_config(mock_hass) -> None:
    """Test get auth providers."""
    with pytest.raises(probatio.Invalid):
        manager = await auth.auth_manager_from_config(
            mock_hass,
            [
                {"name": "Test Name", "type": "insecure_example", "users": []},
                {
                    "name": "Invalid configuration because no users",
                    "type": "insecure_example",
                    "id": "invalid_config",
                },
            ],
            [],
        )

    manager = await auth.auth_manager_from_config(
        mock_hass,
        [
            {"name": "Test Name", "type": "insecure_example", "users": []},
            {
                "name": "Test Name 2",
                "type": "insecure_example",
                "id": "another",
                "users": [],
            },
        ],
        [],
    )

    providers = [
        {"name": provider.name, "id": provider.id, "type": provider.type}
        for provider in manager.auth_providers
    ]

    assert providers == [
        {"name": "Test Name", "type": "insecure_example", "id": None},
        {"name": "Test Name 2", "type": "insecure_example", "id": "another"},
    ]


async def test_auth_manager_from_config_auth_modules(mock_hass) -> None:
    """Test get auth modules."""
    with pytest.raises(probatio.Invalid):
        manager = await auth.auth_manager_from_config(
            mock_hass,
            [
                {"name": "Test Name", "type": "insecure_example", "users": []},
                {
                    "name": "Test Name 2",
                    "type": "insecure_example",
                    "id": "another",
                    "users": [],
                },
            ],
            [
                {"name": "Module 1", "type": "insecure_example", "data": []},
                {
                    "name": "Invalid configuration because no data",
                    "type": "insecure_example",
                    "id": "another",
                },
            ],
        )

    manager = await auth.auth_manager_from_config(
        mock_hass,
        [
            {"name": "Test Name", "type": "insecure_example", "users": []},
            {
                "name": "Test Name 2",
                "type": "insecure_example",
                "id": "another",
                "users": [],
            },
        ],
        [
            {"name": "Module 1", "type": "insecure_example", "data": []},
            {
                "name": "Module 2",
                "type": "insecure_example",
                "id": "another",
                "data": [],
            },
        ],
    )
    providers = [
        {"name": provider.name, "type": provider.type, "id": provider.id}
        for provider in manager.auth_providers
    ]
    assert providers == [
        {"name": "Test Name", "type": "insecure_example", "id": None},
        {"name": "Test Name 2", "type": "insecure_example", "id": "another"},
    ]

    modules = [
        {"name": module.name, "type": module.type, "id": module.id}
        for module in manager.auth_mfa_modules
    ]
    assert modules == [
        {"name": "Module 1", "type": "insecure_example", "id": "insecure_example"},
        {"name": "Module 2", "type": "insecure_example", "id": "another"},
    ]


async def test_create_new_user(hass: HomeAssistant) -> None:
    """Test creating new user."""
    events = []

    @callback
    def user_added(event):
        events.append(event)

    hass.bus.async_listen("user_added", user_added)

    manager = await auth.auth_manager_from_config(
        hass,
        [
            {
                "type": "insecure_example",
                "users": [
                    {
                        "username": "test-user",
                        "password": "test-pass",
                        "name": "Test Name",
                    }
                ],
            }
        ],
        [],
    )

    step = await manager.login_flow.async_init(("insecure_example", None))
    assert step["type"] is data_entry_flow.FlowResultType.FORM

    step = await manager.login_flow.async_configure(
        step["flow_id"], {"username": "test-user", "password": "test-pass"}
    )
    assert step["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    credential = step["result"]
    assert credential is not None

    user = await manager.async_get_or_create_user(credential)
    assert user is not None
    assert user.is_owner is False
    assert user.name == "Test Name"

    await hass.async_block_till_done()
    assert len(events) == 1
    assert events[0].data["user_id"] == user.id


async def _async_sign_in(manager: auth.AuthManager) -> Credentials:
    """Finish a login flow as test-user and return its credentials."""
    step = await manager.login_flow.async_init(("insecure_example", None))
    step = await manager.login_flow.async_configure(
        step["flow_id"], {"username": "test-user", "password": "test-pass"}
    )
    return step["result"]


async def test_new_credentials_signed_in_twice(hass: HomeAssistant) -> None:
    """Test two first sign ins of one account create one user."""
    manager = await auth.auth_manager_from_config(
        hass,
        [
            {
                "type": "insecure_example",
                "users": [{"username": "test-user", "password": "test-pass"}],
            }
        ],
        [],
    )
    first = await _async_sign_in(manager)
    second = await _async_sign_in(manager)
    assert first.is_new
    assert second.is_new

    user = await manager.async_get_or_create_user(first)
    with pytest.raises(DuplicateCredentialsError):
        await manager.async_get_or_create_user(second)

    assert await manager.async_get_users() == [user]


async def test_new_credentials_redeemed_concurrently(hass: HomeAssistant) -> None:
    """Test concurrent first sign ins of one account create one user."""
    manager = await auth.auth_manager_from_config(
        hass,
        [
            {
                "type": "insecure_example",
                "users": [{"username": "test-user", "password": "test-pass"}],
            }
        ],
        [],
    )
    provider = manager.auth_providers[0]
    first = await _async_sign_in(manager)
    second = await _async_sign_in(manager)
    release = asyncio.Event()
    user_meta = provider.async_user_meta_for_credentials

    async def slow_user_meta(credentials: Credentials) -> auth_models.UserMeta:
        await release.wait()
        return await user_meta(credentials)

    with patch.object(provider, "async_user_meta_for_credentials", slow_user_meta):
        tasks = [
            hass.async_create_task(manager.async_get_or_create_user(credentials))
            for credentials in (first, second)
        ]
        await asyncio.sleep(0)
        release.set()
        user, error = await asyncio.gather(*tasks, return_exceptions=True)

    assert isinstance(error, DuplicateCredentialsError)
    assert await manager.async_get_users() == [user]


async def test_login_as_existing_user(mock_hass) -> None:
    """Test login as existing user."""
    manager = await auth.auth_manager_from_config(
        mock_hass,
        [
            {
                "type": "insecure_example",
                "users": [
                    {
                        "username": "test-user",
                        "password": "test-pass",
                        "name": "Test Name",
                    }
                ],
            }
        ],
        [],
    )
    mock_hass.auth = manager
    ensure_auth_manager_loaded(manager)

    # Add a fake user that we're not going to log in with
    user = MockUser(
        id="mock-user2", is_owner=False, is_active=False, name="Not user"
    ).add_to_auth_manager(manager)
    user.credentials.append(
        auth_models.Credentials(
            id="mock-id2",
            auth_provider_type="insecure_example",
            auth_provider_id=None,
            data={"username": "other-user"},
            is_new=False,
        )
    )

    # Add fake user with credentials for example auth provider.
    user = MockUser(
        id="mock-user", is_owner=False, is_active=False, name="Paulus"
    ).add_to_auth_manager(manager)
    user.credentials.append(
        auth_models.Credentials(
            id="mock-id",
            auth_provider_type="insecure_example",
            auth_provider_id=None,
            data={"username": "test-user"},
            is_new=False,
        )
    )

    step = await manager.login_flow.async_init(("insecure_example", None))
    assert step["type"] is data_entry_flow.FlowResultType.FORM

    step = await manager.login_flow.async_configure(
        step["flow_id"], {"username": "test-user", "password": "test-pass"}
    )
    assert step["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY

    credential = step["result"]
    user = await manager.async_get_user_by_credentials(credential)
    assert user is not None
    assert user.id == "mock-user"
    assert user.is_owner is False
    assert user.is_active is False
    assert user.name == "Paulus"


async def test_linking_user_to_two_auth_providers(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test linking user to two auth providers."""
    manager = await auth.auth_manager_from_config(
        hass,
        [
            {
                "type": "insecure_example",
                "users": [{"username": "test-user", "password": "test-pass"}],
            },
            {
                "type": "insecure_example",
                "id": "another-provider",
                "users": [{"username": "another-user", "password": "another-password"}],
            },
        ],
        [],
    )

    step = await manager.login_flow.async_init(("insecure_example", None))
    step = await manager.login_flow.async_configure(
        step["flow_id"], {"username": "test-user", "password": "test-pass"}
    )
    credential = step["result"]
    user = await manager.async_get_or_create_user(credential)
    assert user is not None

    step = await manager.login_flow.async_init(("insecure_example", "another-provider"))
    step = await manager.login_flow.async_configure(
        step["flow_id"], {"username": "another-user", "password": "another-password"}
    )
    new_credential = step["result"]
    await manager.async_link_user(user, new_credential)
    assert len(user.credentials) == 2

    # Linking it again to same user is a no-op
    await manager.async_link_user(user, new_credential)
    assert len(user.credentials) == 2

    # Linking a credential to a user while the credential is
    # already linked to another user should raise
    user_2 = await manager.async_create_user("User 2")
    with pytest.raises(ValueError):
        await manager.async_link_user(user_2, new_credential)
    assert len(user_2.credentials) == 0


async def test_removing_credentials_ends_their_sessions(
    mock_hass: HomeAssistant,
) -> None:
    """Test removing credentials revokes only the sessions that signed in with them."""
    manager = await auth.auth_manager_from_config(
        mock_hass,
        [
            {"type": "insecure_example", "users": []},
            {"type": "insecure_example", "id": "another-provider", "users": []},
        ],
        [],
    )
    provider = manager.get_auth_provider("insecure_example", None)
    other_provider = manager.get_auth_provider("insecure_example", "another-provider")
    assert provider is not None
    assert other_provider is not None
    user = await manager.async_create_user("Alice")
    removed = provider.async_create_credentials({"username": "alice"})
    kept = other_provider.async_create_credentials({"username": "alice"})
    await manager.async_link_user(user, removed)
    await manager.async_link_user(user, kept)
    removed_session = await manager.async_create_refresh_token(
        user, CLIENT_ID, credential=removed
    )
    kept_session = await manager.async_create_refresh_token(
        user, "https://other.example.com/", credential=kept
    )
    unrelated = await manager.async_create_refresh_token(
        user, "https://unrelated.example.com/"
    )
    revoked: list[str] = []
    manager.async_register_revoke_token_callback(
        removed_session.id, lambda: revoked.append(removed_session.id)
    )

    await manager.async_remove_credentials(removed)

    assert user.credentials == [kept]
    assert manager.async_get_refresh_token(removed_session.id) is None
    assert revoked == [removed_session.id]
    assert manager.async_get_refresh_token(kept_session.id) is kept_session
    assert manager.async_get_refresh_token(unrelated.id) is unrelated


async def test_saving_loading(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test storing and saving data.

    Creates one of each type that we store to test we restore correctly.
    """
    manager = await auth.auth_manager_from_config(
        hass,
        [
            {
                "type": "insecure_example",
                "users": [{"username": "test-user", "password": "test-pass"}],
            }
        ],
        [],
    )

    step = await manager.login_flow.async_init(("insecure_example", None))
    step = await manager.login_flow.async_configure(
        step["flow_id"], {"username": "test-user", "password": "test-pass"}
    )
    credential = step["result"]
    user = await manager.async_get_or_create_user(credential)

    await manager.async_activate_user(user)
    # the first refresh token will be used to create access token
    refresh_token = await manager.async_create_refresh_token(
        user, CLIENT_ID, credential=credential
    )
    manager.async_create_access_token(refresh_token, "192.168.0.1")
    # the second refresh token will not be used
    await manager.async_create_refresh_token(
        user, "dummy-client", credential=credential
    )

    await flush_store(manager._store._store)

    store2 = auth_store.AuthStore(hass)
    await store2.async_load()
    users = await store2.async_get_users()
    assert len(users) == 1
    assert users[0].permissions == user.permissions
    assert users[0] == user
    assert len(users[0].refresh_tokens) == 2
    for r_token in users[0].refresh_tokens.values():
        if r_token.client_id == CLIENT_ID:
            # verify the first refresh token
            assert r_token.last_used_at is not None
            assert r_token.last_used_ip == "192.168.0.1"
        elif r_token.client_id == "dummy-client":
            # verify the second refresh token
            assert r_token.last_used_at is None
            assert r_token.last_used_ip is None
        else:
            pytest.fail(f"Unknown client_id: {r_token.client_id}")


async def test_cannot_retrieve_expired_access_token(hass: HomeAssistant) -> None:
    """Test that we cannot retrieve expired access tokens."""
    manager = await auth.auth_manager_from_config(hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    refresh_token = await manager.async_create_refresh_token(user, CLIENT_ID)
    assert refresh_token.user.id is user.id
    assert refresh_token.client_id == CLIENT_ID

    access_token = manager.async_create_access_token(refresh_token)
    assert manager.async_validate_access_token(access_token) is refresh_token

    # We patch time directly here because we want the access token to be created with
    # an expired time, but we do not want to freeze time so that jwt will compare it
    # to the patched time. If we freeze time for the test it will be frozen for jwt
    # as well and the token will not be expired.
    with patch(
        "homeassistant.auth.time.time",
        return_value=time.time()
        - auth_const.ACCESS_TOKEN_EXPIRATION.total_seconds()
        - 11,
    ):
        access_token = manager.async_create_access_token(refresh_token)

    assert manager.async_validate_access_token(access_token) is None


async def test_generating_system_user(hass: HomeAssistant) -> None:
    """Test that we can add a system user."""
    events = []

    @callback
    def user_added(event):
        events.append(event)

    hass.bus.async_listen("user_added", user_added)

    manager = await auth.auth_manager_from_config(hass, [], [])
    user = await manager.async_create_system_user("Hass.io")
    token = await manager.async_create_refresh_token(user)
    assert user.system_generated
    assert user.groups == []
    assert not user.local_only
    assert token is not None
    assert token.client_id is None
    assert token.token_type == auth.models.TOKEN_TYPE_SYSTEM
    assert token.expire_at is None

    await hass.async_block_till_done()
    assert len(events) == 1
    assert events[0].data["user_id"] == user.id

    # Passing arguments
    user = await manager.async_create_system_user(
        "Hass.io", group_ids=[GROUP_ID_ADMIN], local_only=True
    )
    token = await manager.async_create_refresh_token(user)
    assert user.system_generated
    assert user.is_admin
    assert user.local_only
    assert token is not None
    assert token.client_id is None
    assert token.token_type == auth.models.TOKEN_TYPE_SYSTEM
    assert token.expire_at is None

    await hass.async_block_till_done()
    assert len(events) == 2
    assert events[1].data["user_id"] == user.id


async def test_refresh_token_requires_client_for_user(hass: HomeAssistant) -> None:
    """Test create refresh token for a user with client_id."""
    manager = await auth.auth_manager_from_config(hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    assert user.system_generated is False

    with pytest.raises(ValueError):
        await manager.async_create_refresh_token(user)

    token = await manager.async_create_refresh_token(user, CLIENT_ID)
    assert token is not None
    assert token.client_id == CLIENT_ID
    assert token.token_type == auth_models.TOKEN_TYPE_NORMAL
    # default access token expiration
    assert token.access_token_expiration == auth_const.ACCESS_TOKEN_EXPIRATION


async def test_refresh_token_not_requires_client_for_system_user(
    hass: HomeAssistant,
) -> None:
    """Test create refresh token for a system user w/o client_id."""
    manager = await auth.auth_manager_from_config(hass, [], [])
    user = await manager.async_create_system_user("Hass.io")
    assert user.system_generated is True

    with pytest.raises(ValueError):
        await manager.async_create_refresh_token(user, CLIENT_ID)

    token = await manager.async_create_refresh_token(user)
    assert token is not None
    assert token.client_id is None
    assert token.token_type == auth_models.TOKEN_TYPE_SYSTEM


async def test_refresh_token_with_specific_access_token_expiration(
    hass: HomeAssistant,
) -> None:
    """Test create a refresh token with specific access token expiration."""
    manager = await auth.auth_manager_from_config(hass, [], [])
    user = MockUser().add_to_auth_manager(manager)

    token = await manager.async_create_refresh_token(
        user, CLIENT_ID, access_token_expiration=timedelta(days=100)
    )
    assert token is not None
    assert token.client_id == CLIENT_ID
    assert token.access_token_expiration == timedelta(days=100)
    assert token.token_type == auth.models.TOKEN_TYPE_NORMAL
    assert token.expire_at is not None


async def test_refresh_token_type(hass: HomeAssistant) -> None:
    """Test create a refresh token with token type."""
    manager = await auth.auth_manager_from_config(hass, [], [])
    user = MockUser().add_to_auth_manager(manager)

    with pytest.raises(ValueError):
        await manager.async_create_refresh_token(
            user, CLIENT_ID, token_type=auth_models.TOKEN_TYPE_SYSTEM
        )

    token = await manager.async_create_refresh_token(
        user, CLIENT_ID, token_type=auth_models.TOKEN_TYPE_NORMAL
    )
    assert token is not None
    assert token.client_id == CLIENT_ID
    assert token.token_type == auth_models.TOKEN_TYPE_NORMAL


async def test_refresh_token_type_long_lived_access_token(hass: HomeAssistant) -> None:
    """Test create a refresh token has long-lived access token type."""
    manager = await auth.auth_manager_from_config(hass, [], [])
    user = MockUser().add_to_auth_manager(manager)

    with pytest.raises(ValueError):
        await manager.async_create_refresh_token(
            user, token_type=auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN
        )

    token = await manager.async_create_refresh_token(
        user,
        client_name="GPS LOGGER",
        client_icon="mdi:home",
        token_type=auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN,
    )
    assert token is not None
    assert token.client_id is None
    assert token.client_name == "GPS LOGGER"
    assert token.client_icon == "mdi:home"
    assert token.token_type == auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN
    assert token.expire_at is None


async def test_refresh_token_provider_validation(mock_hass) -> None:
    """Test that creating access token from refresh token checks with provider."""
    manager = await auth.auth_manager_from_config(
        mock_hass,
        [
            {
                "type": "insecure_example",
                "users": [{"username": "test-user", "password": "test-pass"}],
            }
        ],
        [],
    )

    credential = auth_models.Credentials(
        id="mock-credential-id",
        auth_provider_type="insecure_example",
        auth_provider_id=None,
        data={"username": "test-user"},
        is_new=False,
    )

    user = MockUser().add_to_auth_manager(manager)
    user.credentials.append(credential)
    refresh_token = await manager.async_create_refresh_token(
        user, CLIENT_ID, credential=credential
    )
    ip = "127.0.0.1"

    assert manager.async_create_access_token(refresh_token, ip) is not None

    with (
        patch(
            "homeassistant.auth.providers.insecure_example.ExampleAuthProvider.async_validate_refresh_token",
            side_effect=InvalidAuthError("Invalid access"),
        ) as call,
        pytest.raises(InvalidAuthError),
    ):
        manager.async_create_access_token(refresh_token, ip)

    call.assert_called_with(refresh_token, ip)


async def test_cannot_deactive_owner(mock_hass) -> None:
    """Test that we cannot deactivate the owner."""
    manager = await auth.auth_manager_from_config(mock_hass, [], [])
    owner = MockUser(is_owner=True).add_to_auth_manager(manager)

    with pytest.raises(ValueError):
        await manager.async_deactivate_user(owner)


async def test_cannot_remove_owner(mock_hass: HomeAssistant) -> None:
    """Test that we cannot remove the owner."""
    manager = await auth.auth_manager_from_config(mock_hass, [], [])
    owner = MockUser(is_owner=True).add_to_auth_manager(manager)

    with pytest.raises(ValueError):
        await manager.async_remove_user(owner)

    assert await manager.async_get_user(owner.id) is owner


async def test_deactivate_user_removes_refresh_tokens(hass: HomeAssistant) -> None:
    """Test that deactivating a user removes their refresh tokens."""
    manager = await auth.auth_manager_from_config(hass, [], [])
    user = MockUser().add_to_auth_manager(manager)

    refresh_token1 = await manager.async_create_refresh_token(user, CLIENT_ID)
    refresh_token2 = await manager.async_create_refresh_token(user, "other-client")
    assert len(user.refresh_tokens) == 2
    assert manager.async_get_refresh_token(refresh_token1.id) == refresh_token1
    assert manager.async_get_refresh_token(refresh_token2.id) == refresh_token2

    await manager.async_deactivate_user(user)

    # Verify user is deactivated and all refresh tokens are removed
    assert user.is_active is False
    assert len(user.refresh_tokens) == 0
    assert manager.async_get_refresh_token(refresh_token1.id) is None
    assert manager.async_get_refresh_token(refresh_token2.id) is None


async def test_remove_refresh_token(hass: HomeAssistant) -> None:
    """Test that we can remove a refresh token."""
    manager = await auth.auth_manager_from_config(hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    refresh_token = await manager.async_create_refresh_token(user, CLIENT_ID)
    access_token = manager.async_create_access_token(refresh_token)

    manager.async_remove_refresh_token(refresh_token)

    assert manager.async_get_refresh_token(refresh_token.id) is None
    assert manager.async_validate_access_token(access_token) is None


async def test_remove_expired_refresh_token(hass: HomeAssistant) -> None:
    """Test that expired refresh tokens are deleted."""
    manager = await auth.auth_manager_from_config(hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    now = dt_util.utcnow()
    with freeze_time(now):
        refresh_token1 = await manager.async_create_refresh_token(user, CLIENT_ID)
        assert (
            refresh_token1.expire_at
            == now.timestamp() + timedelta(days=90).total_seconds()
        )

    with freeze_time(now + timedelta(days=30)):
        async_fire_time_changed(hass, now + timedelta(days=30))
        refresh_token2 = await manager.async_create_refresh_token(user, CLIENT_ID)
        assert (
            refresh_token2.expire_at
            == now.timestamp() + timedelta(days=120).total_seconds()
        )

    with freeze_time(now + timedelta(days=89, hours=23)):
        async_fire_time_changed(hass, now + timedelta(days=89, hours=23))
        await hass.async_block_till_done()
        assert manager.async_get_refresh_token(refresh_token1.id)
        assert manager.async_get_refresh_token(refresh_token2.id)

    with freeze_time(now + timedelta(days=90, seconds=5)):
        async_fire_time_changed(hass, now + timedelta(days=90, seconds=5))
        await hass.async_block_till_done()
        assert manager.async_get_refresh_token(refresh_token1.id) is None
        assert manager.async_get_refresh_token(refresh_token2.id)

    with freeze_time(now + timedelta(days=120, seconds=5)):
        async_fire_time_changed(hass, now + timedelta(days=120, seconds=5))
        await hass.async_block_till_done()
        assert manager.async_get_refresh_token(refresh_token1.id) is None
        assert manager.async_get_refresh_token(refresh_token2.id) is None


async def test_update_expire_at_refresh_token(hass: HomeAssistant) -> None:
    """Test that expire at is updated when refresh token is used."""
    manager = await auth.auth_manager_from_config(hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    now = dt_util.utcnow()
    with freeze_time(now):
        refresh_token = await manager.async_create_refresh_token(user, CLIENT_ID)
        assert (
            refresh_token.expire_at
            == now.timestamp() + timedelta(days=90).total_seconds()
        )

    with freeze_time(now + timedelta(days=30)):
        async_fire_time_changed(hass, now + timedelta(days=30))
        await hass.async_block_till_done()
        assert manager.async_create_access_token(refresh_token)
        await hass.async_block_till_done()
        assert (
            refresh_token.expire_at
            == now.timestamp()
            + timedelta(days=30).total_seconds()
            + timedelta(days=90).total_seconds()
        )


async def test_register_revoke_token_callback(mock_hass) -> None:
    """Test that a registered revoke token callback is called."""
    manager = await auth.auth_manager_from_config(mock_hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    refresh_token = await manager.async_create_refresh_token(user, CLIENT_ID)

    called = False

    def cb():
        nonlocal called
        called = True

    manager.async_register_revoke_token_callback(refresh_token.id, cb)
    manager.async_remove_refresh_token(refresh_token)
    assert called


async def test_unregister_revoke_token_callback(mock_hass) -> None:
    """Test that a revoke token callback can be unregistered."""
    manager = await auth.auth_manager_from_config(mock_hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    refresh_token = await manager.async_create_refresh_token(user, CLIENT_ID)

    called = False

    def cb():
        nonlocal called
        called = True

    unregister = manager.async_register_revoke_token_callback(refresh_token.id, cb)
    unregister()

    manager.async_remove_refresh_token(refresh_token)
    assert not called


async def test_create_access_token(mock_hass) -> None:
    """Test normal refresh_token's jwt_key keep same after used."""
    manager = await auth.auth_manager_from_config(mock_hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    refresh_token = await manager.async_create_refresh_token(user, CLIENT_ID)
    assert refresh_token.token_type == auth_models.TOKEN_TYPE_NORMAL
    jwt_key = refresh_token.jwt_key
    access_token = manager.async_create_access_token(refresh_token)
    assert access_token is not None
    assert refresh_token.jwt_key == jwt_key
    jwt_payload = jwt.decode(access_token, jwt_key, algorithms=["HS256"])
    assert jwt_payload["iss"] == refresh_token.id
    assert (
        jwt_payload["exp"] - jwt_payload["iat"] == timedelta(minutes=30).total_seconds()
    )


async def test_create_long_lived_access_token(mock_hass) -> None:
    """Test refresh_token's jwt_key changed for long-lived access token."""
    manager = await auth.auth_manager_from_config(mock_hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    refresh_token = await manager.async_create_refresh_token(
        user,
        client_name="GPS Logger",
        token_type=auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN,
        access_token_expiration=timedelta(days=300),
    )
    assert refresh_token.token_type == auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN
    access_token = manager.async_create_access_token(refresh_token)
    jwt_payload = jwt.decode(access_token, refresh_token.jwt_key, algorithms=["HS256"])
    assert jwt_payload["iss"] == refresh_token.id
    assert (
        jwt_payload["exp"] - jwt_payload["iat"] == timedelta(days=300).total_seconds()
    )


async def test_log_access_token_usage_long_lived_access_token(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test long-lived access token usage is saved once after a delay."""
    manager = await auth.auth_manager_from_config(hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    token_1 = await manager.async_create_refresh_token(
        user,
        client_name="Script 1",
        token_type=auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN,
    )
    token_2 = await manager.async_create_refresh_token(
        user,
        client_name="Script 2",
        token_type=auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN,
    )
    store = manager._store._store
    await flush_store(store)

    with patch.object(
        store, "async_delay_save", wraps=store.async_delay_save
    ) as mock_delay_save:
        freezer.tick(timedelta(seconds=1))
        manager.async_log_access_token_usage(token_1, "192.168.0.1")
        manager.async_log_access_token_usage(token_2, "192.168.0.2")
        freezer.tick(timedelta(seconds=1))
        manager.async_log_access_token_usage(token_1, "192.168.0.3")
        assert token_1.last_used_at == dt_util.utcnow()
        assert token_1.last_used_ip == "192.168.0.3"
        assert mock_delay_save.call_count == 0

        freezer.tick(auth_store.LONG_LIVED_ACCESS_TOKEN_USAGE_SAVE_DELAY)
        async_fire_time_changed(hass)
        assert mock_delay_save.call_count == 1

    await flush_store(store)
    store2 = auth_store.AuthStore(hass)
    await store2.async_load()
    stored_token_1 = store2.async_get_refresh_token(token_1.id)
    assert stored_token_1.last_used_at == token_1.last_used_at
    assert stored_token_1.last_used_ip == "192.168.0.3"
    assert token_1.expire_at is None
    assert store2.async_get_refresh_token(token_2.id).last_used_ip == "192.168.0.2"


async def test_log_access_token_usage_saved_by_other_save(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test a save landing before the delay also saves the token usage."""
    manager = await auth.auth_manager_from_config(hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    refresh_token = await manager.async_create_refresh_token(
        user,
        client_name="Script",
        token_type=auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN,
    )
    store = manager._store._store
    await flush_store(store)

    manager.async_log_access_token_usage(refresh_token, "192.168.0.1")
    await manager.async_update_user(user, name="Updated")
    await flush_store(store)

    with patch.object(store, "async_delay_save") as mock_delay_save:
        freezer.tick(auth_store.LONG_LIVED_ACCESS_TOKEN_USAGE_SAVE_DELAY)
        async_fire_time_changed(hass)
        mock_delay_save.assert_not_called()

    store2 = auth_store.AuthStore(hass)
    await store2.async_load()
    assert store2.async_get_refresh_token(refresh_token.id).last_used_ip == (
        "192.168.0.1"
    )


async def test_log_access_token_usage_saved_on_stop(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test pending token usage is saved when Home Assistant stops."""
    manager = await auth.auth_manager_from_config(hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    refresh_token = await manager.async_create_refresh_token(
        user,
        client_name="Script",
        token_type=auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN,
    )
    await flush_store(manager._store._store)

    manager.async_log_access_token_usage(refresh_token, "192.168.0.1")
    await hass.async_stop(force=True)

    stored_tokens = {
        token["id"]: token for token in hass_storage["auth"]["data"]["refresh_tokens"]
    }
    assert stored_tokens[refresh_token.id]["last_used_ip"] == "192.168.0.1"


async def test_log_access_token_usage_in_shutdown_job_saved_on_stop(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test token usage logged by a later shutdown job is saved on stop."""
    manager = await auth.auth_manager_from_config(hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    refresh_token = await manager.async_create_refresh_token(
        user,
        client_name="Script",
        token_type=auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN,
    )
    await flush_store(manager._store._store)

    # Requests are still authenticated while shutdown jobs run
    remove_job = hass.async_add_shutdown_job(
        HassJob(
            lambda: manager.async_log_access_token_usage(refresh_token, "192.168.0.1"),
            job_type=HassJobType.Callback,
        )
    )
    await hass.async_stop(force=True)
    # The hass fixture stops Home Assistant again on teardown
    remove_job()

    stored_tokens = {
        token["id"]: token for token in hass_storage["auth"]["data"]["refresh_tokens"]
    }
    assert stored_tokens[refresh_token.id]["last_used_ip"] == "192.168.0.1"


async def test_log_access_token_usage_while_stopping(hass: HomeAssistant) -> None:
    """Test token usage logged while stopping is saved without a delay."""
    manager = await auth.auth_manager_from_config(hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    refresh_token = await manager.async_create_refresh_token(
        user,
        client_name="Script",
        token_type=auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN,
    )
    store = manager._store._store
    await flush_store(store)

    hass.set_state(CoreState.stopping)
    with patch.object(store, "async_delay_save") as mock_delay_save:
        manager.async_log_access_token_usage(refresh_token, "192.168.0.1")
    mock_delay_save.assert_called_once()
    assert manager._store._usage_save_timer is None


async def test_log_access_token_usage_ignores_normal_token(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test usage of a normal refresh token is only logged on token refresh."""
    manager = await auth.auth_manager_from_config(hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    refresh_token = await manager.async_create_refresh_token(user, CLIENT_ID)
    manager.async_create_access_token(refresh_token)
    last_used_at = refresh_token.last_used_at

    freezer.tick(timedelta(hours=1))
    manager.async_log_access_token_usage(refresh_token, "192.168.0.1")
    assert refresh_token.last_used_at == last_used_at
    assert refresh_token.last_used_ip is None


async def test_one_long_lived_access_token_per_refresh_token(mock_hass) -> None:
    """Test one refresh_token can only have one long-lived access token."""
    manager = await auth.auth_manager_from_config(mock_hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    refresh_token = await manager.async_create_refresh_token(
        user,
        client_name="GPS Logger",
        token_type=auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN,
        access_token_expiration=timedelta(days=3000),
    )
    assert refresh_token.token_type == auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN
    access_token = manager.async_create_access_token(refresh_token)
    jwt_key = refresh_token.jwt_key

    rt = manager.async_validate_access_token(access_token)
    assert rt.id == refresh_token.id

    with pytest.raises(ValueError):
        await manager.async_create_refresh_token(
            user,
            client_name="GPS Logger",
            token_type=auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN,
            access_token_expiration=timedelta(days=3000),
        )

    manager.async_remove_refresh_token(refresh_token)
    assert refresh_token.id not in user.refresh_tokens
    rt = manager.async_validate_access_token(access_token)
    assert rt is None, "Previous issued access token has been invoked"

    refresh_token_2 = await manager.async_create_refresh_token(
        user,
        client_name="GPS Logger",
        token_type=auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN,
        access_token_expiration=timedelta(days=3000),
    )
    assert refresh_token_2.id != refresh_token.id
    assert refresh_token_2.token_type == auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN
    access_token_2 = manager.async_create_access_token(refresh_token_2)
    jwt_key_2 = refresh_token_2.jwt_key

    assert access_token != access_token_2
    assert jwt_key != jwt_key_2

    rt = manager.async_validate_access_token(access_token_2)
    jwt_payload = jwt.decode(access_token_2, rt.jwt_key, algorithms=["HS256"])
    assert jwt_payload["iss"] == refresh_token_2.id
    assert (
        jwt_payload["exp"] - jwt_payload["iat"] == timedelta(days=3000).total_seconds()
    )


async def test_login_with_auth_module(mock_hass) -> None:
    """Test login as existing user with auth module."""
    manager = await auth.auth_manager_from_config(
        mock_hass,
        [
            {
                "type": "insecure_example",
                "users": [
                    {
                        "username": "test-user",
                        "password": "test-pass",
                        "name": "Test Name",
                    }
                ],
            }
        ],
        [
            {
                "type": "insecure_example",
                "data": [{"user_id": "mock-user", "pin": "test-pin"}],
            }
        ],
    )
    mock_hass.auth = manager
    ensure_auth_manager_loaded(manager)

    # Add fake user with credentials for example auth provider.
    user = MockUser(
        id="mock-user", is_owner=False, is_active=False, name="Paulus"
    ).add_to_auth_manager(manager)
    user.credentials.append(
        auth_models.Credentials(
            id="mock-id",
            auth_provider_type="insecure_example",
            auth_provider_id=None,
            data={"username": "test-user"},
            is_new=False,
        )
    )

    step = await manager.login_flow.async_init(("insecure_example", None))
    assert step["type"] is data_entry_flow.FlowResultType.FORM

    step = await manager.login_flow.async_configure(
        step["flow_id"], {"username": "test-user", "password": "test-pass"}
    )

    # After auth_provider validated, request auth module input form
    assert step["type"] is data_entry_flow.FlowResultType.FORM
    assert step["step_id"] == "mfa"

    step = await manager.login_flow.async_configure(
        step["flow_id"], {"pin": "invalid-pin"}
    )

    # Invalid code error
    assert step["type"] is data_entry_flow.FlowResultType.FORM
    assert step["step_id"] == "mfa"
    assert step["errors"] == {"base": "invalid_code"}

    step = await manager.login_flow.async_configure(
        step["flow_id"], {"pin": "test-pin"}
    )

    # Finally passed, get credential
    assert step["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert step["result"]
    assert step["result"].id == "mock-id"


async def test_login_command_line_with_auth_module(mock_hass: HomeAssistant) -> None:
    """Test the command line provider asks for an enabled auth module."""
    manager = await auth.auth_manager_from_config(
        mock_hass,
        [
            {
                "type": "command_line",
                "command": str(
                    Path(__file__).parent / "providers/test_command_line_cmd.sh"
                ),
            }
        ],
        [
            {
                "type": "insecure_example",
                "data": [{"user_id": "mock-user", "pin": "test-pin"}],
            }
        ],
    )
    mock_hass.auth = manager
    ensure_auth_manager_loaded(manager)

    user = MockUser(id="mock-user").add_to_auth_manager(manager)
    user.credentials.append(
        auth_models.Credentials(
            id="mock-id",
            auth_provider_type="command_line",
            auth_provider_id=None,
            data={"username": "good-user"},
            is_new=False,
        )
    )

    step = await manager.login_flow.async_init(("command_line", None))
    step = await manager.login_flow.async_configure(
        step["flow_id"], {"username": "good-user", "password": "good-pass"}
    )
    assert step["type"] is data_entry_flow.FlowResultType.FORM
    assert step["step_id"] == "mfa"

    step = await manager.login_flow.async_configure(
        step["flow_id"], {"pin": "test-pin"}
    )
    assert step["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert step["result"].id == "mock-id"


async def test_login_trusted_networks_skips_auth_module(
    mock_hass: HomeAssistant,
) -> None:
    """Test a provider without an MFA login flow does not ask for auth modules."""
    manager = await auth.auth_manager_from_config(
        mock_hass,
        [{"type": "trusted_networks", "trusted_networks": ["192.168.0.1"]}],
        [
            {
                "type": "insecure_example",
                "data": [{"user_id": "mock-user", "pin": "test-pin"}],
            }
        ],
    )
    mock_hass.auth = manager
    ensure_auth_manager_loaded(manager)

    user = MockUser(id="mock-user").add_to_auth_manager(manager)
    user.credentials.append(
        auth_models.Credentials(
            id="mock-id",
            auth_provider_type="trusted_networks",
            auth_provider_id=None,
            data={"user_id": "mock-user"},
            is_new=False,
        )
    )
    assert await manager.async_get_enabled_mfa(user)

    step = await manager.login_flow.async_init(
        ("trusted_networks", None), context={"ip_address": ip_address("192.168.0.1")}
    )
    step = await manager.login_flow.async_configure(
        step["flow_id"], {"user": "mock-user"}
    )
    assert step["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert step["result"].id == "mock-id"


@patch("homeassistant.auth.MAX_LOGIN_FLOWS", 1)
async def test_login_flow_limit_unknown_provider(mock_hass: HomeAssistant) -> None:
    """Test a request for an unknown provider doesn't evict a login flow."""
    manager = await auth.auth_manager_from_config(
        mock_hass, [{"type": "insecure_example", "users": []}], []
    )
    step = await manager.login_flow.async_init(("insecure_example", None))

    with pytest.raises(data_entry_flow.UnknownHandler):
        await manager.login_flow.async_init(("unknown", None))
    assert [flow["flow_id"] for flow in manager.login_flow.async_progress()] == [
        step["flow_id"]
    ]

    # The eviction interval wasn't used up by the rejected request.
    step = await manager.login_flow.async_init(("insecure_example", None))
    assert [flow["flow_id"] for flow in manager.login_flow.async_progress()] == [
        step["flow_id"]
    ]


@pytest.mark.parametrize("limit", ["MAX_LOGIN_FLOWS", "MAX_LOGIN_FLOWS_PER_SOURCE"])
async def test_login_flow_limit_keeps_mfa_flows(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    monkeypatch: pytest.MonkeyPatch,
    limit: str,
) -> None:
    """Test flows waiting for MFA are not evicted when a limit is reached."""
    monkeypatch.setattr(auth, limit, 2)
    manager = await auth.auth_manager_from_config(
        hass,
        [
            {
                "type": "insecure_example",
                "users": [{"username": "test-user", "password": "test-pass"}],
            }
        ],
        [
            {
                "type": "insecure_example",
                "data": [{"user_id": "mock-user", "pin": "test-pin"}],
            }
        ],
    )
    hass.auth = manager
    ensure_auth_manager_loaded(manager)
    user = MockUser(id="mock-user").add_to_auth_manager(manager)
    user.credentials.append(
        auth_models.Credentials(
            id="mock-id",
            auth_provider_type="insecure_example",
            auth_provider_id=None,
            data={"username": "test-user"},
            is_new=False,
        )
    )

    async def async_init_mfa_flow() -> str:
        step = await manager.login_flow.async_init(("insecure_example", None))
        step = await manager.login_flow.async_configure(
            step["flow_id"], {"username": "test-user", "password": "test-pass"}
        )
        assert step["step_id"] == "mfa"
        return step["flow_id"]

    mfa_flow_id = await async_init_mfa_flow()
    await manager.login_flow.async_init(("insecure_example", None))

    # The flow that didn't reach MFA is evicted instead of the older MFA flow.
    step = await manager.login_flow.async_init(("insecure_example", None))
    assert [flow["flow_id"] for flow in manager.login_flow.async_progress()] == [
        mfa_flow_id,
        step["flow_id"],
    ]

    freezer.tick(LOGIN_FLOW_EVICTION_INTERVAL)
    await manager.login_flow.async_configure(
        step["flow_id"], {"username": "test-user", "password": "test-pass"}
    )

    # Nothing can be evicted when all flows are waiting for MFA.
    with pytest.raises(TooManyRequestsError):
        await manager.login_flow.async_init(("insecure_example", None))

    # Once their MFA window is over they can't finish, so they make room.
    freezer.tick(MFA_SESSION_EXPIRATION)
    step = await manager.login_flow.async_init(("insecure_example", None))
    assert [flow["flow_id"] for flow in manager.login_flow.async_progress()] == [
        step["flow_id"]
    ]


@patch("homeassistant.auth.MAX_LOGIN_FLOWS", 3)
@patch("homeassistant.auth.MAX_LOGIN_FLOWS_PER_SOURCE", 2)
async def test_login_flow_limit_per_source(mock_hass: HomeAssistant) -> None:
    """Test a flood from one source can't push out or lock out other logins."""
    manager = await auth.auth_manager_from_config(
        mock_hass, [{"type": "insecure_example", "users": []}], []
    )

    async def async_init_flow(address: str) -> str:
        step = await manager.login_flow.async_init(
            ("insecure_example", None),
            context=AuthFlowContext(ip_address=ip_address(address)),
        )
        return step["flow_id"]

    other = await async_init_flow("192.168.1.2")
    flood = [await async_init_flow("192.168.1.1") for _ in range(6)]

    # The flooding source only ever evicts its own oldest flow.
    assert [flow["flow_id"] for flow in manager.login_flow.async_progress()] == [
        other,
        *flood[-2:],
    ]

    # A new source gets in by evicting from the source with the most flows.
    newcomer = await async_init_flow("192.168.1.3")
    assert [flow["flow_id"] for flow in manager.login_flow.async_progress()] == [
        other,
        flood[-1],
        newcomer,
    ]


@patch("homeassistant.auth.MAX_LOGIN_FLOWS", 5)
async def test_login_flow_limit_counts_mfa_flows_toward_their_source(
    hass: HomeAssistant,
) -> None:
    """Test the source with the most flows loses one, counting flows at MFA."""
    manager = await auth.auth_manager_from_config(
        hass,
        [
            {
                "type": "insecure_example",
                "users": [{"username": "test-user", "password": "test-pass"}],
            }
        ],
        [
            {
                "type": "insecure_example",
                "data": [{"user_id": "mock-user", "pin": "test-pin"}],
            }
        ],
    )
    hass.auth = manager
    ensure_auth_manager_loaded(manager)
    user = MockUser(id="mock-user").add_to_auth_manager(manager)
    user.credentials.append(
        auth_models.Credentials(
            id="mock-id",
            auth_provider_type="insecure_example",
            auth_provider_id=None,
            data={"username": "test-user"},
            is_new=False,
        )
    )

    async def async_init_flow(address: str) -> str:
        step = await manager.login_flow.async_init(
            ("insecure_example", None),
            context=AuthFlowContext(ip_address=ip_address(address)),
        )
        return step["flow_id"]

    async def async_init_mfa_flow(address: str) -> str:
        flow_id = await async_init_flow(address)
        step = await manager.login_flow.async_configure(
            flow_id, {"username": "test-user", "password": "test-pass"}
        )
        assert step["step_id"] == "mfa"
        return flow_id

    busiest = [
        await async_init_mfa_flow("192.168.1.1"),
        await async_init_mfa_flow("192.168.1.1"),
        await async_init_flow("192.168.1.1"),
    ]
    other = [await async_init_flow("192.168.1.2") for _ in range(2)]

    newcomer = await async_init_flow("192.168.1.3")

    assert [flow["flow_id"] for flow in manager.login_flow.async_progress()] == [
        *busiest[:2],
        *other,
        newcomer,
    ]


@pytest.mark.parametrize(
    ("context", "source"),
    [
        pytest.param(
            AuthFlowContext(ip_address=ip_address("192.168.1.1")),
            ip_address("192.168.1.1"),
            id="ipv4",
        ),
        pytest.param(
            AuthFlowContext(ip_address=ip_address("::ffff:192.168.1.1")),
            ip_address("192.168.1.1"),
            id="ipv4-mapped",
        ),
        pytest.param(
            AuthFlowContext(ip_address=ip_address("2001:db8:1:2:aaaa::1")),
            ip_network("2001:db8:1:2::/64"),
            id="ipv6-network",
        ),
        pytest.param(AuthFlowContext(), None, id="no-address"),
    ],
)
def test_login_flow_source(
    context: AuthFlowContext, source: IPv4Address | IPv6Network | None
) -> None:
    """Test login flows count toward their address, IPv6 by its /64 network."""
    assert auth._async_login_flow_source(context) == source


async def test_login_with_multi_auth_module(mock_hass) -> None:
    """Test login as existing user with multiple auth modules."""
    manager = await auth.auth_manager_from_config(
        mock_hass,
        [
            {
                "type": "insecure_example",
                "users": [
                    {
                        "username": "test-user",
                        "password": "test-pass",
                        "name": "Test Name",
                    }
                ],
            }
        ],
        [
            {
                "type": "insecure_example",
                "data": [{"user_id": "mock-user", "pin": "test-pin"}],
            },
            {
                "type": "insecure_example",
                "id": "module2",
                "data": [{"user_id": "mock-user", "pin": "test-pin2"}],
            },
        ],
    )
    mock_hass.auth = manager
    ensure_auth_manager_loaded(manager)

    # Add fake user with credentials for example auth provider.
    user = MockUser(
        id="mock-user", is_owner=False, is_active=False, name="Paulus"
    ).add_to_auth_manager(manager)
    user.credentials.append(
        auth_models.Credentials(
            id="mock-id",
            auth_provider_type="insecure_example",
            auth_provider_id=None,
            data={"username": "test-user"},
            is_new=False,
        )
    )

    step = await manager.login_flow.async_init(("insecure_example", None))
    assert step["type"] is data_entry_flow.FlowResultType.FORM

    step = await manager.login_flow.async_configure(
        step["flow_id"], {"username": "test-user", "password": "test-pass"}
    )

    # After auth_provider validated, request select auth module
    assert step["type"] is data_entry_flow.FlowResultType.FORM
    assert step["step_id"] == "select_mfa_module"

    step = await manager.login_flow.async_configure(
        step["flow_id"], {"multi_factor_auth_module": "module2"}
    )

    assert step["type"] is data_entry_flow.FlowResultType.FORM
    assert step["step_id"] == "mfa"

    step = await manager.login_flow.async_configure(
        step["flow_id"], {"pin": "test-pin2"}
    )

    # Finally passed, get credential
    assert step["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert step["result"]
    assert step["result"].id == "mock-id"


async def test_auth_module_expired_session(
    mock_hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test login as existing user."""
    manager = await auth.auth_manager_from_config(
        mock_hass,
        [
            {
                "type": "insecure_example",
                "users": [
                    {
                        "username": "test-user",
                        "password": "test-pass",
                        "name": "Test Name",
                    }
                ],
            }
        ],
        [
            {
                "type": "insecure_example",
                "data": [{"user_id": "mock-user", "pin": "test-pin"}],
            }
        ],
    )
    mock_hass.auth = manager
    ensure_auth_manager_loaded(manager)

    # Add fake user with credentials for example auth provider.
    user = MockUser(
        id="mock-user", is_owner=False, is_active=False, name="Paulus"
    ).add_to_auth_manager(manager)
    user.credentials.append(
        auth_models.Credentials(
            id="mock-id",
            auth_provider_type="insecure_example",
            auth_provider_id=None,
            data={"username": "test-user"},
            is_new=False,
        )
    )

    step = await manager.login_flow.async_init(("insecure_example", None))
    assert step["type"] is data_entry_flow.FlowResultType.FORM

    step = await manager.login_flow.async_configure(
        step["flow_id"], {"username": "test-user", "password": "test-pass"}
    )

    assert step["type"] is data_entry_flow.FlowResultType.FORM
    assert step["step_id"] == "mfa"

    freezer.tick(MFA_SESSION_EXPIRATION + timedelta(seconds=1))
    step = await manager.login_flow.async_configure(
        step["flow_id"], {"pin": "test-pin"}
    )
    # login flow abort due session timeout
    assert step["type"] is data_entry_flow.FlowResultType.ABORT
    assert step["reason"] == "login_expired"


async def test_enable_mfa_for_user(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test enable mfa module for user."""
    manager = await auth.auth_manager_from_config(
        hass,
        [
            {
                "type": "insecure_example",
                "users": [{"username": "test-user", "password": "test-pass"}],
            }
        ],
        [{"type": "insecure_example", "data": []}],
    )

    step = await manager.login_flow.async_init(("insecure_example", None))
    step = await manager.login_flow.async_configure(
        step["flow_id"], {"username": "test-user", "password": "test-pass"}
    )
    credential = step["result"]
    user = await manager.async_get_or_create_user(credential)
    assert user is not None

    # new user don't have mfa enabled
    modules = await manager.async_get_enabled_mfa(user)
    assert len(modules) == 0

    module = manager.get_auth_mfa_module("insecure_example")
    # mfa module don't have data
    assert bool(module._data) is False

    # test enable mfa for user
    await manager.async_enable_user_mfa(user, "insecure_example", {"pin": "test-pin"})
    assert len(module._data) == 1
    assert module._data[0] == {"user_id": user.id, "pin": "test-pin"}

    # test get enabled mfa
    modules = await manager.async_get_enabled_mfa(user)
    assert len(modules) == 1
    assert "insecure_example" in modules

    # re-enable mfa for user will override
    await manager.async_enable_user_mfa(
        user, "insecure_example", {"pin": "test-pin-new"}
    )
    assert len(module._data) == 1
    assert module._data[0] == {"user_id": user.id, "pin": "test-pin-new"}
    modules = await manager.async_get_enabled_mfa(user)
    assert len(modules) == 1
    assert "insecure_example" in modules

    # system user cannot enable mfa
    system_user = await manager.async_create_system_user("system-user")
    with pytest.raises(ValueError):
        await manager.async_enable_user_mfa(
            system_user, "insecure_example", {"pin": "test-pin"}
        )
    assert len(module._data) == 1
    modules = await manager.async_get_enabled_mfa(system_user)
    assert len(modules) == 0

    # disable mfa for user
    await manager.async_disable_user_mfa(user, "insecure_example")
    assert bool(module._data) is False

    # test get enabled mfa
    modules = await manager.async_get_enabled_mfa(user)
    assert len(modules) == 0

    # disable mfa for user don't enabled just silent fail
    await manager.async_disable_user_mfa(user, "insecure_example")


async def test_async_remove_user(hass: HomeAssistant) -> None:
    """Test removing a user."""
    events = async_capture_events(hass, "user_removed")
    manager = await auth.auth_manager_from_config(
        hass,
        [
            {
                "type": "insecure_example",
                "users": [
                    {
                        "username": "test-user",
                        "password": "test-pass",
                        "name": "Test Name",
                    }
                ],
            }
        ],
        [],
    )
    hass.auth = manager
    ensure_auth_manager_loaded(manager)

    # Add fake user with credentials for example auth provider.
    user = MockUser(
        id="mock-user", is_owner=False, is_active=False, name="Paulus"
    ).add_to_auth_manager(manager)
    user.credentials.append(
        auth_models.Credentials(
            id="mock-id",
            auth_provider_type="insecure_example",
            auth_provider_id=None,
            data={"username": "test-user"},
            is_new=False,
        )
    )
    assert len(user.credentials) == 1

    await hass.auth.async_remove_user(user)

    assert len(await manager.async_get_users()) == 0
    assert len(user.credentials) == 0

    await hass.async_block_till_done()
    assert len(events) == 1
    assert events[0].data["user_id"] == user.id


async def test_async_remove_user_revokes_refresh_tokens(hass: HomeAssistant) -> None:
    """Test removing a user revokes its refresh tokens."""
    manager = await auth.auth_manager_from_config(hass, [], [])
    user = MockUser(is_owner=False).add_to_auth_manager(manager)
    refresh_token = await manager.async_create_refresh_token(user, CLIENT_ID)
    access_token = manager.async_create_access_token(refresh_token)
    revoked = Mock()
    manager.async_register_revoke_token_callback(refresh_token.id, revoked)

    await manager.async_remove_user(user)

    revoked.assert_called_once_with()
    assert manager.async_get_refresh_token(refresh_token.id) is None
    assert manager.async_validate_access_token(access_token) is None


async def test_async_remove_user_fail_if_remove_credential_fails(
    hass: HomeAssistant, hass_admin_user: MockUser, hass_admin_credential: Credentials
) -> None:
    """Test removing a user."""
    await hass.auth.async_link_user(hass_admin_user, hass_admin_credential)

    with (
        patch.object(hass.auth, "async_remove_credentials", side_effect=ValueError),
        pytest.raises(ValueError),
    ):
        await hass.auth.async_remove_user(hass_admin_user)


async def test_new_users(mock_hass) -> None:
    """Test newly created users."""
    manager = await auth.auth_manager_from_config(
        mock_hass,
        [
            {
                "type": "insecure_example",
                "users": [
                    {
                        "username": "test-user",
                        "password": "test-pass",
                        "name": "Test Name",
                    },
                    {
                        "username": "test-user-2",
                        "password": "test-pass",
                        "name": "Test Name",
                    },
                    {
                        "username": "test-user-3",
                        "password": "test-pass",
                        "name": "Test Name",
                    },
                ],
            }
        ],
        [],
    )
    ensure_auth_manager_loaded(manager)

    user = await manager.async_create_user("Hello")
    # first user in the system is owner and admin
    assert user.is_owner
    assert user.is_admin
    assert not user.local_only
    assert user.groups == []

    user = await manager.async_create_user("Hello 2")
    assert not user.is_admin
    assert user.groups == []

    user = await manager.async_create_user(
        "Hello 3", group_ids=["system-admin"], local_only=True
    )
    assert user.is_admin
    assert user.groups[0].id == "system-admin"
    assert user.local_only

    user_cred = await manager.async_get_or_create_user(
        auth_models.Credentials(
            id="mock-id",
            auth_provider_type="insecure_example",
            auth_provider_id=None,
            data={"username": "test-user"},
            is_new=True,
        )
    )
    assert user_cred.is_admin


async def test_rename_does_not_change_refresh_token(mock_hass) -> None:
    """Test that we can rename without changing refresh token."""
    manager = await auth.auth_manager_from_config(mock_hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    await manager.async_create_refresh_token(user, CLIENT_ID)

    assert len(list(user.refresh_tokens.values())) == 1
    token_before = list(user.refresh_tokens.values())[0]

    await manager.async_update_user(user, name="new name")
    assert user.name == "new name"

    assert len(list(user.refresh_tokens.values())) == 1
    token_after = list(user.refresh_tokens.values())[0]

    assert token_before == token_after


async def test_event_user_updated_fires(hass: HomeAssistant) -> None:
    """Test the user updated event fires."""
    manager = await auth.auth_manager_from_config(hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    await manager.async_create_refresh_token(user, CLIENT_ID)

    assert len(list(user.refresh_tokens.values())) == 1

    events = async_capture_events(hass, EVENT_USER_UPDATED)

    await manager.async_update_user(user, name="new name")
    assert user.name == "new name"

    await hass.async_block_till_done()
    assert len(events) == 1


async def test_access_token_with_invalid_signature(mock_hass) -> None:
    """Test rejecting access tokens with an invalid signature."""
    manager = await auth.auth_manager_from_config(mock_hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    refresh_token = await manager.async_create_refresh_token(
        user,
        client_name="Good Client",
        token_type=auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN,
        access_token_expiration=timedelta(days=3000),
    )
    assert refresh_token.token_type == auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN
    access_token = manager.async_create_access_token(refresh_token)

    rt = manager.async_validate_access_token(access_token)
    assert rt.id == refresh_token.id

    # Now we corrupt the signature
    header, payload, signature = access_token.split(".")
    invalid_signature = "a" * len(signature)
    invalid_token = f"{header}.{payload}.{invalid_signature}"

    assert access_token != invalid_token

    result = manager.async_validate_access_token(invalid_token)
    assert result is None


async def test_access_token_with_null_signature(mock_hass) -> None:
    """Test rejecting access tokens with a null signature."""
    manager = await auth.auth_manager_from_config(mock_hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    refresh_token = await manager.async_create_refresh_token(
        user,
        client_name="Good Client",
        token_type=auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN,
        access_token_expiration=timedelta(days=3000),
    )
    assert refresh_token.token_type == auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN
    access_token = manager.async_create_access_token(refresh_token)

    rt = manager.async_validate_access_token(access_token)
    assert rt.id == refresh_token.id

    # Now we make the signature all nulls
    header, payload, signature = access_token.split(".")
    invalid_signature = "\0" * len(signature)
    invalid_token = f"{header}.{payload}.{invalid_signature}"

    assert access_token != invalid_token

    result = manager.async_validate_access_token(invalid_token)
    assert result is None


async def test_access_token_with_empty_signature(mock_hass) -> None:
    """Test rejecting access tokens with an empty signature."""
    manager = await auth.auth_manager_from_config(mock_hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    refresh_token = await manager.async_create_refresh_token(
        user,
        client_name="Good Client",
        token_type=auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN,
        access_token_expiration=timedelta(days=3000),
    )
    assert refresh_token.token_type == auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN
    access_token = manager.async_create_access_token(refresh_token)

    rt = manager.async_validate_access_token(access_token)
    assert rt.id == refresh_token.id

    # Now we make the signature all nulls
    header, payload, _ = access_token.split(".")
    invalid_token = f"{header}.{payload}."

    assert access_token != invalid_token

    result = manager.async_validate_access_token(invalid_token)
    assert result is None


async def test_access_token_with_empty_key(mock_hass) -> None:
    """Test rejecting access tokens with an empty key."""
    manager = await auth.auth_manager_from_config(mock_hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    refresh_token = await manager.async_create_refresh_token(
        user,
        client_name="Good Client",
        token_type=auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN,
        access_token_expiration=timedelta(days=3000),
    )
    assert refresh_token.token_type == auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN

    access_token = manager.async_create_access_token(refresh_token)

    manager.async_remove_refresh_token(refresh_token)
    # Now remove the token from the keyring
    # so we will get an empty key

    assert manager.async_validate_access_token(access_token) is None


async def test_reject_access_token_with_impossible_large_size(mock_hass) -> None:
    """Test rejecting access tokens with impossible sizes."""
    manager = await auth.auth_manager_from_config(mock_hass, [], [])
    assert manager.async_validate_access_token("a" * 10000) is None


async def test_reject_token_with_invalid_json_payload(mock_hass) -> None:
    """Test rejecting access tokens with invalid json payload."""
    jws = jwt.PyJWS()
    token_with_invalid_json = jws.encode(
        b"invalid", INVALID_SIGNING_KEY, "HS256", {"alg": "HS256", "typ": "JWT"}
    )
    manager = await auth.auth_manager_from_config(mock_hass, [], [])
    assert manager.async_validate_access_token(token_with_invalid_json) is None


async def test_reject_token_with_not_dict_json_payload(mock_hass) -> None:
    """Test rejecting access tokens with not a dict json payload."""
    jws = jwt.PyJWS()
    token_not_a_dict_json = jws.encode(
        b'["invalid"]', INVALID_SIGNING_KEY, "HS256", {"alg": "HS256", "typ": "JWT"}
    )
    manager = await auth.auth_manager_from_config(mock_hass, [], [])
    assert manager.async_validate_access_token(token_not_a_dict_json) is None


async def test_access_token_that_expires_soon(mock_hass) -> None:
    """Test access token from refresh token that expires very soon."""
    now = dt_util.utcnow()
    manager = await auth.auth_manager_from_config(mock_hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    refresh_token = await manager.async_create_refresh_token(
        user,
        client_name="Token that expires very soon",
        token_type=auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN,
        access_token_expiration=timedelta(seconds=1),
    )
    assert refresh_token.token_type == auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN
    access_token = manager.async_create_access_token(refresh_token)

    rt = manager.async_validate_access_token(access_token)
    assert rt.id == refresh_token.id

    with freeze_time(now + timedelta(minutes=1)):
        assert manager.async_validate_access_token(access_token) is None


async def test_access_token_from_the_future(mock_hass) -> None:
    """Test we reject an access token from the future."""
    now = dt_util.utcnow()
    manager = await auth.auth_manager_from_config(mock_hass, [], [])
    user = MockUser().add_to_auth_manager(manager)
    with freeze_time(now + timedelta(days=365)):
        refresh_token = await manager.async_create_refresh_token(
            user,
            client_name="Token that expires very soon",
            token_type=auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN,
            access_token_expiration=timedelta(days=10),
        )
        assert (
            refresh_token.token_type == auth_models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN
        )
        access_token = manager.async_create_access_token(refresh_token)

    assert manager.async_validate_access_token(access_token) is None

    with freeze_time(now + timedelta(days=365)):
        rt = manager.async_validate_access_token(access_token)
        assert rt.id == refresh_token.id


_EXAMPLE_PROVIDER = "homeassistant.auth.providers.insecure_example.ExampleAuthProvider"


async def test_every_provider_is_initialized(mock_hass: HomeAssistant) -> None:
    """Test providers are initialized before anybody tries to log in."""
    with patch(f"{_EXAMPLE_PROVIDER}.async_initialize") as mock_initialize:
        await auth.auth_manager_from_config(
            mock_hass,
            [
                {"type": "insecure_example", "users": []},
                {"type": "insecure_example", "id": "another", "users": []},
            ],
            [],
        )

    assert mock_initialize.call_count == 2


async def test_a_provider_that_cannot_initialize_is_not_fatal(
    mock_hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a broken provider leaves the other ways into the instance working."""
    with patch(f"{_EXAMPLE_PROVIDER}.async_initialize", side_effect=ValueError("boom")):
        manager = await auth.auth_manager_from_config(
            mock_hass, [{"type": "insecure_example", "users": []}], []
        )

    assert "Error initializing auth provider insecure_example" in caplog.text
    assert len(manager.auth_providers) == 1


async def test_provider_initialization_is_not_swallowed_when_cancelled(
    mock_hass: HomeAssistant,
) -> None:
    """Test only errors of a provider are logged, not a cancellation."""
    with (
        patch(
            f"{_EXAMPLE_PROVIDER}.async_initialize",
            side_effect=asyncio.CancelledError,
        ),
        pytest.raises(asyncio.CancelledError),
    ):
        await auth.auth_manager_from_config(
            mock_hass, [{"type": "insecure_example", "users": []}], []
        )
