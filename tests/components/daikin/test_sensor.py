"""Tests for Daikin sensors."""

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.daikin.const import DOMAIN, KEY_MAC
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.const import CONF_HOST, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import ZoneDevice


async def _async_setup_daikin(hass: HomeAssistant, zone_device: ZoneDevice) -> None:
    """Set up a Daikin config entry with a mocked library device."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=zone_device.mac,
        data={CONF_HOST: "127.0.0.1", KEY_MAC: zone_device.mac},
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("key", "attribute", "value"),
    [
        ("heat_exchanger_temperature", "heat_exchanger_temperature", 49.5),
        ("fan_speed", "fan_speed", 116),
    ],
)
async def test_monitor_data_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    zone_device: ZoneDevice,
    key: str,
    attribute: str,
    value: float,
) -> None:
    """Test the diagnostic sensors of units reporting monitor data."""
    zone_device.enable_monitor_data.return_value = True
    zone_device.support_heat_exchanger_temperature = True
    zone_device.support_fan_speed = True
    setattr(zone_device, attribute, value)

    await _async_setup_daikin(hass, zone_device)

    zone_device.enable_monitor_data.assert_awaited_once()
    entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, f"{zone_device.mac}-{key}"
    )
    assert entity_id is not None
    entry = entity_registry.async_get(entity_id)
    assert entry.entity_category is EntityCategory.DIAGNOSTIC
    assert entry.disabled_by is None
    assert float(hass.states.get(entity_id).state) == value


@pytest.mark.parametrize("key", ["heat_exchanger_temperature", "fan_speed"])
async def test_monitor_data_sensors_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    zone_device: ZoneDevice,
    key: str,
) -> None:
    """Test the diagnostic sensors are disabled by default."""
    zone_device.support_heat_exchanger_temperature = True
    zone_device.support_fan_speed = True
    zone_device.heat_exchanger_temperature = 49.5
    zone_device.fan_speed = 116

    await _async_setup_daikin(hass, zone_device)

    entry = entity_registry.async_get(
        entity_registry.async_get_entity_id(
            SENSOR_DOMAIN, DOMAIN, f"{zone_device.mac}-{key}"
        )
    )
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


@pytest.mark.parametrize("key", ["heat_exchanger_temperature", "fan_speed"])
async def test_no_monitor_data_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    zone_device: ZoneDevice,
    key: str,
) -> None:
    """Test units without monitor data get no diagnostic sensors."""
    await _async_setup_daikin(hass, zone_device)

    zone_device.enable_monitor_data.assert_awaited_once()
    assert (
        entity_registry.async_get_entity_id(
            SENSOR_DOMAIN, DOMAIN, f"{zone_device.mac}-{key}"
        )
        is None
    )
