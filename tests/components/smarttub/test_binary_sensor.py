"""Test the SmartTub binary sensor platform."""

from collections.abc import Generator
from unittest.mock import MagicMock, create_autospec, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
import smarttub
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_OFF, STATE_ON, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util


@pytest.fixture(autouse=True)
def platforms() -> Generator[None]:
    """Limit the loaded platforms to binary_sensor."""
    with patch("homeassistant.components.smarttub.PLATFORMS", [Platform.BINARY_SENSOR]):
        yield


async def test_binary_sensors(spa, setup_entry, hass: HomeAssistant) -> None:
    """Test simple binary sensors."""

    entity_id = f"binary_sensor.{spa.brand}_{spa.model}_online"
    state = hass.states.get(entity_id)
    # disabled by default
    assert state is None

    entity_id = f"binary_sensor.{spa.brand}_{spa.model}_error"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_OFF


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_reminders(
    setup_entry,
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    config_entry: MockConfigEntry,
) -> None:
    """Test the reminder sensor."""
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


@pytest.fixture
def mock_error(spa):
    """Mock error."""
    error = create_autospec(smarttub.SpaError, instance=True)
    error.code = 11
    error.title = "Flow Switch Stuck Open"
    error.description = None
    error.active = True
    error.created_at = dt_util.utcnow()
    error.updated_at = dt_util.utcnow()
    error.error_type = "TUB_ERROR"
    return error


async def test_error(
    spa: MagicMock,
    spa_state: smarttub.SpaStateFull,
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_error: MagicMock,
) -> None:
    """Test the error sensor."""

    spa.get_errors.return_value = [mock_error]
    spa_state.error_code = mock_error.code

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = f"binary_sensor.{spa.brand}_{spa.model}_error"
    state = hass.states.get(entity_id)
    assert state is not None

    assert state.state == STATE_ON
    assert state.attributes["error_code"] == 11


async def test_error_matches_current_code(
    spa: MagicMock,
    spa_state: smarttub.SpaStateFull,
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_error: MagicMock,
) -> None:
    """Test details come from the entry matching the current status code."""

    older_error = create_autospec(smarttub.SpaError, instance=True)
    older_error.code = 1002
    older_error.title = "AC POWER DISCONNECTED"
    older_error.description = None
    older_error.active = True
    older_error.created_at = dt_util.utcnow()
    older_error.updated_at = dt_util.utcnow()
    older_error.error_type = "SYS_ERROR"

    spa.get_errors.return_value = [older_error, mock_error]
    spa_state.error_code = mock_error.code

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(f"binary_sensor.{spa.brand}_{spa.model}_error")
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes["error_code"] == mock_error.code
    assert state.attributes["error_title"] == mock_error.title


async def test_error_history_ignored(
    spa: MagicMock,
    spa_state: smarttub.SpaStateFull,
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_error: MagicMock,
) -> None:
    """Test a stale error in the errors list does not trigger the sensor."""

    spa.get_errors.return_value = [mock_error]
    spa_state.error_code = 0

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(f"binary_sensor.{spa.brand}_{spa.model}_error")
    assert state is not None
    assert state.state == STATE_OFF
    assert "error_code" not in state.attributes


async def test_error_without_history_entry(
    spa: MagicMock,
    spa_state: smarttub.SpaStateFull,
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test the sensor is on, with only the code, when no history entry matches."""

    spa.get_errors.return_value = []
    spa_state.error_code = 42

    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(f"binary_sensor.{spa.brand}_{spa.model}_error")
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes["error_code"] == 42
    assert "error_title" not in state.attributes


async def test_snooze_reminder(spa, setup_entry, hass: HomeAssistant) -> None:
    """Test snoozing a reminder."""

    entity_id = f"binary_sensor.{spa.brand}_{spa.model}_myfilter_reminder"
    reminder = spa.get_reminders.return_value[0]
    days = 30

    await hass.services.async_call(
        "smarttub",
        "snooze_reminder",
        {
            "entity_id": entity_id,
            "days": days,
        },
        blocking=True,
    )

    reminder.snooze.assert_called_with(days)


async def test_reset_reminder(spa, setup_entry, hass: HomeAssistant) -> None:
    """Test snoozing a reminder."""

    entity_id = f"binary_sensor.{spa.brand}_{spa.model}_myfilter_reminder"
    reminder = spa.get_reminders.return_value[0]
    days = 180

    await hass.services.async_call(
        "smarttub",
        "reset_reminder",
        {
            "entity_id": entity_id,
            "days": days,
        },
        blocking=True,
    )

    reminder.reset.assert_called_with(days)


async def test_cover_sensor(hass: HomeAssistant, spa, setup_entry) -> None:
    """Test cover sensor."""

    entity_id = f"binary_sensor.{spa.brand}_{spa.model}_cover_sensor"

    state = hass.states.get(entity_id)
    assert state is not None

    assert state.state == STATE_OFF  # closed
