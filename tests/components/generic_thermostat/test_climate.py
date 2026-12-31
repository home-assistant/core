"""The tests for the generic_thermostat."""

import datetime as dt
from typing import Any
from unittest.mock import patch

from freezegun import freeze_time
from freezegun.api import FrozenDateTimeFactory
import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockUser,
    assert_setup_component,
    async_fire_time_changed,
    async_mock_service,
    get_fixture_path,
    mock_restore_cache,
    mock_restore_cache_with_extra_data,
    setup_test_component_platform,
)

from homeassistant import config as hass_config, core as ha
from homeassistant.components import input_boolean, switch
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    PRESET_ACTIVITY,
    PRESET_AWAY,
    PRESET_COMFORT,
    PRESET_ECO,
    PRESET_HOME,
    PRESET_NONE,
    PRESET_SLEEP,
    ClimateEntityStateAttribute,
    HVACMode,
)
from homeassistant.components.generic_thermostat.const import DOMAIN
from homeassistant.components.homeassistant import HomeAssistantService
from homeassistant.const import (
    SERVICE_RELOAD,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfTemperature,
)
from homeassistant.core import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    Context,
    CoreState,
    HomeAssistant,
    ServiceCall,
    State,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import (
    device_registry as dr,
    entity_platform,
    entity_registry as er,
)
from homeassistant.helpers.typing import StateType
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import (
    METRIC_SYSTEM,
    US_CUSTOMARY_SYSTEM,
    UnitSystem,
)

from tests.components.climate import common
from tests.components.switch.common import MockSwitch

ENTITY = "climate.test"
ENT_SENSOR = "sensor.test"
ENT_SWITCH = "switch.test"
HEAT_ENTITY = "climate.test_heat"
COOL_ENTITY = "climate.test_cool"
ATTR_AWAY_MODE = "away_mode"
MIN_TEMP = 3.0
MAX_TEMP = 65.0
TARGET_TEMP = 42.0
COLD_TOLERANCE = 0.5
HOT_TOLERANCE = 0.5
TARGET_TEMP_STEP = 0.5
CONFIG_ENTRY_OPTIONS = {
    "name": "Test",
    "heater": ENT_SWITCH,
    "target_sensor": ENT_SENSOR,
    "ac_mode": False,
    "cold_tolerance": 0.3,
    "hot_tolerance": 0.3,
}


async def test_setup_missing_conf(hass: HomeAssistant) -> None:
    """Test set up heat_control with missing config values."""
    config = {
        "platform": "generic_thermostat",
        "name": "test",
        "target_sensor": ENT_SENSOR,
    }
    with assert_setup_component(0):
        await async_setup_component(hass, "climate", {"climate": config})


async def test_valid_conf(hass: HomeAssistant) -> None:
    """Test set up generic_thermostat with valid config values."""
    assert await async_setup_component(
        hass,
        "climate",
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
            }
        },
    )


@pytest.fixture
async def setup_comp_1(hass: HomeAssistant) -> None:
    """Initialize components."""
    hass.config.units = METRIC_SYSTEM
    assert await async_setup_component(hass, "homeassistant", {})
    await hass.async_block_till_done()


@pytest.mark.usefixtures("setup_comp_1")
async def test_heater_input_boolean(hass: HomeAssistant) -> None:
    """Test heater switching input_boolean."""
    heater_switch = "input_boolean.test"
    assert await async_setup_component(
        hass, input_boolean.DOMAIN, {"input_boolean": {"test": None}}
    )

    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "heater": heater_switch,
                "target_sensor": ENT_SENSOR,
                "initial_hvac_mode": HVACMode.HEAT,
            }
        },
    )
    await hass.async_block_till_done()

    assert hass.states.get(heater_switch).state == STATE_OFF

    _setup_sensor(hass, 18)
    await hass.async_block_till_done()
    await common.async_set_temperature(hass, 23)
    await hass.async_block_till_done()

    assert hass.states.get(heater_switch).state == STATE_ON


@pytest.mark.usefixtures("setup_comp_1")
async def test_heater_switch(
    hass: HomeAssistant, mock_switch_entities: list[MockSwitch]
) -> None:
    """Test heater switching test switch."""
    setup_test_component_platform(hass, switch.DOMAIN, mock_switch_entities)
    switch_1 = mock_switch_entities[1]
    assert await async_setup_component(
        hass, switch.DOMAIN, {"switch": {"platform": "test"}}
    )
    await hass.async_block_till_done()
    heater_switch = switch_1.entity_id

    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "heater": heater_switch,
                "target_sensor": ENT_SENSOR,
                "initial_hvac_mode": HVACMode.HEAT,
            }
        },
    )

    await hass.async_block_till_done()
    assert hass.states.get(heater_switch).state == STATE_OFF

    _setup_sensor(hass, 18)
    await common.async_set_temperature(hass, 23)
    await hass.async_block_till_done()

    assert hass.states.get(heater_switch).state == STATE_ON


