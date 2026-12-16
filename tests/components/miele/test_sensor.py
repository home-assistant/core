"""Tests for miele sensor module."""

from datetime import UTC, datetime, timedelta
import http
from unittest.mock import MagicMock, Mock

from aiohttp import ClientResponseError
from freezegun.api import FrozenDateTimeFactory
from pymiele import MieleDevices, MieleTemperature
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_object_fixture,
    mock_restore_cache_with_extra_data,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.miele.const import DOMAIN
from homeassistant.components.miele.sensor import _convert_temperature, _get_plate_count
from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
    SensorEntityCapabilityAttribute,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from . import get_data_callback, setup_integration


@pytest.mark.freeze_time("2025-05-31 12:30:00+00:00")
@pytest.mark.parametrize("platforms", [(SENSOR_DOMAIN,)])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensor_states(
    hass: HomeAssistant,
    mock_miele_client: MagicMock,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    setup_platform: MockConfigEntry,
) -> None:
    """Test sensor state after polling the API for data."""

    await snapshot_platform(hass, entity_registry, snapshot, setup_platform.entry_id)


@pytest.mark.freeze_time("2025-05-31 12:30:00+00:00")
@pytest.mark.parametrize("platforms", [(SENSOR_DOMAIN,)])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensor_states_api_push(
    hass: HomeAssistant,
    mock_miele_client: MagicMock,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    setup_platform: MockConfigEntry,
    push_data_and_actions: None,
) -> None:
    """Test sensor state when the API pushes data via SSE."""

    await snapshot_platform(hass, entity_registry, snapshot, setup_platform.entry_id)


@pytest.mark.freeze_time("2025-05-31 12:30:00+00:00")
@pytest.mark.parametrize("platforms", [(SENSOR_DOMAIN,)])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensor_states_api_push_one_device(
    hass: HomeAssistant,
    mock_miele_client: MagicMock,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    setup_platform: MockConfigEntry,
    push_data_and_actions: None,
) -> None:
    """Test sensor state when the API pushes data for one device only via SSE."""

    dev_file = await async_load_json_object_fixture(hass, "1_device.json", DOMAIN)
    data_callback = get_data_callback(mock_miele_client)
    await data_callback(dev_file)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.refrigerator_temperature").state != "unavailable"
    assert hass.states.get("sensor.freezer_temperature").state == "-19.0"
    await snapshot_platform(hass, entity_registry, snapshot, setup_platform.entry_id)


@pytest.mark.parametrize("load_device_file", ["hob.json"])
@pytest.mark.parametrize("platforms", [(SENSOR_DOMAIN,)])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_hob_sensor_states(
    hass: HomeAssistant,
    mock_miele_client: MagicMock,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    setup_platform: None,
) -> None:
    """Test sensor state."""

    await snapshot_platform(hass, entity_registry, snapshot, setup_platform.entry_id)


@pytest.mark.parametrize("load_device_file", ["fridge_freezer.json"])
@pytest.mark.parametrize("platforms", [(SENSOR_DOMAIN,)])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_fridge_freezer_sensor_states(
    hass: HomeAssistant,
    mock_miele_client: MagicMock,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    setup_platform: None,
) -> None:
    """Test sensor state."""

    await snapshot_platform(hass, entity_registry, snapshot, setup_platform.entry_id)


