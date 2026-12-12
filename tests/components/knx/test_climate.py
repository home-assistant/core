"""Test KNX climate."""

import pytest
from pytest_homeassistant.common import (
    async_capture_events,
    async_mock_restore_state_shutdown_restart,
    mock_restore_cache,
    mock_restore_cache_with_extra_data,
)

from homeassistant.components.climate import HVACMode
from homeassistant.components.knx.const import CONF_SYNC_STATE, ClimateConf
from homeassistant.components.knx.schema import ClimateSchema
from homeassistant.const import (
    CONF_NAME,
    STATE_IDLE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.restore_state import STORAGE_KEY as RESTORE_STATE_KEY
from homeassistant.setup import async_setup_component

from . import KnxEntityGenerator
from .conftest import KNXTestKit

RAW_FLOAT_MINUS_1_0 = (0x87, 0x9C)
RAW_FLOAT_20_0 = (0x07, 0xD0)
RAW_FLOAT_21_0 = (0x0C, 0x1A)
RAW_FLOAT_22_0 = (0x0C, 0x4C)

BINARY_COMFORT_NIGHT = {
    ClimateSchema.CONF_OPERATION_MODE_COMFORT_ADDRESS: "1/2/6",
    ClimateSchema.CONF_OPERATION_MODE_NIGHT_ADDRESS: "1/2/7",
}


async def test_climate_basic_temperature_set(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Test KNX climate basic."""
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                CONF_SYNC_STATE: "init",
            }
        }
    )
    events = async_capture_events(hass, "state_changed")

    # read temperature
    await knx.assert_read("1/2/3")
    # read target temperature
    await knx.assert_read("1/2/5")
    # StateUpdater initialize state
    await knx.receive_response("1/2/3", RAW_FLOAT_21_0)
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    events.clear()

    # set new temperature
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": "climate.test", "temperature": 20},
        blocking=True,
    )
    await knx.assert_write("1/2/4", RAW_FLOAT_20_0)
    assert len(events) == 1


@pytest.mark.parametrize("heat_cool_ga", [None, "4/4/4"])
async def test_climate_on_off(
    hass: HomeAssistant, knx: KNXTestKit, heat_cool_ga: str | None
) -> None:
    """Test KNX climate on/off."""
    on_off_ga = "3/3/3"
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_ON_OFF_ADDRESS: on_off_ga,
                ClimateSchema.CONF_ON_OFF_STATE_ADDRESS: "1/2/9",
            }
            | (
                {
                    ClimateSchema.CONF_HEAT_COOL_ADDRESS: heat_cool_ga,
                    ClimateSchema.CONF_HEAT_COOL_STATE_ADDRESS: "1/2/11",
                }
                if heat_cool_ga
                else {}
            )
        }
    )
    # read temperature state
    await knx.assert_read("1/2/3")
    await knx.receive_response("1/2/3", RAW_FLOAT_20_0)
    # read target temperature state
    await knx.assert_read("1/2/5")
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    # read on/off state
    await knx.assert_read("1/2/9")
    await knx.receive_response("1/2/9", 1)
    # read heat/cool state
    if heat_cool_ga:
        await knx.assert_read("1/2/11")
        await knx.receive_response("1/2/11", 0)  # cool

    # turn off
    await hass.services.async_call(
        "climate",
        "turn_off",
        {"entity_id": "climate.test"},
        blocking=True,
    )
    await knx.assert_write(on_off_ga, 0)
    assert hass.states.get("climate.test").state == "off"

    # turn on
    await hass.services.async_call(
        "climate",
        "turn_on",
        {"entity_id": "climate.test"},
        blocking=True,
    )
    await knx.assert_write(on_off_ga, 1)
    if heat_cool_ga:
        # does not fall back to default hvac mode after turn_on
        assert hass.states.get("climate.test").state == "cool"
    else:
        assert hass.states.get("climate.test").state == "heat"

    # set hvac mode to off triggers turn_off if no controller_mode is available
    await hass.services.async_call(
        "climate",
        "set_hvac_mode",
        {"entity_id": "climate.test", "hvac_mode": HVACMode.OFF},
        blocking=True,
    )
    await knx.assert_write(on_off_ga, 0)
    assert hass.states.get("climate.test").state == "off"

    # set hvac mode to heat
    await hass.services.async_call(
        "climate",
        "set_hvac_mode",
        {"entity_id": "climate.test", "hvac_mode": HVACMode.HEAT},
        blocking=True,
    )
    if heat_cool_ga:
        await knx.assert_write(heat_cool_ga, 1)
        await knx.assert_write(on_off_ga, 1)
    else:
        await knx.assert_write(on_off_ga, 1)
    assert hass.states.get("climate.test").state == "heat"


@pytest.mark.parametrize("on_off_ga", [None, "4/4/4"])
async def test_climate_hvac_mode(
    hass: HomeAssistant, knx: KNXTestKit, on_off_ga: str | None
) -> None:
    """Test KNX climate hvac mode."""
    controller_mode_ga = "3/3/3"
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_CONTROLLER_MODE_ADDRESS: controller_mode_ga,
                ClimateSchema.CONF_CONTROLLER_MODE_STATE_ADDRESS: "1/2/7",
                ClimateConf.OPERATION_MODES: ["Auto"],
            }
            | (
                {
                    ClimateSchema.CONF_ON_OFF_ADDRESS: on_off_ga,
                }
                if on_off_ga
                else {}
            )
        }
    )
    # read states state updater
    # StateUpdater semaphore allows 2 concurrent requests
    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")
    # StateUpdater initialize state
    await knx.receive_response("1/2/3", RAW_FLOAT_20_0)
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.assert_read("1/2/7")
    await knx.receive_response("1/2/7", (0x01,))

    # turn hvac mode to off - set_hvac_mode() doesn't send to
    # on_off if dedicated hvac mode is available
    await hass.services.async_call(
        "climate",
        "set_hvac_mode",
        {"entity_id": "climate.test", "hvac_mode": HVACMode.OFF},
        blocking=True,
    )
    await knx.assert_write(controller_mode_ga, (0x06,))
    if on_off_ga:
        await knx.assert_write(on_off_ga, 0)
    assert hass.states.get("climate.test").state == "off"

    # set hvac to non default mode
    await hass.services.async_call(
        "climate",
        "set_hvac_mode",
        {"entity_id": "climate.test", "hvac_mode": HVACMode.COOL},
        blocking=True,
    )
    await knx.assert_write(controller_mode_ga, (0x03,))
    if on_off_ga:
        await knx.assert_write(on_off_ga, 1)
    assert hass.states.get("climate.test").state == "cool"

    # turn off
    await hass.services.async_call(
        "climate",
        "turn_off",
        {"entity_id": "climate.test"},
        blocking=True,
    )
    if on_off_ga:
        await knx.assert_write(on_off_ga, 0)
    else:
        await knx.assert_write(controller_mode_ga, (0x06,))
    assert hass.states.get("climate.test").state == "off"

    # turn on
    await hass.services.async_call(
        "climate",
        "turn_on",
        {"entity_id": "climate.test"},
        blocking=True,
    )
    if on_off_ga:
        await knx.assert_write(on_off_ga, 1)
    else:
        # restore last hvac mode
        await knx.assert_write(controller_mode_ga, (0x03,))
    assert hass.states.get("climate.test").state == "cool"


async def test_climate_heat_cool_read_only(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Test KNX climate hvac mode."""
    heat_cool_state_ga = "3/3/3"
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_HEAT_COOL_STATE_ADDRESS: heat_cool_state_ga,
            }
        }
    )
    # read states state updater
    # StateUpdater semaphore allows 2 concurrent requests
    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")
    # StateUpdater initialize state
    await knx.receive_response("1/2/3", RAW_FLOAT_20_0)
    await knx.receive_response("1/2/5", RAW_FLOAT_20_0)
    await knx.assert_read(heat_cool_state_ga)
    await knx.receive_response(heat_cool_state_ga, True)  # heat

    state = hass.states.get("climate.test")
    assert state.state == "heat"
    assert state.attributes["hvac_modes"] == ["heat"]
    assert state.attributes["hvac_action"] == "heating"

    await knx.receive_write(heat_cool_state_ga, False)  # cool
    state = hass.states.get("climate.test")
    assert state.state == "cool"
    assert state.attributes["hvac_modes"] == ["cool"]
    assert state.attributes["hvac_action"] == "cooling"


