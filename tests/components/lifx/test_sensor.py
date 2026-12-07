"""Test the LIFX sensor platform."""

from unittest.mock import patch

from lifx import Connectivity, FirmwareInfo, ThreadInfo, ThreadRoutingRole, WifiInfo
import pytest

from homeassistant.components import lifx
from homeassistant.components.lifx.sensor import LIFXRssiSensor
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
    SensorStateClass,
)
from homeassistant.const import (
    SIGNAL_STRENGTH_DECIBELS,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import SERIAL, async_setup_lifx_entry, async_trigger_update
from .helpers import create_mock_light, set_connectivity


@pytest.mark.parametrize(
    ("firmware", "unit"),
    [
        pytest.param((2, 77), SIGNAL_STRENGTH_DECIBELS, id="db"),
        pytest.param((4, 0), SIGNAL_STRENGTH_DECIBELS_MILLIWATT, id="dbm"),
    ],
)
async def test_rssi_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    firmware: tuple[int, int],
    unit: str,
) -> None:
    """Test RSSI uses the public WifiInfo value and unit."""
    entity_registry.async_get_or_create(
        "sensor",
        lifx.DOMAIN,
        f"{SERIAL}_rssi",
        disabled_by=None,
        suggested_object_id="my_group_my_bulb_rssi",
    )
    device = create_mock_light()
    device.state.wifi_info = WifiInfo(0.000001, FirmwareInfo(0, *firmware))

    entry = await async_setup_lifx_entry(hass, device)

    await async_trigger_update(hass)

    # The signal is only requested while the sensor is enabled
    assert device.fetch_radio_info is True

    state = hass.states.get("sensor.my_group_my_bulb_rssi")
    assert state
    assert state.state == "-60"
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == unit
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.SIGNAL_STRENGTH
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert device.fetch_radio_info is False


@pytest.mark.parametrize("connectivity", [Connectivity.WIFI, Connectivity.THREAD])
async def test_rssi_signal_is_not_read_while_the_sensor_is_disabled(
    hass: HomeAssistant,
    connectivity: Connectivity,
) -> None:
    """Test the signal is left out of the poll until the sensor is enabled."""
    device = create_mock_light()
    set_connectivity(device, connectivity)

    await async_setup_lifx_entry(hass, device)

    await async_trigger_update(hass)

    assert device.fetch_radio_info is False


async def test_thread_rssi_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test Thread RSSI has a stable unit before and after the first reading."""
    entity_registry.async_get_or_create(
        "sensor",
        lifx.DOMAIN,
        f"{SERIAL}_rssi",
        disabled_by=None,
        suggested_object_id="my_group_my_bulb_rssi",
    )
    device = create_mock_light()
    set_connectivity(device, Connectivity.THREAD)
    device.state.wifi_info = WifiInfo(0.00001, FirmwareInfo(0, 2, 77))

    entry = await async_setup_lifx_entry(hass, device)

    state = hass.states.get("sensor.my_group_my_bulb_rssi")
    assert state
    assert state.state == "unknown"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == SIGNAL_STRENGTH_DECIBELS_MILLIWATT
    )
    assert device.fetch_radio_info is True

    device.state.thread_info = ThreadInfo(
        rloc=1024,
        network_name="Test mesh",
        role=ThreadRoutingRole.ROUTER,
        next_hop=2048,
        link_quality_in=3,
        link_quality_out=3,
        link_margin_db=40,
    )
    await async_trigger_update(hass)

    state = hass.states.get("sensor.my_group_my_bulb_rssi")
    assert state
    assert state.state == "-60"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == SIGNAL_STRENGTH_DECIBELS_MILLIWATT
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.SIGNAL_STRENGTH
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert device.fetch_radio_info is False


async def test_rssi_sensor_entity_id_changes_in_place(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the RSSI sensor keeps reporting under its new entity_id after a rename."""
    entity_registry.async_get_or_create(
        "sensor",
        lifx.DOMAIN,
        f"{SERIAL}_rssi",
        disabled_by=None,
        suggested_object_id="my_group_my_bulb_rssi",
    )
    device = create_mock_light()
    device.state.wifi_info = WifiInfo(0.000001, device.state.host_firmware)
    entry = await async_setup_lifx_entry(hass, device)

    # An in-place rename does not add the entity to hass again
    with patch.object(LIFXRssiSensor, "async_added_to_hass") as added:
        entity_registry.async_update_entity(
            "sensor.my_group_my_bulb_rssi", new_entity_id="sensor.renamed_rssi"
        )
        await hass.async_block_till_done()
    added.assert_not_called()

    assert device.fetch_radio_info is True
    await async_trigger_update(hass)
    state = hass.states.get("sensor.renamed_rssi")
    assert state
    assert state.state == "-60"

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert device.fetch_radio_info is False
