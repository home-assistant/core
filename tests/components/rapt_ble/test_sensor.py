"""Test the RAPT Pill BLE sensors."""

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.rapt_ble.const import DOMAIN
from homeassistant.components.sensor import (
    SensorEntityCapabilityAttribute,
    SensorStateClass,
)
from homeassistant.const import STATE_UNKNOWN, EntityStateAttribute
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.service_info.bluetooth import BluetoothServiceInfo

from . import (
    COMPLETE_SERVICE_INFO,
    RAPT_MAC,
    V2_NO_VELOCITY_SERVICE_INFO,
    V2_SERVICE_INFO,
)

VELOCITY_ENTITY_ID = "sensor.rapt_pill_0666_specific_gravity_velocity"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test setting up creates the sensors."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=RAPT_MAC,
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 0
    inject_bluetooth_service_info(hass, COMPLETE_SERVICE_INFO)
    await hass.async_block_till_done()
    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("service_info", "expected_state"),
    [
        pytest.param(V2_SERVICE_INFO, "-14.8217964172363", id="valid_velocity"),
        pytest.param(V2_NO_VELOCITY_SERVICE_INFO, STATE_UNKNOWN, id="invalid_velocity"),
    ],
)
async def test_specific_gravity_velocity_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    service_info: BluetoothServiceInfo,
    expected_state: str,
) -> None:
    """Test the specific gravity velocity sensor from a v2 payload."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=RAPT_MAC,
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    inject_bluetooth_service_info(hass, service_info)
    await hass.async_block_till_done()
    assert len(hass.states.async_all()) == 4

    velocity_sensor = hass.states.get(VELOCITY_ENTITY_ID)
    assert velocity_sensor is not None
    assert velocity_sensor.state == expected_state
    assert (
        velocity_sensor.attributes[EntityStateAttribute.FRIENDLY_NAME]
        == "RAPT Pill 0666 Specific Gravity Velocity"
    )
    assert (
        velocity_sensor.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )
    assert (
        velocity_sensor.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == "SG points/day"
    )

    entity_entry = entity_registry.async_get(VELOCITY_ENTITY_ID)
    assert entity_entry is not None
    assert entity_entry.translation_key == "specific_gravity_velocity"
    assert entity_entry.options["sensor"]["suggested_display_precision"] == 1

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