async def test_climate_heat_cool_read_only_on_off(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Test KNX climate hvac mode."""
    on_off_ga = "2/2/2"
    heat_cool_state_ga = "3/3/3"
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_ON_OFF_ADDRESS: on_off_ga,
                ClimateSchema.CONF_HEAT_COOL_STATE_ADDRESS: heat_cool_state_ga,
            }
        }
    )
    # read states state updater
    # StateUpdater semaphore allows 2 concurrent requests
    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")
    # StateUpdater initialize state
    await knx.receive_response("1/2/3", RAW_FLOAT_20_0)
    await knx.receive_response("1/2/5", RAW_FLOAT_20_0)
    await knx.assert_read(heat_cool_state_ga)
    await knx.receive_response(heat_cool_state_ga, True)  # heat

    state = hass.states.get("climate.test")
    assert state.state == "off"
    assert set(state.attributes["hvac_modes"]) == {"off", "heat"}
    assert state.attributes["hvac_action"] == "off"

    await knx.receive_write(heat_cool_state_ga, False)  # cool
    state = hass.states.get("climate.test")
    assert state.state == "off"
    assert set(state.attributes["hvac_modes"]) == {"off", "cool"}
    assert state.attributes["hvac_action"] == "off"

    await knx.receive_write(on_off_ga, True)
    state = hass.states.get("climate.test")
    assert state.state == "cool"
    assert set(state.attributes["hvac_modes"]) == {"off", "cool"}
    assert state.attributes["hvac_action"] == "cooling"


async def test_climate_preset_mode(
    hass: HomeAssistant, knx: KNXTestKit, entity_registry: er.EntityRegistry
) -> None:
    """Test KNX climate preset mode."""
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_OPERATION_MODE_ADDRESS: "1/2/6",
                ClimateSchema.CONF_OPERATION_MODE_STATE_ADDRESS: "1/2/7",
            }
        }
    )

    # StateUpdater initialize state
    # StateUpdater semaphore allows 2 concurrent requests
    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")
    await knx.receive_response("1/2/3", RAW_FLOAT_21_0)
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.assert_read("1/2/7")
    await knx.receive_response("1/2/7", (0x01,))  # comfort

    knx.assert_state("climate.test", HVACMode.HEAT, preset_mode="comfort")
    # set preset mode
    await hass.services.async_call(
        "climate",
        "set_preset_mode",
        {"entity_id": "climate.test", "preset_mode": "building_protection"},
        blocking=True,
    )
    await knx.assert_write("1/2/6", (0x04,))
    knx.assert_state("climate.test", HVACMode.HEAT, preset_mode="building_protection")

    # set preset mode
    await hass.services.async_call(
        "climate",
        "set_preset_mode",
        {"entity_id": "climate.test", "preset_mode": "economy"},
        blocking=True,
    )
    await knx.assert_write("1/2/6", (0x03,))
    knx.assert_state("climate.test", HVACMode.HEAT, preset_mode="economy")

    assert len(knx.xknx.devices) == 2
    for device in knx.xknx.devices:
        assert len(device.device_updated_cbs) == 2
    # test removing also removes hooks
    entity_registry.async_remove("climate.test")
    # If we remove the entity the underlying devices should disappear too
    assert len(knx.xknx.devices) == 0


async def test_climate_turn_on_not_writable_controller_mode(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Test turn_on doesn't use a controller mode that is not writable."""
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_CONTROLLER_MODE_ADDRESS: "1/2/6",
                ClimateSchema.CONF_CONTROLLER_MODE_STATE_ADDRESS: "1/2/7",
                ClimateConf.CONTROLLER_MODES: ["Heat", "Off"],
            }
        }
    )
    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")
    await knx.receive_response("1/2/3", RAW_FLOAT_20_0)
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.assert_read("1/2/7")
    # bus reports a mode not in controller_modes
    await knx.receive_response("1/2/7", (0x03,))  # cool
    knx.assert_state("climate.test", HVACMode.COOL)

    await hass.services.async_call(
        "climate", "turn_off", {"entity_id": "climate.test"}, blocking=True
    )
    await knx.assert_write("1/2/6", (0x06,))
    knx.assert_state("climate.test", HVACMode.OFF)

    await hass.services.async_call(
        "climate", "turn_on", {"entity_id": "climate.test"}, blocking=True
    )
    await knx.assert_write("1/2/6", (0x01,))
    knx.assert_state("climate.test", HVACMode.HEAT)


