"""Test the Whirlpool Sensor domain."""

from datetime import UTC, datetime, timedelta

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    async_fire_time_changed,
    mock_restore_cache_with_extra_data,
)
from syrupy.assertion import SnapshotAssertion
from whirlpool.dryer import MachineState as DryerMachineState
from whirlpool.microwave import MicrowaveCavityState, MicrowaveCookTimerState
from whirlpool.oven import CavityState as OvenCavityState
from whirlpool.washer import MachineState as WasherMachineState

from homeassistant.components.automation import DOMAIN as AUTOMATION_DOMAIN
from homeassistant.components.whirlpool.const import DOMAIN
from homeassistant.components.whirlpool.sensor import SCAN_INTERVAL
from homeassistant.const import STATE_UNKNOWN, Platform, UnitOfTemperature
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util.dt import as_timestamp, utc_from_timestamp, utcnow

from . import (
    create_mock_entry,
    init_integration,
    init_integration_with_entry,
    snapshot_whirlpool_entities,
    trigger_attr_callback,
)

WASHER_ENTITY_ID_BASE = "sensor.washer"
DRYER_ENTITY_ID_BASE = "sensor.dryer"


# Freeze time for WasherDryerTimeSensor
@pytest.mark.freeze_time("2025-05-04 12:00:00")
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    await init_integration(hass)
    snapshot_whirlpool_entities(hass, entity_registry, snapshot, Platform.SENSOR)


