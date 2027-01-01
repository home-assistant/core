"""The tests for the generic_hygrostat."""

import datetime as dt

from freezegun import freeze_time
from freezegun.api import FrozenDateTimeFactory
import probatio
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    assert_setup_component,
    async_fire_time_changed,
    mock_restore_cache,
    mock_restore_cache_with_extra_data,
    setup_test_component_platform,
)

from homeassistant import core as ha
from homeassistant.components import input_boolean, switch
from homeassistant.components.generic_hygrostat.const import (
    DOMAIN,
    GenericHygrostatEntityStateAttribute,
)
from homeassistant.components.generic_hygrostat.humidifier import (
    GenericHygrostatExtraStoredData,
)
from homeassistant.components.homeassistant import HomeAssistantService
from homeassistant.components.humidifier import (
    DOMAIN as HUMIDIFIER_DOMAIN,
    MODE_AWAY,
    MODE_NORMAL,
    HumidifierEntityStateAttribute,
    HumidifierService,
    HumidifierServiceArgument,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    EVENT_HOMEASSISTANT_STOP,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    TargetKey,
)
from homeassistant.core import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    CoreState,
    Event,
    HomeAssistant,
    ServiceCall,
    State,
    callback,
)
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.restore_state import RestoreStateData
from homeassistant.helpers.typing import StateType
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from tests.components.switch.common import MockSwitch

ENTITY = "humidifier.test"
ENT_SENSOR = "sensor.test"
ENT_SWITCH = "switch.test"
MIN_HUMIDITY = 20
MAX_HUMIDITY = 65
TARGET_HUMIDITY = 42


async def test_setup_missing_conf(hass: HomeAssistant) -> None:
    """Test set up humidity_control with missing config values."""
    config = {
        "platform": "generic_hygrostat",
        "name": "test",
        "target_sensor": ENT_SENSOR,
    }
    with assert_setup_component(0):
        await async_setup_component(hass, "humidifier", {"humidifier": config})
        await hass.async_block_till_done()


@pytest.mark.parametrize("device_class", ["humidifier", "dehumidifier"])
@pytest.mark.parametrize("is_on", [False, True])
@pytest.mark.parametrize("core_state", [CoreState.starting, CoreState.running])
async def test_action_from_existing_output_state(
    hass: HomeAssistant, device_class: str, is_on: bool, core_state: CoreState
) -> None:
    """Initialize action from an unchanged output during startup or reload."""
    calls = await _setup_switch(hass, is_on)
    humidity = 41 if is_on == (device_class == "humidifier") else 43
    _setup_sensor(hass, humidity)
    hass.set_state(core_state)
    mock_restore_cache(
        hass, [State(ENTITY, STATE_ON, {HumidifierEntityStateAttribute.HUMIDITY: 42})]
    )

    assert await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            HUMIDIFIER_DOMAIN: {
                "platform": "generic_hygrostat",
                "name": "test",
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "device_class": device_class,
                "target_humidity": 42,
                "initial_state": True,
            }
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY)
    assert state is not None
    expected = "idle"
    if is_on:
        expected = "humidifying" if device_class == "humidifier" else "drying"
    assert state.attributes["action"] == expected
    assert state.attributes[HumidifierEntityStateAttribute.HUMIDITY] == 42
    assert hass.states.get(ENT_SWITCH).state == (STATE_ON if is_on else STATE_OFF)
    assert calls == []


async def test_valid_conf(hass: HomeAssistant) -> None:
    """Test set up generic_hygrostat with valid config values."""
    assert await async_setup_component(
        hass,
        "humidifier",
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test",
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
            }
        },
    )
    await hass.async_block_till_done()


@pytest.fixture
async def setup_comp_1(hass: HomeAssistant) -> None:
    """Initialize components."""
    assert await async_setup_component(hass, "homeassistant", {})
    await hass.async_block_till_done()


@pytest.mark.usefixtures("setup_comp_1")
async def test_humidifier_input_boolean(hass: HomeAssistant) -> None:
    """Test humidifier switching input_boolean."""
    humidifier_switch = "input_boolean.test"
    assert await async_setup_component(
        hass, input_boolean.DOMAIN, {"input_boolean": {"test": None}}
    )
    await hass.async_block_till_done()

    assert await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test",
                "humidifier": humidifier_switch,
                "target_sensor": ENT_SENSOR,
                "initial_state": True,
            }
        },
    )
    await hass.async_block_till_done()

    assert hass.states.get(humidifier_switch).state == STATE_OFF

    _setup_sensor(hass, 23)
    await hass.async_block_till_done()
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_HUMIDITY,
        {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.HUMIDITY: 32},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert hass.states.get(humidifier_switch).state == STATE_ON
    assert hass.states.get(ENTITY).attributes.get("action") == "humidifying"


@pytest.mark.usefixtures("setup_comp_1")
async def test_humidifier_switch(
    hass: HomeAssistant, mock_switch_entities: list[MockSwitch]
) -> None:
    """Test humidifier switching test switch."""
    setup_test_component_platform(hass, switch.DOMAIN, mock_switch_entities)
    switch_1 = mock_switch_entities[1]
    assert await async_setup_component(
        hass, switch.DOMAIN, {"switch": {"platform": "test"}}
    )
    await hass.async_block_till_done()
    humidifier_switch = switch_1.entity_id

    assert await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test",
                "humidifier": humidifier_switch,
                "target_sensor": ENT_SENSOR,
                "initial_state": True,
            }
        },
    )

    await hass.async_block_till_done()
    assert hass.states.get(humidifier_switch).state == STATE_OFF

    _setup_sensor(hass, 23)
    await hass.async_block_till_done()

    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_HUMIDITY,
        {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.HUMIDITY: 32},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert hass.states.get(humidifier_switch).state == STATE_ON
    assert hass.states.get(ENTITY).attributes.get("action") == "humidifying"


