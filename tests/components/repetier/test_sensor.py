"""Tests for the Repetier-Server sensor platform."""

from datetime import UTC, datetime
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import MockRepetierClient, make_printer_payload

MK4_JOB_END_ENTITY_ID = "sensor.prusa_mk4_job_end"
VORON_STATUS_ENTITY_ID = "sensor.voron_v0_status"
VORON_JOB_NAME_ENTITY_ID = "sensor.voron_v0_job_name"
VORON_EXTRUDER_TEMP_ENTITY_ID = "sensor.voron_v0_extruder_1_temperature"
ENDER_STATUS_ENTITY_ID = "sensor.ender_3_status"


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_repetier_client")
async def test_sensors_snapshot(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test all Repetier-Server sensor entities and states via snapshot."""
    freezer.move_to(datetime(2023, 11, 14, 22, 40, 44, tzinfo=UTC))
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_printer_state_transitions_and_dynamic_heaters(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_repetier_client: MockRepetierClient,
    mock_printers_data: list[dict[str, Any]],
) -> None:
    """Test paused, offline, idle unknown, and dynamically discovered heater states."""
    mock_printers_data[1]["online"] = 0
    mock_printers_data[1]["extruder"] = []
    mock_printers_data[1]["heatedBeds"] = []
    mock_printers_data[1]["heatedChambers"] = []

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.is_state(VORON_STATUS_ENTITY_ID, "off")
    assert hass.states.is_state(VORON_JOB_NAME_ENTITY_ID, STATE_UNAVAILABLE)
    assert hass.states.get(VORON_EXTRUDER_TEMP_ENTITY_ID) is None

    mock_printers_data[0]["paused"] = True
    mock_printers_data[1]["online"] = 1
    mock_printers_data[1]["extruder"] = [
        {"error": 0, "output": 0.0, "tempRead": 24.5, "tempSet": 0.0}
    ]
    mock_printers_data[1]["heatedBeds"] = [
        {"error": 0, "output": 0.0, "tempRead": 23.0, "tempSet": 0.0}
    ]
    mock_printers_data[1]["heatedChambers"] = []

    mock_repetier_client.push_update()
    await hass.async_block_till_done()

    assert hass.states.is_state("sensor.prusa_mk4_status", "paused")
    assert hass.states.is_state(VORON_STATUS_ENTITY_ID, "idle")
    assert hass.states.is_state(VORON_JOB_NAME_ENTITY_ID, STATE_UNKNOWN)
    assert hass.states.is_state(VORON_EXTRUDER_TEMP_ENTITY_ID, "24.5")

    mock_printers_data[1]["online"] = 0
    mock_repetier_client.push_update()
    await hass.async_block_till_done()

    assert hass.states.is_state(VORON_EXTRUDER_TEMP_ENTITY_ID, STATE_UNAVAILABLE)


async def test_dynamic_printer_addition(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_repetier_client: MockRepetierClient,
    mock_printers_data: list[dict[str, Any]],
) -> None:
    """Test newly added printers on Repetier-Server get entities automatically."""
    mock_printers_data.pop(1)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(ENDER_STATUS_ENTITY_ID) is None

    mock_printers_data.append(
        make_printer_payload(
            "ender_3",
            "Ender 3",
            extruder=[{"error": 0, "output": 0.0, "tempRead": 21.0, "tempSet": 0.0}],
        )
    )

    mock_repetier_client.push_update()
    await hass.async_block_till_done()

    assert hass.states.is_state(ENDER_STATUS_ENTITY_ID, "idle")

    # Disconnect leaves entity discovery untouched.
    mock_repetier_client.connected = False
    mock_repetier_client.push_update()
    await hass.async_block_till_done()
    assert hass.states.is_state(ENDER_STATUS_ENTITY_ID, STATE_UNAVAILABLE)


@pytest.mark.parametrize(
    ("print_time_delta", "expected_end"),
    [
        pytest.param(60.0, "2023-11-14T23:13:20+00:00", id="jitter_ignored"),
        pytest.param(300.0, "2023-11-14T23:18:20+00:00", id="significant_change"),
    ],
)
async def test_job_end_ignores_small_variance(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_repetier_client: MockRepetierClient,
    mock_printers_data: list[dict[str, Any]],
    freezer: FrozenDateTimeFactory,
    print_time_delta: float,
    expected_end: str,
) -> None:
    """Test job_end ignores minor estimation jitter."""
    freezer.move_to(datetime(2023, 11, 14, 22, 40, 44, tzinfo=UTC))
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.is_state(MK4_JOB_END_ENTITY_ID, "2023-11-14T23:13:20+00:00")

    mock_printers_data[0]["printTime"] += print_time_delta
    mock_repetier_client.push_update()
    await hass.async_block_till_done()

    assert hass.states.is_state(MK4_JOB_END_ENTITY_ID, expected_end)


async def test_job_end_resets_variance_on_new_job(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_repetier_client: MockRepetierClient,
    mock_printers_data: list[dict[str, Any]],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test starting a new job resets timestamp variance filtering immediately."""
    freezer.move_to(datetime(2023, 11, 14, 22, 40, 44, tzinfo=UTC))
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.is_state(MK4_JOB_END_ENTITY_ID, "2023-11-14T23:13:20+00:00")

    # New job whose end time is only 60s different should not be suppressed.
    mock_printers_data[0]["job"] = "calibration_cube"
    mock_printers_data[0]["jobid"] = 43
    mock_printers_data[0]["printTime"] += 60.0
    mock_repetier_client.push_update()
    await hass.async_block_till_done()

    assert hass.states.is_state(MK4_JOB_END_ENTITY_ID, "2023-11-14T23:14:20+00:00")
