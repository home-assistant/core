"""Tests Starlink binary sensors."""

from copy import deepcopy
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util.json import JsonArrayType

from . import STATUS_DATA_FIXTURE, setup_integration

# Alerts that a dish which does not support roaming stops reporting. The
# library builds the alert dict from the fields the dish actually sends, so
# these keys are simply absent instead of being False.
MISSING_ALERTS = (
    "alert_roaming",
    "alert_unexpected_location",
    "alert_is_power_save_idle",
)


def _status_without_missing_alerts() -> JsonArrayType:
    """Return status data where the dish omits the missing alerts."""
    status_data = deepcopy(STATUS_DATA_FIXTURE)
    for alert in MISSING_ALERTS:
        del status_data[2][alert]
    return status_data


def _status_with_motors_stuck() -> JsonArrayType:
    """Return status data where the dish reports stuck motors."""
    status_data = _status_without_missing_alerts()
    status_data[2]["alert_motors_stuck"] = True
    return status_data


@pytest.mark.parametrize(
    "entity_id",
    [
        "binary_sensor.starlink_roaming_mode",
        "binary_sensor.starlink_unexpected_location",
        "binary_sensor.starlink_sleep",
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_alert_reported_by_dish(hass: HomeAssistant, entity_id: str) -> None:
    """Test that an alert the dish reports is used as the state."""
    assert hass.states.get(entity_id).state == STATE_OFF


@pytest.mark.parametrize(
    "status_data",
    [pytest.param(_status_without_missing_alerts(), id="alerts_not_reported")],
    indirect=True,
)
@pytest.mark.parametrize(
    "entity_id",
    [
        "binary_sensor.starlink_roaming_mode",
        "binary_sensor.starlink_unexpected_location",
        "binary_sensor.starlink_sleep",
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_alert_not_reported_by_dish(hass: HomeAssistant, entity_id: str) -> None:
    """Test that an alert the dish omits is unknown instead of raising."""
    assert hass.states.get(entity_id).state == STATE_UNKNOWN


@pytest.mark.parametrize(
    "status_data",
    [pytest.param(_status_with_motors_stuck(), id="motors_stuck")],
    indirect=True,
)
@pytest.mark.usefixtures("init_integration")
async def test_remaining_alerts_unaffected(hass: HomeAssistant) -> None:
    """Test that alerts the dish still reports keep working."""
    assert hass.states.get("binary_sensor.starlink_motors_stuck").state == "on"
    assert hass.states.get("binary_sensor.starlink_thermal_throttle").state == STATE_OFF


async def test_all_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test all binary sensor entities."""
    with patch("homeassistant.components.starlink.PLATFORMS", [Platform.BINARY_SENSOR]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


NEW_ALERTS = pytest.mark.parametrize(
    ("alert", "entity_id"),
    [
        pytest.param(
            "alert_lower_signal_than_predicted",
            "binary_sensor.starlink_signal_lower_than_predicted",
            id="lower_signal_than_predicted",
        ),
        pytest.param(
            "alert_thermal_shutdown",
            "binary_sensor.starlink_thermal_shutdown",
            id="thermal_shutdown",
        ),
        pytest.param(
            "alert_power_supply_thermal_throttle",
            "binary_sensor.starlink_power_supply_thermal_throttle",
            id="power_supply_thermal_throttle",
        ),
    ],
)


@NEW_ALERTS
@pytest.mark.parametrize(
    ("alert_value", "expected_state"),
    [
        pytest.param(True, STATE_ON, id="on"),
        pytest.param(False, STATE_OFF, id="off"),
        pytest.param(None, STATE_UNKNOWN, id="not_reported"),
    ],
)
async def test_alerts(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    status_data: JsonArrayType,
    alert: str,
    entity_id: str,
    alert_value: bool | None,
    expected_state: str,
) -> None:
    """Test the signal and thermal alerts, including a dish that omits them."""
    if alert_value is None:
        del status_data[2][alert]
    else:
        status_data[2][alert] = alert_value
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(entity_id).state == expected_state