async def test_climate_last_hvac_mode_read_only_controller_mode(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Test a reported mode is kept for hvac_modes without writable modes."""
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_CONTROLLER_MODE_STATE_ADDRESS: "1/2/7",
                ClimateSchema.CONF_ON_OFF_ADDRESS: "1/2/8",
            }
        }
    )
    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")
    await knx.receive_response("1/2/3", RAW_FLOAT_20_0)
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.assert_read("1/2/7")
    await knx.receive_response("1/2/7", (0x03,))  # cool
    await knx.receive_write("1/2/3", RAW_FLOAT_21_0)
    knx.assert_state("climate.test", HVACMode.OFF, hvac_modes=["cool", "off"])

    await hass.services.async_call(
        "climate", "turn_on", {"entity_id": "climate.test"}, blocking=True
    )
    await knx.assert_write("1/2/8", 1)
    knx.assert_state("climate.test", HVACMode.COOL, hvac_modes=["cool", "off"])


@pytest.mark.parametrize("restored_mode", [HVACMode.HEAT, HVACMode.OFF])
@pytest.mark.parametrize("on_off_invert", [False, True])
async def test_climate_restore_on_off(
    hass: HomeAssistant, knx: KNXTestKit, restored_mode: HVACMode, on_off_invert: bool
) -> None:
    """Test KNX climate restores on/off state until bus read completes."""
    mock_restore_cache(hass, (State("climate.test", restored_mode),))
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_ON_OFF_ADDRESS: "1/2/8",
                ClimateSchema.CONF_ON_OFF_STATE_ADDRESS: "1/2/9",
                ClimateConf.ON_OFF_INVERT: on_off_invert,
            }
        }
    )
    # restored state is used before any response is received - no telegram sent
    knx.assert_state("climate.test", restored_mode)

    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")
    await knx.receive_response("1/2/3", RAW_FLOAT_20_0)
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.assert_read("1/2/9")
    knx.assert_state("climate.test", restored_mode)

    # bus confirms restored value
    await knx.receive_response(
        "1/2/9", int((restored_mode != HVACMode.OFF) != on_off_invert)
    )
    knx.assert_state("climate.test", restored_mode)


@pytest.mark.parametrize(
    ("extra_data", "turn_on_payload", "turn_on_mode"),
    [
        ({"last_hvac_mode": "cool"}, (0x03,), HVACMode.COOL),
        # not writable by the current configuration
        ({"last_hvac_mode": "dry"}, (0x01,), HVACMode.HEAT),
        ({"last_hvac_mode": "invalid"}, (0x01,), HVACMode.HEAT),
        ({}, (0x01,), HVACMode.HEAT),  # extra data without last_hvac_mode
    ],
)
async def test_climate_restore_controller_mode_off(
    hass: HomeAssistant,
    knx: KNXTestKit,
    extra_data: dict[str, str],
    turn_on_payload: tuple[int],
    turn_on_mode: HVACMode,
) -> None:
    """Test KNX climate restores controller mode off without on/off address."""
    mock_restore_cache_with_extra_data(
        hass, ((State("climate.test", HVACMode.OFF), extra_data),)
    )
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_CONTROLLER_MODE_ADDRESS: "1/2/6",
                ClimateSchema.CONF_CONTROLLER_MODE_STATE_ADDRESS: "1/2/7",
                ClimateConf.CONTROLLER_MODES: ["Heat", "Cool", "Off"],
            }
        }
    )
    knx.assert_state("climate.test", HVACMode.OFF)

    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")
    await knx.receive_response("1/2/3", RAW_FLOAT_20_0)
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.assert_read("1/2/7")
    knx.assert_state("climate.test", HVACMode.OFF)
    await knx.receive_response("1/2/7", (0x06,))  # off
    knx.assert_state("climate.test", HVACMode.OFF)

    # turn on uses the restored last hvac mode, or the default
    await hass.services.async_call(
        "climate",
        "turn_on",
        {"entity_id": "climate.test"},
        blocking=True,
    )
    await knx.assert_write("1/2/6", turn_on_payload)
    knx.assert_state("climate.test", turn_on_mode)


@pytest.mark.parametrize("on_off_ga", [None, "4/4/4"])
async def test_climate_restore_controller_mode_cool(
    hass: HomeAssistant, knx: KNXTestKit, on_off_ga: str | None
) -> None:
    """Test KNX climate restores a non-default controller mode."""
    mock_restore_cache(hass, (State("climate.test", HVACMode.COOL),))
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_CONTROLLER_MODE_ADDRESS: "1/2/6",
                ClimateSchema.CONF_CONTROLLER_MODE_STATE_ADDRESS: "1/2/7",
            }
            | ({ClimateSchema.CONF_ON_OFF_ADDRESS: on_off_ga} if on_off_ga else {})
        }
    )
    knx.assert_state("climate.test", HVACMode.COOL, hvac_action="cooling")

    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")
    await knx.receive_response("1/2/3", RAW_FLOAT_20_0)
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.assert_read("1/2/7")
    knx.assert_state("climate.test", HVACMode.COOL)
    # bus reports a different value than restored
    await knx.receive_response("1/2/7", (0x01,))  # heat
    knx.assert_state("climate.test", HVACMode.HEAT)


async def test_climate_restore_last_hvac_mode(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Test restored controller mode is used when turning on again."""
    mock_restore_cache(hass, (State("climate.test", HVACMode.COOL),))
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_CONTROLLER_MODE_ADDRESS: "1/2/6",
            }
        }
    )
    knx.assert_state("climate.test", HVACMode.COOL)
    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")

    # turn off and on before any update was received from the bus
    await hass.services.async_call(
        "climate", "turn_off", {"entity_id": "climate.test"}, blocking=True
    )
    await knx.assert_write("1/2/6", (0x06,))
    knx.assert_state("climate.test", HVACMode.OFF)

    await hass.services.async_call(
        "climate", "turn_on", {"entity_id": "climate.test"}, blocking=True
    )
    await knx.assert_write("1/2/6", (0x03,))
    knx.assert_state("climate.test", HVACMode.COOL)

    await knx.receive_response("1/2/3", RAW_FLOAT_20_0)
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)


@pytest.mark.parametrize(
    ("extra_data", "controller_modes", "turn_on_mode"),
    [
        ({"last_hvac_mode": "cool"}, None, HVACMode.COOL),
        # turn_on doesn't write the controller mode with an on/off address
        ({"last_hvac_mode": "cool"}, ["Heat", "Off"], HVACMode.COOL),
        ({"last_hvac_mode": "off"}, None, HVACMode.HEAT),
        ({}, None, HVACMode.HEAT),  # extra data without last_hvac_mode
    ],
)
async def test_climate_restore_off_with_on_off_and_controller_mode(
    hass: HomeAssistant,
    knx: KNXTestKit,
    extra_data: dict[str, str],
    controller_modes: list[str] | None,
    turn_on_mode: HVACMode,
) -> None:
    """Test restoring off with on/off address keeps the last controller mode."""
    mock_restore_cache_with_extra_data(
        hass, ((State("climate.test", HVACMode.OFF), extra_data),)
    )
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_CONTROLLER_MODE_ADDRESS: "1/2/6",
                ClimateSchema.CONF_ON_OFF_ADDRESS: "1/2/8",
            }
            | (
                {ClimateConf.CONTROLLER_MODES: controller_modes}
                if controller_modes
                else {}
            )
        }
    )
    knx.assert_state("climate.test", HVACMode.OFF)

    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")
    await knx.receive_response("1/2/3", RAW_FLOAT_20_0)
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)

    await hass.services.async_call(
        "climate", "turn_on", {"entity_id": "climate.test"}, blocking=True
    )
    await knx.assert_write("1/2/8", 1)
    # controller mode was restored from the last hvac mode, not set to off
    knx.assert_state("climate.test", turn_on_mode)

    await async_mock_restore_state_shutdown_restart(hass)
    stored = {
        data["state"]["entity_id"]: data
        for data in knx.hass_storage[RESTORE_STATE_KEY]["data"]
    }
    assert stored["climate.test"]["extra_data"] == {"last_hvac_mode": turn_on_mode}


