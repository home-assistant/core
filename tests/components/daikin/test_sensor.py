"""Tests for Daikin sensors."""

from datetime import timedelta
from unittest.mock import patch

from aiohttp.web_exceptions import HTTPForbidden
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.daikin.const import DOMAIN, KEY_MAC, TIMEOUT_SEC
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import ZoneDevice, configure_zone_device


async def _async_setup_daikin(
    hass: HomeAssistant, zone_device: ZoneDevice
) -> MockConfigEntry:
    """Set up a Daikin config entry with a mocked library device."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=zone_device.mac,
        data={CONF_HOST: "127.0.0.1", KEY_MAC: zone_device.mac},
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_monitor_data_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    zone_device: ZoneDevice,
) -> None:
    """Test the diagnostic sensors of units reporting monitor data."""
    zone_device.enable_monitor_data.return_value = True
    zone_device.support_heat_exchanger_temperature = True
    zone_device.support_fan_speed = True
    zone_device.heat_exchanger_temperature = 49.5
    zone_device.fan_speed = 116

    with patch("homeassistant.components.daikin.PLATFORMS", [Platform.SENSOR]):
        config_entry = await _async_setup_daikin(hass, zone_device)

    zone_device.enable_monitor_data.assert_awaited_once()
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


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


async def test_monitor_data_forbidden(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    zone_device: ZoneDevice,
) -> None:
    """Test the unit is still set up if the adapter refuses the monitor data."""
    zone_device.enable_monitor_data.side_effect = HTTPForbidden

    config_entry = await _async_setup_daikin(hass, zone_device)

    assert config_entry.state is ConfigEntryState.LOADED
    zone_device.enable_monitor_data.assert_awaited_once()
    for key in ("heat_exchanger_temperature", "fan_speed"):
        assert (
            entity_registry.async_get_entity_id(
                SENSOR_DOMAIN, DOMAIN, f"{zone_device.mac}-{key}"
            )
            is None
        )


async def test_outside_temperature_while_off(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    zone_device: ZoneDevice,
) -> None:
    """Test the monitor data provides the outside temperature while the unit is off."""

    async def _enable_monitor_data() -> bool:
        zone_device.support_outside_temperature = True
        zone_device.outside_temperature = 12.0
        return True

    configure_zone_device(zone_device, zones=[["Living", "1", 22]], mode="off")
    zone_device.outside_temperature = None
    zone_device.enable_monitor_data.side_effect = _enable_monitor_data

    await _async_setup_daikin(hass, zone_device)

    entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, f"{zone_device.mac}-outside_temperature"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == "12.0"

    zone_device.outside_temperature = 11.5
    freezer.tick(timedelta(seconds=TIMEOUT_SEC))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == "11.5"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(("energy", "state"), [(1.234, "1.23"), (None, STATE_UNKNOWN)])
async def test_compressor_energy_today(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    zone_device: ZoneDevice,
    energy: float | None,
    state: str,
) -> None:
    """Test the compressor energy of today, also when the unit reports none."""
    zone_device.support_energy_consumption = True
    zone_device.today_total_energy_consumption = energy

    with patch("homeassistant.components.daikin.PLATFORMS", [Platform.SENSOR]):
        await _async_setup_daikin(hass, zone_device)

    entity_id = entity_registry.async_get_entity_id(
        SENSOR_DOMAIN, DOMAIN, f"{zone_device.mac}-total_energy_today"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == state
