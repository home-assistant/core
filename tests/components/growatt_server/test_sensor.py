"""Tests for the Growatt Server sensor platform."""

from datetime import date, timedelta
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import growattServer
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.growatt_server.const import DOMAIN
from homeassistant.components.growatt_server.sensor.max import MAX_SENSOR_TYPES
from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration

INVERTER_OUTPUT_POWER = "sensor.inv123456_output_power"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.freeze_time("2024-01-15 12:30:00")
async def test_sph_sensors_v1_api(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_growatt_v1_api,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test SPH device sensor entities with V1 API."""
    mock_growatt_v1_api.device_list.return_value = {
        "devices": [{"device_sn": "SPH123456", "type": 5}]
    }

    with patch("homeassistant.components.growatt_server.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_sph_sensor_unavailable_on_coordinator_error(
    hass: HomeAssistant,
    mock_growatt_v1_api,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test SPH sensors become unavailable when coordinator fails."""
    mock_growatt_v1_api.device_list.return_value = {
        "devices": [{"device_sn": "SPH123456", "type": 5}]
    }

    with patch("homeassistant.components.growatt_server.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    state = hass.states.get("sensor.sph123456_state_of_charge")
    assert state is not None
    assert state.state != STATE_UNAVAILABLE

    mock_growatt_v1_api.sph_detail.side_effect = growattServer.GrowattV1ApiError(
        message="Rate limited",
        error_code=growattServer.GrowattV1ApiErrorCode.RATE_LIMITED,
        error_msg="Too many requests",
    )

    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get("sensor.sph123456_state_of_charge")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_min_sensors_v1_api(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_growatt_v1_api,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test MIN device sensor entities with V1 API."""
    # V1 API only supports MIN devices (type 7)
    mock_growatt_v1_api.device_list.return_value = {
        "devices": [{"device_sn": "MIN123456", "type": 7}]
    }

    with patch("homeassistant.components.growatt_server.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_inverter_sensors_v1_api(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_growatt_v1_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test classic inverter (type 1) sensor entities with V1 API."""
    mock_growatt_v1_api.device_list.return_value = {
        "devices": [{"device_sn": "INV123456", "type": 1}]
    }

    with patch("homeassistant.components.growatt_server.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("error_code", "reauth_started"),
    [
        pytest.param(
            growattServer.GrowattV1ApiErrorCode.RATE_LIMITED, False, id="rate_limited"
        ),
        pytest.param(
            growattServer.GrowattV1ApiErrorCode.NO_PRIVILEGE, True, id="no_privilege"
        ),
    ],
)
async def test_inverter_v1_api_error(
    hass: HomeAssistant,
    mock_growatt_v1_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    error_code: growattServer.GrowattV1ApiErrorCode,
    reauth_started: bool,
) -> None:
    """Test classic inverter sensors become unavailable when the V1 API fails."""
    mock_growatt_v1_api.device_list.return_value = {
        "devices": [{"device_sn": "INV123456", "type": 1}]
    }

    with patch("homeassistant.components.growatt_server.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    state = hass.states.get(INVERTER_OUTPUT_POWER)
    assert state is not None
    assert state.state == "1044.3"

    mock_growatt_v1_api.inverter_energy.side_effect = growattServer.GrowattV1ApiError(
        message="API error",
        error_code=error_code,
        error_msg="dummy error",
    )

    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(INVERTER_OUTPUT_POWER)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    flows = hass.config_entries.flow.async_progress()
    assert (
        any(
            flow["context"]["source"] == "reauth"
            and flow["context"]["entry_id"] == mock_config_entry.entry_id
            for flow in flows
        )
        is reauth_started
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.freeze_time("2024-01-15 12:30:00")
async def test_max_sensors_v1_api(
    hass: HomeAssistant,
    mock_growatt_v1_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test MAX sensor entities with V1 API."""
    # V1 API type 4 is a MAX (including reclassified MOD) device
    mock_growatt_v1_api.device_list.return_value = {
        "devices": [{"device_sn": "MOD123456", "type": 4}]
    }

    with patch("homeassistant.components.growatt_server.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    assert len(MAX_SENSOR_TYPES) == 24
    for description in MAX_SENSOR_TYPES:
        entity_id = entity_registry.async_get_entity_id(
            "sensor", DOMAIN, f"MOD123456-{description.key}"
        )
        assert entity_id is not None, description.key
        assert hass.states.get(entity_id) is not None, description.key

    expected_values = {
        "tlx_energy_today": 1.0,
        "tlx_energy_total": 686.5,
        "tlx_solar_generation_today": 1.0,
        "tlx_solar_generation_total": 661.5,
        "tlx_current_wattage": 14.7,
        "tlx_internal_wattage": 14.9,
        "tlx_voltage_input_1": 132.8,
        "tlx_voltage_input_2": 65.9,
        "tlx_frequency": 50.04,
        "tlx_temperature_1": 43.9,
    }
    for key, expected in expected_values.items():
        entity_id = entity_registry.async_get_entity_id(
            "sensor", DOMAIN, f"MOD123456-{key}"
        )
        assert entity_id is not None, key
        state = hass.states.get(entity_id)
        assert state is not None, key
        assert float(state.state) == expected, key


@pytest.mark.parametrize(
    ("device_type", "device_sn"),
    [
        ("tlx", "TLX123456"),
        ("inverter", "INV123456"),
        ("storage", "STO123456"),
        ("mix", "MIX123456"),
    ],
    ids=["tlx", "inverter", "storage", "mix"],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.freeze_time("2023-10-21")
async def test_sensors_classic_api(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_growatt_classic_api,
    mock_config_entry_classic: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_type: str,
    device_sn: str,
) -> None:
    """Test sensor entities for non-MIN device types with Classic API."""
    # Classic API supports all device types
    mock_growatt_classic_api.device_list.return_value = [
        {"deviceSn": device_sn, "deviceType": device_type}
    ]
    # Device detail methods (inverter_detail, storage_detail, mix_detail, tlx_detail)
    # are already configured in the default mock_growatt_classic_api fixture

    with patch("homeassistant.components.growatt_server.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry_classic)

    await snapshot_platform(
        hass, entity_registry, snapshot, mock_config_entry_classic.entry_id
    )


@pytest.mark.freeze_time("2023-10-21")
async def test_mix_empty_chart_data(
    hass: HomeAssistant,
    mock_growatt_classic_api,
    mock_config_entry_classic: MockConfigEntry,
) -> None:
    """Test mix device handles empty chart data without crashing."""
    mock_growatt_classic_api.device_list.return_value = [
        {"deviceSn": "MIX123456", "deviceType": "mix"}
    ]
    mock_growatt_classic_api.mix_detail.return_value = {
        "deviceSn": "MIX123456",
        "chartData": {},
    }

    with patch("homeassistant.components.growatt_server.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry_classic)

    # Should not crash - entities should still be created
    states = hass.states.async_entity_ids("sensor")
    assert len(states) > 0


async def test_sensor_coordinator_updates(
    hass: HomeAssistant,
    mock_growatt_v1_api,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test sensors update when coordinator refreshes."""
    with patch("homeassistant.components.growatt_server.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    # Verify sensor exists
    state = hass.states.get("sensor.test_plant_total_energy_today")
    assert state is not None
    assert state.state == "12.5"

    # Update mock data
    mock_growatt_v1_api.plant_energy_overview.return_value = {
        "today_energy": 25.0,  # Changed from 12.5
        "total_energy": 1250.0,
        "current_power": 2.5,
    }

    # Trigger coordinator refresh
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Verify state updated
    state = hass.states.get("sensor.test_plant_total_energy_today")
    assert state is not None
    assert state.state == "25.0"


@pytest.mark.parametrize(
    ("powers", "expected_state"),
    [
        pytest.param(
            [
                {"time": "2026-07-14 18:50", "power": 1000.0},
                {"time": "2026-07-14 19:05", "power": 700.0},
                {"time": "invalid", "power": 900.0},
                {"time": "2026-07-14 18:55", "power": 880.6},
                {"time": "2026-07-14 18:57", "power": None},
            ],
            "880.6",
            id="newest-valid-reading",
        ),
        pytest.param(
            [{"time": "2026-07-14 18:55", "power": 0.0}],
            "0.0",
            id="nighttime-zero",
        ),
        pytest.param(
            [{"time": "2026-07-14 18:45", "power": 900.0}],
            "2500.0",
            id="stale-reading",
        ),
        pytest.param(
            [
                {"time": None, "power": 900.0},
                {"time": "2026-02-30 12:00", "power": 900.0},
            ],
            "2500.0",
            id="invalid-timestamps",
        ),
        pytest.param(
            [
                {"time": "2026-07-14 18:55", "power": "nan"},
                {"time": "2026-07-14 18:56", "power": "inf"},
            ],
            "2500.0",
            id="non-finite-power",
        ),
        pytest.param([], "2500.0", id="missing-readings"),
    ],
)
@pytest.mark.freeze_time("2026-07-14 17:00:00+00:00")
async def test_v1_total_output_power_uses_recent_plant_power(
    hass: HomeAssistant,
    mock_growatt_v1_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    powers: list[dict[str, str | float | None]],
    expected_state: str,
) -> None:
    """Test V1 total output power uses the newest recent plant power reading."""
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    mock_growatt_v1_api.plant_power_overview.return_value = {
        "count": len(powers),
        "powers": powers,
    }

    with patch("homeassistant.components.growatt_server.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    state = hass.states.get("sensor.test_plant_total_output_power")
    assert state is not None
    assert state.state == expected_state
    mock_growatt_v1_api.plant_power_overview.assert_called_once_with(
        "123456", date(2026, 7, 14)
    )


@pytest.mark.freeze_time("2026-07-14 17:00:00+00:00")
async def test_v1_total_output_power_falls_back_on_power_api_error(
    hass: HomeAssistant,
    mock_growatt_v1_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test V1 total output power remains available when plant power fails."""
    mock_growatt_v1_api.plant_power_overview.side_effect = (
        growattServer.GrowattV1ApiError(
            message="Rate limited",
            error_code=growattServer.GrowattV1ApiErrorCode.RATE_LIMITED,
            error_msg="Too many requests",
        )
    )

    with patch("homeassistant.components.growatt_server.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    state = hass.states.get("sensor.test_plant_total_output_power")
    assert state is not None
    assert state.state == "2500.0"


async def test_sensor_unavailable_on_coordinator_error(
    hass: HomeAssistant,
    mock_growatt_v1_api,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test sensors become unavailable when coordinator fails."""
    with patch("homeassistant.components.growatt_server.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    # Verify sensor is initially available
    state = hass.states.get("sensor.min123456_all_batteries_charged_today")
    assert state is not None
    assert state.state != STATE_UNAVAILABLE

    # Cause coordinator update to fail
    mock_growatt_v1_api.min_detail.side_effect = growattServer.GrowattV1ApiError(
        message="Rate limited",
        error_code=growattServer.GrowattV1ApiErrorCode.RATE_LIMITED,
        error_msg="Too many requests",
    )

    # Trigger coordinator refresh
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Verify sensor becomes unavailable
    state = hass.states.get("sensor.min123456_all_batteries_charged_today")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def test_midnight_bounce_suppression(
    hass: HomeAssistant,
    mock_growatt_v1_api,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that stale yesterday values after midnight reset are suppressed.

    The Growatt API sometimes delivers stale yesterday values after a midnight
    reset (9.5 → 0 → 9.5 → 0), causing TOTAL_INCREASING double-counting.
    """
    with patch("homeassistant.components.growatt_server.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    entity_id = "sensor.test_plant_total_energy_today"

    # Initial state: 12.5 kWh produced today
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "12.5"

    # Step 1: Midnight reset — API returns 0 (legitimate reset)
    mock_growatt_v1_api.plant_energy_overview.return_value = {
        "today_energy": 0,
        "total_energy": 1250.0,
        "current_power": 0,
    }
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "0"

    # Step 2: Stale bounce — API returns yesterday's value (12.5) after reset
    mock_growatt_v1_api.plant_energy_overview.return_value = {
        "today_energy": 12.5,
        "total_energy": 1250.0,
        "current_power": 0,
    }
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # Bounce should be suppressed — state stays at 0
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "0"

    # Step 3: Another reset arrives — still 0 (no double-counting)
    mock_growatt_v1_api.plant_energy_overview.return_value = {
        "today_energy": 0,
        "total_energy": 1250.0,
        "current_power": 0,
    }
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "0"

    # Step 4: Genuine new production — small value passes through
    mock_growatt_v1_api.plant_energy_overview.return_value = {
        "today_energy": 0.1,
        "total_energy": 1250.1,
        "current_power": 0.5,
    }
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "0.1"


async def test_normal_reset_no_bounce(
    hass: HomeAssistant,
    mock_growatt_v1_api,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that normal midnight reset without bounce passes through correctly."""
    with patch("homeassistant.components.growatt_server.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    entity_id = "sensor.test_plant_total_energy_today"

    # Initial state: 9.5 kWh
    mock_growatt_v1_api.plant_energy_overview.return_value = {
        "today_energy": 9.5,
        "total_energy": 1250.0,
        "current_power": 0,
    }
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "9.5"

    # Midnight reset — API returns 0
    mock_growatt_v1_api.plant_energy_overview.return_value = {
        "today_energy": 0,
        "total_energy": 1250.0,
        "current_power": 0,
    }
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "0"

    # No bounce — genuine new production starts
    mock_growatt_v1_api.plant_energy_overview.return_value = {
        "today_energy": 0.1,
        "total_energy": 1250.1,
        "current_power": 0.5,
    }
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "0.1"

    # Production continues normally
    mock_growatt_v1_api.plant_energy_overview.return_value = {
        "today_energy": 1.5,
        "total_energy": 1251.5,
        "current_power": 2.0,
    }
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "1.5"


async def test_midnight_bounce_repeated(
    hass: HomeAssistant,
    mock_growatt_v1_api,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test multiple consecutive stale bounces are all suppressed."""
    with patch("homeassistant.components.growatt_server.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    entity_id = "sensor.test_plant_total_energy_today"

    # Set up a known pre-reset value
    mock_growatt_v1_api.plant_energy_overview.return_value = {
        "today_energy": 8.0,
        "total_energy": 1250.0,
        "current_power": 0,
    }
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == "8.0"

    # Midnight reset
    mock_growatt_v1_api.plant_energy_overview.return_value = {
        "today_energy": 0,
        "total_energy": 1250.0,
        "current_power": 0,
    }
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == "0"

    # First stale bounce — suppressed
    mock_growatt_v1_api.plant_energy_overview.return_value = {
        "today_energy": 8.0,
        "total_energy": 1250.0,
        "current_power": 0,
    }
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == "0"

    # Back to 0
    mock_growatt_v1_api.plant_energy_overview.return_value = {
        "today_energy": 0,
        "total_energy": 1250.0,
        "current_power": 0,
    }
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == "0"

    # Second stale bounce — also suppressed
    mock_growatt_v1_api.plant_energy_overview.return_value = {
        "today_energy": 8.0,
        "total_energy": 1250.0,
        "current_power": 0,
    }
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == "0"

    # Back to 0 again
    mock_growatt_v1_api.plant_energy_overview.return_value = {
        "today_energy": 0,
        "total_energy": 1250.0,
        "current_power": 0,
    }
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == "0"

    # Finally, genuine new production passes through
    mock_growatt_v1_api.plant_energy_overview.return_value = {
        "today_energy": 0.2,
        "total_energy": 1250.2,
        "current_power": 1.0,
    }
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(entity_id).state == "0.2"


async def test_non_total_increasing_sensor_unaffected_by_bounce_suppression(
    hass: HomeAssistant,
    mock_growatt_v1_api,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that non-TOTAL_INCREASING sensors are not affected by bounce suppression.

    The total_energy_output sensor (totalEnergy) has state_class=TOTAL,
    so bounce suppression (which only targets TOTAL_INCREASING) should not apply.
    """
    with patch("homeassistant.components.growatt_server.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry)

    # total_energy_output uses state_class=TOTAL (not TOTAL_INCREASING)
    entity_id = "sensor.test_plant_total_lifetime_energy_output"

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "1250.0"

    # Simulate API returning 0 — no bounce suppression on TOTAL sensors
    mock_growatt_v1_api.plant_energy_overview.return_value = {
        "today_energy": 12.5,
        "total_energy": 0,
        "current_power": 2.5,
    }
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "0"

    # Value recovers — passes through without suppression
    mock_growatt_v1_api.plant_energy_overview.return_value = {
        "today_energy": 12.5,
        "total_energy": 1250.0,
        "current_power": 2.5,
    }
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "1250.0"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_total_sensors_classic_api(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_growatt_classic_api,
    mock_config_entry_classic: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test total sensors with Classic API."""
    # Classic API uses TLX devices
    mock_growatt_classic_api.device_list.return_value = [
        {"deviceSn": "TLX123456", "deviceType": "tlx"}
    ]

    with patch("homeassistant.components.growatt_server.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass, mock_config_entry_classic)

    await snapshot_platform(
        hass, entity_registry, snapshot, mock_config_entry_classic.entry_id
    )
