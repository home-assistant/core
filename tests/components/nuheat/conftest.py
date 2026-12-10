"""Shared NuHeat fixtures."""

from collections.abc import Generator
import time
from unittest.mock import AsyncMock, patch

from chemelex_nuheat import Account, NuHeatClient
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.application_credentials import (
    ClientCredential,
    async_import_client_credential,
)
from homeassistant.components.nuheat.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from .helpers import ACCOUNT_SUBJECT, oauth_data, thermostat


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return an OAuth account entry."""
    data = oauth_data()
    data["auth_implementation"] = DOMAIN
    data["token"].update(
        refresh_token="synthetic-refresh", expires_at=time.time() + 3600
    )
    return MockConfigEntry(
        domain=DOMAIN, version=2, unique_id=ACCOUNT_SUBJECT, data=data
    )


@pytest.fixture
def mock_nuheat_client(request: pytest.FixtureRequest) -> Generator[AsyncMock]:
    """Mock the SDK at both integration import sites."""
    with (
        patch("homeassistant.components.nuheat.NuHeatClient", autospec=True) as client,
        patch("homeassistant.components.nuheat.config_flow.NuHeatClient", client),
    ):
        api = AsyncMock(spec=NuHeatClient)
        api.get_account.return_value = Account("Owner@Example.com")
        api.list_thermostats.return_value = [
            request.param if hasattr(request, "param") else thermostat()
        ]
        client.return_value = api
        yield api


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Keep config flow tests independent of integration setup."""
    with patch(
        "homeassistant.components.nuheat.async_setup_entry", return_value=None
    ) as setup:
        yield setup


@pytest.fixture
async def setup_integration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nuheat_client: AsyncMock,
    mock_credentials: None,
) -> None:
    """Set up the real platform with a mocked SDK."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
async def mock_credentials(hass: HomeAssistant) -> None:
    """Register local credentials through the Application Credentials component."""
    assert await async_setup_component(hass, "application_credentials", {})
    await async_import_client_credential(
        hass, DOMAIN, ClientCredential("synthetic-client", "synthetic-secret")
    )
