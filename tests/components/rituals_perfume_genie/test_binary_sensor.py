"""Tests for the Rituals Perfume Genie binary sensor platform."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    EntityCategory,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .common import (
    init_integration,
    mock_config_entry,
    mock_diffuser_v1_battery_cartridge,
    mock_diffuser_v2_no_battery_no_cartridge,
)


async def test_binary_sensors(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test the creation and values of the Rituals Perfume Genie binary sensor."""
    config_entry = mock_config_entry(unique_id="binary_sensor_test_diffuser_v1")
    diffuser = mock_diffuser_v1_battery_cartridge()
    await init_integration(hass, config_entry, [diffuser])
    hublot = diffuser.hublot

    state = hass.states.get("binary_sensor.genie_charging")
    assert state
    assert state.state == STATE_ON
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == BinarySensorDeviceClass.BATTERY_CHARGING
    )

    entry = entity_registry.async_get("binary_sensor.genie_charging")
    assert entry
    assert entry.unique_id == f"{hublot}-charging"
    assert entry.entity_category == EntityCategory.DIAGNOSTIC


async def test_cartridge(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test the cartridge binary sensor, with and without a cartridge."""
    config_entry = mock_config_entry(unique_id="binary_sensor_test_cartridge")
    await init_integration(
        hass,
        config_entry,
        [
            mock_diffuser_v1_battery_cartridge(),
            mock_diffuser_v2_no_battery_no_cartridge(),
        ],
    )

    state = hass.states.get("binary_sensor.genie_cartridge")
    assert state
    assert state.state == STATE_ON

    entry = entity_registry.async_get("binary_sensor.genie_cartridge")
    assert entry
    assert entry.unique_id == "lot123v1-cartridge"
    assert entry.entity_category == EntityCategory.DIAGNOSTIC

    state = hass.states.get("binary_sensor.genie_v2_cartridge")
    assert state
    assert state.state == STATE_OFF