@pytest.mark.parametrize(
    ("restored_state", "restored_mode"),
    [
        # auto is shown, but doesn't replace the stored writable mode
        (HVACMode.AUTO, HVACMode.AUTO),
        (STATE_UNKNOWN, HVACMode.COOL),
        (STATE_UNAVAILABLE, HVACMode.COOL),
    ],
)
async def test_climate_restore_keeps_last_hvac_mode(
    hass: HomeAssistant,
    knx: KNXTestKit,
    restored_state: str,
    restored_mode: HVACMode,
) -> None:
    """Test the stored last hvac mode is kept if the state can't replace it."""
    mock_restore_cache_with_extra_data(
        hass,
        ((State("climate.test", restored_state), {"last_hvac_mode": "cool"}),),
    )
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_CONTROLLER_MODE_ADDRESS: "1/2/6",
                ClimateSchema.CONF_CONTROLLER_MODE_STATE_ADDRESS: "1/2/7",
                ClimateConf.CONTROLLER_MODES: ["Heat", "Cool", "Off"],
            }
        }
    )
    knx.assert_state("climate.test", restored_mode)
    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")
    await knx.receive_response("1/2/3", RAW_FLOAT_20_0)
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.assert_read("1/2/7")
    knx.assert_state("climate.test", restored_mode)

    await hass.services.async_call(
        "climate", "turn_off", {"entity_id": "climate.test"}, blocking=True
    )
    await knx.assert_write("1/2/6", (0x06,))
    await hass.services.async_call(
        "climate", "turn_on", {"entity_id": "climate.test"}, blocking=True
    )
    await knx.assert_write("1/2/6", (0x03,))
    knx.assert_state("climate.test", HVACMode.COOL)

    # a mode received from the bus replaces the restored one
    await knx.receive_response("1/2/7", (0x01,))  # heat
    knx.assert_state("climate.test", HVACMode.HEAT)


async def test_climate_restore_unknown_mode_keeps_extra_data(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Test a mode not supported by the configuration keeps the stored mode."""
    mock_restore_cache_with_extra_data(
        hass,
        ((State("climate.test", HVACMode.AUTO), {"last_hvac_mode": "cool"}),),
    )
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_HEAT_COOL_ADDRESS: "1/2/10",
                ClimateSchema.CONF_ON_OFF_ADDRESS: "1/2/8",
            }
        }
    )
    # auto can't be reported by a heat/cool address
    knx.assert_state("climate.test", HVACMode.COOL)
    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")
    await knx.receive_response("1/2/3", RAW_FLOAT_20_0)
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    knx.assert_state("climate.test", HVACMode.COOL)

    await hass.services.async_call(
        "climate", "turn_off", {"entity_id": "climate.test"}, blocking=True
    )
    await knx.assert_write("1/2/8", 0)
    await hass.services.async_call(
        "climate", "turn_on", {"entity_id": "climate.test"}, blocking=True
    )
    await knx.assert_write("1/2/8", 1)
    knx.assert_state("climate.test", HVACMode.COOL)


async def test_climate_restore_read_only_heat_cool(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Test KNX climate restores read-only heat/cool mode."""
    mock_restore_cache(hass, (State("climate.test", HVACMode.COOL),))
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_HEAT_COOL_STATE_ADDRESS: "1/2/11",
            }
        }
    )
    knx.assert_state("climate.test", HVACMode.COOL, hvac_modes=["cool"])

    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")
    await knx.receive_response("1/2/3", RAW_FLOAT_20_0)
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.assert_read("1/2/11")
    knx.assert_state("climate.test", HVACMode.COOL, hvac_modes=["cool"])
    await knx.receive_response("1/2/11", True)  # heat
    knx.assert_state("climate.test", HVACMode.HEAT, hvac_modes=["heat"])


async def test_climate_restore_unsupported_modes(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Test restoring modes not writable by the current configuration.

    Controller and preset mode are shown like values received from the bus. The
    controller mode is not used for turn_on.
    """
    mock_restore_cache(
        hass,
        (State("climate.test", HVACMode.COOL, {"preset_mode": "economy"}),),
    )
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_CONTROLLER_MODE_ADDRESS: "1/2/6",
                ClimateSchema.CONF_OPERATION_MODE_ADDRESS: "1/2/7",
                ClimateConf.CONTROLLER_MODES: ["Heat", "Off"],
                ClimateConf.OPERATION_MODES: ["Comfort", "Standby"],
            }
        }
    )
    knx.assert_state("climate.test", HVACMode.COOL, preset_mode="economy")

    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")
    await knx.receive_response("1/2/3", RAW_FLOAT_20_0)
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)

    await hass.services.async_call(
        "climate", "turn_off", {"entity_id": "climate.test"}, blocking=True
    )
    await knx.assert_write("1/2/6", (0x06,))
    # last hvac mode was not set to not writable cool
    await hass.services.async_call(
        "climate", "turn_on", {"entity_id": "climate.test"}, blocking=True
    )
    await knx.assert_write("1/2/6", (0x01,))
    knx.assert_state("climate.test", HVACMode.HEAT)


async def test_climate_restore_read_only_controller_mode(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Test restoring a mode only reported by a read-only state address."""
    mock_restore_cache_with_extra_data(
        hass,
        ((State("climate.test", HVACMode.AUTO), {"last_hvac_mode": "auto"}),),
    )
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_HEAT_COOL_ADDRESS: "1/2/10",
                ClimateSchema.CONF_CONTROLLER_MODE_STATE_ADDRESS: "1/2/7",
            }
        }
    )
    knx.assert_state("climate.test", HVACMode.AUTO)

    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")
    await knx.receive_response("1/2/3", RAW_FLOAT_20_0)
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.assert_read("1/2/7")
    knx.assert_state("climate.test", HVACMode.AUTO)
    await knx.receive_response("1/2/7", (0x01,))  # heat
    knx.assert_state("climate.test", HVACMode.HEAT)