@pytest.mark.usefixtures("setup_comp_1")
async def test_unique_id(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test setting a unique ID."""
    unique_id = "some_unique_id"
    _setup_sensor(hass, 18)
    _setup_switch(hass, True)
    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "unique_id": unique_id,
            }
        },
    )
    await hass.async_block_till_done()

    entry = entity_registry.async_get(ENTITY)
    assert entry
    assert entry.unique_id == unique_id


def _setup_sensor(hass: HomeAssistant, temp: StateType) -> None:
    """Set up the test sensor."""
    hass.states.async_set(ENT_SENSOR, temp)


@pytest.fixture
async def setup_comp_2(hass: HomeAssistant) -> None:
    """Initialize components."""
    hass.config.units = METRIC_SYSTEM
    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "cold_tolerance": 2,
                "hot_tolerance": 4,
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "away_temp": 16,
                "sleep_temp": 17,
                "home_temp": 19,
                "comfort_temp": 20,
                "eco_temp": 18,
                "activity_temp": 21,
                "initial_hvac_mode": HVACMode.HEAT,
            }
        },
    )
    await hass.async_block_till_done()


async def test_setup_defaults_to_unknown(hass: HomeAssistant) -> None:
    """Test the setting of defaults to unknown."""
    hass.config.units = METRIC_SYSTEM
    await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "cold_tolerance": 2,
                "hot_tolerance": 4,
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "away_temp": 16,
            }
        },
    )
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == HVACMode.OFF


async def test_setup_gets_current_temp_from_sensor(hass: HomeAssistant) -> None:
    """Test that current temperature is updated on entity addition."""
    hass.config.units = METRIC_SYSTEM
    _setup_sensor(hass, 18)
    await hass.async_block_till_done()
    await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "cold_tolerance": 2,
                "hot_tolerance": 4,
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "away_temp": 16,
            }
        },
    )
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).attributes["current_temperature"] == 18


@pytest.mark.usefixtures("setup_comp_2")
async def test_default_setup_params(hass: HomeAssistant) -> None:
    """Test the setup with default parameters."""
    state = hass.states.get(ENTITY)
    assert state.attributes.get("min_temp") == 7
    assert state.attributes.get("max_temp") == 35
    assert state.attributes.get("temperature") == 7
    assert state.attributes.get("target_temp_step") == 0.1


@pytest.mark.usefixtures("setup_comp_2")
async def test_get_hvac_modes(hass: HomeAssistant) -> None:
    """Test that the operation list returns the correct modes."""
    state = hass.states.get(ENTITY)
    modes = state.attributes.get("hvac_modes")
    assert modes == [HVACMode.HEAT, HVACMode.OFF]


@pytest.mark.usefixtures("setup_comp_2")
async def test_set_target_temp(hass: HomeAssistant) -> None:
    """Test the setting of the target temperature."""
    await common.async_set_temperature(hass, 30)
    state = hass.states.get(ENTITY)
    assert state.attributes.get("temperature") == 30.0
    with pytest.raises(probatio.Invalid):
        await common.async_set_temperature(hass, None)
    state = hass.states.get(ENTITY)
    assert state.attributes.get("temperature") == 30.0


@pytest.mark.usefixtures("setup_comp_2")
async def test_set_target_temp_change_preset(hass: HomeAssistant) -> None:
    """Test the setting of the target temperature.

    Verify that preset is changed.
    """
    await common.async_set_temperature(hass, 30)
    state = hass.states.get(ENTITY)
    assert state.attributes.get("preset_mode") == PRESET_NONE
    await common.async_set_temperature(hass, 20)
    state = hass.states.get(ENTITY)
    assert state.attributes.get("preset_mode") == PRESET_COMFORT


@pytest.mark.parametrize(
    ("preset", "temp"),
    [
        (PRESET_NONE, 23),
        (PRESET_AWAY, 16),
        (PRESET_COMFORT, 20),
        (PRESET_ECO, 18),
        (PRESET_HOME, 19),
        (PRESET_SLEEP, 17),
        (PRESET_ACTIVITY, 21),
    ],
)
@pytest.mark.usefixtures("setup_comp_2")
async def test_set_away_mode(hass: HomeAssistant, preset, temp) -> None:
    """Test the setting away mode."""
    await common.async_set_temperature(hass, 23)
    await common.async_set_preset_mode(hass, preset)
    state = hass.states.get(ENTITY)
    assert state.attributes.get("temperature") == temp


@pytest.mark.parametrize(
    ("preset", "temp"),
    [
        (PRESET_NONE, 23),
        (PRESET_AWAY, 16),
        (PRESET_COMFORT, 20),
        (PRESET_ECO, 18),
        (PRESET_HOME, 19),
        (PRESET_SLEEP, 17),
        (PRESET_ACTIVITY, 21),
    ],
)
@pytest.mark.usefixtures("setup_comp_2")
async def test_set_away_mode_and_restore_prev_temp(
    hass: HomeAssistant, preset, temp
) -> None:
    """Test the setting and removing away mode.

    Verify original temperature is restored.
    """
    await common.async_set_temperature(hass, 23)
    await common.async_set_preset_mode(hass, preset)
    state = hass.states.get(ENTITY)
    assert state.attributes.get("temperature") == temp
    await common.async_set_preset_mode(hass, PRESET_NONE)
    state = hass.states.get(ENTITY)
    assert state.attributes.get("temperature") == 23


@pytest.mark.parametrize(
    ("preset", "temp"),
    [
        (PRESET_NONE, 23),
        (PRESET_AWAY, 16),
        (PRESET_COMFORT, 20),
        (PRESET_ECO, 18),
        (PRESET_HOME, 19),
        (PRESET_SLEEP, 17),
        (PRESET_ACTIVITY, 21),
    ],
)
@pytest.mark.usefixtures("setup_comp_2")
async def test_set_away_mode_twice_and_restore_prev_temp(
    hass: HomeAssistant, preset, temp
) -> None:
    """Test the setting away mode twice in a row.

    Verify original temperature is restored.
    """
    await common.async_set_temperature(hass, 23)
    await common.async_set_preset_mode(hass, preset)
    await common.async_set_preset_mode(hass, preset)
    state = hass.states.get(ENTITY)
    assert state.attributes.get("temperature") == temp
    await common.async_set_preset_mode(hass, PRESET_NONE)
    state = hass.states.get(ENTITY)
    assert state.attributes.get("temperature") == 23


@pytest.mark.usefixtures("setup_comp_2")
async def test_set_preset_mode_invalid(hass: HomeAssistant) -> None:
    """Test an invalid mode raises an error and ignore case when checking modes."""
    await common.async_set_temperature(hass, 23)
    await common.async_set_preset_mode(hass, "away")
    state = hass.states.get(ENTITY)
    assert state.attributes.get("preset_mode") == "away"
    await common.async_set_preset_mode(hass, "none")
    state = hass.states.get(ENTITY)
    assert state.attributes.get("preset_mode") == "none"
    with pytest.raises(ServiceValidationError):
        await common.async_set_preset_mode(hass, "Sleep")
    state = hass.states.get(ENTITY)
    assert state.attributes.get("preset_mode") == "none"


@pytest.mark.usefixtures("setup_comp_2")
async def test_sensor_bad_value(hass: HomeAssistant) -> None:
    """Test sensor that have None as state."""
    state = hass.states.get(ENTITY)
    temp = state.attributes.get("current_temperature")

    _setup_sensor(hass, None)
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY)
    assert state.attributes.get("current_temperature") == temp

    _setup_sensor(hass, "inf")
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY)
    assert state.attributes.get("current_temperature") == temp

    _setup_sensor(hass, "nan")
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY)
    assert state.attributes.get("current_temperature") == temp


async def test_sensor_unknown(hass: HomeAssistant) -> None:
    """Test when target sensor is Unknown."""
    hass.states.async_set("sensor.unknown", STATE_UNKNOWN)
    assert await async_setup_component(
        hass,
        "climate",
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "unknown",
                "heater": ENT_SWITCH,
                "target_sensor": "sensor.unknown",
            }
        },
    )
    await hass.async_block_till_done()
    state = hass.states.get("climate.unknown")
    assert state.attributes.get("current_temperature") is None


async def test_sensor_unavailable(hass: HomeAssistant) -> None:
    """Test when target sensor is Unavailable."""
    hass.states.async_set("sensor.unavailable", STATE_UNAVAILABLE)
    assert await async_setup_component(
        hass,
        "climate",
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "unavailable",
                "heater": ENT_SWITCH,
                "target_sensor": "sensor.unavailable",
            }
        },
    )
    await hass.async_block_till_done()
    state = hass.states.get("climate.unavailable")
    assert state.attributes.get("current_temperature") is None


@pytest.mark.usefixtures("setup_comp_2")
async def test_set_target_temp_heater_on(hass: HomeAssistant) -> None:
    """Test if target temperature turn heater on."""
    calls = _setup_switch(hass, False)
    _setup_sensor(hass, 25)
    await hass.async_block_till_done()
    await common.async_set_temperature(hass, 30)
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_ON
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_2")
async def test_set_target_temp_heater_off(hass: HomeAssistant) -> None:
    """Test if target temperature turn heater off."""
    calls = _setup_switch(hass, True)
    _setup_sensor(hass, 30)
    await hass.async_block_till_done()
    await common.async_set_temperature(hass, 25)
    assert len(calls) == 2
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_OFF
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_2")
async def test_temp_change_heater_on_within_tolerance(hass: HomeAssistant) -> None:
    """Test if temperature change doesn't turn on within tolerance."""
    calls = _setup_switch(hass, False)
    await common.async_set_temperature(hass, 30)
    _setup_sensor(hass, 29)
    await hass.async_block_till_done()
    assert len(calls) == 0


@pytest.mark.usefixtures("setup_comp_2")
async def test_temp_change_heater_on_outside_tolerance(hass: HomeAssistant) -> None:
    """Test if temperature change turn heater on outside cold tolerance."""
    calls = _setup_switch(hass, False)
    await common.async_set_temperature(hass, 30)
    _setup_sensor(hass, 27)
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_ON
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_2")
async def test_no_command_while_heater_has_no_state(hass: HomeAssistant) -> None:
    """Test that no command is sent while the heater has no state yet.

    A heater that is not available yet (e.g. its integration is still starting)
    must not be commanded, as it may already be on and be a toggle device.
    """
    calls = _log_switch_calls(hass)
    await common.async_set_temperature(hass, 30)
    _setup_sensor(hass, 20)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # Once the heater reports that it is already on, there is nothing to do
    hass.states.async_set(ENT_SWITCH, STATE_ON)
    await hass.async_block_till_done()
    assert len(calls) == 0


@pytest.mark.usefixtures("setup_comp_2")
async def test_heater_turned_on_once_it_gets_its_state(hass: HomeAssistant) -> None:
    """Test that control resumes when the heater gets its first state."""
    calls = _log_switch_calls(hass)
    await common.async_set_temperature(hass, 30)
    _setup_sensor(hass, 20)
    await hass.async_block_till_done()
    assert len(calls) == 0

    hass.states.async_set(ENT_SWITCH, STATE_OFF)
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_ON
    assert call.data["entity_id"] == ENT_SWITCH


async def test_max_cycle_duration_after_heater_gets_its_state(
    hass: HomeAssistant,
) -> None:
    """Test that the max cycle shut-off is kept when control resumes."""
    hass.config.temperature_unit = UnitOfTemperature.CELSIUS
    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "cold_tolerance": 0.3,
                "hot_tolerance": 0.3,
                "target_temp": 25,
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "min_cycle_duration": dt.timedelta(minutes=0),
                "max_cycle_duration": dt.timedelta(minutes=10),
                "initial_hvac_mode": HVACMode.HEAT,
            }
        },
    )
    await hass.async_block_till_done()

    calls = _log_switch_calls(hass)
    _setup_sensor(hass, 20)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # The heater gets its first state, control resumes and turns it on
    hass.states.async_set(ENT_SWITCH, STATE_OFF)
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0].service == HomeAssistantService.TURN_ON

    # The max cycle shut-off is still scheduled
    test_time = dt_util.utcnow()
    async_fire_time_changed(hass, test_time)
    await hass.async_block_till_done()
    async_fire_time_changed(hass, test_time + dt.timedelta(minutes=10))
    await hass.async_block_till_done()
    assert len(calls) == 2
    assert calls[1].service == HomeAssistantService.TURN_OFF


