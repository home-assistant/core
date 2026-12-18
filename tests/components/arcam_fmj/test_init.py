"""Tests for the Arcam FMJ config entry setup."""

from unittest.mock import Mock

from arcam.fmj.errors import ConnectionFailed
from arcam.fmj.packets import AmxDuetResponse
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.arcam_fmj.const import (
    CONF_AMXDUET,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from homeassistant.components.homeassistant import (
    DOMAIN as HA_DOMAIN,
    HomeAssistantService,
)
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .conftest import MOCK_CONFIG_ENTRY, MOCK_ENTITY_ID, MOCK_HOST, MOCK_PORT, MOCK_UUID


@pytest.mark.usefixtures("player_setup")
async def test_device_via_device_links(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that the zone 2 device links to the zone 1 device via via_device_id."""
    zone1_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, MOCK_UUID), mock_config_entry.entry_id
    )
    assert zone1_device is not None

    zone2_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{MOCK_UUID}-2"), mock_config_entry.entry_id
    )
    assert zone2_device is not None
    assert zone2_device.via_device_id == zone1_device.id


MOCK_AMXDUET = {
    "Device-Make": "ARCAM",
    "Device-Model": "AVR30",
    "Device-Revision": "1.0",
}


async def _reconnect(
    hass: HomeAssistant, client: Mock, freezer: FrozenDateTimeFactory
) -> None:
    """Drop the connection and let the client connect again."""
    client.notify_connection(ConnectionFailed())
    await hass.async_block_till_done()
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def _assert_devices(
    device_registry: dr.DeviceRegistry,
    entry: MockConfigEntry,
    model: str,
    sw_version: str | None,
) -> None:
    """Assert the model and software version of both zone devices."""
    for unique_id in (MOCK_UUID, f"{MOCK_UUID}-2"):
        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, unique_id), entry.entry_id
        )
        assert device is not None
        assert device.model == model
        assert device.sw_version == sw_version


@pytest.mark.parametrize(
    "config_entry_data", [{**MOCK_CONFIG_ENTRY, CONF_AMXDUET: MOCK_AMXDUET}]
)
@pytest.mark.usefixtures("player_setup")
async def test_stored_amxduet(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    client_class: Mock,
) -> None:
    """Test that stored AMX data seeds the client and the device model."""
    client_class.assert_called_once_with(MOCK_HOST, MOCK_PORT, amxduet=MOCK_AMXDUET)
    _assert_devices(device_registry, mock_config_entry, "AVR30", "1.0")


@pytest.mark.usefixtures("player_setup")
async def test_no_stored_amxduet(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    client_class: Mock,
) -> None:
    """Test setup before the device has been identified."""
    client_class.assert_called_once_with(MOCK_HOST, MOCK_PORT, amxduet=None)
    assert CONF_AMXDUET not in mock_config_entry.data
    _assert_devices(device_registry, mock_config_entry, "Arcam FMJ AVR", None)


@pytest.mark.usefixtures("player_setup")
async def test_amxduet_stored_on_connect(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    client: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that the AMX data the device gives on connect is stored."""
    client.amxduet = AmxDuetResponse(dict(MOCK_AMXDUET))
    await _reconnect(hass, client, freezer)

    assert mock_config_entry.data == {**MOCK_CONFIG_ENTRY, CONF_AMXDUET: MOCK_AMXDUET}
    _assert_devices(device_registry, mock_config_entry, "AVR30", "1.0")

    # A changed answer from the device replaces the stored data.
    client.amxduet = AmxDuetResponse({**MOCK_AMXDUET, "Device-Revision": "2.0"})
    await _reconnect(hass, client, freezer)

    assert mock_config_entry.data[CONF_AMXDUET] == {
        **MOCK_AMXDUET,
        "Device-Revision": "2.0",
    }
    _assert_devices(device_registry, mock_config_entry, "AVR30", "2.0")


@pytest.mark.usefixtures("player_setup")
async def test_device_info_updated_on_connect(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    client: Mock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a device registered after a connect keeps the reported model."""
    client.amxduet = AmxDuetResponse(dict(MOCK_AMXDUET))
    await _reconnect(hass, client, freezer)

    # Entities added later register their device from the coordinator's device_info.
    for coordinator in mock_config_entry.runtime_data.coordinators.values():
        device_registry.async_get_or_create_from_info(
            config_entry_id=mock_config_entry.entry_id,
            device_info=coordinator.device_info,
        )

    _assert_devices(device_registry, mock_config_entry, "AVR30", "1.0")


@pytest.mark.usefixtures("player_setup")
async def test_amxduet_not_stored_on_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    client: Mock,
) -> None:
    """Test that a refresh while connected does not store the AMX data."""
    client.amxduet = AmxDuetResponse(dict(MOCK_AMXDUET))
    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {ATTR_ENTITY_ID: MOCK_ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert CONF_AMXDUET not in mock_config_entry.data