@pytest.mark.usefixtures("setup_comp_1")
async def test_unique_id(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Test setting a unique ID."""
    unique_id = "some_unique_id"
    _setup_sensor(hass, 18)
    await _setup_switch(hass, True)
    assert await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test",
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "unique_id": unique_id,
            }
        },
    )
    await hass.async_block_till_done()

    entry = entity_registry.async_get(ENTITY)
    assert entry
    assert entry.unique_id == unique_id


def _setup_sensor(hass: HomeAssistant, humidity: StateType) -> None:
    """Set up the test sensor."""
    hass.states.async_set(ENT_SENSOR, humidity)


@pytest.fixture
async def setup_comp_0(hass: HomeAssistant) -> None:
    """Initialize components."""
    _setup_sensor(hass, 45)
    hass.states.async_set(ENT_SWITCH, STATE_OFF)
    await hass.async_block_till_done()
    assert await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test",
                "dry_tolerance": 2,
                "wet_tolerance": 4,
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "device_class": "dehumidifier",
                "away_humidity": 35,
                "initial_state": True,
            }
        },
    )
    await hass.async_block_till_done()


@pytest.fixture
async def setup_comp_2(hass: HomeAssistant) -> None:
    """Initialize components."""
    _setup_sensor(hass, 45)
    hass.states.async_set(ENT_SWITCH, STATE_OFF)
    await hass.async_block_till_done()
    assert await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test",
                "dry_tolerance": 2,
                "wet_tolerance": 4,
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "away_humidity": 35,
                "initial_state": True,
            }
        },
    )
    await hass.async_block_till_done()


async def test_unavailable_state(hass: HomeAssistant) -> None:
    """Test the setting of defaults to unknown."""
    await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test",
                "dry_tolerance": 2,
                "wet_tolerance": 4,
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "away_humidity": 35,
            }
        },
    )
    # The target sensor is unavailable, that should propagate to the humidifier entity:
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == STATE_UNAVAILABLE

    # Sensor online
    _setup_sensor(hass, 30)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == STATE_OFF


async def test_setup_defaults_to_unknown(hass: HomeAssistant) -> None:
    """Test the setting of defaults to unknown."""
    await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test",
                "dry_tolerance": 2,
                "wet_tolerance": 4,
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "away_humidity": 35,
            }
        },
    )
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("setup_comp_2")
async def test_default_setup_params(hass: HomeAssistant) -> None:
    """Test the setup with default parameters."""
    state = hass.states.get(ENTITY)
    assert state.attributes.get("min_humidity") == 0
    assert state.attributes.get("max_humidity") == 100
    assert state.attributes.get("humidity") == 0
    assert state.attributes.get("action") == "idle"


@pytest.mark.usefixtures("setup_comp_0")
async def test_default_setup_params_dehumidifier(hass: HomeAssistant) -> None:
    """Test the setup with default parameters for dehumidifier."""
    state = hass.states.get(ENTITY)
    assert state.attributes.get("min_humidity") == 0
    assert state.attributes.get("max_humidity") == 100
    assert state.attributes.get("humidity") == 100
    assert state.attributes.get("action") == "idle"


@pytest.mark.usefixtures("setup_comp_2")
async def test_get_modes(hass: HomeAssistant) -> None:
    """Test that the attributes returns the correct modes."""
    state = hass.states.get(ENTITY)
    modes = state.attributes.get("available_modes")
    assert modes == [MODE_NORMAL, MODE_AWAY]


@pytest.mark.usefixtures("setup_comp_2")
async def test_set_target_humidity(hass: HomeAssistant) -> None:
    """Test the setting of the target humidity."""
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_HUMIDITY,
        {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.HUMIDITY: 40},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY)
    assert state.attributes.get("humidity") == 40
    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            HUMIDIFIER_DOMAIN,
            HumidifierService.SET_HUMIDITY,
            {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.HUMIDITY: None},
            blocking=True,
        )
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY)
    assert state.attributes.get("humidity") == 40


@pytest.mark.usefixtures("setup_comp_2")
async def test_set_away_mode(hass: HomeAssistant) -> None:
    """Test the setting away mode."""
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_HUMIDITY,
        {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.HUMIDITY: 44},
        blocking=True,
    )
    await hass.async_block_till_done()
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_MODE,
        {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.MODE: MODE_AWAY},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY)
    assert state.attributes.get("humidity") == 35


@pytest.mark.usefixtures("setup_comp_2")
async def test_set_away_mode_and_restore_prev_humidity(hass: HomeAssistant) -> None:
    """Test the setting and removing away mode.

    Verify original humidity is restored.
    """
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_HUMIDITY,
        {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.HUMIDITY: 44},
        blocking=True,
    )
    await hass.async_block_till_done()
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_MODE,
        {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.MODE: MODE_AWAY},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY)
    assert state.attributes.get("humidity") == 35
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_MODE,
        {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.MODE: MODE_NORMAL},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY)
    assert state.attributes.get("humidity") == 44


@pytest.mark.usefixtures("setup_comp_2")
async def test_set_away_mode_twice_and_restore_prev_humidity(
    hass: HomeAssistant,
) -> None:
    """Test the setting away mode twice in a row.

    Verify original humidity is restored.
    """
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_HUMIDITY,
        {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.HUMIDITY: 44},
        blocking=True,
    )
    await hass.async_block_till_done()
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_MODE,
        {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.MODE: MODE_AWAY},
        blocking=True,
    )
    await hass.async_block_till_done()
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_MODE,
        {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.MODE: MODE_AWAY},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY)
    assert state.attributes.get("humidity") == 35
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_MODE,
        {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.MODE: MODE_NORMAL},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY)
    assert state.attributes.get("humidity") == 44


@pytest.mark.usefixtures("setup_comp_2")
async def test_sensor_affects_attribute(hass: HomeAssistant) -> None:
    """Test that the sensor changes are reflected in the current_humidity attribute."""
    state = hass.states.get(ENTITY)
    assert state.attributes.get("current_humidity") == 45

    _setup_sensor(hass, 47)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY)
    assert state.attributes.get("current_humidity") == 47


@pytest.mark.usefixtures("setup_comp_2")
async def test_sensor_bad_value(hass: HomeAssistant) -> None:
    """Test sensor that have None as state."""
    assert hass.states.get(ENTITY).state == STATE_ON

    _setup_sensor(hass, None)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("setup_comp_2")
async def test_sensor_bad_value_twice(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test sensor that the second bad value is not logged as warning."""
    assert hass.states.get(ENTITY).state == STATE_ON

    _setup_sensor(hass, "forty")
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY).state == STATE_UNAVAILABLE
    assert [
        rec.levelname
        for rec in caplog.records
        if "Unable to update from sensor" in rec.message
    ] == ["WARNING"]

    caplog.clear()

    _setup_sensor(hass, "fifty")
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY).state == STATE_UNAVAILABLE
    assert [
        rec.levelname
        for rec in caplog.records
        if "Unable to update from sensor" in rec.message
    ] == ["DEBUG"]


@pytest.mark.usefixtures("setup_comp_2")
async def test_set_target_humidity_humidifier_on(hass: HomeAssistant) -> None:
    """Test if target humidity turn humidifier on."""
    calls = await _setup_switch(hass, False)
    _setup_sensor(hass, 36)
    await hass.async_block_till_done()
    calls.clear()
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_HUMIDITY,
        {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.HUMIDITY: 45},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_ON
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_2")
async def test_set_target_humidity_humidifier_off(hass: HomeAssistant) -> None:
    """Test if target humidity turn humidifier off."""
    calls = await _setup_switch(hass, True)
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    calls.clear()
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_HUMIDITY,
        {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.HUMIDITY: 36},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_OFF
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_2")
async def test_humidity_change_humidifier_on_within_tolerance(
    hass: HomeAssistant,
) -> None:
    """Test if humidity change doesn't turn on within tolerance."""
    calls = await _setup_switch(hass, False)
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_HUMIDITY,
        {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.HUMIDITY: 44},
        blocking=True,
    )
    await hass.async_block_till_done()
    _setup_sensor(hass, 43)
    await hass.async_block_till_done()
    assert len(calls) == 0