async def test_external_toggle_resets_min_cycle(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test that an external toggle cancels the min_cycle scheduled check."""
    # Set up thermostat with min cycle duration and cooldown
    await _setup_thermostat_with_min_cycle_duration(hass, False, HVACMode.HEAT)

    fake_changed = dt_util.utcnow()
    # Perform initial actions at the same frozen time so the cycle timer is recent
    freezer.move_to(fake_changed)
    # Start with switch on and record service call registrations
    calls = _setup_switch(hass, True)

    # Cause condition to try to turn off (inside min cycle)
    await common.async_set_temperature(hass, 25)
    _setup_sensor(hass, 30)
    await hass.async_block_till_done()

    # No service calls should have been made because we're within min_cycle
    assert len(calls) == 0

    # Simulate an external toggle shortly after (resets internals)
    freezer.move_to(fake_changed + dt.timedelta(minutes=1))
    hass.states.async_set(ENT_SWITCH, STATE_OFF)
    await hass.async_block_till_done()

    # Advance past the original min_cycle; since callbacks were cancelled by
    # the external toggle, no automatic turn_off should occur
    async_fire_time_changed(hass, fake_changed + dt.timedelta(minutes=11))
    await hass.async_block_till_done()

    assert len(calls) == 0


@pytest.mark.usefixtures("setup_comp_2")
async def test_temp_change_heater_off_within_tolerance(hass: HomeAssistant) -> None:
    """Test if temperature change doesn't turn off within tolerance."""
    calls = _setup_switch(hass, True)
    await common.async_set_temperature(hass, 30)
    _setup_sensor(hass, 33)
    await hass.async_block_till_done()
    assert len(calls) == 0


@pytest.mark.usefixtures("setup_comp_2")
async def test_temp_change_heater_off_outside_tolerance(hass: HomeAssistant) -> None:
    """Test if temperature change turn heater off outside hot tolerance."""
    calls = _setup_switch(hass, True)
    await common.async_set_temperature(hass, 30)
    _setup_sensor(hass, 35)
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_OFF
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_2")
async def test_running_when_hvac_mode_is_off(hass: HomeAssistant) -> None:
    """Test that the switch turns off when enabled is set False."""
    calls = _setup_switch(hass, True)
    await common.async_set_temperature(hass, 30)
    await common.async_set_hvac_mode(hass, HVACMode.OFF)
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_OFF
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_2")
async def test_no_state_change_when_hvac_mode_off(hass: HomeAssistant) -> None:
    """Test that the switch doesn't turn on when enabled is False."""
    calls = _setup_switch(hass, False)
    await common.async_set_temperature(hass, 30)
    await common.async_set_hvac_mode(hass, HVACMode.OFF)
    _setup_sensor(hass, 25)
    await hass.async_block_till_done()
    assert len(calls) == 0


@pytest.mark.usefixtures("setup_comp_2")
async def test_hvac_mode_heat(hass: HomeAssistant) -> None:
    """Test change mode from OFF to HEAT.

    Switch turns on when temp below setpoint and mode changes.
    """
    await common.async_set_hvac_mode(hass, HVACMode.OFF)
    await common.async_set_temperature(hass, 30)
    _setup_sensor(hass, 25)
    await hass.async_block_till_done()
    calls = _setup_switch(hass, False)
    await common.async_set_hvac_mode(hass, HVACMode.HEAT)
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_ON
    assert call.data["entity_id"] == ENT_SWITCH


def _log_switch_calls(
    hass: HomeAssistant, *, mirror_state: bool = False
) -> list[ServiceCall]:
    """Log the service calls to turn the test switch on or off."""
    calls = []

    @callback
    def log_call(call: ServiceCall) -> None:
        """Log service calls."""
        calls.append(call)
        if mirror_state:
            hass.states.async_set(
                ENT_SWITCH,
                STATE_ON if call.service == HomeAssistantService.TURN_ON else STATE_OFF,
                context=call.context,
            )

    hass.services.async_register(ha.DOMAIN, HomeAssistantService.TURN_ON, log_call)
    hass.services.async_register(ha.DOMAIN, HomeAssistantService.TURN_OFF, log_call)

    return calls


def _setup_switch(
    hass: HomeAssistant, is_on: bool, *, mirror_state: bool = False
) -> list[ServiceCall]:
    """Set up the test switch."""
    hass.states.async_set(ENT_SWITCH, STATE_ON if is_on else STATE_OFF)
    return _log_switch_calls(hass, mirror_state=mirror_state)


@pytest.fixture
async def setup_comp_3(hass: HomeAssistant) -> None:
    """Initialize components."""
    hass.config.temperature_unit = UnitOfTemperature.CELSIUS
    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "cold_tolerance": 2,
                "hot_tolerance": 4,
                "away_temp": 30,
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "ac_mode": True,
                "initial_hvac_mode": HVACMode.COOL,
            }
        },
    )
    await hass.async_block_till_done()


@pytest.mark.usefixtures("setup_comp_3")
async def test_set_target_temp_ac_off(hass: HomeAssistant) -> None:
    """Test if target temperature turn ac off."""
    calls = _setup_switch(hass, True)
    _setup_sensor(hass, 25)
    await hass.async_block_till_done()
    await common.async_set_temperature(hass, 30)
    assert len(calls) == 2
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_OFF
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_3")
async def test_turn_away_mode_on_cooling(hass: HomeAssistant) -> None:
    """Test the setting away mode when cooling."""
    _setup_switch(hass, True)
    _setup_sensor(hass, 25)
    await hass.async_block_till_done()
    await common.async_set_temperature(hass, 19)
    await common.async_set_preset_mode(hass, PRESET_AWAY)
    state = hass.states.get(ENTITY)
    assert state.attributes.get("temperature") == 30


@pytest.mark.usefixtures("setup_comp_3")
async def test_hvac_mode_cool(hass: HomeAssistant) -> None:
    """Test change mode from OFF to COOL.

    Switch turns on when temp below setpoint and mode changes.
    """
    await common.async_set_hvac_mode(hass, HVACMode.OFF)
    await common.async_set_temperature(hass, 25)
    _setup_sensor(hass, 30)
    await hass.async_block_till_done()
    calls = _setup_switch(hass, False)
    await common.async_set_hvac_mode(hass, HVACMode.COOL)
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_ON
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_3")
async def test_set_target_temp_ac_on(hass: HomeAssistant) -> None:
    """Test if target temperature turn ac on."""
    calls = _setup_switch(hass, False)
    _setup_sensor(hass, 30)
    await hass.async_block_till_done()
    await common.async_set_temperature(hass, 25)
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_ON
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_3")
async def test_temp_change_ac_off_within_tolerance(hass: HomeAssistant) -> None:
    """Test if temperature change doesn't turn ac off within tolerance."""
    calls = _setup_switch(hass, True)
    await common.async_set_temperature(hass, 30)
    _setup_sensor(hass, 29.8)
    await hass.async_block_till_done()
    assert len(calls) == 0


@pytest.mark.usefixtures("setup_comp_3")
async def test_set_temp_change_ac_off_outside_tolerance(hass: HomeAssistant) -> None:
    """Test if temperature change turn ac off."""
    calls = _setup_switch(hass, True)
    await common.async_set_temperature(hass, 30)
    _setup_sensor(hass, 27)
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_OFF
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_3")
async def test_temp_change_ac_on_within_tolerance(hass: HomeAssistant) -> None:
    """Test if temperature change doesn't turn ac on within tolerance."""
    calls = _setup_switch(hass, False)
    await common.async_set_temperature(hass, 25)
    _setup_sensor(hass, 25.2)
    await hass.async_block_till_done()
    assert len(calls) == 0


@pytest.mark.usefixtures("setup_comp_3")
async def test_temp_change_ac_on_outside_tolerance(hass: HomeAssistant) -> None:
    """Test if temperature change turn ac on."""
    calls = _setup_switch(hass, False)
    await common.async_set_temperature(hass, 25)
    _setup_sensor(hass, 30)
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_ON
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_3")
async def test_running_when_operating_mode_is_off_2(hass: HomeAssistant) -> None:
    """Test that the switch turns off when enabled is set False."""
    calls = _setup_switch(hass, True)
    await common.async_set_temperature(hass, 30)
    await common.async_set_hvac_mode(hass, HVACMode.OFF)
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_OFF
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_3")
async def test_no_state_change_when_operation_mode_off_2(hass: HomeAssistant) -> None:
    """Test that the switch doesn't turn on when enabled is False."""
    calls = _setup_switch(hass, False)
    await common.async_set_temperature(hass, 30)
    await common.async_set_hvac_mode(hass, HVACMode.OFF)
    _setup_sensor(hass, 35)
    await hass.async_block_till_done()
    assert len(calls) == 0


async def test_set_target_temp_with_hvac_mode_heat(hass: HomeAssistant) -> None:
    """Test setting the target temperature and HVAC mode together."""
    hass.config.units = METRIC_SYSTEM
    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "cold_tolerance": 2,
                "hot_tolerance": 4,
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "initial_hvac_mode": HVACMode.OFF,
                "target_temp": 20,
            }
        },
    )
    await hass.async_block_till_done()
    await common.async_set_temperature(hass, temperature=30, hvac_mode=HVACMode.HEAT)
    state = hass.states.get(ENTITY)
    assert state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMPERATURE) == 30.0
    assert state.state == HVACMode.HEAT


async def test_set_target_temp_with_hvac_mode_off(hass: HomeAssistant) -> None:
    """Test setting a temperature while switching the climate mode to OFF."""
    hass.config.units = METRIC_SYSTEM
    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "cold_tolerance": 2,
                "hot_tolerance": 4,
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "initial_hvac_mode": HVACMode.HEAT,
                "target_temp": 20,
            }
        },
    )
    await hass.async_block_till_done()

    await common.async_set_temperature(hass, temperature=30, hvac_mode=HVACMode.OFF)

    state = hass.states.get(ENTITY)
    assert state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMPERATURE) == 30.0
    assert state.state == HVACMode.OFF


async def test_set_target_temp_with_hvac_mode_cool_when_ac_mode_enabled(
    hass: HomeAssistant,
) -> None:
    """Test that COOL is accepted from set_temperature when ac_mode is enabled."""
    hass.config.units = METRIC_SYSTEM
    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "cold_tolerance": 2,
                "hot_tolerance": 4,
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "initial_hvac_mode": HVACMode.OFF,
                "target_temp": 20,
                "ac_mode": True,
            }
        },
    )
    await hass.async_block_till_done()

    await common.async_set_temperature(hass, temperature=30, hvac_mode=HVACMode.COOL)

    state = hass.states.get(ENTITY)
    assert state.attributes.get(ClimateEntityStateAttribute.TARGET_TEMPERATURE) == 30.0
    assert state.state == HVACMode.COOL


