"""Tests for Nature Remo integration setup."""

from dataclasses import replace
from unittest.mock import AsyncMock

from aionatureremo import Appliance, NatureRemoAuthError, NatureRemoConnectionError
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.nature_remo.const import DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from . import async_poll


async def test_setup_and_unload(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The entry loads and unloads cleanly."""
    assert init_integration.state is ConfigEntryState.LOADED

    await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()
    assert init_integration.state is ConfigEntryState.NOT_LOADED


async def test_energy_only_hub_is_registered(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A Remo E lite with no sensor events is still registered.

    It reports no temperature/humidity/illuminance/motion events, so no
    device-scoped entity is ever created for it; without eager registration
    its hub device would be missing.
    """
    hub = device_registry.async_get_device_by_identifier(
        (DOMAIN, "device-remoe-1"), init_integration.entry_id
    )
    assert hub is not None
    assert hub.manufacturer == "Nature"
    assert hub.model == "Remo-E-lite"
    assert hub.sw_version == "1.7.2"
    assert hub.serial_number == "4W123456789012"
    assert hub.configuration_url == "https://home.nature.global/"
    assert (dr.CONNECTION_NETWORK_MAC, "ab:cd:ef:12:34:59") in hub.connections


async def test_appliance_links_to_its_hub(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """The smart meter points at its parent hub via via_device.

    It must be linked to the Remo E lite rather than orphaned at the top
    level, regardless of platform setup ordering. Appliances this platform
    exposes no entities for are not registered at all, so a fresh install
    shows no empty devices.
    """
    hub = device_registry.async_get_device_by_identifier(
        (DOMAIN, "device-remoe-1"), init_integration.entry_id
    )
    meter = device_registry.async_get_device_by_identifier(
        (DOMAIN, "appliance-meter-1"), init_integration.entry_id
    )
    assert hub is not None
    assert meter is not None
    assert meter.via_device_id == hub.id

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, "appliance-ac-1"), init_integration.entry_id
        )
        is None
    )


async def test_setup_retries_on_connection_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: AsyncMock,
) -> None:
    """A connection failure during first refresh puts the entry in retry."""
    mock_client.get_devices.side_effect = NatureRemoConnectionError("refused")
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_auth_error_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: AsyncMock,
) -> None:
    """An auth failure during first refresh errors the entry and asks for a token."""
    mock_client.get_devices.side_effect = NatureRemoAuthError(401, "bad token")
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["step_id"] == "reauth_confirm"
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id


async def test_auth_error_while_polling_starts_reauth(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A token revoked after setup asks for a new one on the next poll."""
    mock_client.get_devices.side_effect = NatureRemoAuthError(401, "bad token")
    await async_poll(hass, freezer)

    assert init_integration.state is ConfigEntryState.LOADED
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["step_id"] == "reauth_confirm"
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == init_integration.entry_id


async def test_appliance_rename_reaches_the_device_registry_on_reload(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_client: AsyncMock,
    appliances: list[Appliance],
    device_registry: dr.DeviceRegistry,
) -> None:
    """A nickname edited in the Nature app is picked up on reload."""
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "appliance-meter-1"), init_integration.entry_id
    )
    assert device is not None
    assert device.name == "Smart meter"

    mock_client.get_appliances.return_value = [
        replace(appliance, nickname="Grid meter")
        if appliance.id == "appliance-meter-1"
        else appliance
        for appliance in appliances
    ]
    await hass.config_entries.async_reload(init_integration.entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "appliance-meter-1"), init_integration.entry_id
    )
    assert device is not None
    assert device.name == "Grid meter"