@pytest.mark.parametrize("load_device_file", ["oven.json"])
@pytest.mark.parametrize("platforms", [(SENSOR_DOMAIN,)])
async def test_oven_temperatures_scenario(
    hass: HomeAssistant,
    mock_miele_client: MagicMock,
    setup_platform: None,
    mock_config_entry: MockConfigEntry,
    device_fixture: MieleDevices,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Parametrized test for verifying temperature sensors for oven devices."""

    # Initial state when oven is created for the first time
    # — no core probe entities yet
    check_sensor_state(hass, "sensor.oven_temperature", "unknown", 0)
    check_sensor_state(hass, "sensor.oven_target_temperature", "unknown", 0)
    check_sensor_state(hass, "sensor.oven_core_temperature", None, 0)
    check_sensor_state(hass, "sensor.oven_core_target_temperature", None, 0)

    # Simulate temperature settings, no probe temperature
    device_fixture["DummyOven"]["state"]["targetTemperature"][0]["value_raw"] = 8000
    device_fixture["DummyOven"]["state"]["targetTemperature"][0]["value_localized"] = (
        80.0
    )
    device_fixture["DummyOven"]["state"]["temperature"][0]["value_raw"] = 2150
    device_fixture["DummyOven"]["state"]["temperature"][0]["value_localized"] = 21.5

    freezer.tick(timedelta(seconds=130))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    check_sensor_state(hass, "sensor.oven_temperature", "21.5", 1)
    check_sensor_state(hass, "sensor.oven_target_temperature", "80.0", 1)
    check_sensor_state(hass, "sensor.oven_core_temperature", None, 1)
    check_sensor_state(hass, "sensor.oven_core_target_temperature", None, 1)

    # Simulate unsetting temperature
    device_fixture["DummyOven"]["state"]["targetTemperature"][0]["value_raw"] = -32768
    device_fixture["DummyOven"]["state"]["targetTemperature"][0]["value_localized"] = (
        None
    )
    device_fixture["DummyOven"]["state"]["temperature"][0]["value_raw"] = -32768
    device_fixture["DummyOven"]["state"]["temperature"][0]["value_localized"] = None

    freezer.tick(timedelta(seconds=130))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    check_sensor_state(hass, "sensor.oven_temperature", "unknown", 2)
    check_sensor_state(hass, "sensor.oven_target_temperature", "unknown", 2)
    check_sensor_state(hass, "sensor.oven_core_temperature", None, 2)
    check_sensor_state(hass, "sensor.oven_core_target_temperature", None, 2)

    # Simulate temperature settings with probe temperature
    device_fixture["DummyOven"]["state"]["targetTemperature"][0]["value_raw"] = 8000
    device_fixture["DummyOven"]["state"]["targetTemperature"][0]["value_localized"] = (
        80.0
    )
    device_fixture["DummyOven"]["state"]["coreTargetTemperature"][0]["value_raw"] = 3000
    device_fixture["DummyOven"]["state"]["coreTargetTemperature"][0][
        "value_localized"
    ] = 30.0
    device_fixture["DummyOven"]["state"]["temperature"][0]["value_raw"] = 2183
    device_fixture["DummyOven"]["state"]["temperature"][0]["value_localized"] = 21.83
    device_fixture["DummyOven"]["state"]["coreTemperature"][0]["value_raw"] = 2200
    device_fixture["DummyOven"]["state"]["coreTemperature"][0]["value_localized"] = 22.0

    freezer.tick(timedelta(seconds=130))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    check_sensor_state(hass, "sensor.oven_temperature", "21.83", 3)
    check_sensor_state(hass, "sensor.oven_target_temperature", "80.0", 3)
    check_sensor_state(hass, "sensor.oven_core_temperature", "22.0", 2)
    check_sensor_state(hass, "sensor.oven_core_target_temperature", "30.0", 3)

    # Simulate unsetting temperature
    device_fixture["DummyOven"]["state"]["targetTemperature"][0]["value_raw"] = -32768
    device_fixture["DummyOven"]["state"]["targetTemperature"][0]["value_localized"] = (
        None
    )
    device_fixture["DummyOven"]["state"]["coreTargetTemperature"][0][
        "value_raw"
    ] = -32768
    device_fixture["DummyOven"]["state"]["coreTargetTemperature"][0][
        "value_localized"
    ] = None
    device_fixture["DummyOven"]["state"]["temperature"][0]["value_raw"] = -32768
    device_fixture["DummyOven"]["state"]["temperature"][0]["value_localized"] = None
    device_fixture["DummyOven"]["state"]["coreTemperature"][0]["value_raw"] = -32768
    device_fixture["DummyOven"]["state"]["coreTemperature"][0]["value_localized"] = None

    freezer.tick(timedelta(seconds=130))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    check_sensor_state(hass, "sensor.oven_temperature", "unknown", 4)
    check_sensor_state(hass, "sensor.oven_target_temperature", "unknown", 4)
    check_sensor_state(hass, "sensor.oven_core_temperature", "unknown", 4)
    check_sensor_state(hass, "sensor.oven_core_target_temperature", "unknown", 4)


def check_sensor_state(
    hass: HomeAssistant,
    sensor_entity: str,
    expected: str,
    step: int,
):
    """Check the state of sensor matches the expected state."""

    state = hass.states.get(sensor_entity)

    if expected is None:
        assert state is None, (
            f"[{sensor_entity}] Step {step + 1}: got {state.state}, expected nothing"
        )
    else:
        assert state is not None, f"Missing entity: {sensor_entity}"
        assert state.state == expected, (
            f"[{sensor_entity}] Step {step + 1}: got {state.state}, expected {expected}"
        )


@pytest.mark.parametrize("load_device_file", ["oven.json"])
@pytest.mark.parametrize("platforms", [(SENSOR_DOMAIN,)])
async def test_oven_core_probe_sensors_unknown_when_inactive(
    hass: HomeAssistant,
    mock_miele_client: MagicMock,
    setup_platform: None,
    device_fixture: MieleDevices,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Oven food-probe sensors must not expose API inactive sentinels.

    Miele uses raw value -32768 (centidegrees) when the probe is not in use. After the
    probe has reported a valid reading once, those entities must stay in the UI but
    their state must be unknown—not a bogus numeric temperature.
    """
    core_temp = "sensor.oven_core_temperature"
    core_target = "sensor.oven_core_target_temperature"

    assert hass.states.get(core_temp) is None
    assert hass.states.get(core_target) is None

    device_fixture["DummyOven"]["state"]["coreTargetTemperature"][0]["value_raw"] = 3000
    device_fixture["DummyOven"]["state"]["coreTargetTemperature"][0][
        "value_localized"
    ] = 30.0
    device_fixture["DummyOven"]["state"]["coreTemperature"][0]["value_raw"] = 2200
    device_fixture["DummyOven"]["state"]["coreTemperature"][0]["value_localized"] = 22.0

    freezer.tick(timedelta(seconds=130))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(core_temp) is not None
    assert hass.states.get(core_temp).state == "22.0"
    assert hass.states.get(core_target) is not None
    assert hass.states.get(core_target).state == "30.0"

    device_fixture["DummyOven"]["state"]["coreTargetTemperature"][0][
        "value_raw"
    ] = -32768
    device_fixture["DummyOven"]["state"]["coreTargetTemperature"][0][
        "value_localized"
    ] = None
    device_fixture["DummyOven"]["state"]["coreTemperature"][0]["value_raw"] = -32768
    device_fixture["DummyOven"]["state"]["coreTemperature"][0]["value_localized"] = None

    freezer.tick(timedelta(seconds=130))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(core_temp).state == STATE_UNKNOWN
    assert hass.states.get(core_target).state == STATE_UNKNOWN


@pytest.mark.parametrize("load_device_file", ["oven.json"])
@pytest.mark.parametrize("platforms", [(SENSOR_DOMAIN,)])
async def test_oven_core_probe_unknown_when_inactive_raw_scaled(
    hass: HomeAssistant,
    mock_miele_client: MagicMock,
    setup_platform: None,
    device_fixture: MieleDevices,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Some ovens report int16-min differently; both must be unknown.

    Both must map to unknown, not a numeric sensor state.
    """
    core_temp = "sensor.oven_core_temperature"

    device_fixture["DummyOven"]["state"]["coreTemperature"][0]["value_raw"] = 2200
    device_fixture["DummyOven"]["state"]["coreTemperature"][0]["value_localized"] = 22.0

    freezer.tick(timedelta(seconds=130))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(core_temp) is not None
    assert hass.states.get(core_temp).state == "22.0"

    device_fixture["DummyOven"]["state"]["coreTemperature"][0]["value_raw"] = -3276800
    device_fixture["DummyOven"]["state"]["coreTemperature"][0]["value_localized"] = None

    freezer.tick(timedelta(seconds=130))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(core_temp).state == STATE_UNKNOWN


@pytest.mark.parametrize("load_device_file", ["oven.json"])
@pytest.mark.parametrize("platforms", [(SENSOR_DOMAIN,)])
async def test_temperature_sensor_registry_lookup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_miele_client: MagicMock,
    setup_platform: None,
    device_fixture: MieleDevices,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test core temperature sensor provided after entity registry lookup."""

    # Initial state, the oven is showing core temperature (probe)
    freezer.tick(timedelta(seconds=130))
    device_fixture["DummyOven"]["state"]["coreTemperature"][0]["value_raw"] = 2200
    device_fixture["DummyOven"]["state"]["coreTemperature"][0]["value_localized"] = 22.0
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    entity_id = "sensor.oven_core_temperature"

    assert hass.states.get(entity_id) is not None
    assert hass.states.get(entity_id).state == "22.0"

    # reload device when turned off, reporting the invalid value
    mock_miele_client.get_devices.return_value = await async_load_json_object_fixture(
        hass, "oven.json", DOMAIN
    )

    # unload config entry and reload to make sure that the entity is still provided
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == "unavailable"

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "unknown"


@pytest.mark.parametrize("load_device_file", ["vacuum_device.json"])
@pytest.mark.parametrize("platforms", [(SENSOR_DOMAIN,)])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_vacuum_sensor_states(
    hass: HomeAssistant,
    mock_miele_client: MagicMock,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    setup_platform: None,
) -> None:
    """Test robot vacuum cleaner sensor state."""

    await snapshot_platform(hass, entity_registry, snapshot, setup_platform.entry_id)


@pytest.mark.parametrize("load_device_file", ["fan_devices.json"])
@pytest.mark.parametrize("platforms", [(SENSOR_DOMAIN,)])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_fan_hob_sensor_states(
    hass: HomeAssistant,
    mock_miele_client: MagicMock,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    setup_platform: None,
) -> None:
    """Test robot fan / hob sensor state."""

    await snapshot_platform(hass, entity_registry, snapshot, setup_platform.entry_id)


@pytest.mark.parametrize("load_device_file", ["coffee_system.json"])
@pytest.mark.parametrize("platforms", [(SENSOR_DOMAIN,)])
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_coffee_system_sensor_states(
    hass: HomeAssistant,
    mock_miele_client: MagicMock,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    setup_platform: None,
) -> None:
    """Test coffee system sensor state."""

    await snapshot_platform(hass, entity_registry, snapshot, setup_platform.entry_id)


@pytest.mark.parametrize("load_device_file", ["laundry.json"])
@pytest.mark.parametrize("platforms", [(SENSOR_DOMAIN,)])
async def test_laundry_wash_scenario(
    hass: HomeAssistant,
    mock_miele_client: MagicMock,
    setup_platform: None,
    mock_config_entry: MockConfigEntry,
    device_fixture: MieleDevices,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test time sensors for washing machine when API glitches at end."""

    step = 0
    freezer.move_to("2025-05-31T12:00:00+00:00")

    # Initial state when the washing machine is off
    check_sensor_state(hass, "sensor.washing_machine", "off", step)
    check_sensor_state(hass, "sensor.washing_machine_program", "no_program", step)
    check_sensor_state(
        hass, "sensor.washing_machine_program_phase", "not_running", step
    )
    check_sensor_state(
        hass, "sensor.washing_machine_target_temperature", "unknown", step
    )
    check_sensor_state(hass, "sensor.washing_machine_spin_speed", "unknown", step)
    # OFF -> remaining forced to unknown
    check_sensor_state(hass, "sensor.washing_machine_remaining_time", "unknown", step)
    # OFF -> elapsed forced to unknown (some devices continue
    # reporting last value of last cycle)
    check_sensor_state(hass, "sensor.washing_machine_elapsed_time", "unknown", step)
    check_sensor_state(hass, "sensor.washing_machine_start", "unknown", step)
    check_sensor_state(hass, "sensor.washing_machine_finish", "unknown", step)
    # consumption sensors have to report "unknown" when the device is not working
    check_sensor_state(
        hass, "sensor.washing_machine_energy_consumption", "unknown", step
    )
    check_sensor_state(
        hass, "sensor.washing_machine_water_consumption", "unknown", step
    )

    # Simulate program started
    device_fixture["DummyWasher"]["state"]["status"]["value_raw"] = 5
    device_fixture["DummyWasher"]["state"]["status"]["value_localized"] = "In use"
    device_fixture["DummyWasher"]["state"]["ProgramID"]["value_raw"] = 3
    device_fixture["DummyWasher"]["state"]["ProgramID"]["value_localized"] = (
        "Minimum iron"
    )
    device_fixture["DummyWasher"]["state"]["programPhase"]["value_raw"] = 260
    device_fixture["DummyWasher"]["state"]["programPhase"]["value_localized"] = (
        "Main wash"
    )
    device_fixture["DummyWasher"]["state"]["remainingTime"][0] = 1
    device_fixture["DummyWasher"]["state"]["remainingTime"][1] = 45
    device_fixture["DummyWasher"]["state"]["targetTemperature"][0]["value_raw"] = 3000
    device_fixture["DummyWasher"]["state"]["targetTemperature"][0][
        "value_localized"
    ] = 30.0
    device_fixture["DummyWasher"]["state"]["elapsedTime"][0] = 0
    device_fixture["DummyWasher"]["state"]["elapsedTime"][1] = 12
    device_fixture["DummyWasher"]["state"]["spinningSpeed"]["value_raw"] = 1200
    device_fixture["DummyWasher"]["state"]["spinningSpeed"]["value_localized"] = "1200"
    device_fixture["DummyWasher"]["state"]["ecoFeedback"] = {
        "currentEnergyConsumption": {
            "value": 0.9,
            "unit": "kWh",
        },
        "currentWaterConsumption": {
            "value": 52,
            "unit": "l",
        },
    }

    freezer.move_to("2025-05-31T12:30:00+00:00")
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # at this point, appliance is working, but it started reporting a
    # value from last cycle, so it is forced to 0
    check_sensor_state(hass, "sensor.washing_machine_energy_consumption", "0", step)
    check_sensor_state(hass, "sensor.washing_machine_water_consumption", "0", step)

    # intermediate step, only to report new consumption values
    device_fixture["DummyWasher"]["state"]["ecoFeedback"] = {
        "currentEnergyConsumption": {
            "value": 0.0,
            "unit": "kWh",
        },
        "currentWaterConsumption": {
            "value": 0,
            "unit": "l",
        },
    }
    device_fixture["DummyWasher"]["state"]["elapsedTime"][0] = 0
    device_fixture["DummyWasher"]["state"]["elapsedTime"][1] = 14
    device_fixture["DummyWasher"]["state"]["remainingTime"][0] = 1
    device_fixture["DummyWasher"]["state"]["remainingTime"][1] = 43

    freezer.move_to("2025-05-31T12:32:00+00:00")
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    step += 1

    check_sensor_state(hass, "sensor.washing_machine", "in_use", step)
    check_sensor_state(hass, "sensor.washing_machine_program", "minimum_iron", step)
    check_sensor_state(hass, "sensor.washing_machine_program_phase", "main_wash", step)
    check_sensor_state(hass, "sensor.washing_machine_target_temperature", "30.0", step)
    check_sensor_state(hass, "sensor.washing_machine_spin_speed", "1200", step)
    # IN_USE -> elapsed, remaining time from API (normal case)
    check_sensor_state(hass, "sensor.washing_machine_remaining_time", "103", step)
    check_sensor_state(hass, "sensor.washing_machine_elapsed_time", "14", step)
    check_sensor_state(
        hass, "sensor.washing_machine_start", "2025-05-31T12:18:00+00:00", step
    )
    check_sensor_state(
        hass, "sensor.washing_machine_finish", "2025-05-31T14:15:00+00:00", step
    )
    check_sensor_state(hass, "sensor.washing_machine_energy_consumption", "0.0", step)
    check_sensor_state(hass, "sensor.washing_machine_water_consumption", "0", step)

    # intermediate step, only to report new consumption values
    device_fixture["DummyWasher"]["state"]["ecoFeedback"] = {
        "currentEnergyConsumption": {
            "value": 0.1,
            "unit": "kWh",
        },
        "currentWaterConsumption": {
            "value": 7,
            "unit": "l",
        },
    }

    freezer.move_to("2025-05-31T12:34:00+00:00")
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # at this point, it starts reporting value from API
    check_sensor_state(hass, "sensor.washing_machine_energy_consumption", "0.1", step)
    check_sensor_state(hass, "sensor.washing_machine_water_consumption", "7", step)

    # Simulate rinse hold phase
    device_fixture["DummyWasher"]["state"]["status"]["value_raw"] = 11
    device_fixture["DummyWasher"]["state"]["status"]["value_localized"] = "Rinse hold"
    device_fixture["DummyWasher"]["state"]["programPhase"]["value_raw"] = 262
    device_fixture["DummyWasher"]["state"]["programPhase"]["value_localized"] = (
        "Rinse hold"
    )
    device_fixture["DummyWasher"]["state"]["remainingTime"][0] = 0
    device_fixture["DummyWasher"]["state"]["remainingTime"][1] = 8
    device_fixture["DummyWasher"]["state"]["elapsedTime"][0] = 1
    device_fixture["DummyWasher"]["state"]["elapsedTime"][1] = 49

    freezer.move_to("2025-05-31T14:07:00+00:00")
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    step += 1

    check_sensor_state(hass, "sensor.washing_machine", "rinse_hold", step)
    check_sensor_state(hass, "sensor.washing_machine_program", "minimum_iron", step)
    check_sensor_state(hass, "sensor.washing_machine_program_phase", "rinse_hold", step)
    check_sensor_state(hass, "sensor.washing_machine_target_temperature", "30.0", step)
    check_sensor_state(hass, "sensor.washing_machine_spin_speed", "1200", step)
    # RINSE HOLD -> elapsed, remaining time from API (normal case)
    check_sensor_state(hass, "sensor.washing_machine_remaining_time", "8", step)
    check_sensor_state(hass, "sensor.washing_machine_elapsed_time", "109", step)
    check_sensor_state(
        hass, "sensor.washing_machine_start", "2025-05-31T12:18:00+00:00", step
    )
    check_sensor_state(
        hass, "sensor.washing_machine_finish", "2025-05-31T14:15:00+00:00", step
    )

    # Simulate program ended
    device_fixture["DummyWasher"]["state"]["status"]["value_raw"] = 7
    device_fixture["DummyWasher"]["state"]["status"]["value_localized"] = "Finished"
    device_fixture["DummyWasher"]["state"]["programPhase"]["value_raw"] = 267
    device_fixture["DummyWasher"]["state"]["programPhase"]["value_localized"] = (
        "Anti-crease"
    )
    device_fixture["DummyWasher"]["state"]["remainingTime"][0] = 0
    device_fixture["DummyWasher"]["state"]["remainingTime"][1] = 0
    device_fixture["DummyWasher"]["state"]["elapsedTime"][0] = 0
    device_fixture["DummyWasher"]["state"]["elapsedTime"][1] = 0
    device_fixture["DummyWasher"]["state"]["ecoFeedback"] = None

    freezer.move_to("2025-05-31T14:30:00+00:00")
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    step += 1

    check_sensor_state(hass, "sensor.washing_machine", "program_ended", step)
    check_sensor_state(hass, "sensor.washing_machine_program", "minimum_iron", step)
    check_sensor_state(
        hass, "sensor.washing_machine_program_phase", "anti_crease", step
    )
    check_sensor_state(hass, "sensor.washing_machine_target_temperature", "30.0", step)
    check_sensor_state(hass, "sensor.washing_machine_spin_speed", "1200", step)
    # PROGRAM_ENDED -> remaining time forced to 0
    check_sensor_state(hass, "sensor.washing_machine_remaining_time", "0", step)
    # PROGRAM_ENDED -> elapsed time kept from last program
    # (some devices immediately go to 0)
    check_sensor_state(hass, "sensor.washing_machine_elapsed_time", "109", step)
    check_sensor_state(
        hass, "sensor.washing_machine_start", "2025-05-31T12:18:00+00:00", step
    )
    check_sensor_state(
        hass, "sensor.washing_machine_finish", "2025-05-31T14:15:00+00:00", step
    )
    # consumption values now report last known value,
    # API might start reporting null object
    check_sensor_state(hass, "sensor.washing_machine_energy_consumption", "0.1", step)
    check_sensor_state(hass, "sensor.washing_machine_water_consumption", "7", step)

    # Simulate when door is opened after program ended
    device_fixture["DummyWasher"]["state"]["status"]["value_raw"] = 3
    device_fixture["DummyWasher"]["state"]["status"]["value_localized"] = (
        "Programme selected"
    )
    device_fixture["DummyWasher"]["state"]["programPhase"]["value_raw"] = 256
    device_fixture["DummyWasher"]["state"]["programPhase"]["value_localized"] = ""
    device_fixture["DummyWasher"]["state"]["targetTemperature"][0]["value_raw"] = 4000
    device_fixture["DummyWasher"]["state"]["targetTemperature"][0][
        "value_localized"
    ] = 40.0
    device_fixture["DummyWasher"]["state"]["remainingTime"][0] = 1
    device_fixture["DummyWasher"]["state"]["remainingTime"][1] = 59
    device_fixture["DummyWasher"]["state"]["elapsedTime"][0] = 0
    device_fixture["DummyWasher"]["state"]["elapsedTime"][1] = 0

    freezer.move_to("2025-05-31T14:32:00+00:00")
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    step += 1

    check_sensor_state(hass, "sensor.washing_machine", "programmed", step)
    check_sensor_state(hass, "sensor.washing_machine_program", "minimum_iron", step)
    check_sensor_state(
        hass, "sensor.washing_machine_program_phase", "not_running", step
    )
    check_sensor_state(hass, "sensor.washing_machine_target_temperature", "40.0", step)
    check_sensor_state(hass, "sensor.washing_machine_spin_speed", "1200", step)
    # PROGRAMMED -> elapsed, remaining time from API (normal case)
    check_sensor_state(hass, "sensor.washing_machine_remaining_time", "119", step)
    check_sensor_state(hass, "sensor.washing_machine_elapsed_time", "0", step)
    check_sensor_state(hass, "sensor.washing_machine_start", "unknown", step)
    check_sensor_state(
        hass, "sensor.washing_machine_finish", "2025-05-31T16:31:00+00:00", step
    )


@pytest.mark.parametrize("load_device_file", ["oven.json"])
@pytest.mark.parametrize(
    ("appliance", "model", "version", "program_id", "expected"),
    [
        pytest.param(12, "H6860-60BP", 2, 7, "fan_plus", id="legacy-oven"),
        pytest.param(12, "H 6260 B", 2, 7, "conventional_heat", id="class-1-oven"),
        pytest.param(12, "H7660BP", 4, 7, "auto_roast", id="new-oven"),
        pytest.param(12, "H7660BP", 4, 465, "lasagne", id="oven-recipe"),
        pytest.param(67, "DO7860", 4, 13, "fan_plus", id="dialog-shared"),
        pytest.param(67, "DO7860", 4, 3031, "lasagne", id="dialog-recipe"),
        pytest.param(13, "H6800BMX", 2, 7, "bottom_heat", id="microwave-oven"),
        pytest.param(13, "H6800BMX", 2, 15, "browning", id="microwave-browning"),
        pytest.param(15, "DG6600", 2, 1, "steam_cooking", id="steam-oven"),
        pytest.param(31, "DGC 6860 D", 2, 1, "fan_plus", id="combi-fan"),
        pytest.param(31, "DGC 6860 D", 2, 3, "conventional_heat", id="combi-heat"),
        pytest.param(31, "DGC6400", 2, 1, "combination_mode", id="class-2-combi"),
        pytest.param(31, "DGC7460", 4, 2078, "potato_wedges", id="new-combi"),
        pytest.param(
            31, "DGC7460", 4, 3419, "prawns_and_green_beans", id="combi-recipe"
        ),
        pytest.param(45, "DGM6800", 2, 2, "microwave", id="steam-microwave"),
        pytest.param(1, "WMG823", 2, 2, "cottons", id="legacy-washer"),
        pytest.param(1, "WWH860", 4, 2, "normal", id="new-washer"),
        pytest.param(1, "WWH860", 4, 19, "drain_only", id="drain-only"),
        pytest.param(1, "WWH860", 4, 20, "spin_only", id="spin-only"),
        pytest.param(1, "WWH860", 4, 21, "drain_spin", id="drain-and-spin"),
        pytest.param(24, "WTR870", 3, 255, "mobile_start", id="mobile-start"),
        pytest.param(24, "WTR870", 4, 61, "down_duvets", id="washer-dryer"),
        pytest.param(2, "TMV840WP", 2, 24, "cottons_hygiene", id="dryer-hygiene"),
        pytest.param(2, "TSL783WP", 4, 24, "steam_care", id="dryer-steam-care"),
        pytest.param(2, "TCR790WP", 4, 40, "minimum_iron_hygiene", id="dryer-iron"),
        pytest.param(7, "G6865-W", 2, 28, "eco", id="legacy-dishwasher"),
        pytest.param(7, "G6865-W", 2, 44, "glasses_warm", id="legacy-glasses"),
        pytest.param(7, "G6865-W", 2, 29, "quick_wash_40_c", id="legacy-quick-wash"),
        pytest.param(7, "G7310", 4, 29, "glasses", id="new-glasses"),
        pytest.param(7, "G7310", 4, 28, "intensive", id="new-dishwasher"),
        pytest.param(7, "G7196", 4, 216, "quick_intense", id="quick-intense"),
        pytest.param(17, "CM6160", 4, 24054, "japanese_tea", id="second-profile"),
        pytest.param(17, "CM6160", 4, 24029, "japanese_tea_pot", id="tea-pot"),
        pytest.param(17, "CM6160", 4, 24030, "coffee_pot", id="coffee-pot"),
    ],
)
async def test_program_by_appliance(
    hass: HomeAssistant,
    mock_miele_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    appliance: int,
    model: str,
    version: int,
    program_id: int,
    expected: str,
) -> None:
    """Test that appliance type, protocol and oven family disambiguate program IDs."""
    device = mock_miele_client.get_devices.return_value["DummyOven"]
    ident = device["ident"]
    ident["deviceName"] = "Test appliance"
    ident["type"]["value_raw"] = appliance
    ident["deviceIdentLabel"]["techType"] = model
    ident["protocolVersion"] = version
    device["state"]["ProgramID"]["value_raw"] = program_id
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("sensor.test_appliance_program")
    assert state is not None
    assert state.state == expected
    assert expected in state.attributes[SensorEntityCapabilityAttribute.OPTIONS]


@pytest.mark.parametrize("load_device_file", ["oven.json"])
async def test_legacy_oven_program_options(
    hass: HomeAssistant,
    mock_miele_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Only remove an option when all of its IDs have been reassigned."""
    oven = mock_miele_client.get_devices.return_value["DummyOven"]
    oven["ident"]["protocolVersion"] = 2
    oven["ident"]["deviceIdentLabel"]["techType"] = "H6860-60BP"
    oven["state"]["ProgramID"]["value_raw"] = 19
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("sensor.oven_program")
    assert state.state == "moisture_plus"
    options = state.attributes[SensorEntityCapabilityAttribute.OPTIONS]
    assert "microwave" not in options
    assert "moisture_plus_fan_plus" in options  # ID 40 is reassigned, but 49 remains.
    assert "prawns_and_green_beans" not in options


@pytest.mark.parametrize("load_device_file", ["laundry.json"])
@pytest.mark.parametrize(
    ("protocol", "program_id", "expected"),
    [
        pytest.param({"protocolVersion": 4}, 2, "cottons", id="normal"),
        pytest.param({"protocolVersion": 4}, 6, "warm_air", id="time-dry"),
        pytest.param({"protocolVersion": 4}, 10, "pre_ironing", id="pre-ironing"),
        pytest.param({"protocolVersion": 3}, 38, "pre_ironing", id="smoothing"),
        pytest.param(
            {"protocolVersion": 2}, 100, "gentle_smoothing", id="legacy-smoothing"
        ),
        pytest.param({"protocolVersion": 4}, 20, "large_pillows", id="pillows"),
        pytest.param({"protocolVersion": 4}, 60, "dry_fresh", id="dry-fresh"),
        pytest.param({"protocolVersion": 3}, 60, "dry_fresh", id="protocol-3"),
        pytest.param({"protocolVersion": 2}, 20, "cottons", id="legacy-cottons"),
        pytest.param({"protocolVersion": 2}, 60, "warm_air", id="legacy-warm-air"),
        pytest.param({"protocolVersion": 2}, 200, "large_pillows", id="legacy-pillows"),
        pytest.param({"protocolVersion": 7}, 60, "warm_air", id="unsupported-protocol"),
        pytest.param({"protocolVersion": 7}, 301, "wash2dry", id="wash2dry"),
        pytest.param({}, 60, "warm_air", id="missing-protocol"),
    ],
)
async def test_dryer_program_update_without_protocol(
    hass: HomeAssistant,
    mock_miele_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    protocol: dict[str, int],
    program_id: int,
    expected: str,
) -> None:
    """Test an update without a protocol version uses the initial identification."""
    dryer = mock_miele_client.get_devices.return_value["DummyDryer"]
    del dryer["ident"]["protocolVersion"]
    dryer["ident"].update(protocol)
    await setup_integration(hass, mock_config_entry)

    update = await async_load_json_object_fixture(hass, "laundry.json", DOMAIN)
    del update["DummyDryer"]["ident"]["protocolVersion"]
    update["DummyDryer"]["state"]["ProgramID"]["value_raw"] = program_id
    await get_data_callback(mock_miele_client)(update)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.tumble_dryer_program").state == expected


@pytest.mark.parametrize("load_device_file", ["laundry.json"])
async def test_dryer_protocol_reported_later(
    hass: HomeAssistant,
    mock_miele_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Use the shared mapping until the dryer reports its protocol."""
    dryer = mock_miele_client.get_devices.return_value["DummyDryer"]
    del dryer["ident"]["protocolVersion"]
    dryer["state"]["ProgramID"]["value_raw"] = 60
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("sensor.tumble_dryer_program")
    assert state.state == "warm_air"
    assert "dry_fresh" not in state.attributes[SensorEntityCapabilityAttribute.OPTIONS]

    update = await async_load_json_object_fixture(hass, "laundry.json", DOMAIN)
    update["DummyDryer"]["state"]["ProgramID"]["value_raw"] = 60
    await get_data_callback(mock_miele_client)(update)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.tumble_dryer_program")
    assert state.state == "dry_fresh"
    assert "dry_fresh" in state.attributes[SensorEntityCapabilityAttribute.OPTIONS]


@pytest.mark.parametrize("load_device_file", ["laundry.json"])
@pytest.mark.parametrize("platforms", [(SENSOR_DOMAIN,)])
async def test_laundry_dry_scenario(
    hass: HomeAssistant,
    mock_miele_client: MagicMock,
    setup_platform: None,
    mock_config_entry: MockConfigEntry,
    device_fixture: MieleDevices,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test time sensors for tumble dryer when API reports stale time."""

    step = 0
    freezer.move_to("2025-05-31T12:00:00+00:00")

    # Initial state when the washing machine is off
    check_sensor_state(hass, "sensor.tumble_dryer", "off", step)
    check_sensor_state(hass, "sensor.tumble_dryer_program", "no_program", step)
    check_sensor_state(hass, "sensor.tumble_dryer_program_phase", "not_running", step)
    check_sensor_state(hass, "sensor.tumble_dryer_drying_step", "unknown", step)
    # OFF -> elapsed, remaining forced to unknown (some devices
    # continue reporting last value of last cycle)
    check_sensor_state(hass, "sensor.tumble_dryer_remaining_time", "unknown", step)
    check_sensor_state(hass, "sensor.tumble_dryer_elapsed_time", "unknown", step)
    check_sensor_state(hass, "sensor.tumble_dryer_start", "unknown", step)
    check_sensor_state(hass, "sensor.tumble_dryer_finish", "unknown", step)

    # Simulate program started
    device_fixture["DummyDryer"]["state"]["status"]["value_raw"] = 5
    device_fixture["DummyDryer"]["state"]["status"]["value_localized"] = "In use"
    device_fixture["DummyDryer"]["state"]["ProgramID"]["value_raw"] = 3
    device_fixture["DummyDryer"]["state"]["ProgramID"]["value_localized"] = (
        "Minimum iron"
    )
    device_fixture["DummyDryer"]["state"]["programPhase"]["value_raw"] = 514
    device_fixture["DummyDryer"]["state"]["programPhase"]["value_localized"] = "Drying"
    device_fixture["DummyDryer"]["state"]["remainingTime"][0] = 0
    device_fixture["DummyDryer"]["state"]["remainingTime"][1] = 49
    device_fixture["DummyDryer"]["state"]["elapsedTime"][0] = 0
    device_fixture["DummyDryer"]["state"]["elapsedTime"][1] = 20
    device_fixture["DummyDryer"]["state"]["dryingStep"]["value_raw"] = 2
    device_fixture["DummyDryer"]["state"]["dryingStep"]["value_localized"] = "Normal"

    freezer.move_to("2025-05-31T12:30:00+00:00")
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    step += 1

    check_sensor_state(hass, "sensor.tumble_dryer", "in_use", step)
    check_sensor_state(hass, "sensor.tumble_dryer_program", "minimum_iron", step)
    check_sensor_state(hass, "sensor.tumble_dryer_program_phase", "drying", step)
    check_sensor_state(hass, "sensor.tumble_dryer_drying_step", "normal", step)
    # IN_USE -> elapsed, remaining time from API (normal case)
    check_sensor_state(hass, "sensor.tumble_dryer_remaining_time", "49", step)
    check_sensor_state(hass, "sensor.tumble_dryer_elapsed_time", "20", step)
    check_sensor_state(
        hass, "sensor.tumble_dryer_start", "2025-05-31T12:10:00+00:00", step
    )
    check_sensor_state(
        hass, "sensor.tumble_dryer_finish", "2025-05-31T13:19:00+00:00", step
    )

    # Simulate program end
    device_fixture["DummyDryer"]["state"]["status"]["value_raw"] = 7
    device_fixture["DummyDryer"]["state"]["status"]["value_localized"] = "Finished"
    device_fixture["DummyDryer"]["state"]["programPhase"]["value_raw"] = 522
    device_fixture["DummyDryer"]["state"]["programPhase"]["value_localized"] = (
        "Finished"
    )
    device_fixture["DummyDryer"]["state"]["remainingTime"][0] = 0
    device_fixture["DummyDryer"]["state"]["remainingTime"][1] = 0
    device_fixture["DummyDryer"]["state"]["elapsedTime"][0] = 1
    device_fixture["DummyDryer"]["state"]["elapsedTime"][1] = 18

    freezer.move_to("2025-05-31T14:30:00+00:00")
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    step += 1

    check_sensor_state(hass, "sensor.tumble_dryer", "program_ended", step)
    check_sensor_state(hass, "sensor.tumble_dryer_program", "minimum_iron", step)
    check_sensor_state(hass, "sensor.tumble_dryer_program_phase", "finished", step)
    check_sensor_state(hass, "sensor.tumble_dryer_drying_step", "normal", step)
    # PROGRAM_ENDED -> remaining time forced to 0
    check_sensor_state(hass, "sensor.tumble_dryer_remaining_time", "0", step)
    # PROGRAM_ENDED -> elapsed time kept from last program
    # (some devices immediately go to 0)
    check_sensor_state(hass, "sensor.tumble_dryer_elapsed_time", "20", step)
    check_sensor_state(
        hass, "sensor.tumble_dryer_start", "2025-05-31T12:10:00+00:00", step
    )
    check_sensor_state(
        hass, "sensor.tumble_dryer_finish", "2025-05-31T13:19:00+00:00", step
    )


@pytest.mark.parametrize("restore_state", ["45", STATE_UNKNOWN, STATE_UNAVAILABLE])
@pytest.mark.parametrize(
    "restore_state_abs", ["2025-05-31T13:19:00+00:00", STATE_UNKNOWN, STATE_UNAVAILABLE]
)
@pytest.mark.parametrize("load_device_file", ["laundry.json"])
@pytest.mark.parametrize("platforms", [(SENSOR_DOMAIN,)])
async def test_elapsed_time_sensor_restored(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_miele_client: MagicMock,
    setup_platform: None,
    device_fixture: MieleDevices,
    freezer: FrozenDateTimeFactory,
    restore_state,
    restore_state_abs,
) -> None:
    """Test that elapsed time returns the restored value when program ended."""

    entity_id = "sensor.washing_machine_elapsed_time"
    entity_id_abs = "sensor.washing_machine_finish"

    # Simulate program started
    device_fixture["DummyWasher"]["state"]["status"]["value_raw"] = 5
    device_fixture["DummyWasher"]["state"]["status"]["value_localized"] = "In use"
    device_fixture["DummyWasher"]["state"]["ProgramID"]["value_raw"] = 3
    device_fixture["DummyWasher"]["state"]["ProgramID"]["value_localized"] = (
        "Minimum iron"
    )
    device_fixture["DummyWasher"]["state"]["programPhase"]["value_raw"] = 260
    device_fixture["DummyWasher"]["state"]["programPhase"]["value_localized"] = (
        "Main wash"
    )
    device_fixture["DummyWasher"]["state"]["remainingTime"][0] = 1
    device_fixture["DummyWasher"]["state"]["remainingTime"][1] = 45
    device_fixture["DummyWasher"]["state"]["targetTemperature"][0]["value_raw"] = 3000
    device_fixture["DummyWasher"]["state"]["targetTemperature"][0][
        "value_localized"
    ] = 30.0
    device_fixture["DummyWasher"]["state"]["elapsedTime"][0] = 0
    device_fixture["DummyWasher"]["state"]["elapsedTime"][1] = 12
    device_fixture["DummyWasher"]["state"]["spinningSpeed"]["value_raw"] = 1200
    device_fixture["DummyWasher"]["state"]["spinningSpeed"]["value_localized"] = "1200"

    freezer.move_to(datetime(2025, 5, 31, 12, 30, tzinfo=UTC))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == "12"
    assert hass.states.get(entity_id_abs).state == "2025-05-31T14:15:00+00:00"

    # Simulate program ended
    device_fixture["DummyWasher"]["state"]["status"]["value_raw"] = 7
    device_fixture["DummyWasher"]["state"]["status"]["value_localized"] = "Finished"
    device_fixture["DummyWasher"]["state"]["programPhase"]["value_raw"] = 267
    device_fixture["DummyWasher"]["state"]["programPhase"]["value_localized"] = (
        "Anti-crease"
    )
    device_fixture["DummyWasher"]["state"]["remainingTime"][0] = 0
    device_fixture["DummyWasher"]["state"]["remainingTime"][1] = 0
    device_fixture["DummyWasher"]["state"]["elapsedTime"][0] = 0
    device_fixture["DummyWasher"]["state"]["elapsedTime"][1] = 0

    freezer.move_to(datetime(2025, 5, 31, 14, 20, tzinfo=UTC))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # unload config entry and reload to make sure that the state is restored

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == "unavailable"
    assert hass.states.get(entity_id_abs).state == "unavailable"

    # simulate restore with state different from native value
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(
                    entity_id,
                    restore_state,
                    {
                        "unit_of_measurement": "min",
                    },
                ),
                {
                    "native_value": "12",
                    "native_unit_of_measurement": "min",
                },
            ),
            (
                State(
                    entity_id_abs,
                    restore_state_abs,
                    {"device_class": "timestamp"},
                ),
                {
                    "native_value": datetime(2025, 5, 31, 14, 15, tzinfo=UTC),
                    "native_unit_of_measurement": None,
                },
            ),
        ],
    )
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # check that elapsed time is the one restored and not the value reported by API (0)
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "12"

    # check that absolute time is the one restored and not the value reported by API
    state = hass.states.get(entity_id_abs)
    assert state is not None
    assert state.state == "2025-05-31T14:15:00+00:00"


def _core_temperature_entry(value_raw: object | None) -> MieleTemperature:
    """Build a MieleTemperature like the API returns for core/zone readings."""
    return MieleTemperature({"value_raw": value_raw})


@pytest.mark.parametrize(
    ("entries", "index", "expected"),
    [
        ([], 0, None),
        ([_core_temperature_entry(2200)], 1, None),
        ([_core_temperature_entry(None)], 0, None),
        ([_core_temperature_entry(-32768)], 0, None),
        ([_core_temperature_entry(-32766)], 0, None),
        ([_core_temperature_entry(-3276800)], 0, None),
        ([_core_temperature_entry(-3276600)], 0, None),
        ([_core_temperature_entry(2150)], 0, 21.5),
    ],
)
def test_convert_temperature(
    entries: list[MieleTemperature],
    index: int,
    expected: float | None,
) -> None:
    """Cover _convert_temperature branches."""
    assert _convert_temperature(entries, index) == expected


def test_convert_temperature_invalid_raw_types() -> None:
    """int() must not raise: bad API payloads become unknown."""
    assert _convert_temperature([_core_temperature_entry("n/a")], 0) is None
    assert _convert_temperature([_core_temperature_entry([1])], 0) is None


@pytest.mark.parametrize(
    ("tech_type", "expected"),
    [
        ("KM7575", 6),
        ("KM7699", 5),
        ("KM7899", 5),
        ("KM7999 FR/R01", 5),
        ("KMX 123", 6),
        ("KMDA7774-1 R01", 5),
        ("Unknown model", 4),
    ],
)
def test_get_plate_count(tech_type: str, expected: int) -> None:
    """Cover _get_plate_count prefix matching, including the KM7999 entry."""
    assert _get_plate_count(tech_type) == expected


async def test_filling_level_sensors_added_after_recovery(
    hass: HomeAssistant,
    mock_miele_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test filling level sensors are added once the endpoint recovers."""
    mock_miele_client.get_filling_levels.side_effect = ClientResponseError(
        Mock(), Mock(), status=http.HTTPStatus.SERVICE_UNAVAILABLE
    )
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("sensor.washing_machine_twindos_1_level") is None

    mock_miele_client.get_filling_levels.side_effect = None
    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.washing_machine_twindos_1_level").state == "63"

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


async def test_filling_levels_polling_stops_without_sensors_after_recovery(
    hass: HomeAssistant,
    mock_miele_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test polling stops after recovery when no filling level sensors exist."""
    mock_miele_client.get_filling_levels.side_effect = TimeoutError
    await setup_integration(hass, mock_config_entry)

    mock_miele_client.get_filling_levels.side_effect = None
    mock_miele_client.get_filling_levels.return_value = []
    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_miele_client.get_filling_levels.call_count == 2

    freezer.tick(timedelta(seconds=120))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_miele_client.get_filling_levels.call_count == 2
