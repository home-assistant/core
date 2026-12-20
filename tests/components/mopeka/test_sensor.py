"""Test the Mopeka sensors."""

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.mopeka.const import DOMAIN
from homeassistant.components.sensor import SensorEntityCapabilityAttribute
from homeassistant.const import (
    STATE_UNKNOWN,
    EntityStateAttribute,
    UnitOfLength,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import (
    PRO_200B_SERVICE_INFO,
    PRO_GOOD_SIGNAL_SERVICE_INFO,
    PRO_SERVICE_INFO,
    PRO_UNUSABLE_SIGNAL_SERVICE_INFO,
)


async def test_sensors_unusable_signal(hass: HomeAssistant) -> None:
    """Test setting up creates the sensors when there is unusable signal."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="aa:bb:cc:dd:ee:ff",
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all("sensor")) == 0
    inject_bluetooth_service_info(hass, PRO_UNUSABLE_SIGNAL_SERVICE_INFO)
    await hass.async_block_till_done()
    assert len(hass.states.async_all("sensor")) == 4

    temp_sensor = hass.states.get("sensor.pro_plus_eeff_temperature")
    temp_sensor_attrs = temp_sensor.attributes
    assert temp_sensor.state == "30"
    assert (
        temp_sensor_attrs[EntityStateAttribute.FRIENDLY_NAME]
        == "Pro Plus EEFF Temperature"
    )
    assert (
        temp_sensor_attrs[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    assert (
        temp_sensor_attrs[SensorEntityCapabilityAttribute.STATE_CLASS] == "measurement"
    )

    tank_sensor = hass.states.get("sensor.pro_plus_eeff_tank_level")
    tank_sensor_attrs = tank_sensor.attributes
    assert tank_sensor.state == STATE_UNKNOWN
    assert (
        tank_sensor_attrs[EntityStateAttribute.FRIENDLY_NAME]
        == "Pro Plus EEFF Tank Level"
    )
    assert (
        tank_sensor_attrs[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfLength.MILLIMETERS
    )
    assert (
        tank_sensor_attrs[SensorEntityCapabilityAttribute.STATE_CLASS] == "measurement"
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_sensors_poor_signal(hass: HomeAssistant) -> None:
    """Test setting up creates the sensors when there is poor signal."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="aa:bb:cc:dd:ee:ff",
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all("sensor")) == 0
    inject_bluetooth_service_info(hass, PRO_SERVICE_INFO)
    await hass.async_block_till_done()
    assert len(hass.states.async_all("sensor")) == 4

    temp_sensor = hass.states.get("sensor.pro_plus_eeff_temperature")
    temp_sensor_attrs = temp_sensor.attributes
    assert temp_sensor.state == "30"
    assert (
        temp_sensor_attrs[EntityStateAttribute.FRIENDLY_NAME]
        == "Pro Plus EEFF Temperature"
    )
    assert (
        temp_sensor_attrs[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    assert (
        temp_sensor_attrs[SensorEntityCapabilityAttribute.STATE_CLASS] == "measurement"
    )

    tank_sensor = hass.states.get("sensor.pro_plus_eeff_tank_level")
    tank_sensor_attrs = tank_sensor.attributes
    assert tank_sensor.state == "0"
    assert (
        tank_sensor_attrs[EntityStateAttribute.FRIENDLY_NAME]
        == "Pro Plus EEFF Tank Level"
    )
    assert (
        tank_sensor_attrs[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfLength.MILLIMETERS
    )
    assert (
        tank_sensor_attrs[SensorEntityCapabilityAttribute.STATE_CLASS] == "measurement"
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors_good_signal(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test setting up creates the sensors when there is good signal."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="aa:bb:cc:dd:ee:ff",
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all("sensor")) == 0
    inject_bluetooth_service_info(hass, PRO_GOOD_SIGNAL_SERVICE_INFO)
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors_pro_200b(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the Pro-200B."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="aa:bb:cc:dd:ee:ff",
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_all("sensor")) == 0
    inject_bluetooth_service_info(hass, PRO_200B_SERVICE_INFO)
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