@pytest.mark.parametrize(
    ("on_off_ga", "controller_modes", "turn_off_write", "last_hvac_mode"),
    [
        (None, None, ("1/2/6", (0x06,)), HVACMode.COOL),
        # turn_on writes the controller mode - only writable modes are kept
        (None, ["Heat", "Off"], ("1/2/6", (0x06,)), HVACMode.HEAT),
        # turn_on doesn't write the controller mode with an on/off address
        ("1/2/8", ["Heat", "Off"], ("1/2/8", 0), HVACMode.COOL),
    ],
)
async def test_climate_save_last_hvac_mode(
    hass: HomeAssistant,
    knx: KNXTestKit,
    on_off_ga: str | None,
    controller_modes: list[str] | None,
    turn_off_write: tuple[str, tuple[int] | int],
    last_hvac_mode: HVACMode,
) -> None:
    """Test the last non-off hvac mode is saved for restoring."""
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_CONTROLLER_MODE_ADDRESS: "1/2/6",
                ClimateSchema.CONF_CONTROLLER_MODE_STATE_ADDRESS: "1/2/7",
            }
            | ({ClimateSchema.CONF_ON_OFF_ADDRESS: on_off_ga} if on_off_ga else {})
            | (
                {ClimateConf.CONTROLLER_MODES: controller_modes}
                if controller_modes
                else {}
            )
        }
    )
    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")
    await knx.receive_response("1/2/3", RAW_FLOAT_20_0)
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.assert_read("1/2/7")
    await knx.receive_response("1/2/7", (0x03,))  # cool
    await hass.services.async_call(
        "climate", "turn_off", {"entity_id": "climate.test"}, blocking=True
    )
    await knx.assert_write(*turn_off_write)
    knx.assert_state("climate.test", HVACMode.OFF)

    await async_mock_restore_state_shutdown_restart(hass)
    stored = {
        data["state"]["entity_id"]: data
        for data in knx.hass_storage[RESTORE_STATE_KEY]["data"]
    }
    assert stored["climate.test"]["state"]["state"] == HVACMode.OFF
    assert stored["climate.test"]["extra_data"] == {"last_hvac_mode": last_hvac_mode}


async def test_climate_restore_preset_mode(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Test KNX climate restores preset mode until bus read completes."""
    mock_restore_cache(
        hass,
        (
            State(
                "climate.test",
                HVACMode.HEAT,
                {"preset_mode": "economy", "temperature": 23.0},
            ),
        ),
    )
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_OPERATION_MODE_ADDRESS: "1/2/6",
                ClimateSchema.CONF_OPERATION_MODE_STATE_ADDRESS: "1/2/7",
            }
        }
    )
    # target temperature is not restored
    knx.assert_state(
        "climate.test", HVACMode.HEAT, preset_mode="economy", temperature=None
    )

    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")
    await knx.receive_response("1/2/3", RAW_FLOAT_20_0)
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.assert_read("1/2/7")
    knx.assert_state("climate.test", HVACMode.HEAT, preset_mode="economy")
    await knx.receive_response("1/2/7", (0x03,))  # economy
    knx.assert_state("climate.test", HVACMode.HEAT, preset_mode="economy")


@pytest.mark.parametrize(
    ("mode_config", "restored_preset", "responses"),
    [
        # standby is reported as all zero, which can't update a restored preset
        (BINARY_COMFORT_NIGHT, "standby", [("1/2/6", False), ("1/2/7", False)]),
        # a standby address may only be a command input that doesn't answer
        (
            BINARY_COMFORT_NIGHT
            | {ClimateSchema.CONF_OPERATION_MODE_STANDBY_ADDRESS: "1/2/8"},
            "standby",
            [("1/2/6", False), ("1/2/7", False), ("1/2/8", True)],
        ),
        (
            {
                ClimateSchema.CONF_OPERATION_MODE_ADDRESS: "1/2/11",
                ClimateSchema.CONF_OPERATION_MODE_STANDBY_ADDRESS: "1/2/8",
            },
            "standby",
            [("1/2/8", False)],
        ),
        (
            BINARY_COMFORT_NIGHT
            | {ClimateSchema.CONF_CONTROLLER_STATUS_STATE_ADDRESS: "1/2/10"},
            "comfort",
            [
                ("1/2/10", (0x22,)),  # standby, heat
                ("1/2/6", False),
                ("1/2/7", False),
            ],
        ),
        (
            BINARY_COMFORT_NIGHT
            | {ClimateSchema.CONF_OPERATION_MODE_STATE_ADDRESS: "1/2/11"},
            "comfort",
            [
                ("1/2/11", (0x02,)),  # standby
                ("1/2/6", False),
                ("1/2/7", False),
            ],
        ),
        # a write-only operation mode address doesn't report standby
        (
            BINARY_COMFORT_NIGHT
            | {ClimateSchema.CONF_OPERATION_MODE_ADDRESS: "1/2/11"},
            "standby",
            [("1/2/6", False), ("1/2/7", False)],
        ),
    ],
)
async def test_climate_restore_preset_mode_binary(
    hass: HomeAssistant,
    knx: KNXTestKit,
    mode_config: dict[str, str],
    restored_preset: str,
    responses: list[tuple[str, bool | tuple[int]]],
) -> None:
    """Test restoring the preset mode with binary operation mode addresses."""
    mock_restore_cache(
        hass,
        (State("climate.test", HVACMode.HEAT, {"preset_mode": "comfort"}),),
    )
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
            }
            | mode_config
        }
    )
    knx.assert_state("climate.test", HVACMode.HEAT, preset_mode=restored_preset)

    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")
    await knx.receive_response("1/2/3", RAW_FLOAT_20_0)
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    for address, payload in responses:
        await knx.assert_read(address)
        await knx.receive_response(address, payload)
    knx.assert_state("climate.test", HVACMode.HEAT, preset_mode="standby")


@pytest.mark.parametrize(
    ("restored_state", "expected_mode"),
    [
        (None, HVACMode.OFF),
        (State("climate.test", STATE_UNKNOWN), HVACMode.OFF),
        (State("climate.test", STATE_UNAVAILABLE), HVACMode.OFF),
        (State("climate.test", "invalid"), HVACMode.OFF),
        (
            State("climate.test", HVACMode.HEAT, {"preset_mode": "invalid"}),
            HVACMode.HEAT,
        ),
    ],
)
async def test_climate_restore_invalid(
    hass: HomeAssistant,
    knx: KNXTestKit,
    restored_state: State | None,
    expected_mode: HVACMode,
) -> None:
    """Test KNX climate keeps defaults if there is no valid state to restore."""
    if restored_state is not None:
        mock_restore_cache(hass, (restored_state,))
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_ON_OFF_ADDRESS: "1/2/8",
                ClimateSchema.CONF_OPERATION_MODE_ADDRESS: "1/2/6",
            }
        }
    )
    # xknx defaults: on/off not initialized -> off; operation mode standby
    knx.assert_state("climate.test", expected_mode, preset_mode="standby")

    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")
    await knx.receive_response("1/2/3", RAW_FLOAT_20_0)
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)


async def test_climate_restore_bus_value_wins(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Test values received from the bus override the restored state."""
    mock_restore_cache(
        hass,
        (State("climate.test", HVACMode.COOL, {"preset_mode": "economy"}),),
    )
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_ON_OFF_ADDRESS: "1/2/8",
                ClimateSchema.CONF_ON_OFF_STATE_ADDRESS: "1/2/9",
                ClimateSchema.CONF_HEAT_COOL_ADDRESS: "1/2/10",
                ClimateSchema.CONF_HEAT_COOL_STATE_ADDRESS: "1/2/11",
                ClimateSchema.CONF_OPERATION_MODE_ADDRESS: "1/2/6",
                ClimateSchema.CONF_OPERATION_MODE_STATE_ADDRESS: "1/2/7",
            }
        }
    )
    knx.assert_state("climate.test", HVACMode.COOL, preset_mode="economy")

    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")
    await knx.receive_response("1/2/3", RAW_FLOAT_20_0)
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.assert_read("1/2/9")
    await knx.receive_response("1/2/9", 0)  # off
    knx.assert_state("climate.test", HVACMode.OFF, preset_mode="economy")
    await knx.assert_read("1/2/7")
    await knx.receive_response("1/2/7", (0x01,))  # comfort
    await knx.assert_read("1/2/11")
    await knx.receive_response("1/2/11", 1)  # heat
    knx.assert_state("climate.test", HVACMode.OFF, preset_mode="comfort")

    await knx.receive_write("1/2/9", 1)  # on
    knx.assert_state("climate.test", HVACMode.HEAT, preset_mode="comfort")


