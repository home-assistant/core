"""Common fixtures for Grandstream Home tests."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.grandstream_home.const import DOMAIN
from homeassistant.core import HomeAssistant


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Mock config entry with MAC unique_id."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="GDS3710 EC74D79753C5",
        unique_id="ec:74:d7:97:53:c5",
        minor_version=2,
        data={
            "host": "192.168.1.100",
            "username": "gdsha",
            "password": "password",
            "type": "GDS",
            "port": 443,
            "verify_ssl": False,
            "webhook_id": "test-webhook-id",
        },
    )


@pytest.fixture
async def mock_config_entry_with_product_model(hass: HomeAssistant) -> MockConfigEntry:
    """Mock config entry with product_model in config data."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="GDS3710 EC74D79753C5",
        unique_id="ec:74:d7:97:53:c5",
        minor_version=2,
        data={
            "host": "192.168.1.100",
            "username": "gdsha",
            "password": "password",
            "type": "GDS",
            "model": "GDS3710",
            "port": 443,
            "verify_ssl": False,
            "webhook_id": "test-webhook-id",
        },
    )


@pytest.fixture
def mock_gds_api() -> Generator[MagicMock]:
    """Mock Grandstream API and related functions."""
    api_instance = MagicMock()
    api_instance.device_mac = "00:0B:82:12:34:56"
    api_instance.version = "1.0.0"
    api_instance.host = "192.168.1.100"
    api_instance.product_model = "GDS3710"
    api_instance.is_online = True
    api_instance.register_ha_urls.return_value = {"response": "success"}

    with (
        patch(
            "homeassistant.components.grandstream_home.create_device_api_instance",
            return_value=api_instance,
        ) as mock_create,
        patch(
            "homeassistant.components.grandstream_home.config_flow.create_device_api_instance",
            new=mock_create,
        ),
        patch(
            "homeassistant.components.grandstream_home.attempt_login",
            return_value=(True, None),
        ) as mock_login,
        patch(
            "homeassistant.components.grandstream_home.config_flow.attempt_login",
            new=mock_login,
        ),
        patch(
            "homeassistant.components.grandstream_home.coordinator.fetch_gds_status",
            return_value={
                "phone_status": "available",
                "version": "1.0.0",
            },
        ),
    ):
        yield api_instance


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_gds_api: MagicMock,
) -> MockConfigEntry:
    """Set up the Grandstream Home integration for testing."""
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    return mock_config_entry
