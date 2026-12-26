"""Common fixtures for the GPSD tests."""

from collections.abc import AsyncGenerator, Generator
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.gpsd.const import DEFAULT_HOST, DEFAULT_PORT, DOMAIN
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant

from . import FakeGPSDClient


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.gpsd.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a mock GPSD config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: DEFAULT_HOST, CONF_PORT: DEFAULT_PORT},
    )


@pytest.fixture
def mock_gpsd_client() -> Generator[FakeGPSDClient]:
    """Return a fake GPSD client and patch the integration to use it."""
    client = FakeGPSDClient(
        connection_args={"host": DEFAULT_HOST, "port": DEFAULT_PORT},
        reconnect=2,
    )
    with patch("homeassistant.components.gpsd.aiogps", return_value=client):
        yield client


@pytest.fixture
async def setup_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gpsd_client: FakeGPSDClient,
) -> AsyncGenerator[MockConfigEntry]:
    """Set up the GPSD config entry."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    yield mock_config_entry
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_gpsd_client.exited
