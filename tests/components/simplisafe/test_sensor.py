"""Define tests for SimpliSafe sensor entities."""

from copy import deepcopy
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    load_json_object_fixture,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util.json import JsonObjectType

from .conftest import SYSTEM_ID

CAMERA_BATTERY_ENTITY_ID = "sensor.camera_camera_battery"


def _subscription_with_camera_battery(
    readings: list[list[int]],
) -> dict[int, JsonObjectType]:
    """Return subscription data whose camera reports these battery readings."""
    data = deepcopy(load_json_object_fixture("subscription_data.json", "simplisafe"))
    camera = data["location"]["system"]["cameras"][0]
    camera["cameraSettings"]["admin"]["battery"] = readings
    return {SYSTEM_ID: data}


@pytest.fixture(name="data_subscription")
def data_subscription_fixture() -> dict[int, JsonObjectType]:
    """Define subscription data for a battery-powered camera.

    The readings are deliberately out of order, as the newest one must be used.
    """
    return _subscription_with_camera_battery(
        [[1791363667, 76], [1791450067, 74], [1791277267, 78]]
    )


async def _async_setup_sensors(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Set up only the sensor platform."""
    with patch("homeassistant.components.simplisafe.PLATFORMS", [Platform.SENSOR]):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "patch_simplisafe_api")
async def test_sensor_entities(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test that all sensor entities are created."""
    await _async_setup_sensors(hass, config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.mark.usefixtures("patch_simplisafe_api")
async def test_camera_battery_uses_newest_reading(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test that the camera battery sensor reports the newest reading."""
    await _async_setup_sensors(hass, config_entry)

    state = hass.states.get(CAMERA_BATTERY_ENTITY_ID)
    assert state is not None
    assert state.state == "74"


@pytest.mark.parametrize(
    "data_subscription",
    [
        _subscription_with_camera_battery([]),
        _subscription_with_camera_battery([["not", "valid", "reading"]]),
    ],
)
@pytest.mark.usefixtures("patch_simplisafe_api")
async def test_no_camera_battery_without_readings(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test that cameras without battery readings get no battery sensor."""
    await _async_setup_sensors(hass, config_entry)

    assert hass.states.get(CAMERA_BATTERY_ENTITY_ID) is None