async def _setup_thermostat_with_min_cycle_duration(
    hass: HomeAssistant, ac_mode: bool, initial_hvac_mode: HVACMode
):
    """Initialize components."""
    hass.config.temperature_unit = UnitOfTemperature.CELSIUS
    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "cold_tolerance": 0.3,
                "hot_tolerance": 0.3,
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "ac_mode": ac_mode,
                # cycle_cooldown ensures switch stays off for n minutes
                "cycle_cooldown": dt.timedelta(minutes=10),
                # min_cycle_duration only ensures switch stays on for n minutes
                "min_cycle_duration": dt.timedelta(minutes=10),
                "initial_hvac_mode": initial_hvac_mode,
            }
        },
    )
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    (
        "ac_mode",
        "initial_hvac_mode",
        "initial_switch_state",
        "sensor_temperature",
        "target_temperature",
    ),
    [
        (True, HVACMode.COOL, False, 30, 25),
        (True, HVACMode.COOL, True, 25, 30),
        (False, HVACMode.HEAT, True, 25, 30),
        (False, HVACMode.HEAT, False, 30, 25),
    ],
)
async def test_heating_cooling_switch_does_not_toggle_when_within_min_cycle_duration(
    hass: HomeAssistant,
    ac_mode: bool,
    initial_hvac_mode: HVACMode,
    initial_switch_state: bool,
    sensor_temperature: int,
    target_temperature: int,
) -> None:
    """Test if heating/cooling does not toggle when inside minimum cycle."""
    # Given
    await _setup_thermostat_with_min_cycle_duration(hass, ac_mode, initial_hvac_mode)
    calls = _setup_switch(hass, initial_switch_state)

    # When
    await common.async_set_temperature(hass, target_temperature)
    _setup_sensor(hass, sensor_temperature)
    await hass.async_block_till_done()

    # Then
    assert len(calls) == 0


@pytest.mark.parametrize(
    (
        "ac_mode",
        "initial_hvac_mode",
        "initial_switch_state",
        "sensor_temperature",
        "target_temperature",
        "expected_triggered_service_call",
    ),
    [
        (True, HVACMode.COOL, False, 30, 25, HomeAssistantService.TURN_ON),
        (True, HVACMode.COOL, True, 25, 30, HomeAssistantService.TURN_OFF),
        (False, HVACMode.HEAT, False, 25, 30, HomeAssistantService.TURN_ON),
        (False, HVACMode.HEAT, True, 30, 25, HomeAssistantService.TURN_OFF),
    ],
)
async def test_heating_cooling_switch_toggles_when_outside_min_cycle_duration(
    hass: HomeAssistant,
    ac_mode: bool,
    initial_hvac_mode: HVACMode,
    initial_switch_state: bool,
    sensor_temperature: int,
    target_temperature: int,
    expected_triggered_service_call: str,
) -> None:
    """Test if heating/cooling toggles when outside minimum cycle."""
    # Given
    await _setup_thermostat_with_min_cycle_duration(hass, ac_mode, initial_hvac_mode)
    fake_changed = dt.datetime(1970, 11, 11, 11, 11, 11, tzinfo=dt_util.UTC)
    with freeze_time(fake_changed):
        calls = _setup_switch(hass, initial_switch_state)

    # When
    await common.async_set_temperature(hass, target_temperature)
    _setup_sensor(hass, sensor_temperature)
    await hass.async_block_till_done()

    # Then
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == expected_triggered_service_call
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.parametrize(
    (
        "ac_mode",
        "initial_hvac_mode",
        "initial_switch_state",
        "sensor_temperature",
        "target_temperature",
        "changed_hvac_mode",
        "expected_triggered_service_call",
    ),
    [
        (
            True,
            HVACMode.COOL,
            False,
            30,
            25,
            HVACMode.COOL,
            HomeAssistantService.TURN_ON,
        ),
        (
            True,
            HVACMode.COOL,
            True,
            25,
            30,
            HVACMode.OFF,
            HomeAssistantService.TURN_OFF,
        ),
        (
            False,
            HVACMode.HEAT,
            False,
            25,
            30,
            HVACMode.HEAT,
            HomeAssistantService.TURN_ON,
        ),
        (
            False,
            HVACMode.HEAT,
            True,
            30,
            25,
            HVACMode.OFF,
            HomeAssistantService.TURN_OFF,
        ),
    ],
)
async def test_hvac_mode_change_toggles_switch_within_min_cycle_duration(
    hass: HomeAssistant,
    ac_mode: bool,
    initial_hvac_mode: HVACMode,
    initial_switch_state: bool,
    sensor_temperature: int,
    target_temperature: int,
    changed_hvac_mode: HVACMode,
    expected_triggered_service_call: str,
) -> None:
    """Test if mode change toggles heating/cooling despite minimum cycle."""
    # Given
    await _setup_thermostat_with_min_cycle_duration(hass, ac_mode, initial_hvac_mode)
    calls = _setup_switch(hass, initial_switch_state)

    # When
    await common.async_set_temperature(hass, target_temperature)
    _setup_sensor(hass, sensor_temperature)
    await hass.async_block_till_done()

    # Then
    assert len(calls) == 0
    await common.async_set_hvac_mode(hass, changed_hvac_mode)
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == "homeassistant"
    assert call.service == expected_triggered_service_call
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.fixture
async def setup_comp_7(hass: HomeAssistant) -> None:
    """Initialize components."""
    hass.config.temperature_unit = UnitOfTemperature.CELSIUS
    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "cold_tolerance": 0.3,
                "hot_tolerance": 0.3,
                "heater": ENT_SWITCH,
                "target_temp": 25,
                "target_sensor": ENT_SENSOR,
                "ac_mode": True,
                "min_cycle_duration": dt.timedelta(minutes=15),
                # cycle_cooldown ensures switch stays off for n minutes
                "cycle_cooldown": dt.timedelta(minutes=15),
                "keep_alive": dt.timedelta(minutes=10),
                "initial_hvac_mode": HVACMode.COOL,
            }
        },
    )

    await hass.async_block_till_done()


@pytest.mark.usefixtures("setup_comp_7")
async def test_temp_change_ac_trigger_on_long_enough_3(hass: HomeAssistant) -> None:
    """Test if turn on signal is sent at keep-alive intervals."""
    calls = _setup_switch(hass, True)
    await hass.async_block_till_done()
    _setup_sensor(hass, 30)
    await hass.async_block_till_done()
    await common.async_set_temperature(hass, 25)
    test_time = dt_util.utcnow()
    async_fire_time_changed(hass, test_time)
    await hass.async_block_till_done()
    assert len(calls) == 0
    async_fire_time_changed(hass, test_time + dt.timedelta(minutes=5))
    await hass.async_block_till_done()
    assert len(calls) == 0
    async_fire_time_changed(hass, test_time + dt.timedelta(minutes=10))
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_ON
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_7")
async def test_temp_change_ac_trigger_off_long_enough_3(hass: HomeAssistant) -> None:
    """Test if turn on signal is sent at keep-alive intervals."""
    calls = _setup_switch(hass, False)
    await hass.async_block_till_done()
    _setup_sensor(hass, 20)
    await hass.async_block_till_done()
    await common.async_set_temperature(hass, 25)
    test_time = dt_util.utcnow()
    async_fire_time_changed(hass, test_time)
    await hass.async_block_till_done()
    assert len(calls) == 0
    async_fire_time_changed(hass, test_time + dt.timedelta(minutes=5))
    await hass.async_block_till_done()
    assert len(calls) == 0
    async_fire_time_changed(hass, test_time + dt.timedelta(minutes=10))
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_OFF
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.fixture
async def setup_comp_8(hass: HomeAssistant) -> None:
    """Initialize components."""
    hass.config.temperature_unit = UnitOfTemperature.CELSIUS
    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "cold_tolerance": 0.3,
                "hot_tolerance": 0.3,
                "target_temp": 25,
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "min_cycle_duration": dt.timedelta(minutes=15),
                # cycle_cooldown ensures switch stays off for n minutes
                "cycle_cooldown": dt.timedelta(minutes=15),
                "keep_alive": dt.timedelta(minutes=10),
                "initial_hvac_mode": HVACMode.HEAT,
            }
        },
    )
    await hass.async_block_till_done()


@pytest.mark.usefixtures("setup_comp_8")
async def test_temp_change_heater_trigger_on_long_enough_2(hass: HomeAssistant) -> None:
    """Test if turn on signal is sent at keep-alive intervals."""
    calls = _setup_switch(hass, True)
    await hass.async_block_till_done()
    _setup_sensor(hass, 20)
    await hass.async_block_till_done()
    await common.async_set_temperature(hass, 25)
    test_time = dt_util.utcnow()
    async_fire_time_changed(hass, test_time)
    await hass.async_block_till_done()
    assert len(calls) == 0
    async_fire_time_changed(hass, test_time + dt.timedelta(minutes=5))
    await hass.async_block_till_done()
    assert len(calls) == 0
    async_fire_time_changed(hass, test_time + dt.timedelta(minutes=10))
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_ON
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_8")
async def test_temp_change_heater_trigger_off_long_enough_2(
    hass: HomeAssistant,
) -> None:
    """Test if turn on signal is sent at keep-alive intervals."""
    calls = _setup_switch(hass, False)
    await hass.async_block_till_done()
    _setup_sensor(hass, 30)
    await hass.async_block_till_done()
    await common.async_set_temperature(hass, 25)
    test_time = dt_util.utcnow()
    async_fire_time_changed(hass, test_time)
    await hass.async_block_till_done()
    assert len(calls) == 0
    async_fire_time_changed(hass, test_time + dt.timedelta(minutes=5))
    await hass.async_block_till_done()
    assert len(calls) == 0
    async_fire_time_changed(hass, test_time + dt.timedelta(minutes=10))
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_OFF
    assert call.data["entity_id"] == ENT_SWITCH


