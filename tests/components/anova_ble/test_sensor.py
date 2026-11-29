"""Test the Anova BLE sensors."""

from dataclasses import replace
from unittest.mock import MagicMock

from pyanova_ble import AnovaStatus
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration
from .conftest import RUNNING_STATE, STOPPED_STATE

STATUS_ENTITY_ID = "sensor.anova_status"


@pytest.fixture
def platforms() -> list[Platform]:
    """Only set up the sensor platform."""
    return [Platform.SENSOR]


async def test_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_anova: MagicMock,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the sensors match the snapshot."""
    mock_anova.async_get_state.return_value = RUNNING_STATE
    await setup_integration(hass, mock_config_entry)
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        pytest.param(AnovaStatus.LOW_WATER, "low_water", id="low_water"),
        pytest.param(AnovaStatus.POWER_LOSS, "power_loss", id="power_loss"),
        pytest.param(AnovaStatus.HEATER_ERROR, "heater_error", id="heater_error"),
        pytest.param(
            AnovaStatus.USER_CHANGE_PARAMETER,
            "user_change_parameter",
            id="user_change_parameter",
        ),
        pytest.param(None, STATE_UNKNOWN, id="unknown"),
    ],
)
async def test_status(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_anova: MagicMock,
    status: AnovaStatus | None,
    expected: str,
) -> None:
    """Test alarms and statuses the library does not know."""
    mock_anova.async_get_state.return_value = replace(STOPPED_STATE, status=status)
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(STATUS_ENTITY_ID).state == expected
