"""Tests for the sensors HomeKit links from the same device."""

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.homekit.linked_sensors import async_device_lookup
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er


@pytest.mark.parametrize(
    ("unique_only", "expected"),
    [
        pytest.param(True, {}, id="exactly_one"),
        pytest.param(
            False,
            {("sensor", SensorDeviceClass.BATTERY): "sensor.test_battery_2"},
            id="last_one",
        ),
    ],
)
async def test_two_of_a_kind(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    unique_only: bool,
    expected: dict[tuple[str, str], str],
) -> None:
    """Test a device with two batteries links one only for older entries."""
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={("test", "device")}
    )
    for unique_id in ("battery_1", "battery_2"):
        entity_registry.async_get_or_create(
            "sensor",
            "test",
            unique_id,
            device_id=device.id,
            original_device_class=SensorDeviceClass.BATTERY,
            suggested_object_id=f"test_{unique_id}",
        )

    assert async_device_lookup(entity_registry, device.id, unique_only) == expected