@pytest.mark.usefixtures("setup_comp_2")
async def test_humidity_change_humidifier_on_outside_tolerance(
    hass: HomeAssistant,
) -> None:
    """Test if humidity change turn humidifier on outside dry tolerance."""
    calls = await _setup_switch(hass, False)
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_HUMIDITY,
        {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.HUMIDITY: 44},
        blocking=True,
    )
    await hass.async_block_till_done()
    _setup_sensor(hass, 42)
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_ON
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_2")
async def test_humidity_change_humidifier_off_within_tolerance(
    hass: HomeAssistant,
) -> None:
    """Test if humidity change doesn't turn off within tolerance."""
    calls = await _setup_switch(hass, True)
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_HUMIDITY,
        {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.HUMIDITY: 46},
        blocking=True,
    )
    await hass.async_block_till_done()
    _setup_sensor(hass, 48)
    await hass.async_block_till_done()
    assert len(calls) == 0


@pytest.mark.usefixtures("setup_comp_2")
async def test_humidity_change_humidifier_off_outside_tolerance(
    hass: HomeAssistant,
) -> None:
    """Test if humidity change turn humidifier off outside wet tolerance."""
    calls = await _setup_switch(hass, True)
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_HUMIDITY,
        {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.HUMIDITY: 46},
        blocking=True,
    )
    await hass.async_block_till_done()
    _setup_sensor(hass, 50)
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_OFF
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_2")
async def test_operation_mode_humidify(hass: HomeAssistant) -> None:
    """Test change mode from OFF to HUMIDIFY.

    Switch turns on when humidity below setpoint and mode changes.
    """
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY},
        blocking=True,
    )
    await hass.async_block_till_done()
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_HUMIDITY,
        {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.HUMIDITY: 45},
        blocking=True,
    )
    await hass.async_block_till_done()
    _setup_sensor(hass, 40)
    await hass.async_block_till_done()
    calls = await _setup_switch(hass, False)
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_ON
    assert call.data["entity_id"] == ENT_SWITCH


async def _setup_switch(hass: HomeAssistant, is_on: bool) -> list[ServiceCall]:
    """Set up the test switch."""
    hass.states.async_set(ENT_SWITCH, STATE_ON if is_on else STATE_OFF)
    calls = []

    @callback
    def log_call(call: ServiceCall) -> None:
        """Log service calls."""
        calls.append(call)

    hass.services.async_register(ha.DOMAIN, HomeAssistantService.TURN_ON, log_call)
    hass.services.async_register(ha.DOMAIN, HomeAssistantService.TURN_OFF, log_call)

    await hass.async_block_till_done()
    return calls


@pytest.fixture
async def setup_comp_3(hass: HomeAssistant) -> None:
    """Initialize components."""
    assert await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test",
                "dry_tolerance": 2,
                "wet_tolerance": 4,
                "away_humidity": 30,
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "device_class": "dehumidifier",
                "initial_state": True,
                "target_humidity": 40,
            }
        },
    )
    await hass.async_block_till_done()


@pytest.mark.usefixtures("setup_comp_3")
async def test_set_target_humidity_dry_off(hass: HomeAssistant) -> None:
    """Test if target humidity turn dry off."""
    calls = await _setup_switch(hass, True)
    _setup_sensor(hass, 50)
    await hass.async_block_till_done()
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_HUMIDITY,
        {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.HUMIDITY: 55},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_OFF
    assert call.data["entity_id"] == ENT_SWITCH
    assert hass.states.get(ENTITY).attributes.get("action") == "drying"


@pytest.mark.usefixtures("setup_comp_3")
async def test_turn_away_mode_on_drying(hass: HomeAssistant) -> None:
    """Test the setting away mode when drying."""
    await _setup_switch(hass, True)
    _setup_sensor(hass, 50)
    await hass.async_block_till_done()
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_HUMIDITY,
        {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.HUMIDITY: 34},
        blocking=True,
    )
    await hass.async_block_till_done()
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_MODE,
        {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.MODE: MODE_AWAY},
        blocking=True,
    )
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY)
    assert state.attributes.get("humidity") == 30


@pytest.mark.usefixtures("setup_comp_3")
async def test_operation_mode_dry(hass: HomeAssistant) -> None:
    """Test change mode from OFF to DRY.

    Switch turns on when humidity below setpoint and state changes.
    """
    calls = await _setup_switch(hass, False)
    _setup_sensor(hass, 30)
    await hass.async_block_till_done()
    assert len(calls) == 0
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY},
        blocking=True,
    )
    await hass.async_block_till_done()
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    assert len(calls) == 0
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_ON
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_3")
async def test_set_target_humidity_dry_on(hass: HomeAssistant) -> None:
    """Test if target humidity turn dry on."""
    calls = await _setup_switch(hass, False)
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_ON
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_3")
async def test_init_ignores_tolerance(hass: HomeAssistant) -> None:
    """Test if tolerance is ignored on initialization."""
    calls = await _setup_switch(hass, True)
    _setup_sensor(hass, 39)
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_OFF
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_3")
async def test_humidity_change_dry_off_within_tolerance(hass: HomeAssistant) -> None:
    """Test if humidity change doesn't turn dry off within tolerance."""
    calls = await _setup_switch(hass, True)
    _setup_sensor(hass, 45)
    _setup_sensor(hass, 39)
    await hass.async_block_till_done()
    assert len(calls) == 0


@pytest.mark.usefixtures("setup_comp_3")
async def test_set_humidity_change_dry_off_outside_tolerance(
    hass: HomeAssistant,
) -> None:
    """Test if humidity change turn dry off."""
    calls = await _setup_switch(hass, True)
    _setup_sensor(hass, 36)
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_OFF
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_3")
async def test_humidity_change_dry_on_within_tolerance(hass: HomeAssistant) -> None:
    """Test if humidity change doesn't turn dry on within tolerance."""
    calls = await _setup_switch(hass, False)
    _setup_sensor(hass, 37)
    _setup_sensor(hass, 41)
    await hass.async_block_till_done()
    assert len(calls) == 0


@pytest.mark.usefixtures("setup_comp_3")
async def test_humidity_change_dry_on_outside_tolerance(hass: HomeAssistant) -> None:
    """Test if humidity change turn dry on."""
    calls = await _setup_switch(hass, False)
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_ON
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_3")
async def test_running_when_operating_mode_is_off_2(hass: HomeAssistant) -> None:
    """Test that the switch turns off when enabled is set False."""
    calls = await _setup_switch(hass, True)
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_OFF
    assert call.data["entity_id"] == ENT_SWITCH
    assert hass.states.get(ENTITY).attributes.get("action") == "off"


