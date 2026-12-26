"""Common fixtures for the Bring! tests."""

from collections.abc import Generator
from unittest.mock import AsyncMock, patch
import uuid

from bring_api import (
    BringActivityResponse,
    BringAuthResponse,
    BringItemsResponse,
    BringListResponse,
    BringUserSettingsResponse,
    BringUsersResponse,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, load_fixture

from homeassistant.components.bring.const import CONF_INSTALLATION_ID, DOMAIN
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD

EMAIL = "test-email"
PASSWORD = "test-password"

UUID = "00000000-00000000-00000000-00000000"
INSTALLATION_ID = "2d6c2b0e-4b2a-4c43-9d7e-58c3f6a3b1f0"


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.bring.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_bring_client() -> Generator[AsyncMock]:
    """Mock a Bring client."""
    with (
        patch(
            "homeassistant.components.bring.Bring",
            autospec=True,
        ) as mock_client,
        patch(
            "homeassistant.components.bring.config_flow.Bring",
            new=mock_client,
        ),
    ):
        client = mock_client.return_value
        client.uuid = UUID
        client.mail = EMAIL
        client.login.return_value = BringAuthResponse.from_json(
            load_fixture("login.json", DOMAIN)
        )
        client.load_lists.return_value = BringListResponse.from_json(
            load_fixture("lists.json", DOMAIN)
        )
        client.get_list.return_value = BringItemsResponse.from_json(
            load_fixture("items.json", DOMAIN)
        )
        client.get_all_user_settings.return_value = BringUserSettingsResponse.from_json(
            load_fixture("usersettings.json", DOMAIN)
        )
        client.get_activity.return_value = BringActivityResponse.from_json(
            load_fixture("activity.json", DOMAIN)
        )
        client.get_list_users.return_value = BringUsersResponse.from_json(
            load_fixture("users.json", DOMAIN)
        )

        yield client


@pytest.fixture(autouse=True)
def mock_push_listener() -> Generator[AsyncMock]:
    """Mock the push listener, push stays disconnected unless a test says otherwise."""
    with patch(
        "homeassistant.components.bring.push.BringPushListener", autospec=True
    ) as mock_listener:
        yield mock_listener


@pytest.fixture
def mock_uuid() -> Generator[AsyncMock]:
    """Mock uuid."""

    with patch(
        "homeassistant.components.bring.todo.uuid.uuid4",
        autospec=True,
    ) as mock_client:
        mock_client.return_value = uuid.UUID("b669ad23-606a-4652-b302-995d34b1cb1c")
        yield mock_client


@pytest.fixture(name="bring_config_entry")
def mock_bring_config_entry() -> MockConfigEntry:
    """Mock bring configuration entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_EMAIL: EMAIL,
            CONF_PASSWORD: PASSWORD,
            CONF_INSTALLATION_ID: INSTALLATION_ID,
        },
        unique_id=UUID,
        minor_version=2,
    )