async def test_max_cycle_duration_turns_off(hass: HomeAssistant) -> None:
    """Test that max_cycle_duration forces the heater off after the duration."""
    hass.config.temperature_unit = UnitOfTemperature.CELSIUS
    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "cold_tolerance": 0.3,
                "hot_tolerance": 0.3,
                "target_temp": 25,
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "min_cycle_duration": dt.timedelta(minutes=0),
                "max_cycle_duration": dt.timedelta(minutes=10),
                "initial_hvac_mode": HVACMode.HEAT,
            }
        },
    )
    await hass.async_block_till_done()

    calls = _setup_switch(hass, False)
    # Ensure sensor indicates below target so heater will turn on
    _setup_sensor(hass, 20)
    await hass.async_block_till_done()

    # Heater should have been turned on
    assert len(calls) == 1
    call = calls[0]
    assert call.service == HomeAssistantService.TURN_ON

    # Advance time to trigger max cycle shut-off
    test_time = dt_util.utcnow()
    async_fire_time_changed(hass, test_time)
    await hass.async_block_till_done()
    async_fire_time_changed(hass, test_time + dt.timedelta(minutes=10))
    await hass.async_block_till_done()

    # One additional turn_off call should have occurred
    assert len(calls) == 2
    assert calls[1].service == HomeAssistantService.TURN_OFF


async def test_max_cycle_duration_does_not_restart_without_cooldown(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test that max_cycle_duration does not immediately restart the heater."""
    hass.config.temperature_unit = UnitOfTemperature.CELSIUS
    now = dt_util.utcnow()
    freezer.move_to(now)
    calls = _setup_switch(hass, False, mirror_state=True)
    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "cold_tolerance": 0.3,
                "hot_tolerance": 0.3,
                "target_temp": 25,
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "max_cycle_duration": dt.timedelta(minutes=10),
                "initial_hvac_mode": HVACMode.HEAT,
            }
        },
    )
    await hass.async_block_till_done()

    _setup_sensor(hass, 20)
    await hass.async_block_till_done()
    assert [call.service for call in calls] == [HomeAssistantService.TURN_ON]

    freezer.move_to(now + dt.timedelta(minutes=10))
    async_fire_time_changed(hass, now + dt.timedelta(minutes=10))
    await hass.async_block_till_done()

    assert [call.service for call in calls] == [
        HomeAssistantService.TURN_ON,
        HomeAssistantService.TURN_OFF,
    ]
    assert hass.states.is_state(ENT_SWITCH, STATE_OFF)


async def test_max_cycle_duration_restarts_after_cooldown(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test that the heater restarts after max cycle duration and cooldown."""
    hass.config.temperature_unit = UnitOfTemperature.CELSIUS
    now = dt_util.utcnow()
    freezer.move_to(now)
    calls = _setup_switch(hass, False, mirror_state=True)
    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "cold_tolerance": 0.3,
                "hot_tolerance": 0.3,
                "target_temp": 25,
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "max_cycle_duration": dt.timedelta(minutes=10),
                "cycle_cooldown": dt.timedelta(minutes=15),
                "initial_hvac_mode": HVACMode.HEAT,
            }
        },
    )
    await hass.async_block_till_done()

    _setup_sensor(hass, 20)
    await hass.async_block_till_done()
    assert [call.service for call in calls] == [HomeAssistantService.TURN_ON]

    freezer.move_to(now + dt.timedelta(minutes=10))
    async_fire_time_changed(hass, now + dt.timedelta(minutes=10))
    await hass.async_block_till_done()
    assert [call.service for call in calls] == [
        HomeAssistantService.TURN_ON,
        HomeAssistantService.TURN_OFF,
    ]

    freezer.move_to(now + dt.timedelta(minutes=24))
    async_fire_time_changed(hass, now + dt.timedelta(minutes=24))
    await hass.async_block_till_done()
    assert len(calls) == 2

    freezer.move_to(now + dt.timedelta(minutes=25))
    async_fire_time_changed(hass, now + dt.timedelta(minutes=25))
    await hass.async_block_till_done()
    assert [call.service for call in calls] == [
        HomeAssistantService.TURN_ON,
        HomeAssistantService.TURN_OFF,
        HomeAssistantService.TURN_ON,
    ]


async def test_external_toggle_resets_max_cycle(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test that an external toggle cancels the max_cycle scheduled check."""
    hass.config.temperature_unit = UnitOfTemperature.CELSIUS
    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "cold_tolerance": 0.3,
                "hot_tolerance": 0.3,
                "target_temp": 25,
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "min_cycle_duration": dt.timedelta(minutes=0),
                "max_cycle_duration": dt.timedelta(minutes=10),
                "initial_hvac_mode": HVACMode.HEAT,
            }
        },
    )
    await hass.async_block_till_done()

    calls = _setup_switch(hass, False)
    # Trigger heater to turn on
    _setup_sensor(hass, 20)
    await hass.async_block_till_done()
    assert len(calls) == 1

    # Simulate an external toggle event shortly after (resets internals)
    test_time = dt_util.utcnow()
    async_fire_time_changed(hass, test_time)
    freezer.move_to(test_time + dt.timedelta(minutes=1))
    hass.states.async_set(ENT_SWITCH, STATE_ON)
    await hass.async_block_till_done()

    # Advance past the original max duration; since callbacks were cancelled by
    # the external toggle, no automatic turn_off should occur
    async_fire_time_changed(hass, test_time + dt.timedelta(minutes=11))
    await hass.async_block_till_done()

    # Only the original turn_on call should be present
    assert len(calls) == 1


async def test_default_cycle_cooldown_allows_immediate_restart(
    hass: HomeAssistant,
) -> None:
    """Test default `cycle_cooldown` allows immediate restart when omitted."""
    hass.config.temperature_unit = UnitOfTemperature.CELSIUS
    # Do not provide `cycle_cooldown` here; default should be zero timedelta
    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "cold_tolerance": 0.3,
                "hot_tolerance": 0.3,
                "target_temp": 25,
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "min_cycle_duration": dt.timedelta(minutes=0),
                "initial_hvac_mode": HVACMode.HEAT,
            }
        },
    )
    await hass.async_block_till_done()

    # Start with the switch ON so the thermostat can issue a turn_off
    calls = _setup_switch(hass, True)

    # Trigger off
    _setup_sensor(hass, 30)
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0].service == HomeAssistantService.TURN_OFF

    # Reflect the physical device change (services are not changing state in
    # this test harness). Update the entity to OFF so the thermostat sees the
    # device as inactive and can attempt to turn it on again.
    hass.states.async_set(ENT_SWITCH, STATE_OFF)
    await hass.async_block_till_done()

    # Immediately trigger on again; with default cooldown=0 this should be allowed
    _setup_sensor(hass, 20)
    await hass.async_block_till_done()
    assert len(calls) == 2
    assert calls[1].service == HomeAssistantService.TURN_ON


async def test_cycle_cooldown_schedules_restart_after_cooldown(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test that cooldown blocks restart and schedules a restart check."""
    hass.config.temperature_unit = UnitOfTemperature.CELSIUS
    now = dt_util.utcnow()
    freezer.move_to(now)

    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "cold_tolerance": 0.3,
                "hot_tolerance": 0.3,
                "target_temp": 25,
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "min_cycle_duration": dt.timedelta(minutes=0),
                "cycle_cooldown": dt.timedelta(minutes=15),
                "initial_hvac_mode": HVACMode.HEAT,
            }
        },
    )
    await hass.async_block_till_done()

    # Force the thermostat into cooldown by faking a recent toggle time.
    thermostats = hass.data[entity_platform.DATA_DOMAIN_PLATFORM_ENTITIES][
        (CLIMATE_DOMAIN, "generic_thermostat")
    ]
    thermostat = thermostats[ENTITY]
    thermostat._last_toggled_time = now

    # Ensure turning on is blocked while in cooldown
    calls = _setup_switch(hass, False)
    _setup_sensor(hass, 20)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # Advance to end of cooldown and trigger the scheduled check
    freezer.move_to(now + dt.timedelta(minutes=15))
    async_fire_time_changed(hass, now + dt.timedelta(minutes=15))
    await hass.async_block_till_done()

    assert len(calls) == 1
    assert calls[0].service == HomeAssistantService.TURN_ON


@pytest.mark.parametrize(
    (
        "min_cycle_duration",
        "cycle_cooldown",
        "initial_switch_state",
        "sensor_temperature",
        "expected_service",
    ),
    [
        pytest.param(
            10, 0, True, 30, HomeAssistantService.TURN_OFF, id="min_cycle_duration"
        ),
        pytest.param(
            0, 10, False, 20, HomeAssistantService.TURN_ON, id="cycle_cooldown"
        ),
    ],
)
async def test_recheck_scheduled_for_remaining_time(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    min_cycle_duration: int,
    cycle_cooldown: int,
    initial_switch_state: bool,
    sensor_temperature: float,
    expected_service: str,
) -> None:
    """Test the recheck fires when the remaining cycle time is up."""
    hass.config.temperature_unit = UnitOfTemperature.CELSIUS
    now = dt_util.utcnow()
    freezer.move_to(now)

    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "cold_tolerance": 0.3,
                "hot_tolerance": 0.3,
                "target_temp": 25,
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "min_cycle_duration": dt.timedelta(minutes=min_cycle_duration),
                "cycle_cooldown": dt.timedelta(minutes=cycle_cooldown),
                "initial_hvac_mode": HVACMode.HEAT,
            }
        },
    )
    await hass.async_block_till_done()

    calls = _setup_switch(hass, initial_switch_state)
    await hass.async_block_till_done()
    thermostats = hass.data[entity_platform.DATA_DOMAIN_PLATFORM_ENTITIES][
        (CLIMATE_DOMAIN, "generic_thermostat")
    ]
    thermostats[ENTITY]._last_toggled_time = now

    # The reading arrives halfway, so the switch has to wait 5 more minutes
    freezer.move_to(now + dt.timedelta(minutes=5))
    _setup_sensor(hass, sensor_temperature)
    await hass.async_block_till_done()
    assert len(calls) == 0

    freezer.move_to(now + dt.timedelta(minutes=10))
    async_fire_time_changed(hass, now + dt.timedelta(minutes=10))
    await hass.async_block_till_done()

    assert len(calls) == 1
    assert calls[0].service == expected_service