@pytest.mark.usefixtures("setup_comp_3")
async def test_no_state_change_when_operation_mode_off_2(hass: HomeAssistant) -> None:
    """Test that the switch doesn't turn on when enabled is False."""
    calls = await _setup_switch(hass, False)
    _setup_sensor(hass, 30)
    await hass.async_block_till_done()
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY},
        blocking=True,
    )
    await hass.async_block_till_done()
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    assert len(calls) == 0
    assert hass.states.get(ENTITY).attributes.get("action") == "off"


@pytest.fixture
async def setup_comp_4(hass: HomeAssistant) -> None:
    """Initialize components."""
    assert await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test",
                "dry_tolerance": 3,
                "wet_tolerance": 3,
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "device_class": "dehumidifier",
                "min_cycle_duration": {"minutes": 10},
                "initial_state": True,
                "target_humidity": 40,
            }
        },
    )
    await hass.async_block_till_done()


@pytest.mark.usefixtures("setup_comp_4")
async def test_humidity_change_dry_trigger_on_not_long_enough(
    hass: HomeAssistant,
) -> None:
    """Test if humidity change turn dry on."""
    calls = await _setup_switch(hass, False)
    _setup_sensor(hass, 35)
    await hass.async_block_till_done()
    assert len(calls) == 0

    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    assert len(calls) == 0


@pytest.mark.usefixtures("setup_comp_4")
async def test_humidity_change_dry_trigger_on_long_enough(hass: HomeAssistant) -> None:
    """Test if humidity change turn dry on."""
    fake_changed = dt.datetime(1970, 11, 11, 11, 11, 11, tzinfo=dt.UTC)
    with freeze_time(fake_changed):
        calls = await _setup_switch(hass, False)
    _setup_sensor(hass, 35)
    await hass.async_block_till_done()
    assert len(calls) == 0

    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_ON
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_4")
async def test_humidity_change_dry_trigger_off_not_long_enough(
    hass: HomeAssistant,
) -> None:
    """Test if humidity change turn dry on."""
    calls = await _setup_switch(hass, True)
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    assert len(calls) == 0

    _setup_sensor(hass, 35)
    await hass.async_block_till_done()
    assert len(calls) == 0


@pytest.mark.usefixtures("setup_comp_4")
async def test_humidity_change_dry_trigger_off_long_enough(hass: HomeAssistant) -> None:
    """Test if humidity change turn dry on."""
    fake_changed = dt.datetime(1970, 11, 11, 11, 11, 11, tzinfo=dt.UTC)
    with freeze_time(fake_changed):
        calls = await _setup_switch(hass, True)
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    assert len(calls) == 0

    _setup_sensor(hass, 35)
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_OFF
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_4")
async def test_mode_change_dry_trigger_off_not_long_enough(hass: HomeAssistant) -> None:
    """Test if mode change turns dry off despite minimum cycle."""
    calls = await _setup_switch(hass, True)
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    assert len(calls) == 0
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == "homeassistant"
    assert call.service == HomeAssistantService.TURN_OFF
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_4")
async def test_mode_change_dry_trigger_on_not_long_enough(hass: HomeAssistant) -> None:
    """Test if mode change turns dry on despite minimum cycle."""
    calls = await _setup_switch(hass, False)
    _setup_sensor(hass, 35)
    await hass.async_block_till_done()
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY},
        blocking=True,
    )
    await hass.async_block_till_done()
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    assert len(calls) == 0
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == "homeassistant"
    assert call.service == HomeAssistantService.TURN_ON
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.fixture
async def setup_comp_6(hass: HomeAssistant) -> None:
    """Initialize components."""
    assert await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test",
                "dry_tolerance": 3,
                "wet_tolerance": 3,
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "min_cycle_duration": {"minutes": 10},
                "initial_state": True,
                "target_humidity": 40,
            }
        },
    )
    await hass.async_block_till_done()


@pytest.mark.usefixtures("setup_comp_6")
async def test_humidity_change_humidifier_trigger_off_not_long_enough(
    hass: HomeAssistant,
) -> None:
    """Test if humidity change doesn't turn humidifier off because of time."""
    calls = await _setup_switch(hass, True)
    _setup_sensor(hass, 35)
    await hass.async_block_till_done()
    assert len(calls) == 0

    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    assert len(calls) == 0


@pytest.mark.usefixtures("setup_comp_6")
async def test_humidity_change_humidifier_trigger_on_not_long_enough(
    hass: HomeAssistant,
) -> None:
    """Test if humidity change doesn't turn humidifier on because of time."""
    calls = await _setup_switch(hass, False)
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    assert len(calls) == 0

    _setup_sensor(hass, 35)
    await hass.async_block_till_done()
    assert len(calls) == 0


@pytest.mark.usefixtures("setup_comp_6")
async def test_humidity_change_humidifier_trigger_on_long_enough(
    hass: HomeAssistant,
) -> None:
    """Test if humidity change turn humidifier on after min cycle."""
    fake_changed = dt.datetime(1970, 11, 11, 11, 11, 11, tzinfo=dt.UTC)
    with freeze_time(fake_changed):
        calls = await _setup_switch(hass, False)
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    assert len(calls) == 0

    _setup_sensor(hass, 35)
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_ON
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_6")
async def test_humidity_change_humidifier_trigger_off_long_enough(
    hass: HomeAssistant,
) -> None:
    """Test if humidity change turn humidifier off after min cycle."""
    fake_changed = dt.datetime(1970, 11, 11, 11, 11, 11, tzinfo=dt.UTC)
    with freeze_time(fake_changed):
        calls = await _setup_switch(hass, True)
    _setup_sensor(hass, 35)
    await hass.async_block_till_done()
    assert len(calls) == 0

    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_OFF
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_6")
async def test_mode_change_humidifier_trigger_off_not_long_enough(
    hass: HomeAssistant,
) -> None:
    """Test if mode change turns humidifier off despite minimum cycle."""
    calls = await _setup_switch(hass, True)
    _setup_sensor(hass, 35)
    await hass.async_block_till_done()
    assert len(calls) == 0

    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == "homeassistant"
    assert call.service == HomeAssistantService.TURN_OFF
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_6")
async def test_mode_change_humidifier_trigger_on_not_long_enough(
    hass: HomeAssistant,
) -> None:
    """Test if mode change turns humidifier on despite minimum cycle."""
    calls = await _setup_switch(hass, False)
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    assert len(calls) == 0

    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(calls) == 0

    _setup_sensor(hass, 35)
    await hass.async_block_till_done()
    assert len(calls) == 0

    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == "homeassistant"
    assert call.service == HomeAssistantService.TURN_ON
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.fixture
async def setup_comp_7(hass: HomeAssistant) -> None:
    """Initialize components."""
    assert await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test",
                "dry_tolerance": 3,
                "wet_tolerance": 3,
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "device_class": "dehumidifier",
                "min_cycle_duration": {"minutes": 15},
                "keep_alive": {"minutes": 10},
                "initial_state": True,
                "target_humidity": 40,
            }
        },
    )
    await hass.async_block_till_done()


