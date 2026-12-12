"""Test the duotecno setup, unload and id migration."""

from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.duotecno.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .conftest import GATEWAY_ID, USER_INPUT


def _add_old_ids(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> tuple[dr.DeviceEntry, er.RegistryEntry]:
    """Register a device and an entity the way older versions did."""
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "12")}
    )
    entity = entity_registry.async_get_or_create(
        "light",
        DOMAIN,
        "12-3",
        config_entry=entry,
        device_id=device.id,
        suggested_object_id="kitchen",
    )
    return device, entity


async def test_migrate_old_ids(
    hass: HomeAssistant,
    mock_controller: dict[str, AsyncMock],
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test old ids are renamed in place to the gateway's id."""
    mock_config_entry.add_to_hass(hass)
    device, entity = _add_old_ids(
        hass, mock_config_entry, device_registry, entity_registry
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.unique_id == GATEWAY_ID
    migrated = entity_registry.async_get(entity.entity_id)
    assert migrated is not None
    assert migrated.entity_id == "light.kitchen"
    assert migrated.unique_id == f"{GATEWAY_ID}-12-3"
    migrated_device = device_registry.async_get(device.id)
    assert migrated_device is not None
    assert migrated_device.identifiers == {(DOMAIN, f"{GATEWAY_ID}-12")}


@pytest.mark.parametrize("gateway_id", [None])
async def test_migrate_old_ids_without_gateway_id(
    hass: HomeAssistant,
    mock_controller: dict[str, AsyncMock],
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test old ids get the config entry id when the gateway has no id."""
    mock_config_entry.add_to_hass(hass)
    device, entity = _add_old_ids(
        hass, mock_config_entry, device_registry, entity_registry
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    prefix = mock_config_entry.entry_id
    assert mock_config_entry.unique_id is None
    migrated = entity_registry.async_get(entity.entity_id)
    assert migrated is not None
    assert migrated.unique_id == f"{prefix}-12-3"
    migrated_device = device_registry.async_get(device.id)
    assert migrated_device is not None
    assert migrated_device.identifiers == {(DOMAIN, f"{prefix}-12")}


async def test_gateway_id_owned_by_other_entry(
    hass: HomeAssistant,
    mock_controller: dict[str, AsyncMock],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the gateway id is not taken from another entry."""
    MockConfigEntry(domain=DOMAIN, unique_id=GATEWAY_ID, data=USER_INPUT).add_to_hass(
        hass
    )
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.unique_id is None


async def test_unload_disconnects(
    hass: HomeAssistant,
    mock_controller: dict[str, AsyncMock],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test unloading closes the gateway connection."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    mock_controller["disconnect"].assert_not_awaited()

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    mock_controller["disconnect"].assert_awaited_once()


async def test_setup_retry(
    hass: HomeAssistant,
    mock_controller: dict[str, AsyncMock],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup is retried and the connection closed when it fails."""
    mock_controller["connect"].side_effect = OSError
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_controller["disconnect"].assert_awaited_once()


async def test_setup_uses_shared_session(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the library gets Home Assistant's shared aiohttp session."""
    mock_config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.duotecno.PyDuotecno", autospec=True
    ) as mock_controller:
        mock_controller.return_value.gateway_id = GATEWAY_ID
        mock_controller.return_value.get_units.return_value = []
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    mock_controller.assert_called_once_with(session=async_get_clientsession(hass))