@pytest.fixture
async def setup_comp_9(hass: HomeAssistant) -> None:
    """Initialize components."""
    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "cold_tolerance": 0.3,
                "hot_tolerance": 0.3,
                "target_temp": 25,
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "min_cycle_duration": dt.timedelta(minutes=15),
                # cycle_cooldown ensures switch stays off for n minutes
                "cycle_cooldown": dt.timedelta(minutes=15),
                "keep_alive": dt.timedelta(minutes=10),
                "precision": 0.1,
            }
        },
    )
    await hass.async_block_till_done()


@pytest.mark.usefixtures("setup_comp_9")
async def test_precision(hass: HomeAssistant) -> None:
    """Test that setting precision to tenths works as intended."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    await common.async_set_temperature(hass, 55.27)
    state = hass.states.get(ENTITY)
    assert state.attributes.get("temperature") == 55.3
    # check that target_temp_step defaults to precision
    assert state.attributes.get("target_temp_step") == 0.1


@pytest.fixture(
    params=[
        HVACMode.HEAT,
        HVACMode.COOL,
    ]
)
async def setup_comp_10(hass: HomeAssistant, request: pytest.FixtureRequest) -> None:
    """Initialize components."""
    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "cold_tolerance": 0,
                "hot_tolerance": 0,
                "target_temp": 25,
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "initial_hvac_mode": request.param,
            }
        },
    )
    await hass.async_block_till_done()


@pytest.mark.usefixtures("setup_comp_10")
async def test_zero_tolerances(hass: HomeAssistant) -> None:
    """Test that having a zero tolerance doesn't cause the switch to flip-flop."""

    # if the switch is off, it should remain off
    calls = _setup_switch(hass, False)
    _setup_sensor(hass, 25)
    await hass.async_block_till_done()
    await common.async_set_temperature(hass, 25)
    assert len(calls) == 0

    # if the switch is on, it should remain on
    calls = _setup_switch(hass, True)
    _setup_sensor(hass, 25)
    await hass.async_block_till_done()
    await common.async_set_temperature(hass, 25)
    assert len(calls) == 0


async def test_custom_setup_params(hass: HomeAssistant) -> None:
    """Test the setup with custom parameters."""
    result = await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "min_temp": MIN_TEMP,
                "max_temp": MAX_TEMP,
                "target_temp": TARGET_TEMP,
                "target_temp_step": 0.5,
            }
        },
    )
    assert result
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY)
    assert state.attributes.get("min_temp") == MIN_TEMP
    assert state.attributes.get("max_temp") == MAX_TEMP
    assert state.attributes.get("temperature") == TARGET_TEMP
    assert state.attributes.get("target_temp_step") == TARGET_TEMP_STEP


@pytest.mark.parametrize("hvac_mode", [HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL])
async def test_restore_state(hass: HomeAssistant, hvac_mode) -> None:
    """Ensure states are restored on startup."""
    mock_restore_cache(
        hass,
        (
            State(
                "climate.test_thermostat",
                hvac_mode,
                {
                    ClimateEntityStateAttribute.TARGET_TEMPERATURE: "20",
                    ClimateEntityStateAttribute.PRESET_MODE: PRESET_AWAY,
                },
            ),
        ),
    )

    hass.set_state(CoreState.starting)

    await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test_thermostat",
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "away_temp": 14,
            }
        },
    )
    await hass.async_block_till_done()
    state = hass.states.get("climate.test_thermostat")
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 20
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] == PRESET_AWAY
    assert state.state == hvac_mode


@pytest.mark.parametrize(
    ("restored_attributes", "extra_data", "unit_system", "expected_temperature"),
    [
        pytest.param(
            {
                ClimateEntityStateAttribute.TARGET_TEMPERATURE: 20,
                "temperature_unit": UnitOfTemperature.CELSIUS,
            },
            None,
            METRIC_SYSTEM,
            20,
            id="celsius_to_celsius",
        ),
        pytest.param(
            {
                ClimateEntityStateAttribute.TARGET_TEMPERATURE: 20,
                "temperature_unit": UnitOfTemperature.CELSIUS,
            },
            None,
            US_CUSTOMARY_SYSTEM,
            68,
            id="celsius_to_fahrenheit",
        ),
        pytest.param(
            {
                ClimateEntityStateAttribute.TARGET_TEMPERATURE: 68,
                "temperature_unit": UnitOfTemperature.FAHRENHEIT,
            },
            None,
            METRIC_SYSTEM,
            20,
            id="fahrenheit_to_celsius",
        ),
        pytest.param(
            {
                ClimateEntityStateAttribute.TARGET_TEMPERATURE: 68,
                "temperature_unit": UnitOfTemperature.FAHRENHEIT,
            },
            None,
            US_CUSTOMARY_SYSTEM,
            68,
            id="fahrenheit_to_fahrenheit",
        ),
        pytest.param(
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: 20},
            None,
            METRIC_SYSTEM,
            20,
            id="legacy_celsius",
        ),
        pytest.param(
            {ClimateEntityStateAttribute.TARGET_TEMPERATURE: 68},
            None,
            US_CUSTOMARY_SYSTEM,
            68,
            id="legacy_fahrenheit",
        ),
        pytest.param(
            {
                ClimateEntityStateAttribute.TARGET_TEMPERATURE: 99,
                "temperature_unit": UnitOfTemperature.FAHRENHEIT,
            },
            {
                "native_current_temperature": None,
                "native_target_temperature": 20,
                "native_target_temperature_high": None,
                "native_target_temperature_low": None,
                "native_temperature_unit": UnitOfTemperature.CELSIUS,
            },
            US_CUSTOMARY_SYSTEM,
            68,
            id="extra_data_celsius_to_fahrenheit",
        ),
    ],
)
async def test_restore_temperature_unit(
    hass: HomeAssistant,
    restored_attributes: dict[str, int | str],
    extra_data: dict[str, Any] | None,
    unit_system: UnitSystem,
    expected_temperature: int,
) -> None:
    """Test restoration uses the saved unit, falling back to the configured unit."""
    hass.config.units = unit_system
    mock_restore_cache_with_extra_data(
        hass,
        (
            (
                State("climate.test_thermostat", HVACMode.OFF, restored_attributes),
                extra_data,
            ),
        ),
    )

    hass.set_state(CoreState.starting)

    await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test_thermostat",
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
            }
        },
    )
    await hass.async_block_till_done()
    state = hass.states.get("climate.test_thermostat")
    assert (
        state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE]
        == expected_temperature
    )


async def test_no_restore_state(hass: HomeAssistant) -> None:
    """Ensure states are restored on startup if they exist.

    Allows for graceful reboot.
    """
    mock_restore_cache(
        hass,
        (
            State(
                "climate.test_thermostat",
                HVACMode.OFF,
                {
                    ClimateEntityStateAttribute.TARGET_TEMPERATURE: "20",
                    ClimateEntityStateAttribute.PRESET_MODE: PRESET_AWAY,
                },
            ),
        ),
    )

    hass.set_state(CoreState.starting)

    await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test_thermostat",
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "target_temp": 22,
            }
        },
    )
    await hass.async_block_till_done()
    state = hass.states.get("climate.test_thermostat")
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 22
    assert state.state == HVACMode.OFF


async def test_restore_preset_with_configured_target_temp(hass: HomeAssistant) -> None:
    """Ensure a restored preset sets its temperature over the configured one."""
    mock_restore_cache(
        hass,
        (
            State(
                "climate.test_thermostat",
                HVACMode.HEAT,
                {
                    ClimateEntityStateAttribute.TARGET_TEMPERATURE: "14",
                    ClimateEntityStateAttribute.PRESET_MODE: PRESET_AWAY,
                },
            ),
        ),
    )

    hass.set_state(CoreState.starting)

    await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test_thermostat",
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "target_temp": 22,
                "away_temp": 14,
            }
        },
    )
    await hass.async_block_till_done()
    state = hass.states.get("climate.test_thermostat")
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] == PRESET_AWAY
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 14

    await common.async_set_preset_mode(hass, PRESET_NONE)
    state = hass.states.get("climate.test_thermostat")
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 22


async def test_initial_hvac_off_force_heater_off(hass: HomeAssistant) -> None:
    """Ensure that restored state is coherent with real situation.

    'initial_hvac_mode: off' will force HVAC status, but we must be sure
    that heater don't keep on.
    """
    # switch is on
    calls = _setup_switch(hass, True)
    assert hass.states.get(ENT_SWITCH).state == STATE_ON

    _setup_sensor(hass, 16)

    await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test_thermostat",
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "target_temp": 20,
                "initial_hvac_mode": HVACMode.OFF,
            }
        },
    )
    await hass.async_block_till_done()
    state = hass.states.get("climate.test_thermostat")
    # 'initial_hvac_mode' will force state but must prevent heather keep working
    assert state.state == HVACMode.OFF
    # heater must be switched off
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_OFF
    assert call.data["entity_id"] == ENT_SWITCH