@pytest.mark.parametrize(
    ("entity_id", "mock_fixture"),
    [
        ("sensor.washer_end_time", "mock_washer_api"),
        ("sensor.dryer_end_time", "mock_dryer_api"),
    ],
)
@pytest.mark.freeze_time("2022-11-30 00:00:00")
async def test_washer_dryer_time_sensor(
    hass: HomeAssistant,
    entity_id: str,
    mock_fixture: str,
    request: pytest.FixtureRequest,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test Washer/Dryer end time sensors."""
    now = utcnow()
    restored_datetime: datetime = datetime(2022, 11, 29, 00, 00, 00, 00, UTC)
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(entity_id, "1"),
                {"native_value": restored_datetime, "native_unit_of_measurement": None},
            )
        ],
    )

    mock_instance = request.getfixturevalue(mock_fixture)
    mock_instance.get_machine_state.return_value = WasherMachineState.Pause
    await init_integration(hass)

    # Test restored state.
    state = hass.states.get(entity_id)
    assert state.state == restored_datetime.isoformat()

    # Test no time change because the machine is not running.
    await trigger_attr_callback(hass, mock_instance)

    state = hass.states.get(entity_id)
    assert state.state == restored_datetime.isoformat()

    # Test new time when machine starts a cycle.
    if "washer" in entity_id:
        mock_instance.get_machine_state.return_value = (
            WasherMachineState.RunningMainCycle
        )
    else:
        mock_instance.get_machine_state.return_value = (
            DryerMachineState.RunningMainCycle
        )

    mock_instance.get_time_remaining.return_value = 60
    await trigger_attr_callback(hass, mock_instance)

    state = hass.states.get(entity_id)
    expected_time = (now + timedelta(seconds=60)).isoformat()
    assert state.state == expected_time

    # Test no state change for < 60 seconds elapsed time.
    mock_instance.get_time_remaining.return_value = 65
    await trigger_attr_callback(hass, mock_instance)

    state = hass.states.get(entity_id)
    assert state.state == expected_time

    # Test timestamp change for > 60 seconds.
    mock_instance.get_time_remaining.return_value = 125
    await trigger_attr_callback(hass, mock_instance)

    state = hass.states.get(entity_id)
    assert (
        state.state == utc_from_timestamp(as_timestamp(expected_time) + 65).isoformat()
    )

    # Test that periodic updates call the API to fetch data
    mock_instance.fetch_data.reset_mock()
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    mock_instance.fetch_data.assert_called_once()


@pytest.mark.parametrize(
    ("entity_id", "mock_fixture"),
    [
        ("sensor.washer_end_time", "mock_washer_api"),
        ("sensor.dryer_end_time", "mock_dryer_api"),
    ],
)
@pytest.mark.freeze_time("2022-11-30 00:00:00")
async def test_washer_dryer_time_sensor_no_restore(
    hass: HomeAssistant,
    entity_id: str,
    mock_fixture: str,
    request: pytest.FixtureRequest,
) -> None:
    """Test Washer/Dryer end time sensors without state restore."""
    now = utcnow()

    mock_instance = request.getfixturevalue(mock_fixture)
    if "washer" in entity_id:
        mock_instance.get_machine_state.return_value = WasherMachineState.Pause
    else:
        mock_instance.get_machine_state.return_value = DryerMachineState.Pause
    await init_integration(hass)

    state = hass.states.get(entity_id)
    assert state.state == STATE_UNKNOWN

    # Test no change because the machine is paused.
    await trigger_attr_callback(hass, mock_instance)

    state = hass.states.get(entity_id)
    assert state.state == STATE_UNKNOWN

    # Test new time when machine starts a cycle.
    if "washer" in entity_id:
        mock_instance.get_machine_state.return_value = (
            WasherMachineState.RunningMainCycle
        )
    else:
        mock_instance.get_machine_state.return_value = (
            DryerMachineState.RunningMainCycle
        )
    mock_instance.get_time_remaining.return_value = 60
    await trigger_attr_callback(hass, mock_instance)

    state = hass.states.get(entity_id)
    expected_time = (now + timedelta(seconds=60)).isoformat()
    assert state.state == expected_time


@pytest.mark.parametrize(
    ("machine_state", "expected_state"),
    [
        (WasherMachineState.Standby, "standby"),
        (WasherMachineState.Setting, "setting"),
        (WasherMachineState.DelayCountdownMode, "delay_countdown"),
        (WasherMachineState.DelayPause, "delay_paused"),
        (WasherMachineState.SmartDelay, "smart_delay"),
        (WasherMachineState.SmartGridPause, "smart_grid_pause"),
        (WasherMachineState.Pause, "pause"),
        (WasherMachineState.RunningMainCycle, "running_maincycle"),
        (WasherMachineState.RunningPostCycle, "running_postcycle"),
        (WasherMachineState.Exceptions, "exception"),
        (WasherMachineState.Complete, "complete"),
        (WasherMachineState.PowerFailure, "power_failure"),
        (WasherMachineState.ServiceDiagnostic, "service_diagnostic_mode"),
        (WasherMachineState.FactoryDiagnostic, "factory_diagnostic_mode"),
        (WasherMachineState.LifeTest, "life_test"),
        (WasherMachineState.CustomerFocusMode, "customer_focus_mode"),
        (WasherMachineState.DemoMode, "demo_mode"),
        (WasherMachineState.HardStopOrError, "hard_stop_or_error"),
        (WasherMachineState.SystemInit, "system_initialize"),
    ],
)
async def test_washer_machine_states(
    hass: HomeAssistant,
    machine_state: WasherMachineState,
    expected_state: str,
    mock_washer_api,
) -> None:
    """Test Washer machine states."""
    await init_integration(hass)

    mock_washer_api.get_machine_state.return_value = machine_state
    await trigger_attr_callback(hass, mock_washer_api)
    state = hass.states.get("sensor.washer_state")
    assert state is not None
    assert state.state == expected_state


@pytest.mark.parametrize(
    ("cavity_state", "expected_state"),
    [
        (MicrowaveCavityState.Idle, "idle"),
        (MicrowaveCavityState.Cooking, "cooking"),
        (MicrowaveCavityState.Paused, "paused"),
        (MicrowaveCavityState.Completed, "completed"),
        (None, STATE_UNKNOWN),
    ],
)
async def test_microwave_cavity_states(
    hass: HomeAssistant,
    cavity_state: MicrowaveCavityState | None,
    expected_state: str,
    mock_microwave_api,
) -> None:
    """Test microwave cavity states."""
    await init_integration(hass)

    mock_microwave_api.get_cavity_state.return_value = cavity_state
    await trigger_attr_callback(hass, mock_microwave_api)
    state = hass.states.get("sensor.microwave_state")
    assert state is not None
    assert state.state == expected_state


async def test_microwave_temperature_fahrenheit(
    hass: HomeAssistant, mock_microwave_api
) -> None:
    """Test a Fahrenheit cavity temperature is converted from the reported unit."""
    mock_microwave_api.get_display_temperature.return_value = 350
    mock_microwave_api.get_display_temperature_unit.return_value = "F"
    await init_integration(hass)

    state = hass.states.get("sensor.microwave_current_temperature")
    assert state is not None
    assert state.attributes["unit_of_measurement"] == UnitOfTemperature.CELSIUS
    assert float(state.state) == pytest.approx(176.7, abs=0.1)


async def test_microwave_kitchen_timer_sensors_require_support(
    hass: HomeAssistant, mock_microwave_api
) -> None:
    """Test kitchen timer sensors are omitted when the microwave has no timer."""
    mock_microwave_api.get_kitchen_timer.return_value.get_state.return_value = None
    await init_integration(hass)

    assert hass.states.get("sensor.microwave_kitchen_timer_state") is None
    assert hass.states.get("sensor.microwave_kitchen_timer_remaining") is None


@pytest.mark.freeze_time("2022-11-30 00:00:00")
async def test_microwave_time_sensor(
    hass: HomeAssistant,
    mock_microwave_api,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the microwave end time sensor."""
    now = utcnow()
    await init_integration(hass)

    state = hass.states.get("sensor.microwave_end_time")
    assert state is not None
    assert state.state == STATE_UNKNOWN

    mock_microwave_api.get_cook_timer_state.return_value = (
        MicrowaveCookTimerState.Running
    )
    mock_microwave_api.get_cook_time_remaining.return_value = 30
    await trigger_attr_callback(hass, mock_microwave_api)

    state = hass.states.get("sensor.microwave_end_time")
    assert state is not None
    first_end = now + timedelta(seconds=30)
    assert state.state == first_end.isoformat()

    # Unrelated attribute updates must not re-anchor a stale remaining time.
    freezer.tick(timedelta(seconds=5))
    await trigger_attr_callback(hass, mock_microwave_api)
    state = hass.states.get("sensor.microwave_end_time")
    assert state is not None
    assert state.state == first_end.isoformat()

    mock_microwave_api.get_cook_time_remaining.return_value = 25
    await trigger_attr_callback(hass, mock_microwave_api)
    state = hass.states.get("sensor.microwave_end_time")
    assert state is not None
    assert state.state == first_end.isoformat()

    mock_microwave_api.get_cook_timer_state.return_value = (
        MicrowaveCookTimerState.Paused
    )
    await trigger_attr_callback(hass, mock_microwave_api)
    state = hass.states.get("sensor.microwave_end_time")
    assert state is not None
    assert state.state == first_end.isoformat()

    freezer.tick(timedelta(seconds=10))
    mock_microwave_api.get_cook_timer_state.return_value = (
        MicrowaveCookTimerState.Running
    )
    await trigger_attr_callback(hass, mock_microwave_api)
    state = hass.states.get("sensor.microwave_end_time")
    assert state is not None
    resumed_end = utcnow() + timedelta(seconds=25)
    assert state.state == resumed_end.isoformat()

    mock_microwave_api.get_cook_timer_state.return_value = (
        MicrowaveCookTimerState.Completed
    )
    await trigger_attr_callback(hass, mock_microwave_api)
    state = hass.states.get("sensor.microwave_end_time")
    assert state is not None
    assert state.state == utcnow().isoformat()

    # A new short cook must replace the previous completion timestamp.
    freezer.tick(timedelta(seconds=5))
    mock_microwave_api.get_cook_timer_state.return_value = (
        MicrowaveCookTimerState.Running
    )
    mock_microwave_api.get_cook_time_remaining.return_value = 30
    await trigger_attr_callback(hass, mock_microwave_api)
    state = hass.states.get("sensor.microwave_end_time")
    assert state is not None
    assert state.state == (utcnow() + timedelta(seconds=30)).isoformat()


@pytest.mark.freeze_time("2022-11-30 00:00:00")
async def test_microwave_time_sensor_aws_completion(
    hass: HomeAssistant, mock_microwave_api
) -> None:
    """Test the microwave end time sensor uses the reported completion time."""
    now = utcnow()
    complete = int((now + timedelta(seconds=45)).timestamp())
    await init_integration(hass)

    mock_microwave_api.get_cook_timer_state.return_value = (
        MicrowaveCookTimerState.Running
    )
    mock_microwave_api.get_cook_time_remaining.return_value = None
    mock_microwave_api.get_cook_timer_time_complete.return_value = complete
    await trigger_attr_callback(hass, mock_microwave_api)

    state = hass.states.get("sensor.microwave_end_time")
    assert state is not None
    assert state.state == utc_from_timestamp(complete).isoformat()


@pytest.mark.parametrize(
    ("machine_state", "expected_state"),
    [
        (DryerMachineState.Standby, "standby"),
        (DryerMachineState.Setting, "setting"),
        (DryerMachineState.DelayCountdownMode, "delay_countdown"),
        (DryerMachineState.DelayPause, "delay_paused"),
        (DryerMachineState.SmartDelay, "smart_delay"),
        (DryerMachineState.SmartGridPause, "smart_grid_pause"),
        (DryerMachineState.Pause, "pause"),
        (DryerMachineState.RunningMainCycle, "running_maincycle"),
        (DryerMachineState.RunningPostCycle, "running_postcycle"),
        (DryerMachineState.Exceptions, "exception"),
        (DryerMachineState.Complete, "complete"),
        (DryerMachineState.PowerFailure, "power_failure"),
        (DryerMachineState.ServiceDiagnostic, "service_diagnostic_mode"),
        (DryerMachineState.FactoryDiagnostic, "factory_diagnostic_mode"),
        (DryerMachineState.LifeTest, "life_test"),
        (DryerMachineState.CustomerFocusMode, "customer_focus_mode"),
        (DryerMachineState.DemoMode, "demo_mode"),
        (DryerMachineState.HardStopOrError, "hard_stop_or_error"),
        (DryerMachineState.SystemInit, "system_initialize"),
        (DryerMachineState.Cancelled, "cancelled"),
    ],
)
async def test_dryer_machine_states(
    hass: HomeAssistant,
    machine_state: DryerMachineState,
    expected_state: str,
    mock_dryer_api,
) -> None:
    """Test Dryer machine states."""
    await init_integration(hass)

    mock_dryer_api.get_machine_state.return_value = machine_state
    await trigger_attr_callback(hass, mock_dryer_api)
    state = hass.states.get("sensor.dryer_state")
    assert state is not None
    assert state.state == expected_state


@pytest.mark.parametrize(
    (
        "filling",
        "rinsing",
        "sensing",
        "soaking",
        "spinning",
        "washing",
        "expected_state",
    ),
    [
        (True, False, False, False, False, False, "cycle_filling"),
        (False, True, False, False, False, False, "cycle_rinsing"),
        (False, False, True, False, False, False, "cycle_sensing"),
        (False, False, False, True, False, False, "cycle_soaking"),
        (False, False, False, False, True, False, "cycle_spinning"),
        (False, False, False, False, False, True, "cycle_washing"),
    ],
)
async def test_washer_running_states(
    hass: HomeAssistant,
    filling: bool,
    rinsing: bool,
    sensing: bool,
    soaking: bool,
    spinning: bool,
    washing: bool,
    expected_state: str,
    mock_washer_api,
) -> None:
    """Test Washer machine states for RunningMainCycle."""
    await init_integration(hass)

    mock_washer_api.get_machine_state.return_value = WasherMachineState.RunningMainCycle
    mock_washer_api.get_cycle_status_filling.return_value = filling
    mock_washer_api.get_cycle_status_rinsing.return_value = rinsing
    mock_washer_api.get_cycle_status_sensing.return_value = sensing
    mock_washer_api.get_cycle_status_soaking.return_value = soaking
    mock_washer_api.get_cycle_status_spinning.return_value = spinning
    mock_washer_api.get_cycle_status_washing.return_value = washing

    await trigger_attr_callback(hass, mock_washer_api)
    state = hass.states.get("sensor.washer_state")
    assert state is not None
    assert state.state == expected_state


@pytest.mark.parametrize(
    ("entity_id", "mock_fixture", "mock_method_name", "values"),
    [
        (
            "sensor.washer_detergent_level",
            "mock_washer_api",
            "get_dispense_1_level",
            [
                (0, STATE_UNKNOWN),
                (1, "empty"),
                (2, "25"),
                (3, "50"),
                (4, "100"),
                (5, "active"),
            ],
        ),
        (
            "sensor.dual_cavity_oven_upper_oven_state",
            "mock_oven_dual_cavity_api",
            "get_cavity_state",
            [
                (OvenCavityState.Standby, "standby"),
                (OvenCavityState.Preheating, "preheating"),
                (OvenCavityState.Cooking, "cooking"),
                (None, STATE_UNKNOWN),
            ],
        ),
        (
            "sensor.single_cavity_oven_state",
            "mock_oven_single_cavity_api",
            "get_cavity_state",
            [
                (OvenCavityState.Standby, "standby"),
                (OvenCavityState.Preheating, "preheating"),
                (OvenCavityState.Cooking, "cooking"),
                (None, STATE_UNKNOWN),
            ],
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_simple_enum_sensors(
    hass: HomeAssistant,
    entity_id: str,
    mock_fixture: str,
    mock_method_name: str,
    values: list[tuple[int, str]],
    request: pytest.FixtureRequest,
) -> None:
    """Test simple enum sensors where state maps directly from a single API value."""
    await init_integration(hass)

    mock_instance = request.getfixturevalue(mock_fixture)
    mock_method = getattr(mock_instance, mock_method_name)
    for raw_value, expected_state in values:
        mock_method.return_value = raw_value

        await trigger_attr_callback(hass, mock_instance)
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == expected_state


# The oven cook mode sensor has been replaced by a select entity and is deprecated.
DEPRECATED_COOK_MODE_UNIQUE_ID = "said_oven_single-oven_cook_mode_upper"
DEPRECATED_COOK_MODE_ISSUE_ID = "deprecated_oven_cook_mode_said_oven_single_upper"


async def test_oven_cook_mode_sensor_not_created_for_new_installs(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the deprecated cook mode sensor is not created on a fresh install."""
    await init_integration(hass)

    assert hass.states.get("sensor.single_cavity_oven_cook_mode") is None
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, DEPRECATED_COOK_MODE_UNIQUE_ID
        )
        is None
    )
    assert (DOMAIN, DEPRECATED_COOK_MODE_ISSUE_ID) not in issue_registry.issues


async def test_oven_cook_mode_sensor_deprecated(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an existing cook mode sensor is kept and raises a repair issue."""
    entity_registry.async_get_or_create(
        Platform.SENSOR,
        DOMAIN,
        DEPRECATED_COOK_MODE_UNIQUE_ID,
        suggested_object_id="single_cavity_oven_cook_mode",
    )

    await init_integration(hass)

    state = hass.states.get("sensor.single_cavity_oven_cook_mode")
    assert state is not None
    assert state.state == "bake"
    assert (DOMAIN, DEPRECATED_COOK_MODE_ISSUE_ID) in issue_registry.issues


async def test_oven_cook_mode_sensor_removed_when_disabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a disabled deprecated cook mode sensor is removed and the issue cleared."""
    entity_registry.async_get_or_create(
        Platform.SENSOR,
        DOMAIN,
        DEPRECATED_COOK_MODE_UNIQUE_ID,
        suggested_object_id="single_cavity_oven_cook_mode",
        disabled_by=er.RegistryEntryDisabler.USER,
    )

    await init_integration(hass)

    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, DEPRECATED_COOK_MODE_UNIQUE_ID
        )
        is None
    )
    assert (DOMAIN, DEPRECATED_COOK_MODE_ISSUE_ID) not in issue_registry.issues


async def test_oven_cook_mode_sensor_kept_when_used_by_automation(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a disabled cook mode sensor used by an automation is kept and flagged."""
    entry = create_mock_entry()
    entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        Platform.SENSOR,
        DOMAIN,
        DEPRECATED_COOK_MODE_UNIQUE_ID,
        suggested_object_id="single_cavity_oven_cook_mode",
        disabled_by=er.RegistryEntryDisabler.USER,
        config_entry=entry,
    )
    assert await async_setup_component(
        hass,
        AUTOMATION_DOMAIN,
        {
            AUTOMATION_DOMAIN: {
                "alias": "test_automation",
                "trigger": {
                    "platform": "state",
                    "entity_id": "sensor.single_cavity_oven_cook_mode",
                },
                "action": {"action": "notify.notify", "data": {}},
            }
        },
    )

    await init_integration_with_entry(hass, entry)

    # The sensor is still referenced by an automation, so it is kept and the
    # repair issue switches to the variant that lists the usage.
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, DEPRECATED_COOK_MODE_UNIQUE_ID
        )
        is not None
    )
    issue = issue_registry.async_get_issue(DOMAIN, DEPRECATED_COOK_MODE_ISSUE_ID)
    assert issue is not None
    assert issue.translation_key == "deprecated_oven_cook_mode_scripts"
    assert issue.breaks_in_ha_version == "2027.2.0"
    assert issue.config_entry_id == entry.entry_id

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert (DOMAIN, DEPRECATED_COOK_MODE_ISSUE_ID) not in issue_registry.issues


# The oven target temperature sensor has been replaced by a number entity.
DEPRECATED_TARGET_TEMP_UNIQUE_ID = "said_oven_single-oven_target_temperature_upper"
DEPRECATED_TARGET_TEMP_ISSUE_ID = (
    "deprecated_oven_target_temperature_said_oven_single_upper"
)


async def test_oven_target_temperature_sensor_not_created_for_new_installs(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the deprecated target temperature sensor is not created on a fresh install."""
    await init_integration(hass)

    assert hass.states.get("sensor.single_cavity_oven_target_temperature") is None
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, DEPRECATED_TARGET_TEMP_UNIQUE_ID
        )
        is None
    )
    assert (DOMAIN, DEPRECATED_TARGET_TEMP_ISSUE_ID) not in issue_registry.issues


async def test_oven_target_temperature_sensor_deprecated(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an existing target temperature sensor is kept and raises a repair issue."""
    entity_registry.async_get_or_create(
        Platform.SENSOR,
        DOMAIN,
        DEPRECATED_TARGET_TEMP_UNIQUE_ID,
        suggested_object_id="single_cavity_oven_target_temperature",
    )

    await init_integration(hass)

    state = hass.states.get("sensor.single_cavity_oven_target_temperature")
    assert state is not None
    assert state.state == "200"
    assert (DOMAIN, DEPRECATED_TARGET_TEMP_ISSUE_ID) in issue_registry.issues


async def test_oven_target_temperature_sensor_removed_when_disabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a disabled deprecated target temperature sensor is removed."""
    entity_registry.async_get_or_create(
        Platform.SENSOR,
        DOMAIN,
        DEPRECATED_TARGET_TEMP_UNIQUE_ID,
        suggested_object_id="single_cavity_oven_target_temperature",
        disabled_by=er.RegistryEntryDisabler.USER,
    )

    await init_integration(hass)

    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, DEPRECATED_TARGET_TEMP_UNIQUE_ID
        )
        is None
    )
    assert (DOMAIN, DEPRECATED_TARGET_TEMP_ISSUE_ID) not in issue_registry.issues


async def test_oven_target_temperature_sensor_kept_when_used_by_automation(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a disabled target temperature sensor used by an automation is kept."""
    entry = create_mock_entry()
    entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        Platform.SENSOR,
        DOMAIN,
        DEPRECATED_TARGET_TEMP_UNIQUE_ID,
        suggested_object_id="single_cavity_oven_target_temperature",
        disabled_by=er.RegistryEntryDisabler.USER,
        config_entry=entry,
    )
    assert await async_setup_component(
        hass,
        AUTOMATION_DOMAIN,
        {
            AUTOMATION_DOMAIN: {
                "alias": "test_automation",
                "trigger": {
                    "platform": "state",
                    "entity_id": "sensor.single_cavity_oven_target_temperature",
                },
                "action": {"action": "notify.notify", "data": {}},
            }
        },
    )

    await init_integration_with_entry(hass, entry)

    # The sensor is still referenced by an automation, so it is kept and the
    # repair issue switches to the variant that lists the usage.
    assert (
        entity_registry.async_get_entity_id(
            Platform.SENSOR, DOMAIN, DEPRECATED_TARGET_TEMP_UNIQUE_ID
        )
        is not None
    )
    issue = issue_registry.async_get_issue(DOMAIN, DEPRECATED_TARGET_TEMP_ISSUE_ID)
    assert issue is not None
    assert issue.translation_key == "deprecated_oven_target_temperature_scripts"
    assert issue.breaks_in_ha_version == "2027.2.0"
    assert issue.config_entry_id == entry.entry_id

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert (DOMAIN, DEPRECATED_TARGET_TEMP_ISSUE_ID) not in issue_registry.issues
