"""Test Axis component setup process."""

from unittest.mock import AsyncMock, Mock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components import axis
from homeassistant.components.axis.const import CONF_COMPANION, DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    CONF_MODEL,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

from .const import (
    API_DISCOVERY_BASIC_DEVICE_INFO,
    BASIC_DEVICE_INFO_COMPANION_RESPONSE,
    BASIC_DEVICE_INFO_RESPONSE,
    DEFAULT_HOST,
    FORMATTED_MAC,
    MODEL,
    NAME,
)


async def test_setup_entry(config_entry_setup: MockConfigEntry) -> None:
    """Test successful setup of entry."""
    assert config_entry_setup.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    "config_entry_data",
    [
        {
            CONF_HOST: DEFAULT_HOST,
            CONF_USERNAME: "root",
            CONF_PASSWORD: "pass",
            CONF_PORT: 80,
            CONF_MODEL: MODEL,
            CONF_NAME: NAME,
        }
    ],
)
@pytest.mark.parametrize(
    ("api_discovery_items", "basic_device_info_payload", "companion"),
    [
        ({}, BASIC_DEVICE_INFO_RESPONSE, False),
        (API_DISCOVERY_BASIC_DEVICE_INFO, BASIC_DEVICE_INFO_COMPANION_RESPONSE, True),
    ],
)
async def test_setup_entry_stores_companion(
    config_entry_setup: MockConfigEntry, companion: bool
) -> None:
    """Test setup stores the companion flag for entries created without it."""
    assert config_entry_setup.state is ConfigEntryState.LOADED
    assert config_entry_setup.data[CONF_COMPANION] is companion
    assert config_entry_setup.runtime_data.api.config.is_companion is companion


async def test_setup_entry_fails(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test failed setup of entry."""
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.axis.get_axis_api",
        side_effect=axis.CannotConnect,
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)

    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_unload_entry(
    hass: HomeAssistant, config_entry_setup: MockConfigEntry
) -> None:
    """Test successful unload of entry."""
    assert config_entry_setup.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(config_entry_setup.entry_id)
    assert config_entry_setup.state is ConfigEntryState.NOT_LOADED


async def test_remove_config_entry_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    config_entry_setup: MockConfigEntry,
) -> None:
    """Test only devices other than the device of the entry can be removed."""
    assert await async_setup_component(hass, "config", {})
    client = await hass_ws_client(hass)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, FORMATTED_MAC), config_entry_setup.entry_id
    )
    stale_device = device_registry.async_get_or_create(
        config_entry_id=config_entry_setup.entry_id,
        identifiers={(DOMAIN, "00:40:8c:65:43:21")},
    )

    response = await client.remove_device(device.id)
    assert not response["success"]
    assert device_registry.async_get(device.id)

    response = await client.remove_device(stale_device.id)
    assert response["success"]
    assert not device_registry.async_get(stale_device.id)


async def test_remove_config_entry_device_replaced_camera(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    config_entry_setup: MockConfigEntry,
) -> None:
    """Test the camera in use is kept if the entry still has the ID of the old one."""
    assert await async_setup_component(hass, "config", {})
    client = await hass_ws_client(hass)
    old_mac = "00:40:8c:65:43:21"
    hass.config_entries.async_update_entry(config_entry_setup, unique_id=old_mac)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, FORMATTED_MAC), config_entry_setup.entry_id
    )
    old_device = device_registry.async_get_or_create(
        config_entry_id=config_entry_setup.entry_id,
        identifiers={(DOMAIN, old_mac)},
    )

    response = await client.remove_device(device.id)
    assert not response["success"]
    assert device_registry.async_get(device.id)

    response = await client.remove_device(old_device.id)
    assert response["success"]
    assert not device_registry.async_get(old_device.id)


async def test_remove_config_entry_device_not_loaded(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    device_registry: dr.DeviceRegistry,
    config_entry_setup: MockConfigEntry,
) -> None:
    """Test no device can be removed while the entry is not loaded."""
    assert await async_setup_component(hass, "config", {})
    client = await hass_ws_client(hass)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, FORMATTED_MAC), config_entry_setup.entry_id
    )
    stale_device = device_registry.async_get_or_create(
        config_entry_id=config_entry_setup.entry_id,
        identifiers={(DOMAIN, "00:40:8c:65:43:21")},
    )
    assert await hass.config_entries.async_unload(config_entry_setup.entry_id)

    for device_id in (device.id, stale_device.id):
        response = await client.remove_device(device_id)
        assert not response["success"]
        assert "rejected by integration" in response["error"]["message"]
        assert device_registry.async_get(device_id)


@pytest.mark.parametrize("config_entry_version", [1])
async def test_migrate_entry(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test successful migration of entry data."""
    config_entry.add_to_hass(hass)
    assert config_entry.version == 1

    mock_device = Mock()
    mock_device.async_setup = AsyncMock()
    mock_device.async_update_device_registry = AsyncMock()
    mock_device.api.vapix.light_control = None
    mock_device.api.vapix.params.image_format = None

    with patch("homeassistant.components.axis.async_setup_entry", return_value=None):
        assert await hass.config_entries.async_setup(config_entry.entry_id)

    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.version == 3