async def test_update_entity(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Test update climate entity for KNX."""
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_OPERATION_MODE_ADDRESS: "1/2/6",
                ClimateSchema.CONF_OPERATION_MODE_STATE_ADDRESS: "1/2/7",
            }
        }
    )
    assert await async_setup_component(hass, "homeassistant", {})

    # read states state updater
    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")
    # StateUpdater initialize state
    await knx.receive_response("1/2/3", RAW_FLOAT_21_0)
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.assert_read("1/2/7")
    await knx.receive_response("1/2/7", (0x01,))

    # verify update entity retriggers group value reads to the bus
    await hass.services.async_call(
        "homeassistant",
        "update_entity",
        target={"entity_id": "climate.test"},
        blocking=True,
    )

    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")
    await knx.assert_read("1/2/7")


async def test_command_value_idle_mode(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Test KNX climate command_value."""
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_COMMAND_VALUE_STATE_ADDRESS: "1/2/6",
            }
        }
    )
    # read states state updater
    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")
    # StateUpdater initialize state
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.receive_response("1/2/3", RAW_FLOAT_21_0)
    # StateUpdater semaphore allows 2 concurrent requests
    await knx.assert_read("1/2/6")
    await knx.receive_response("1/2/6", (0x32,))

    knx.assert_state("climate.test", HVACMode.HEAT, command_value=20)

    await knx.receive_write("1/2/6", (0x00,))

    knx.assert_state(
        "climate.test", HVACMode.HEAT, command_value=0, hvac_action=STATE_IDLE
    )


async def test_fan_speed_3_steps(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Test KNX climate fan speed 3 steps."""
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_FAN_SPEED_ADDRESS: "1/2/6",
                ClimateSchema.CONF_FAN_SPEED_STATE_ADDRESS: "1/2/7",
                ClimateConf.FAN_SPEED_MODE: "step",
                ClimateConf.FAN_MAX_STEP: 3,
            }
        }
    )

    # read states state updater
    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")

    # StateUpdater initialize state
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.receive_response("1/2/3", RAW_FLOAT_21_0)

    # Query status
    await knx.assert_read("1/2/7")
    await knx.receive_response("1/2/7", (0x01,))
    knx.assert_state(
        "climate.test",
        HVACMode.HEAT,
        fan_mode="low",
        fan_modes=["off", "low", "medium", "high"],
    )

    # set fan mode
    await hass.services.async_call(
        "climate",
        "set_fan_mode",
        {"entity_id": "climate.test", "fan_mode": "medium"},
        blocking=True,
    )
    await knx.assert_write("1/2/6", (0x02,))
    knx.assert_state("climate.test", HVACMode.HEAT, fan_mode="medium")

    # turn off
    await hass.services.async_call(
        "climate",
        "set_fan_mode",
        {"entity_id": "climate.test", "fan_mode": "off"},
        blocking=True,
    )
    await knx.assert_write("1/2/6", (0x0,))
    knx.assert_state("climate.test", HVACMode.HEAT, fan_mode="off")


@pytest.mark.parametrize("raw_value", [0x04, 0xFF])
async def test_fan_speed_step_out_of_range(
    hass: HomeAssistant, knx: KNXTestKit, raw_value: int
) -> None:
    """Test that fan step values beyond fan_max_step don't crash the entity."""
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_FAN_SPEED_ADDRESS: "1/2/6",
                ClimateSchema.CONF_FAN_SPEED_STATE_ADDRESS: "1/2/7",
                ClimateConf.FAN_SPEED_MODE: "step",
                ClimateConf.FAN_MAX_STEP: 3,
            }
        }
    )

    # read states state updater
    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")

    # StateUpdater initialize state
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.receive_response("1/2/3", RAW_FLOAT_21_0)

    # Query status
    await knx.assert_read("1/2/7")

    # a gateway may report a step value beyond the configured fan_max_step
    await knx.receive_write("1/2/7", (raw_value,))
    await hass.async_block_till_done()

    # the invalid telegram is published without breaking the state write
    knx.assert_state("climate.test", HVACMode.HEAT, fan_mode=None)


async def test_fan_speed_2_steps(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Test KNX climate fan speed 2 steps."""
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_FAN_SPEED_ADDRESS: "1/2/6",
                ClimateSchema.CONF_FAN_SPEED_STATE_ADDRESS: "1/2/7",
                ClimateConf.FAN_SPEED_MODE: "step",
                ClimateConf.FAN_MAX_STEP: 2,
            }
        }
    )

    # read states state updater
    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")

    # StateUpdater initialize state
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.receive_response("1/2/3", RAW_FLOAT_21_0)

    # Query status
    await knx.assert_read("1/2/7")
    await knx.receive_response("1/2/7", (0x01,))
    knx.assert_state(
        "climate.test", HVACMode.HEAT, fan_mode="low", fan_modes=["off", "low", "high"]
    )

    # set fan mode
    await hass.services.async_call(
        "climate",
        "set_fan_mode",
        {"entity_id": "climate.test", "fan_mode": "high"},
        blocking=True,
    )
    await knx.assert_write("1/2/6", (0x02,))
    knx.assert_state("climate.test", HVACMode.HEAT, fan_mode="high")

    # turn off
    await hass.services.async_call(
        "climate",
        "set_fan_mode",
        {"entity_id": "climate.test", "fan_mode": "off"},
        blocking=True,
    )
    await knx.assert_write("1/2/6", (0x0,))
    knx.assert_state("climate.test", HVACMode.HEAT, fan_mode="off")


async def test_fan_speed_1_step(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Test KNX climate fan speed 1 step."""
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_FAN_SPEED_ADDRESS: "1/2/6",
                ClimateSchema.CONF_FAN_SPEED_STATE_ADDRESS: "1/2/7",
                ClimateConf.FAN_SPEED_MODE: "step",
                ClimateConf.FAN_MAX_STEP: 1,
            }
        }
    )

    # read states state updater
    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")

    # StateUpdater initialize state
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.receive_response("1/2/3", RAW_FLOAT_21_0)

    # Query status
    await knx.assert_read("1/2/7")
    await knx.receive_response("1/2/7", (0x01,))
    knx.assert_state(
        "climate.test", HVACMode.HEAT, fan_mode="on", fan_modes=["off", "on"]
    )

    # turn off
    await hass.services.async_call(
        "climate",
        "set_fan_mode",
        {"entity_id": "climate.test", "fan_mode": "off"},
        blocking=True,
    )
    await knx.assert_write("1/2/6", (0x0,))
    knx.assert_state("climate.test", HVACMode.HEAT, fan_mode="off")


