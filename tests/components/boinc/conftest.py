"""Common fixtures for the BOINC tests."""

from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    load_json_array_fixture,
    load_json_object_fixture,
)

from homeassistant.components.boinc.const import DOMAIN
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT
from homeassistant.core import HomeAssistant

HOST_CPID = "0123456789abcdef0123456789abcdef"

MOCK_USER_INPUT = {
    CONF_HOST: "192.168.1.20",
    CONF_PORT: 31416,
    CONF_PASSWORD: "test-password",
}


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.boinc.async_setup_entry",
        new_callable=AsyncMock,
        return_value=None,
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Mock a BOINC config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="cruncher",
        data=MOCK_USER_INPUT,
        unique_id=HOST_CPID,
    )


@pytest.fixture
def mock_boinc_client() -> Generator[MagicMock]:
    """Mock the BOINC GUI RPC client."""
    with (
        patch(
            "homeassistant.components.boinc.RPCClient", autospec=True
        ) as mock_client_class,
        patch(
            "homeassistant.components.boinc.config_flow.RPCClient",
            new=mock_client_class,
        ),
    ):
        client = mock_client_class.return_value
        client.__aenter__.return_value = client
        client.connected = False

        async def connect() -> None:
            client.connected = True

        client.connect.side_effect = connect
        client.get_host_info.return_value = load_json_object_fixture(
            "host_info.json", DOMAIN
        )
        client.get_cc_status.return_value = load_json_object_fixture(
            "cc_status.json", DOMAIN
        )
        client.get_results.return_value = load_json_array_fixture(
            "results.json", DOMAIN
        )
        yield client


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_boinc_client: MagicMock,
) -> MockConfigEntry:
    """Set up the BOINC integration for testing."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    return mock_config_entry