@pytest.mark.usefixtures("setup_comp_7")
async def test_humidity_change_dry_trigger_on_long_enough_3(
    hass: HomeAssistant,
) -> None:
    """Test if turn on signal is sent at keep-alive intervals."""
    calls = await _setup_switch(hass, True)
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    assert len(calls) == 0
    async_fire_time_changed(hass, dt_util.utcnow() + dt.timedelta(minutes=5))
    await hass.async_block_till_done()
    assert len(calls) == 0
    async_fire_time_changed(hass, dt_util.utcnow() + dt.timedelta(minutes=10))
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_ON
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_7")
async def test_humidity_change_dry_trigger_off_long_enough_3(
    hass: HomeAssistant,
) -> None:
    """Test if turn on signal is sent at keep-alive intervals."""
    calls = await _setup_switch(hass, False)
    _setup_sensor(hass, 35)
    await hass.async_block_till_done()
    assert len(calls) == 0
    async_fire_time_changed(hass, dt_util.utcnow() + dt.timedelta(minutes=5))
    await hass.async_block_till_done()
    assert len(calls) == 0
    async_fire_time_changed(hass, dt_util.utcnow() + dt.timedelta(minutes=10))
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_OFF
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_7")
async def test_humidity_change_dry_trigger_off_not_long_enough_keep_alive(
    hass: HomeAssistant,
) -> None:
    """Test a keep-alive interval does not bypass the minimum cycle duration."""
    calls = await _setup_switch(hass, True)
    # Settle on a humidity that asks for no change, so the device is left running
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # Dry enough to want the dehumidifier off, but it only just came on
    _setup_sensor(hass, 30)
    await hass.async_block_till_done()
    assert len(calls) == 0

    async_fire_time_changed(hass, dt_util.utcnow() + dt.timedelta(minutes=10))
    await hass.async_block_till_done()
    assert len(calls) == 0


@pytest.mark.usefixtures("setup_comp_7")
async def test_humidity_change_dry_trigger_on_not_long_enough_keep_alive(
    hass: HomeAssistant,
) -> None:
    """Test a keep-alive interval does not bypass the minimum cycle duration."""
    calls = await _setup_switch(hass, False)
    # Settle on a humidity that asks for no change, so the device is left stopped
    _setup_sensor(hass, 35)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # Wet enough to want the dehumidifier on, but it only just went off
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    assert len(calls) == 0

    async_fire_time_changed(hass, dt_util.utcnow() + dt.timedelta(minutes=10))
    await hass.async_block_till_done()
    assert len(calls) == 0


@pytest.fixture
async def setup_comp_8(hass: HomeAssistant) -> None:
    """Initialize components."""
    assert await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test",
                "dry_tolerance": 3,
                "wet_tolerance": 3,
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "min_cycle_duration": {"minutes": 15},
                "keep_alive": {"minutes": 10},
                "initial_state": True,
                "target_humidity": 40,
            }
        },
    )
    await hass.async_block_till_done()


@pytest.mark.usefixtures("setup_comp_8")
async def test_humidity_change_humidifier_trigger_on_long_enough_2(
    hass: HomeAssistant,
) -> None:
    """Test if turn on signal is sent at keep-alive intervals."""
    calls = await _setup_switch(hass, True)
    _setup_sensor(hass, 35)
    await hass.async_block_till_done()
    assert len(calls) == 0
    async_fire_time_changed(hass, dt_util.utcnow() + dt.timedelta(minutes=5))
    await hass.async_block_till_done()
    assert len(calls) == 0
    async_fire_time_changed(hass, dt_util.utcnow() + dt.timedelta(minutes=10))
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_ON
    assert call.data["entity_id"] == ENT_SWITCH


@pytest.mark.usefixtures("setup_comp_8")
async def test_humidity_change_humidifier_trigger_off_long_enough_2(
    hass: HomeAssistant,
) -> None:
    """Test if turn on signal is sent at keep-alive intervals."""
    calls = await _setup_switch(hass, False)
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    assert len(calls) == 0
    async_fire_time_changed(hass, dt_util.utcnow() + dt.timedelta(minutes=5))
    await hass.async_block_till_done()
    assert len(calls) == 0
    async_fire_time_changed(hass, dt_util.utcnow() + dt.timedelta(minutes=10))
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_OFF
    assert call.data["entity_id"] == ENT_SWITCH


async def _setup_min_cycle_hygrostat(
    hass: HomeAssistant, device_class: str
) -> MockConfigEntry:
    """Set up an enabled hygrostat with a minimum cycle duration of 10 minutes."""
    mock_restore_cache(hass, (State(ENTITY, STATE_ON),))
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        title="test",
        options={
            "name": "test",
            "device_class": device_class,
            "humidifier": ENT_SWITCH,
            "target_sensor": ENT_SENSOR,
            "target_humidity": 40,
            "dry_tolerance": 3,
            "wet_tolerance": 3,
            "min_cycle_duration": {"minutes": 10},
        },
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


