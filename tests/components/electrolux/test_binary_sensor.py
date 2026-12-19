"""Binary sensor tests of Electrolux integration."""

from collections.abc import Generator
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_OFF, STATE_ON, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import get_appliance_id, setup_integration


@pytest.fixture(autouse=True)
def override_platforms() -> Generator[None]:
    """Override PLATFORMS."""
    with patch(
        "homeassistant.components.electrolux.PLATFORMS", [Platform.BINARY_SENSOR]
    ):
        yield


@pytest.mark.usefixtures("appliances")
async def test_binary_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test states of the sensor."""
    await setup_integration(hass, mock_config_entry)
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize("appliance_fixture", ["aeg_tumble_dryer"])
@pytest.mark.usefixtures("appliances")
async def test_alert_sensors_follow_reported_alerts(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the alert sensors follow the alerts the appliance pushes."""
    await setup_integration(hass, mock_config_entry)

    water_container = "binary_sensor.aeg_dryer_empty_water_container"
    check_door = "binary_sensor.aeg_dryer_check_door"
    assert (state := hass.states.get(water_container))
    assert state.state == STATE_ON
    assert (state := hass.states.get(check_door))
    assert state.state == STATE_OFF

    coordinator = mock_config_entry.runtime_data.coordinators[
        get_appliance_id("aeg_tumble_dryer")
    ]
    coordinator.callback_handle_event(
        {
            "property": "alerts",
            "value": [
                {
                    "severity": "WARNING",
                    "acknowledgeStatus": "NOT_NEEDED",
                    "code": "CHECK_DOOR",
                }
            ],
        }
    )
    await hass.async_block_till_done()

    assert (state := hass.states.get(water_container))
    assert state.state == STATE_OFF
    assert (state := hass.states.get(check_door))
    assert state.state == STATE_ON
