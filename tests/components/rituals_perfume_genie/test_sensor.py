"""Tests for the Rituals Perfume Genie sensor platform."""

import pytest

from homeassistant.components.rituals_perfume_genie.sensor import SensorDeviceClass
from homeassistant.components.sensor import (
    SensorEntityCapabilityAttribute,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    STATE_UNKNOWN,
    EntityCategory,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .common import (
    init_integration,
    mock_config_entry,
    mock_diffuser,
    mock_diffuser_v1_battery_cartridge,
    mock_diffuser_v3_no_battery_no_fill,
)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors_diffuser_v1_battery_cartridge(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test the creation and values of the Rituals Perfume Genie sensors."""
    config_entry = mock_config_entry(unique_id="id_123_sensor_test_diffuser_v1")
    diffuser = mock_diffuser_v1_battery_cartridge()
    await init_integration(hass, config_entry, [diffuser])
    hublot = diffuser.hublot

    state = hass.states.get("sensor.genie_perfume")
    assert state
    assert state.state == diffuser.perfume

    entry = entity_registry.async_get("sensor.genie_perfume")
    assert entry
    assert entry.unique_id == f"{hublot}-perfume"

    state = hass.states.get("sensor.genie_fill")
    assert state
    assert state.state == "95"
    assert state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT) == PERCENTAGE
    assert (
        state.attributes.get(SensorEntityCapabilityAttribute.STATE_CLASS)
        == SensorStateClass.MEASUREMENT
    )

    entry = entity_registry.async_get("sensor.genie_fill")
    assert entry
    assert entry.unique_id == f"{hublot}-fill"

    state = hass.states.get("sensor.genie_battery")
    assert state
    assert state.state == str(diffuser.battery_percentage)
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == SensorDeviceClass.BATTERY
    )
    assert state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT) == PERCENTAGE

    entry = entity_registry.async_get("sensor.genie_battery")
    assert entry
    assert entry.unique_id == f"{hublot}-battery_percentage"
    assert entry.entity_category == EntityCategory.DIAGNOSTIC

    state = hass.states.get("sensor.genie_wi_fi_signal")
    assert state
    assert state.state == str(diffuser.wifi_percentage)
    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) is None
    assert state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT) == PERCENTAGE

    entry = entity_registry.async_get("sensor.genie_wi_fi_signal")
    assert entry
    assert entry.unique_id == f"{hublot}-wifi_percentage"
    assert entry.entity_category == EntityCategory.DIAGNOSTIC


async def test_sensors_diffuser_v3_no_fill(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test that a Genie 3.0 without fill sensor data does not create a fill entity."""
    config_entry = mock_config_entry(unique_id="id_123_sensor_test_diffuser_v3")
    diffuser = mock_diffuser_v3_no_battery_no_fill()
    await init_integration(hass, config_entry, [diffuser])

    assert hass.states.get("sensor.genie_v3_fill") is None
    assert entity_registry.async_get("sensor.genie_v3_fill") is None

    state = hass.states.get("sensor.genie_v3_perfume")
    assert state
    assert state.state == diffuser.perfume


async def test_sensors_no_cartridge(hass: HomeAssistant) -> None:
    """Test the perfume and fill are unknown without a cartridge."""
    config_entry = mock_config_entry(unique_id="id_123_sensor_test_no_cartridge")
    await init_integration(
        hass,
        config_entry,
        [
            mock_diffuser(
                hublot="lot123",
                has_cartridge=False,
                perfume="Cartridge is not loaded",
                fill="No measurement available",
                fill_raw="-1",
            )
        ],
    )

    state = hass.states.get("sensor.genie_perfume")
    assert state
    assert state.state == STATE_UNKNOWN

    state = hass.states.get("sensor.genie_fill")
    assert state
    assert state.state == STATE_UNKNOWN