@pytest.mark.parametrize(
    ("device_class", "switch_on", "idle_humidity", "trigger_humidity", "service"),
    [
        pytest.param(
            "dehumidifier",
            True,
            45,
            35,
            HomeAssistantService.TURN_OFF,
            id="dehumidifier_off",
        ),
        pytest.param(
            "dehumidifier",
            False,
            35,
            45,
            HomeAssistantService.TURN_ON,
            id="dehumidifier_on",
        ),
        pytest.param(
            "humidifier",
            True,
            35,
            45,
            HomeAssistantService.TURN_OFF,
            id="humidifier_off",
        ),
        pytest.param(
            "humidifier",
            False,
            45,
            35,
            HomeAssistantService.TURN_ON,
            id="humidifier_on",
        ),
    ],
)
async def test_recheck_after_min_cycle_duration(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    device_class: str,
    switch_on: bool,
    idle_humidity: int,
    trigger_humidity: int,
    service: HomeAssistantService,
) -> None:
    """Test the switch toggles after the minimum cycle without a sensor update."""
    calls = await _setup_switch(hass, switch_on)
    _setup_sensor(hass, idle_humidity)
    await _setup_min_cycle_hygrostat(hass, device_class)

    freezer.tick(dt.timedelta(minutes=4))
    _setup_sensor(hass, trigger_humidity)
    await hass.async_block_till_done()

    freezer.tick(dt.timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 0

    freezer.tick(dt.timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0].service == service
    assert calls[0].data[TargetKey.ENTITY_ID] == ENT_SWITCH


@pytest.mark.parametrize("humidity", [35, STATE_UNAVAILABLE])
async def test_recheck_uses_latest_humidity(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, humidity: StateType
) -> None:
    """Test the switch does not toggle if the sensor no longer asks for it."""
    calls = await _setup_switch(hass, False)
    _setup_sensor(hass, 35)
    await _setup_min_cycle_hygrostat(hass, "dehumidifier")

    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    _setup_sensor(hass, humidity)
    await hass.async_block_till_done()

    freezer.tick(dt.timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 0


async def test_no_recheck_when_turned_off(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test the switch does not toggle if the hygrostat was turned off meanwhile."""
    calls = await _setup_switch(hass, False)
    _setup_sensor(hass, 35)
    await _setup_min_cycle_hygrostat(hass, "dehumidifier")

    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY},
        blocking=True,
    )

    freezer.tick(dt.timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 0


async def test_recheck_restarts_when_switch_changes(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test the minimum cycle restarts if the switch is toggled externally."""
    calls = await _setup_switch(hass, False)
    _setup_sensor(hass, 35)
    await _setup_min_cycle_hygrostat(hass, "dehumidifier")

    _setup_sensor(hass, 45)
    await hass.async_block_till_done()

    freezer.tick(dt.timedelta(minutes=5))
    hass.states.async_set(ENT_SWITCH, STATE_ON)
    hass.states.async_set(ENT_SWITCH, STATE_OFF)
    await hass.async_block_till_done()

    freezer.tick(dt.timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 0

    freezer.tick(dt.timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0].service == HomeAssistantService.TURN_ON


async def test_recheck_when_switch_already_toggled(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test no action is sent if the switch was toggled externally meanwhile."""
    calls = await _setup_switch(hass, False)
    _setup_sensor(hass, 35)
    await _setup_min_cycle_hygrostat(hass, "dehumidifier")

    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    hass.states.async_set(ENT_SWITCH, STATE_ON)
    await hass.async_block_till_done()

    freezer.tick(dt.timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 0


async def test_no_recheck_while_switch_unavailable(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test an unavailable switch is not toggled after the minimum cycle."""
    calls = await _setup_switch(hass, False)
    _setup_sensor(hass, 35)
    await _setup_min_cycle_hygrostat(hass, "dehumidifier")

    hass.states.async_set(ENT_SWITCH, STATE_UNAVAILABLE)
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()

    freezer.tick(dt.timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 0


async def test_no_recheck_after_sensor_removed(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test the switch does not toggle on the last humidity of a removed sensor."""
    calls = await _setup_switch(hass, False)
    _setup_sensor(hass, 35)
    await _setup_min_cycle_hygrostat(hass, "dehumidifier")

    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    hass.states.async_remove(ENT_SENSOR)
    await hass.async_block_till_done()

    freezer.tick(dt.timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 0


async def test_no_recheck_after_stop(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test the switch does not toggle while Home Assistant is stopping."""
    calls = await _setup_switch(hass, False)
    _setup_sensor(hass, 35)
    await _setup_min_cycle_hygrostat(hass, "dehumidifier")

    _setup_sensor(hass, 45)
    await hass.async_block_till_done()

    @callback
    def expire_min_cycle(event: Event) -> None:
        """Let the minimum cycle duration expire."""
        freezer.tick(dt.timedelta(minutes=10))
        async_fire_time_changed(hass)

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, expire_min_cycle)
    await hass.async_stop()
    assert len(calls) == 0


async def test_no_recheck_after_unload(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test the switch does not toggle once the hygrostat is unloaded."""
    calls = await _setup_switch(hass, False)
    _setup_sensor(hass, 35)
    config_entry = await _setup_min_cycle_hygrostat(hass, "dehumidifier")

    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    _setup_sensor(hass, 46)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(config_entry.entry_id)

    freezer.tick(dt.timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 0


async def test_float_tolerance_values(hass: HomeAssistant) -> None:
    """Test if dehumidifier does not turn on within floating point tolerance."""
    assert await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test",
                "dry_tolerance": 0.2,
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "device_class": "dehumidifier",
                "initial_state": True,
                "target_humidity": 40,
            }
        },
    )
    await hass.async_block_till_done()
    calls = await _setup_switch(hass, True)
    _setup_sensor(hass, 45)
    _setup_sensor(hass, 39.9)
    await hass.async_block_till_done()
    assert len(calls) == 0


async def test_float_tolerance_values_2(hass: HomeAssistant) -> None:
    """Test dehumidifier turns off outside of floating point tolerance."""
    assert await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test",
                "dry_tolerance": 0.2,
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "device_class": "dehumidifier",
                "initial_state": True,
                "target_humidity": 40,
            }
        },
    )
    await hass.async_block_till_done()
    calls = await _setup_switch(hass, True)
    _setup_sensor(hass, 39.7)
    await hass.async_block_till_done()
    assert len(calls) == 1
    call = calls[0]
    assert call.domain == HOMEASSISTANT_DOMAIN
    assert call.service == HomeAssistantService.TURN_OFF
    assert call.data["entity_id"] == ENT_SWITCH


async def test_custom_setup_params(hass: HomeAssistant) -> None:
    """Test the setup with custom parameters."""
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    result = await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test",
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "min_humidity": MIN_HUMIDITY,
                "max_humidity": MAX_HUMIDITY,
                "target_humidity": TARGET_HUMIDITY,
            }
        },
    )
    await hass.async_block_till_done()
    assert result
    state = hass.states.get(ENTITY)
    assert state.attributes.get("min_humidity") == MIN_HUMIDITY
    assert state.attributes.get("max_humidity") == MAX_HUMIDITY
    assert state.attributes.get("humidity") == TARGET_HUMIDITY


async def test_restore_state(hass: HomeAssistant) -> None:
    """Ensure states are restored on startup."""
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    mock_restore_cache(
        hass,
        (
            State(
                "humidifier.test_hygrostat",
                STATE_OFF,
                {
                    ATTR_ENTITY_ID: ENTITY,
                    HumidifierEntityStateAttribute.HUMIDITY: "40",
                    HumidifierEntityStateAttribute.MODE: MODE_AWAY,
                },
            ),
        ),
    )

    hass.set_state(CoreState.starting)

    await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test_hygrostat",
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "away_humidity": 32,
            }
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get("humidifier.test_hygrostat")
    assert state.attributes[HumidifierEntityStateAttribute.HUMIDITY] == 40
    assert state.attributes[HumidifierEntityStateAttribute.MODE] == MODE_AWAY
    assert state.state == STATE_OFF


async def test_restore_state_target_humidity(hass: HomeAssistant) -> None:
    """Ensure restore target humidity if available."""
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    mock_restore_cache(
        hass,
        (
            State(
                "humidifier.test_hygrostat",
                STATE_OFF,
                {ATTR_ENTITY_ID: ENTITY, HumidifierEntityStateAttribute.HUMIDITY: "40"},
            ),
        ),
    )

    hass.set_state(CoreState.starting)

    await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test_hygrostat",
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "away_humidity": 32,
                "target_humidity": 50,
            }
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get("humidifier.test_hygrostat")
    assert state.attributes[HumidifierEntityStateAttribute.HUMIDITY] == 40
    assert state.state == STATE_OFF


async def test_restore_state_and_return_to_normal(hass: HomeAssistant) -> None:
    """Ensure retain of target humidity for normal mode."""
    _setup_sensor(hass, 55)
    await hass.async_block_till_done()
    mock_restore_cache(
        hass,
        (
            State(
                "humidifier.test_hygrostat",
                STATE_OFF,
                {
                    ATTR_ENTITY_ID: ENTITY,
                    HumidifierEntityStateAttribute.HUMIDITY: "40",
                    HumidifierEntityStateAttribute.MODE: MODE_AWAY,
                    GenericHygrostatEntityStateAttribute.SAVED_HUMIDITY: "50",
                },
            ),
        ),
    )

    hass.set_state(CoreState.starting)

    await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test_hygrostat",
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "away_humidity": 32,
            }
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get("humidifier.test_hygrostat")
    assert state.attributes[HumidifierEntityStateAttribute.HUMIDITY] == 40
    assert state.attributes[GenericHygrostatEntityStateAttribute.SAVED_HUMIDITY] == 50
    assert state.attributes[HumidifierEntityStateAttribute.MODE] == MODE_AWAY
    assert state.state == STATE_OFF

    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_MODE,
        {
            TargetKey.ENTITY_ID: "humidifier.test_hygrostat",
            HumidifierServiceArgument.MODE: MODE_NORMAL,
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get("humidifier.test_hygrostat")
    assert state.attributes[HumidifierEntityStateAttribute.HUMIDITY] == 50
    assert state.attributes[HumidifierEntityStateAttribute.MODE] == MODE_NORMAL
    assert state.state == STATE_OFF


async def test_no_restore_state(hass: HomeAssistant) -> None:
    """Ensure states are restored on startup if they exist.

    Allows for graceful reboot.
    """
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    mock_restore_cache(
        hass,
        (
            State(
                "humidifier.test_hygrostat",
                STATE_OFF,
                {
                    ATTR_ENTITY_ID: ENTITY,
                    HumidifierEntityStateAttribute.HUMIDITY: "40",
                    HumidifierEntityStateAttribute.MODE: MODE_AWAY,
                },
            ),
        ),
    )

    hass.set_state(CoreState.starting)

    await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test_hygrostat",
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "target_humidity": 42,
                "away_humidity": 35,
            }
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get("humidifier.test_hygrostat")
    assert state.attributes[HumidifierEntityStateAttribute.HUMIDITY] == 40
    assert state.state == STATE_OFF


async def test_restore_state_uncoherence_case(hass: HomeAssistant) -> None:
    """Test restore from a strange state.

    - Turn the generic hygrostat off
    - Restart HA and restore state from DB
    """
    _mock_restore_cache(hass, humidity=40)

    calls = await _setup_switch(hass, False)
    _setup_sensor(hass, 35)
    await _setup_humidifier(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY)
    assert state.attributes[HumidifierEntityStateAttribute.HUMIDITY] == 40
    assert state.state == STATE_OFF
    assert len(calls) == 0

    calls = await _setup_switch(hass, False)
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY)
    assert state.state == STATE_OFF


async def _setup_humidifier(hass: HomeAssistant) -> None:
    assert await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test",
                "dry_tolerance": 2,
                "wet_tolerance": 4,
                "away_humidity": 32,
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "device_class": "dehumidifier",
            }
        },
    )
    await hass.async_block_till_done()


def _mock_restore_cache(
    hass: HomeAssistant, humidity: int = 40, state: str = STATE_OFF
) -> None:
    mock_restore_cache(
        hass,
        (
            State(
                ENTITY,
                state,
                {
                    ATTR_ENTITY_ID: ENTITY,
                    HumidifierEntityStateAttribute.HUMIDITY: str(humidity),
                    HumidifierEntityStateAttribute.MODE: MODE_AWAY,
                },
            ),
        ),
    )


async def test_away_fixed_humidity_mode(hass: HomeAssistant) -> None:
    """Ensure retain of target humidity for normal mode."""
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()
    await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test_hygrostat",
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "away_humidity": 32,
                "target_humidity": 40,
                "away_fixed": True,
            }
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get("humidifier.test_hygrostat")
    assert state.attributes[HumidifierEntityStateAttribute.HUMIDITY] == 40
    assert state.attributes[HumidifierEntityStateAttribute.MODE] == MODE_NORMAL
    assert state.state == STATE_OFF

    # Switch to Away mode
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_MODE,
        {
            TargetKey.ENTITY_ID: "humidifier.test_hygrostat",
            HumidifierServiceArgument.MODE: MODE_AWAY,
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    # Target humidity changed to away_humidity
    state = hass.states.get("humidifier.test_hygrostat")
    assert state.attributes[HumidifierEntityStateAttribute.MODE] == MODE_AWAY
    assert state.attributes[HumidifierEntityStateAttribute.HUMIDITY] == 32
    assert state.attributes[GenericHygrostatEntityStateAttribute.SAVED_HUMIDITY] == 40
    assert state.state == STATE_OFF

    # Change target humidity
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_HUMIDITY,
        {
            TargetKey.ENTITY_ID: "humidifier.test_hygrostat",
            HumidifierServiceArgument.HUMIDITY: 42,
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    # Current target humidity not changed
    state = hass.states.get("humidifier.test_hygrostat")
    assert state.attributes[HumidifierEntityStateAttribute.HUMIDITY] == 32
    assert state.attributes[GenericHygrostatEntityStateAttribute.SAVED_HUMIDITY] == 42
    assert state.attributes[HumidifierEntityStateAttribute.MODE] == MODE_AWAY
    assert state.state == STATE_OFF

    # Return to Normal mode
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_MODE,
        {
            TargetKey.ENTITY_ID: "humidifier.test_hygrostat",
            HumidifierServiceArgument.MODE: MODE_NORMAL,
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    # Target humidity changed to away_humidity
    state = hass.states.get("humidifier.test_hygrostat")
    assert state.attributes[HumidifierEntityStateAttribute.HUMIDITY] == 42
    assert state.attributes[GenericHygrostatEntityStateAttribute.SAVED_HUMIDITY] == 32
    assert state.attributes[HumidifierEntityStateAttribute.MODE] == MODE_NORMAL
    assert state.state == STATE_OFF


@pytest.mark.usefixtures("setup_comp_1")
async def test_sensor_stale_duration(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test turn off on sensor stale."""

    humidifier_switch = "input_boolean.test"
    assert await async_setup_component(
        hass, input_boolean.DOMAIN, {"input_boolean": {"test": None}}
    )
    await hass.async_block_till_done()

    assert await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test",
                "humidifier": humidifier_switch,
                "target_sensor": ENT_SENSOR,
                "initial_state": True,
                "sensor_stale_duration": {"minutes": 10},
            }
        },
    )
    await hass.async_block_till_done()

    _setup_sensor(hass, 23)
    await hass.async_block_till_done()

    assert hass.states.get(humidifier_switch).state == STATE_OFF

    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_HUMIDITY,
        {TargetKey.ENTITY_ID: ENTITY, HumidifierServiceArgument.HUMIDITY: 32},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert hass.states.get(humidifier_switch).state == STATE_ON

    # Wait 11 minutes
    freezer.tick(dt.timedelta(minutes=11))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # 11 minutes later, no news from the sensor : emergency cut off
    assert hass.states.get(humidifier_switch).state == STATE_OFF
    assert "emergency" in caplog.text

    # Updated value from sensor received (same value)
    _setup_sensor(hass, 23)
    await hass.async_block_till_done()

    # A new value has arrived, the humidifier should go ON
    assert hass.states.get(humidifier_switch).state == STATE_ON

    # Wait 11 minutes
    freezer.tick(dt.timedelta(minutes=11))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # 11 minutes later, no news from the sensor : emergency cut off
    assert hass.states.get(humidifier_switch).state == STATE_OFF
    assert "emergency" in caplog.text

    # Updated value from sensor received (new value)
    _setup_sensor(hass, 24)
    await hass.async_block_till_done()

    # A new value has arrived, the humidifier should go ON
    assert hass.states.get(humidifier_switch).state == STATE_ON

    # Manual turn off
    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(humidifier_switch).state == STATE_OFF

    # Wait another 11 minutes
    async_fire_time_changed(hass, dt_util.utcnow() + dt.timedelta(minutes=22))
    await hass.async_block_till_done()

    # Still off
    assert hass.states.get(humidifier_switch).state == STATE_OFF

    # Updated value from sensor received
    _setup_sensor(hass, 22)
    await hass.async_block_till_done()

    # Not turning on by itself
    assert hass.states.get(humidifier_switch).state == STATE_OFF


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
            "device_class": "humidifier",
            "dry_tolerance": 2.0,
            "humidifier": source_entity.entity_id,
            "name": "Test",
            "target_sensor": ENT_SENSOR,
            "wet_tolerance": 4.0,
        },
        title="Test",
    )
    helper_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(helper_config_entry.entry_id)
    await hass.async_block_till_done()

    helper_entity = entity_registry.async_get("humidifier.mock_title_test")
    assert helper_entity is not None
    assert helper_entity.device_id == source_entity.device_id


async def test_device_id_yaml(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test no device is set for a YAML-configured hygrostat."""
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

    assert await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test",
                "humidifier": source_entity.entity_id,
                "target_sensor": ENT_SENSOR,
                "unique_id": "generic_hygrostat_yaml",
            }
        },
    )
    await hass.async_block_till_done()

    helper_entity = entity_registry.async_get("humidifier.test")
    assert helper_entity is not None
    assert helper_entity.device_id is None
    assert "attempts to attach a device to an entity" not in caplog.text


async def test_restore_state_after_unavailable(hass: HomeAssistant) -> None:
    """Ensure state and target humidity restore even if last state was unavailable."""
    mock_restore_cache_with_extra_data(
        hass,
        (
            (
                State("humidifier.test_hygrostat", STATE_UNAVAILABLE),
                GenericHygrostatExtraStoredData(
                    target_humidity=62.0,
                    saved_target_humidity=50.0,
                    is_away=False,
                    is_on=True,
                ).as_dict(),
            ),
        ),
    )

    hass.set_state(CoreState.starting)

    await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test_hygrostat",
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "device_class": "dehumidifier",
                "away_humidity": 32,
            }
        },
    )
    await hass.async_block_till_done()

    _setup_sensor(hass, 45)
    await hass.async_block_till_done()

    state = hass.states.get("humidifier.test_hygrostat")
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes[HumidifierEntityStateAttribute.HUMIDITY] == 62.0
    assert state.attributes[GenericHygrostatEntityStateAttribute.SAVED_HUMIDITY] == 50.0
    assert state.attributes[HumidifierEntityStateAttribute.MODE] == MODE_NORMAL


async def test_restore_state_after_unavailable_away_mode(hass: HomeAssistant) -> None:
    """Ensure away mode and saved target restore from extra data after unavailable."""
    mock_restore_cache_with_extra_data(
        hass,
        (
            (
                State("humidifier.test_hygrostat", STATE_UNAVAILABLE),
                GenericHygrostatExtraStoredData(
                    target_humidity=32.0,
                    saved_target_humidity=62.0,
                    is_away=True,
                    is_on=True,
                ).as_dict(),
            ),
        ),
    )

    hass.set_state(CoreState.starting)

    await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test_hygrostat",
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "device_class": "dehumidifier",
                "away_humidity": 32,
            }
        },
    )
    await hass.async_block_till_done()

    await _setup_switch(hass, False)
    _setup_sensor(hass, 45)
    await hass.async_block_till_done()

    state = hass.states.get("humidifier.test_hygrostat")
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes[HumidifierEntityStateAttribute.MODE] == MODE_AWAY
    assert state.attributes[HumidifierEntityStateAttribute.HUMIDITY] == 32.0
    assert state.attributes[GenericHygrostatEntityStateAttribute.SAVED_HUMIDITY] == 62.0

    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_MODE,
        {
            TargetKey.ENTITY_ID: "humidifier.test_hygrostat",
            HumidifierServiceArgument.MODE: MODE_NORMAL,
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get("humidifier.test_hygrostat")
    assert state is not None
    assert state.attributes[HumidifierEntityStateAttribute.MODE] == MODE_NORMAL
    assert state.attributes[HumidifierEntityStateAttribute.HUMIDITY] == 62.0


async def test_persist_extra_restore_data_when_unavailable(
    hass: HomeAssistant,
) -> None:
    """Ensure extra restore data is persisted even when entity becomes unavailable."""
    _setup_sensor(hass, 45)
    await _setup_switch(hass, False)

    await async_setup_component(
        hass,
        HUMIDIFIER_DOMAIN,
        {
            "humidifier": {
                "platform": "generic_hygrostat",
                "name": "test_hygrostat",
                "humidifier": ENT_SWITCH,
                "target_sensor": ENT_SENSOR,
                "device_class": "dehumidifier",
                "away_humidity": 32,
                "initial_state": True,
            }
        },
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        HUMIDIFIER_DOMAIN,
        HumidifierService.SET_HUMIDITY,
        {
            TargetKey.ENTITY_ID: "humidifier.test_hygrostat",
            HumidifierServiceArgument.HUMIDITY: 62,
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    _setup_sensor(hass, STATE_UNAVAILABLE)
    await hass.async_block_till_done()

    state = hass.states.get("humidifier.test_hygrostat")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    await RestoreStateData.async_save_persistent_states(hass)
    restore_data = RestoreStateData(hass)
    await restore_data.async_load()

    stored = restore_data.async_get_stored_state("humidifier.test_hygrostat")
    assert stored is not None
    assert stored.state.state == STATE_UNAVAILABLE
    assert stored.extra_data is not None
    assert stored.extra_data.as_dict() == {
        "target_humidity": 62,
        "saved_target_humidity": 32,
        "is_away": False,
        "is_on": True,
    }