async def test_restore_will_turn_off_(hass: HomeAssistant) -> None:
    """Ensure that restored state is coherent with real situation.

    Thermostat status must trigger heater event if temp raises the target .
    """
    heater_switch = "input_boolean.test"
    mock_restore_cache(
        hass,
        (
            State(
                "climate.test_thermostat",
                HVACMode.HEAT,
                {
                    ClimateEntityStateAttribute.TARGET_TEMPERATURE: "18",
                    ClimateEntityStateAttribute.PRESET_MODE: PRESET_NONE,
                },
            ),
            State(heater_switch, STATE_ON, {}),
        ),
    )

    hass.set_state(CoreState.starting)

    assert await async_setup_component(
        hass, input_boolean.DOMAIN, {"input_boolean": {"test": None}}
    )
    await hass.async_block_till_done()
    assert hass.states.get(heater_switch).state == STATE_ON

    _setup_sensor(hass, 22)

    await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test_thermostat",
                "heater": heater_switch,
                "target_sensor": ENT_SENSOR,
                "target_temp": 20,
            }
        },
    )
    await hass.async_block_till_done()
    state = hass.states.get("climate.test_thermostat")
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 20
    assert state.state == HVACMode.HEAT
    assert hass.states.get(heater_switch).state == STATE_ON


async def test_restore_will_turn_off_when_loaded_second(hass: HomeAssistant) -> None:
    """Ensure that restored state is coherent with real situation.

    Switch is not available until after component is loaded
    """
    heater_switch = "input_boolean.test"
    mock_restore_cache(
        hass,
        (
            State(
                "climate.test_thermostat",
                HVACMode.HEAT,
                {
                    ClimateEntityStateAttribute.TARGET_TEMPERATURE: "18",
                    ClimateEntityStateAttribute.PRESET_MODE: PRESET_NONE,
                },
            ),
            State(heater_switch, STATE_ON, {}),
        ),
    )

    hass.set_state(CoreState.starting)

    await hass.async_block_till_done()
    assert hass.states.get(heater_switch) is None

    _setup_sensor(hass, 16)

    await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test_thermostat",
                "heater": heater_switch,
                "target_sensor": ENT_SENSOR,
                "target_temp": 20,
                "initial_hvac_mode": HVACMode.OFF,
            }
        },
    )
    await hass.async_block_till_done()
    state = hass.states.get("climate.test_thermostat")
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 20
    assert state.state == HVACMode.OFF

    calls_on = async_mock_service(hass, ha.DOMAIN, HomeAssistantService.TURN_ON)
    calls_off = async_mock_service(hass, ha.DOMAIN, HomeAssistantService.TURN_OFF)

    assert await async_setup_component(
        hass, input_boolean.DOMAIN, {"input_boolean": {"test": None}}
    )
    await hass.async_block_till_done()
    # heater must be switched off
    assert len(calls_on) == 0
    assert len(calls_off) == 1
    call = calls_off[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_OFF
    assert call.data["entity_id"] == "input_boolean.test"


async def test_restore_state_uncoherence_case(hass: HomeAssistant) -> None:
    """Test restore from a strange state.

    - Turn the generic thermostat off
    - Restart HA and restore state from DB
    """
    _mock_restore_cache(hass, temperature=20)

    calls = _setup_switch(hass, False)
    _setup_sensor(hass, 15)
    await _setup_climate(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY)
    assert state.attributes[ClimateEntityStateAttribute.TARGET_TEMPERATURE] == 20
    assert state.state == HVACMode.OFF
    assert len(calls) == 0

    calls = _setup_switch(hass, False)
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY)
    assert state.state == HVACMode.OFF


async def _setup_climate(hass: HomeAssistant) -> None:
    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "cold_tolerance": 2,
                "hot_tolerance": 4,
                "away_temp": 30,
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "ac_mode": True,
            }
        },
    )


def _mock_restore_cache(
    hass: HomeAssistant, temperature: int = 20, hvac_mode: HVACMode = HVACMode.OFF
) -> None:
    mock_restore_cache(
        hass,
        (
            State(
                ENTITY,
                hvac_mode,
                {
                    ClimateEntityStateAttribute.TARGET_TEMPERATURE: str(temperature),
                    ClimateEntityStateAttribute.PRESET_MODE: PRESET_AWAY,
                },
            ),
        ),
    )


async def test_reload(hass: HomeAssistant) -> None:
    """Test we can reload."""

    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "heater": "switch.any",
                "target_sensor": "sensor.any",
            }
        },
    )

    await hass.async_block_till_done()
    assert len(hass.states.async_all()) == 1
    assert hass.states.get("climate.test") is not None

    yaml_path = get_fixture_path("configuration.yaml", "generic_thermostat")
    with patch.object(hass_config, "YAML_CONFIG_FILE", yaml_path):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_RELOAD,
            {},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 1
    assert hass.states.get("climate.test") is None
    assert hass.states.get("climate.reload")


async def test_device_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test for source entity device."""

    source_config_entry = MockConfigEntry()
    source_config_entry.add_to_hass(hass)
    source_device_entry = device_registry.async_get_or_create(
        config_entry_id=source_config_entry.entry_id,
        identifiers={("switch", "identifier_test")},
        connections={("mac", "30:31:32:33:34:35")},
    )
    source_entity = entity_registry.async_get_or_create(
        "switch",
        "test",
        "source",
        config_entry=source_config_entry,
        device_id=source_device_entry.id,
    )
    await hass.async_block_till_done()
    assert entity_registry.async_get(source_entity.entity_id) is not None

    helper_config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "Test",
            "heater": source_entity.entity_id,
            "target_sensor": ENT_SENSOR,
            "ac_mode": False,
            "cold_tolerance": 0.3,
            "hot_tolerance": 0.3,
        },
        title="Test",
    )
    helper_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(helper_config_entry.entry_id)
    await hass.async_block_till_done()

    helper_entity = entity_registry.async_get("climate.mock_title_test")
    assert helper_entity is not None
    assert helper_entity.device_id == source_entity.device_id


async def test_device_id_yaml(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test no device is set for a YAML-configured thermostat."""
    source_config_entry = MockConfigEntry()
    source_config_entry.add_to_hass(hass)
    source_device_entry = device_registry.async_get_or_create(
        config_entry_id=source_config_entry.entry_id,
        identifiers={("switch", "identifier_test")},
        connections={("mac", "30:31:32:33:34:35")},
    )
    entity_registry.async_get_or_create(
        "switch",
        "test",
        "source",
        config_entry=source_config_entry,
        device_id=source_device_entry.id,
    )
    await hass.async_block_till_done()

    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "heater": "switch.test_source",
                "target_sensor": ENT_SENSOR,
                "unique_id": "generic_thermostat_yaml",
            }
        },
    )
    await hass.async_block_till_done()

    helper_entity = entity_registry.async_get("climate.test")
    assert helper_entity is not None
    assert helper_entity.device_id is None
    assert "attempts to attach a device to an entity" not in caplog.text


@pytest.mark.parametrize(
    (
        "precision",
        "sensor_reading",
        "target_temp",
        "expected_current",
        "expected_target",
    ),
    [
        pytest.param("0.1", "20.34", 21.77, 20.3, 21.8, id="tenths"),
        pytest.param("0.5", "20.3", 21.7, 20.5, 21.5, id="halves"),
        pytest.param("1", "20.3", 21.7, 20.0, 22.0, id="whole"),
    ],
)
async def test_config_entry_precision_rounds_temperatures(
    hass: HomeAssistant,
    precision: str,
    sensor_reading: str,
    target_temp: float,
    expected_current: float,
    expected_target: float,
) -> None:
    """Test precision from config entry options rounds current and target temperature."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            **CONFIG_ENTRY_OPTIONS,
            "precision": precision,
            "target_temp": target_temp,
        },
        title="Test",
    )
    config_entry.add_to_hass(hass)
    hass.states.async_set(ENT_SWITCH, STATE_OFF)
    hass.states.async_set(ENT_SENSOR, sensor_reading)

    assert await hass.config_entries.async_setup(config_entry.entry_id)

    state = hass.states.get(ENTITY)
    assert state.attributes["current_temperature"] == expected_current
    assert state.attributes["temperature"] == expected_target


@pytest.mark.parametrize(
    ("temp_step", "expected_step"),
    [
        pytest.param("0.1", 0.1, id="tenths"),
        pytest.param("0.5", 0.5, id="halves"),
        pytest.param("1", 1.0, id="whole"),
    ],
)
async def test_config_entry_target_temp_step(
    hass: HomeAssistant, temp_step: str, expected_step: float
) -> None:
    """Test target_temp_step from config entry options sets the step attribute."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={**CONFIG_ENTRY_OPTIONS, "target_temp_step": temp_step},
        title="Test",
    )
    config_entry.add_to_hass(hass)
    hass.states.async_set(ENT_SWITCH, STATE_OFF)
    hass.states.async_set(ENT_SENSOR, "20")

    assert await hass.config_entries.async_setup(config_entry.entry_id)

    assert hass.states.get(ENTITY).attributes["target_temp_step"] == expected_step


