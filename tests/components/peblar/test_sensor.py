"""Tests for the Peblar sensor platform."""

from datetime import timedelta
from enum import StrEnum
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from peblar import (
    ChargeLimiter,
    CPState,
    PeblarConnectionError,
    PeblarScheduledCharging,
    PeblarScheduleSlot,
)
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.peblar.const import (
    DOMAIN,
    PEBLAR_CHARGE_LIMITER_TO_HOME_ASSISTANT,
    PEBLAR_CP_STATE_TO_HOME_ASSISTANT,
)
from homeassistant.components.peblar.services import PeblarService
from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er


@pytest.mark.freeze_time("2024-12-21 21:45:00")
@pytest.mark.parametrize("init_integration", [Platform.SENSOR], indirect=True)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the sensor entities."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)

    # Ensure all entities are correctly assigned to the Peblar EV charger
    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, "23-45-A4O-MOF"), mock_config_entry.entry_id
    )
    assert device_entry
    entity_entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    for entity_entry in entity_entries:
        assert entity_entry.device_id == device_entry.id


@pytest.mark.parametrize(
    ("mapping", "states"),
    [
        (PEBLAR_CHARGE_LIMITER_TO_HOME_ASSISTANT, ChargeLimiter),
        (PEBLAR_CP_STATE_TO_HOME_ASSISTANT, CPState),
    ],
    ids=["charge_limiter", "cp_state"],
)
def test_all_library_states_are_mapped(
    mapping: dict[StrEnum, str | None], states: type[StrEnum]
) -> None:
    """Test every Peblar library state has a mapping."""
    assert set(mapping) == set(states)


@pytest.mark.parametrize("init_integration", [Platform.SENSOR], indirect=True)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_charging_schedule_sensor_follows_polls(
    hass: HomeAssistant,
    mock_peblar: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the schedule sensor picks up changes made on the charger."""
    entity_id = "sensor.peblar_ev_charger_charging_schedule"
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["monday"] == [
        {"start_time": "00:00", "current_limit": 0},
        {"start_time": "23:00", "current_limit": 10},
    ]

    mock_peblar.scheduled_charging.return_value = PeblarScheduledCharging(
        monday=[PeblarScheduleSlot(current_limit=16, start_time=60)],
        tuesday=[],
        wednesday=[],
        thursday=[],
        friday=[],
        saturday=[],
        sunday=[],
    )
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes["monday"] == [{"start_time": "01:00", "current_limit": 16}]
    assert state.attributes["tuesday"] == []


@pytest.mark.parametrize("init_integration", [Platform.SENSOR], indirect=True)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_charging_schedule_sensor_handles_dst_fold(
    hass: HomeAssistant,
    mock_peblar: MagicMock,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a repeated local slot picks the next instant across DST."""
    entity_id = "sensor.peblar_ev_charger_charging_schedule"
    freezer.move_to("2026-10-25 01:15:00+00:00")
    mock_peblar.scheduled_charging.return_value = PeblarScheduledCharging(
        monday=[],
        tuesday=[],
        wednesday=[],
        thursday=[],
        friday=[],
        saturday=[],
        sunday=[PeblarScheduleSlot(current_limit=16, start_time=2 * 60 + 30)],
    )
    await hass.services.async_call(
        DOMAIN,
        PeblarService.GET_CHARGING_SCHEDULE,
        {"config_entry_id": init_integration.entry_id},
        blocking=True,
        return_response=True,
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "2026-10-25T01:30:00+00:00"


@pytest.mark.parametrize("init_integration", [Platform.SENSOR], indirect=True)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_charging_schedule_sensor_skips_dst_gap(
    hass: HomeAssistant,
    mock_peblar: MagicMock,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a weekly slot invalidated by a DST gap finds the next week."""
    entity_id = "sensor.peblar_ev_charger_charging_schedule"
    freezer.move_to("2026-03-23 10:00:00+00:00")
    mock_peblar.scheduled_charging.return_value = PeblarScheduledCharging(
        monday=[],
        tuesday=[],
        wednesday=[],
        thursday=[],
        friday=[],
        saturday=[],
        sunday=[PeblarScheduleSlot(current_limit=16, start_time=2 * 60 + 30)],
    )
    await hass.services.async_call(
        DOMAIN,
        PeblarService.GET_CHARGING_SCHEDULE,
        {"config_entry_id": init_integration.entry_id},
        blocking=True,
        return_response=True,
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "2026-04-05T00:30:00+00:00"


@pytest.mark.parametrize("mock_peblar", [{"TimeZone": "UTC"}], indirect=True)
@pytest.mark.parametrize("init_integration", [Platform.SENSOR], indirect=True)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_charging_schedule_sensor_updates_at_slot_start(
    hass: HomeAssistant,
    mock_peblar: MagicMock,
    init_integration: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the sensor advances when an advertised slot starts."""
    entity_id = "sensor.peblar_ev_charger_charging_schedule"
    freezer.move_to("2026-12-16 10:00:00+00:00")
    mock_peblar.scheduled_charging.return_value = PeblarScheduledCharging(
        monday=[],
        tuesday=[],
        wednesday=[
            PeblarScheduleSlot(current_limit=16, start_time=10 * 60 + 1),
            PeblarScheduleSlot(current_limit=10, start_time=10 * 60 + 2),
        ],
        thursday=[],
        friday=[],
        saturday=[],
        sunday=[],
    )
    await hass.services.async_call(
        DOMAIN,
        PeblarService.GET_CHARGING_SCHEDULE,
        {"config_entry_id": init_integration.entry_id},
        blocking=True,
        return_response=True,
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "2026-12-16T10:01:00+00:00"

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "2026-12-16T10:02:00+00:00"

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "2026-12-23T10:01:00+00:00"


@pytest.mark.parametrize(
    "mock_peblar", [{"ScheduledChargingAllowed": False}], indirect=True
)
@pytest.mark.parametrize("init_integration", [Platform.SENSOR], indirect=True)
@pytest.mark.usefixtures("init_integration")
async def test_charging_schedule_sensor_not_created(
    hass: HomeAssistant,
) -> None:
    """Test a charger without scheduled charging has no schedule sensor."""
    assert hass.states.get("sensor.peblar_ev_charger_charging_schedule") is None


async def test_charging_schedule_sensor_recovers_after_initial_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_peblar: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the schedule sensor is created and recovers after a failed setup poll."""
    entity_id = "sensor.peblar_ev_charger_charging_schedule"
    mock_peblar.scheduled_charging.side_effect = PeblarConnectionError("boom")
    mock_config_entry.add_to_hass(hass)
    with patch("homeassistant.components.peblar.PLATFORMS", [Platform.SENSOR]):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNAVAILABLE

    mock_peblar.scheduled_charging.side_effect = None
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state != STATE_UNAVAILABLE
    assert state.attributes["monday"] == [
        {"start_time": "00:00", "current_limit": 0},
        {"start_time": "23:00", "current_limit": 10},
    ]