async def test_fan_speed_5_steps(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Test KNX climate fan speed 5 steps."""
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_FAN_SPEED_ADDRESS: "1/2/6",
                ClimateSchema.CONF_FAN_SPEED_STATE_ADDRESS: "1/2/7",
                ClimateConf.FAN_SPEED_MODE: "step",
                ClimateConf.FAN_MAX_STEP: 5,
            }
        }
    )

    # read states state updater
    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")

    # StateUpdater initialize state
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.receive_response("1/2/3", RAW_FLOAT_21_0)

    # Query status
    await knx.assert_read("1/2/7")
    await knx.receive_response("1/2/7", (0x01,))
    knx.assert_state(
        "climate.test",
        HVACMode.HEAT,
        fan_mode="1",
        fan_modes=["off", "1", "2", "3", "4", "5"],
    )

    # set fan mode
    await hass.services.async_call(
        "climate",
        "set_fan_mode",
        {"entity_id": "climate.test", "fan_mode": "4"},
        blocking=True,
    )
    await knx.assert_write("1/2/6", (0x04,))
    knx.assert_state("climate.test", HVACMode.HEAT, fan_mode="4")

    # turn off
    await hass.services.async_call(
        "climate",
        "set_fan_mode",
        {"entity_id": "climate.test", "fan_mode": "off"},
        blocking=True,
    )
    await knx.assert_write("1/2/6", (0x0,))
    knx.assert_state("climate.test", HVACMode.HEAT, fan_mode="off")


async def test_fan_speed_percentage(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Test KNX climate fan speed percentage."""
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_FAN_SPEED_ADDRESS: "1/2/6",
                ClimateSchema.CONF_FAN_SPEED_STATE_ADDRESS: "1/2/7",
                ClimateConf.FAN_SPEED_MODE: "percent",
            }
        }
    )

    # read states state updater
    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")

    # StateUpdater initialize state
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.receive_response("1/2/3", RAW_FLOAT_21_0)

    # Query status
    await knx.assert_read("1/2/7")
    await knx.receive_response("1/2/7", (84,))  # 84 / 255 = 33%
    knx.assert_state(
        "climate.test",
        HVACMode.HEAT,
        fan_mode="low",
        fan_modes=["off", "low", "medium", "high"],
    )

    # set fan mode
    await hass.services.async_call(
        "climate",
        "set_fan_mode",
        {"entity_id": "climate.test", "fan_mode": "medium"},
        blocking=True,
    )
    await knx.assert_write("1/2/6", (168,))  # 168 / 255 = 66%
    knx.assert_state("climate.test", HVACMode.HEAT, fan_mode="medium")

    # turn off
    await hass.services.async_call(
        "climate",
        "set_fan_mode",
        {"entity_id": "climate.test", "fan_mode": "off"},
        blocking=True,
    )
    await knx.assert_write("1/2/6", (0x0,))
    knx.assert_state("climate.test", HVACMode.HEAT, fan_mode="off")

    # check fan mode that is not in the fan modes list
    await knx.receive_write("1/2/6", (127,))  # 127 / 255 = 50%
    knx.assert_state("climate.test", HVACMode.HEAT, fan_mode="medium")

    # check FAN_OFF is not picked when fan_speed is closest to zero
    await knx.receive_write("1/2/6", (3,))
    knx.assert_state("climate.test", HVACMode.HEAT, fan_mode="low")


async def test_fan_speed_percentage_4_steps(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Test KNX climate fan speed percentage with 4 steps."""
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_FAN_SPEED_ADDRESS: "1/2/6",
                ClimateSchema.CONF_FAN_SPEED_STATE_ADDRESS: "1/2/7",
                ClimateConf.FAN_SPEED_MODE: "percent",
                ClimateConf.FAN_MAX_STEP: 4,
            }
        }
    )

    # read states state updater
    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")

    # StateUpdater initialize state
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.receive_response("1/2/3", RAW_FLOAT_21_0)

    # Query status
    await knx.assert_read("1/2/7")
    await knx.receive_response("1/2/7", (64,))  # 64 / 255 = 25%
    knx.assert_state(
        "climate.test",
        HVACMode.HEAT,
        fan_mode="25%",
        fan_modes=["off", "25%", "50%", "75%", "100%"],
    )

    # set fan mode
    await hass.services.async_call(
        "climate",
        "set_fan_mode",
        {"entity_id": "climate.test", "fan_mode": "50%"},
        blocking=True,
    )
    await knx.assert_write("1/2/6", (128,))  # 128 / 255 = 50%
    knx.assert_state("climate.test", HVACMode.HEAT, fan_mode="50%")

    # turn off
    await hass.services.async_call(
        "climate",
        "set_fan_mode",
        {"entity_id": "climate.test", "fan_mode": "off"},
        blocking=True,
    )
    await knx.assert_write("1/2/6", (0x0,))
    knx.assert_state("climate.test", HVACMode.HEAT, fan_mode="off")

    # check fan mode that is not in the fan modes list
    await knx.receive_write("1/2/6", (168,))  # 168 / 255 = 66%
    knx.assert_state("climate.test", HVACMode.HEAT, fan_mode="75%")


async def test_fan_speed_zero_mode_auto(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Test KNX climate fan speed 3 steps."""
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_FAN_SPEED_ADDRESS: "1/2/6",
                ClimateSchema.CONF_FAN_SPEED_STATE_ADDRESS: "1/2/7",
                ClimateConf.FAN_MAX_STEP: 3,
                ClimateConf.FAN_SPEED_MODE: "step",
                ClimateConf.FAN_ZERO_MODE: "auto",
            }
        }
    )

    # read states state updater
    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")

    # StateUpdater initialize state
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.receive_response("1/2/3", RAW_FLOAT_21_0)

    # Query status
    await knx.assert_read("1/2/7")
    await knx.receive_response("1/2/7", (0x01,))
    knx.assert_state(
        "climate.test",
        HVACMode.HEAT,
        fan_mode="low",
        fan_modes=["auto", "low", "medium", "high"],
    )

    # set auto
    await hass.services.async_call(
        "climate",
        "set_fan_mode",
        {"entity_id": "climate.test", "fan_mode": "auto"},
        blocking=True,
    )
    await knx.assert_write("1/2/6", (0x0,))
    knx.assert_state("climate.test", HVACMode.HEAT, fan_mode="auto")