@pytest.mark.usefixtures("setup_comp_1")
async def test_hvac_mode_change_user_context(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    """Test user context is preserved through the full chain.

    Full chain:
    1. User calls set_hvac_mode → parent context (has user_id)
    2. Generic thermostat calls homeassistant.turn_on → child context (no user_id)
    3. Switch state changes → child context
    4. Climate state updates in response → child context
    """
    heater_switch = "input_boolean.test"
    assert await async_setup_component(
        hass, input_boolean.DOMAIN, {"input_boolean": {"test": None}}
    )

    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "heater": heater_switch,
                "target_sensor": ENT_SENSOR,
                "initial_hvac_mode": HVACMode.OFF,
                "cold_tolerance": 2,
                "hot_tolerance": 4,
            }
        },
    )
    await hass.async_block_till_done()

    # Set sensor below target so heating triggers on mode change
    _setup_sensor(hass, 18)
    await hass.async_block_till_done()
    await common.async_set_temperature(hass, 23)
    await hass.async_block_till_done()

    assert hass.states.get(heater_switch).state == STATE_OFF

    # Change HVAC mode with a user context
    user_context = Context(user_id=hass_admin_user.id)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        "set_hvac_mode",
        {"entity_id": ENTITY, "hvac_mode": HVACMode.HEAT},
        blocking=True,
        context=user_context,
    )
    await hass.async_block_till_done()

    # Step 2: The heater should have been turned on
    assert hass.states.get(heater_switch).state == STATE_ON

    # The switch state change should have a child context with the
    # user context as parent
    switch_state = hass.states.get(heater_switch)
    child_context = switch_state.context
    assert child_context.id != user_context.id
    assert child_context.parent_id == user_context.id

    # Step 4: The climate entity should keep the parent (user) context,
    # not the child context created for the switch service call
    climate_state = hass.states.get(ENTITY)
    assert climate_state.context.id == user_context.id
    assert climate_state.context.user_id == hass_admin_user.id


@pytest.mark.usefixtures("setup_comp_1")
async def test_sensor_change_inherits_context(hass: HomeAssistant) -> None:
    """Test that sensor changes set the sensor's context on the thermostat.

    When the sensor updates, the thermostat should inherit the sensor's
    context so the resulting switch toggle has the sensor context as parent.
    """
    heater_switch = "input_boolean.test"
    assert await async_setup_component(
        hass, input_boolean.DOMAIN, {"input_boolean": {"test": None}}
    )

    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "heater": heater_switch,
                "target_sensor": ENT_SENSOR,
                "initial_hvac_mode": HVACMode.HEAT,
                "cold_tolerance": 2,
                "hot_tolerance": 4,
            }
        },
    )
    await hass.async_block_till_done()

    await common.async_set_temperature(hass, 30)
    await hass.async_block_till_done()

    assert hass.states.get(heater_switch).state == STATE_OFF

    # Set sensor below target with a specific context
    sensor_context = Context()
    hass.states.async_set(ENT_SENSOR, "18", context=sensor_context)
    await hass.async_block_till_done()

    # The heater should have turned on
    assert hass.states.get(heater_switch).state == STATE_ON

    # The switch state change should have a child context with the
    # sensor context as parent
    switch_state = hass.states.get(heater_switch)
    assert switch_state.context.parent_id == sensor_context.id
    assert switch_state.context.id != sensor_context.id


@pytest.mark.usefixtures("setup_comp_1")
async def test_stale_context_not_used_as_parent(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test that an expired context is not used as parent for the switch call.

    When a keepalive timer fires long after the last user interaction,
    the thermostat should not link the switch service call to the old
    user context.
    """
    heater_switch = "input_boolean.test"
    assert await async_setup_component(
        hass, input_boolean.DOMAIN, {"input_boolean": {"test": None}}
    )

    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "heater": heater_switch,
                "target_sensor": ENT_SENSOR,
                "initial_hvac_mode": HVACMode.HEAT,
                "cold_tolerance": 2,
                "hot_tolerance": 4,
                "keep_alive": dt.timedelta(minutes=10),
            }
        },
    )
    await hass.async_block_till_done()

    # Set temperature and sensor so heater is on
    await common.async_set_temperature(hass, 30)
    _setup_sensor(hass, 18)
    await hass.async_block_till_done()
    assert hass.states.get(heater_switch).state == STATE_ON

    # Capture service calls to check the keepalive context
    calls = async_mock_service(hass, ha.DOMAIN, HomeAssistantService.TURN_ON)

    # Advance time past keepalive interval (10 min) and context expiry (5s)
    freezer.tick(dt.timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # The keepalive should have sent a turn_on call
    assert len(calls) == 1
    assert calls[0].data["entity_id"] == heater_switch

    # The keepalive call's context should have no parent,
    # because the original context expired long ago
    assert calls[0].context.parent_id is None


async def _setup_thermostat_with_tolerances(
    hass: HomeAssistant,
    hvac_mode: HVACMode,
    target: float,
    cold_tolerance: float,
    hot_tolerance: float,
) -> None:
    """Set up a thermostat with the given tolerances."""
    hass.config.units = METRIC_SYSTEM
    assert await async_setup_component(
        hass,
        CLIMATE_DOMAIN,
        {
            "climate": {
                "platform": "generic_thermostat",
                "name": "test",
                "cold_tolerance": cold_tolerance,
                "hot_tolerance": hot_tolerance,
                "target_temp": target,
                "heater": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "ac_mode": hvac_mode == HVACMode.COOL,
                "initial_hvac_mode": hvac_mode,
            }
        },
    )
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("hvac_mode", "target", "cold", "hot", "is_on", "temp", "services"),
    [
        pytest.param(
            HVACMode.HEAT,
            22,
            0.5,
            0,
            False,
            21.5,
            [HomeAssistantService.TURN_ON],
            id="heat_on_at_limit",
        ),
        pytest.param(HVACMode.HEAT, 22, 0.5, 0, False, 21.6, [], id="heat_on_inside"),
        pytest.param(
            HVACMode.HEAT,
            22,
            0.5,
            0,
            True,
            22.0,
            [HomeAssistantService.TURN_OFF],
            id="heat_off_at_limit",
        ),
        pytest.param(HVACMode.HEAT, 22, 0.5, 0, True, 21.9, [], id="heat_off_inside"),
        pytest.param(
            HVACMode.HEAT,
            22,
            0,
            0.5,
            False,
            22.0,
            [HomeAssistantService.TURN_ON],
            id="heat_on_at_target_without_cold_tolerance",
        ),
        pytest.param(
            HVACMode.HEAT,
            22,
            0,
            0.5,
            False,
            22.1,
            [],
            id="heat_on_inside_without_cold_tolerance",
        ),
        pytest.param(
            HVACMode.HEAT,
            15.1,
            0.3,
            0.3,
            False,
            14.8,
            [HomeAssistantService.TURN_ON],
            id="heat_on_at_limit_float_rounding",
        ),
        pytest.param(
            HVACMode.COOL,
            25,
            0,
            0.5,
            False,
            25.5,
            [HomeAssistantService.TURN_ON],
            id="cool_on_at_limit",
        ),
        pytest.param(HVACMode.COOL, 25, 0, 0.5, False, 25.4, [], id="cool_on_inside"),
        pytest.param(
            HVACMode.COOL,
            25,
            0.5,
            0,
            True,
            24.5,
            [HomeAssistantService.TURN_OFF],
            id="cool_off_at_limit",
        ),
        pytest.param(HVACMode.COOL, 25, 0.5, 0, True, 24.6, [], id="cool_off_inside"),
        pytest.param(
            HVACMode.COOL,
            25,
            0.5,
            0,
            False,
            25.0,
            [HomeAssistantService.TURN_ON],
            id="cool_on_at_target_without_hot_tolerance",
        ),
        pytest.param(
            HVACMode.COOL,
            25,
            0.5,
            0,
            False,
            24.9,
            [],
            id="cool_on_inside_without_hot_tolerance",
        ),
    ],
)
async def test_tolerance_band_limits_are_inclusive(
    hass: HomeAssistant,
    hvac_mode: HVACMode,
    target: float,
    cold: float,
    hot: float,
    is_on: bool,
    temp: float,
    services: list[str],
) -> None:
    """Test that the switch toggles exactly at the tolerance limits."""
    _setup_sensor(hass, target)
    calls = _setup_switch(hass, is_on)
    await _setup_thermostat_with_tolerances(hass, hvac_mode, target, cold, hot)
    # At the target the thermostat may already switch, as the target is a limit
    calls.clear()
    _setup_sensor(hass, temp)
    await hass.async_block_till_done()
    assert [call.service for call in calls] == services


@pytest.mark.parametrize("hvac_mode", [HVACMode.HEAT, HVACMode.COOL])
@pytest.mark.parametrize("is_on", [False, True])
async def test_no_flip_flop_with_band_narrower_than_epsilon(
    hass: HomeAssistant, hvac_mode: HVACMode, is_on: bool
) -> None:
    """Test that a band narrower than the epsilon keeps the strict comparison."""
    _setup_sensor(hass, 25)
    await _setup_thermostat_with_tolerances(hass, hvac_mode, 25, 0, 1e-6)
    calls = _setup_switch(hass, is_on)
    _setup_sensor(hass, 25.0)
    await hass.async_block_till_done()
    assert calls == []


@pytest.mark.parametrize("hvac_mode", [HVACMode.HEAT, HVACMode.COOL])
@pytest.mark.parametrize("is_on", [False, True])
async def test_no_flip_flop_with_limits_rounded_to_same_value(
    hass: HomeAssistant, hvac_mode: HVACMode, is_on: bool
) -> None:
    """Test that limits rounded to the same value keep the strict comparison."""
    _setup_sensor(hass, 25)
    tolerance = 1.0000000001e-6
    await _setup_thermostat_with_tolerances(hass, hvac_mode, 25, tolerance, tolerance)
    calls = _setup_switch(hass, is_on)
    _setup_sensor(hass, 25.0)
    await hass.async_block_till_done()
    assert calls == []
