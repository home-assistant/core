"""Tests for the sensors provided by the Pure Energie integration."""

from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.pure_energie.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er


async def test_sensors(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the Pure Energie - SmartBridge sensors."""
    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)

    entry = entity_registry.async_get("sensor.home_power_flow")
    assert entry
    assert entry.device_id
    device_entry = device_registry.async_get(entry.device_id)
    assert device_entry
    assert device_entry.identifiers == {(DOMAIN, "aabbccddeeff")}
    assert device_entry.name == "home"
    assert device_entry.manufacturer == "NET2GRID"
    assert device_entry.model == "SBWF3102"
    assert device_entry.sw_version == "1.6.16"
