"""Test AirVisual Pro sensors."""

from unittest.mock import Mock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.airvisual_pro.const import DOMAIN
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util.json import JsonObjectType

COMMON_KEYS = {
    "air_quality_index",
    "battery_level",
    "carbon_dioxide",
    "humidity",
    "outdoor_air_quality_index",
    "particulate_matter_2_5",
    "temperature",
    "voc",
}


@pytest.fixture
def partial_node_data(data: JsonObjectType) -> JsonObjectType:
    """Return data of an original Node that omits some of the values."""
    status = {k: v for k, v in data["status"].items() if k != "mac_address"}
    measurements = {
        k: v for k, v in data["measurements"].items() if k not in ("pm0_1", "pm1_0")
    }
    return {
        **data,
        "measurements": measurements,
        "status": {**status, "model": "10"},
    }


async def _setup(hass: HomeAssistant, config_entry: MockConfigEntry, pro: Mock) -> None:
    """Set up the integration with its sensors."""
    with patch("homeassistant.components.airvisual_pro.NodeSamba", return_value=pro):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()


def _assert_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    config_entry_id: str,
    keys: set[str],
) -> None:
    """Assert exactly these sensors are registered, and that they all have a value."""
    entries = er.async_entries_for_config_entry(entity_registry, config_entry_id)
    assert {entry.unique_id for entry in entries} == {f"XXXXXXX_{key}" for key in keys}
    states = [hass.states.get(entry.entity_id) for entry in entries]
    assert all(
        state and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
        for state in states
    )


async def test_pro_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    config_entry: MockConfigEntry,
    pro: Mock,
) -> None:
    """Test the Pro gets every sensor."""
    await _setup(hass, config_entry, pro)

    _assert_sensors(
        hass,
        entity_registry,
        config_entry.entry_id,
        {*COMMON_KEYS, "particulate_matter_0_1", "particulate_matter_1_0"},
    )


async def test_node_with_partial_data(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    config_entry: MockConfigEntry,
    pro: Mock,
    partial_node_data: JsonObjectType,
) -> None:
    """Test a Node that omits the MAC address, PM0.1 and PM1.0."""
    pro.async_get_latest_measurements.return_value = partial_node_data
    await _setup(hass, config_entry, pro)

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "XXXXXXX"), config_entry.entry_id
    )
    assert device_entry
    assert device_entry.connections == set()
    _assert_sensors(hass, entity_registry, config_entry.entry_id, COMMON_KEYS)
