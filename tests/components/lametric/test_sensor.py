"""Tests for the LaMetric sensor platform."""

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.lametric.const import DOMAIN
from homeassistant.const import EntityStateAttribute, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

pytestmark = pytest.mark.usefixtures(
    "entity_registry_enabled_by_default", "init_integration"
)


@pytest.mark.parametrize("init_integration", [Platform.SENSOR], indirect=True)
async def test_wifi_signal(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the LaMetric Wi-Fi sensor."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)

    entry = entity_registry.async_get("sensor.frenck_s_lametric_wi_fi_signal")
    assert entry
    assert entry.device_id

    device = device_registry.async_get(entry.device_id)
    assert device
    assert device.configuration_url == "https://127.0.0.1/"
    assert device.connections == {
        (dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:dd:ee:ff"),
        (dr.CONNECTION_BLUETOOTH, "aa:bb:cc:dd:ee:ee"),
    }
    assert device.entry_type is None
    assert device.hw_version is None
    assert device.identifiers == {(DOMAIN, "SA110405124500W00BS9")}
    assert device.manufacturer == "LaMetric Inc."
    assert device.name == "Frenck's LaMetric"
    assert device.serial_number == "SA110405124500W00BS9"
    assert device.sw_version == "2.2.2"


async def test_current_app(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the LaMetric current app sensor."""
    state = hass.states.get("sensor.frenck_s_lametric_current_app")
    assert state
    assert (
        state.attributes.get(EntityStateAttribute.FRIENDLY_NAME)
        == "Frenck's LaMetric Current app"
    )
    assert state.state == "Clock"
    entry = entity_registry.async_get(state.entity_id)
    assert entry
    assert entry.device_id
    assert entry.entity_category is None
    assert entry.unique_id == "SA110405124500W00BS9-current_app"