async def test_climate_humidity(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Test KNX climate humidity."""
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_HUMIDITY_STATE_ADDRESS: "1/2/16",
            }
        }
    )

    # read states state updater
    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")

    # StateUpdater initialize state
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.receive_response("1/2/3", RAW_FLOAT_21_0)

    # Query status
    await knx.assert_read("1/2/16")
    await knx.receive_response("1/2/16", (0x14, 0x74))
    knx.assert_state(
        "climate.test",
        HVACMode.HEAT,
        current_humidity=45.6,
    )


async def test_swing(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Test KNX climate swing."""
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_SWING_ADDRESS: "1/2/6",
                ClimateSchema.CONF_SWING_STATE_ADDRESS: "1/2/7",
            }
        }
    )

    # read states state updater
    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")

    # StateUpdater initialize state
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.receive_response("1/2/3", RAW_FLOAT_21_0)

    # Query status
    await knx.assert_read("1/2/7")
    await knx.receive_response("1/2/7", True)
    knx.assert_state(
        "climate.test",
        HVACMode.HEAT,
        swing_mode="on",
        swing_modes=["on", "off"],
    )

    # turn off
    await hass.services.async_call(
        "climate",
        "set_swing_mode",
        {"entity_id": "climate.test", "swing_mode": "off"},
        blocking=True,
    )
    await knx.assert_write("1/2/6", False)
    knx.assert_state("climate.test", HVACMode.HEAT, swing_mode="off")


async def test_horizontal_swing(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Test KNX climate horizontal swing."""
    await knx.setup_integration(
        {
            ClimateSchema.PLATFORM: {
                CONF_NAME: "test",
                ClimateSchema.CONF_TEMPERATURE_ADDRESS: "1/2/3",
                ClimateSchema.CONF_TARGET_TEMPERATURE_ADDRESS: "1/2/4",
                ClimateSchema.CONF_TARGET_TEMPERATURE_STATE_ADDRESS: "1/2/5",
                ClimateSchema.CONF_SWING_HORIZONTAL_ADDRESS: "1/2/6",
                ClimateSchema.CONF_SWING_HORIZONTAL_STATE_ADDRESS: "1/2/7",
            }
        }
    )

    # read states state updater
    await knx.assert_read("1/2/3")
    await knx.assert_read("1/2/5")

    # StateUpdater initialize state
    await knx.receive_response("1/2/5", RAW_FLOAT_22_0)
    await knx.receive_response("1/2/3", RAW_FLOAT_21_0)

    # Query status
    await knx.assert_read("1/2/7")
    await knx.receive_response("1/2/7", True)
    knx.assert_state(
        "climate.test",
        HVACMode.HEAT,
        swing_horizontal_mode="on",
        swing_horizontal_modes=["on", "off"],
    )

    # turn off
    await hass.services.async_call(
        "climate",
        "set_swing_horizontal_mode",
        {"entity_id": "climate.test", "swing_horizontal_mode": "off"},
        blocking=True,
    )
    await knx.assert_write("1/2/6", False)
    knx.assert_state("climate.test", HVACMode.HEAT, swing_horizontal_mode="off")


async def test_climate_ui_create(
    hass: HomeAssistant,
    knx: KNXTestKit,
    create_ui_entity: KnxEntityGenerator,
) -> None:
    """Test creating a climate entity."""
    await knx.setup_integration()
    await create_ui_entity(
        platform=Platform.CLIMATE,
        entity_data={"name": "test"},
        knx_data={
            "ga_temperature_current": {"state": "0/0/1"},
            "target_temperature": {
                "ga_temperature_target": {"write": "1/1/1", "state": "1/1/2"},
            },
            "sync_state": True,
        },
    )
    # created entity sends read-request to KNX bus
    await knx.assert_read("0/0/1", response=RAW_FLOAT_20_0)
    await knx.assert_read("1/1/2", response=RAW_FLOAT_20_0)
    knx.assert_state("climate.test", HVACMode.HEAT)


async def test_climate_ui_load(knx: KNXTestKit) -> None:
    """Test loading climate entities from storage."""
    await knx.setup_integration(config_store_fixture="config_store_climate.json")
    # direct_indi-op_heat-cool
    await knx.assert_read(
        "0/0/1", response=RAW_FLOAT_20_0, ignore_order=True
    )  # current
    await knx.assert_read("0/1/2", response=RAW_FLOAT_20_0, ignore_order=True)  # target
    await knx.assert_read(
        "0/4/2", response=False, ignore_order=True
    )  # on_off - inverted
    await knx.assert_read("0/3/2", response=True, ignore_order=True)  # heat-cool
    await knx.assert_read("0/2/1", response=True, ignore_order=True)  # comfort
    await knx.assert_read("0/2/2", response=False, ignore_order=True)  # eco
    await knx.assert_read("0/2/3", response=False, ignore_order=True)  # standby
    await knx.assert_read("0/2/4", response=False, ignore_order=True)  # protection

    # sps_op-mode_contr-mode
    await knx.assert_read(
        "1/0/1", response=RAW_FLOAT_20_0, ignore_order=True
    )  # current
    await knx.assert_read("1/1/0", response=RAW_FLOAT_21_0, ignore_order=True)  # target
    await knx.assert_read(
        "1/1/2", response=RAW_FLOAT_MINUS_1_0, ignore_order=True
    )  # shift
    await knx.assert_read("1/1/3", response=True, ignore_order=True)  # active
    await knx.assert_read("1/1/4", response=(0x22,), ignore_order=True)  # valve
    await knx.assert_read("1/4/2", response=(0x22,), ignore_order=True)  # fan speed
    await knx.assert_read("1/4/4", response=False, ignore_order=True)  # swing vertical
    await knx.assert_read(
        "1/4/6", response=False, ignore_order=True
    )  # swing horizontal
    await knx.assert_read(
        "1/0/2", response=RAW_FLOAT_20_0, ignore_order=True
    )  # humidity
    await knx.assert_read(
        "1/2/2",  # operation mode
        response=(0x01,),  # comfort
        ignore_order=True,
    )
    await knx.assert_read(
        "1/3/2",  # controller mode
        response=(0x03,),  # cool
        ignore_order=True,
    )

    knx.assert_state(
        "climate.direct_indi_op_heat_cool",
        HVACMode.HEAT,
        current_temperature=20.0,
        command_value=None,
        min_temp=10.0,
        max_temp=24.0,
        target_temp_step=0.1,
        preset_modes=["comfort", "standby", "economy", "building_protection"],
        preset_mode="comfort",
        hvac_modes=["cool", "heat", "off"],
        hvac_action="heating",
        supported_features=401,
    )
    knx.assert_state(
        "climate.sps_op_mode_contr_mode",
        HVACMode.COOL,
        current_temperature=20.0,
        command_value=13,
        min_temp=14.0,
        max_temp=30.0,
        target_temp_step=0.5,
        preset_modes=["comfort", "standby", "economy", "building_protection"],
        preset_mode="comfort",
        hvac_modes=["auto", "cool", "dry", "fan_only", "heat", "off"],
        hvac_action="cooling",
        supported_features=953,
    )
