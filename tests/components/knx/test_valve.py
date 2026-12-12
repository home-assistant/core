"""Test KNX valve."""

from typing import Any

import pytest
from pytest_homeassistant.common import async_capture_events, mock_restore_cache
from pytest_homeassistant.components.recorder.common import async_wait_recording_done

from homeassistant.components.valve import (
    ValveEntityFeature,
    ValveEntityStateAttribute,
    ValveState,
)
from homeassistant.components.knx.const import CONF_SYNC_STATE, ValveConf
from homeassistant.components.knx.schema import ValveSchema
from homeassistant.components.recorder.history import get_significant_states
from homeassistant.const import (
    CONF_NAME,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    Platform,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util

from . import KnxEntityGenerator
from .conftest import KNXTestKit


async def test_valve_basic(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Test KNX valve basic."""
    await knx.setup_integration(
        {
            ValveSchema.PLATFORM: {
                CONF_NAME: "test",
                ValveSchema.CONF_MOVE_LONG_ADDRESS: "1/0/0",
                ValveSchema.CONF_MOVE_SHORT_ADDRESS: "1/0/1",
                ValveSchema.CONF_POSITION_STATE_ADDRESS: "1/0/2",
                ValveSchema.CONF_POSITION_ADDRESS: "1/0/3",
                CONF_SYNC_STATE: "init",
            }
        }
    )
    events = async_capture_events(hass, "state_changed")

    # read position state address and angle state address
    await knx.assert_read("1/0/2")
    # StateUpdater initialize state
    await knx.receive_response("1/0/2", (0x0F,))
    events.clear()

    # open valve
    await hass.services.async_call(
        "valve", "open_valve", target={"entity_id": "valve.test"}, blocking=True
    )
    await knx.assert_write("1/0/0", False)

    assert len(events) == 1
    events.pop()

    # close valve
    await hass.services.async_call(
        "valve", "close_valve", target={"entity_id": "valve.test"}, blocking=True
    )
    await knx.assert_write("1/0/0", True)

    assert len(events) == 1
    events.pop()

    # stop valve
    await hass.services.async_call(
        "valve", "stop_valve", target={"entity_id": "valve.test"}, blocking=True
    )
    await knx.assert_write("1/0/1", True)

    assert len(events) == 1
    events.pop()

    # set valve position
    await hass.services.async_call(
        "valve",
        "set_valve_position",
        {"position": 25},
        target={"entity_id": "valve.test"},
        blocking=True,
    )

    # in KNX this will result in a payload of 191, percent values
    # are encoded from 0 to 255. We need to transpile the position
    # by using 100 - position due to the way KNX actuators work
    await knx.assert_write("1/0/3", (0xBF,))

    knx.assert_state(
        "valve.test",
        ValveState.CLOSING,
        assumed_state=None,
    )

    assert len(events) == 1
    events.pop()


async def test_valve_restore_assumed_state(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Test a valve without position feedback restores its state and is assumed."""
    mock_restore_cache(
        hass,
        (
            State(
                "valve.test",
                ValveState.OPEN,
                {
                    ValveEntityStateAttribute.CURRENT_POSITION: 40,
                },
            ),
        ),
    )
    await knx.setup_integration(
        {
            ValveSchema.PLATFORM: {
                CONF_NAME: "test",
                ValveSchema.CONF_MOVE_LONG_ADDRESS: "1/0/0",
                ValveSchema.CONF_STOP_ADDRESS: "1/0/1",
            }
        }
    )
    # position can't be read from the bus - no telegrams are sent
    await knx.assert_no_telegram()
    knx.assert_state(
        "valve.test",
        ValveState.OPEN,
        current_position=40,
        assumed_state=True,
    )


@pytest.mark.parametrize(
    "restored_state",
    [STATE_UNKNOWN, STATE_UNAVAILABLE],
)
async def test_valve_restore_unknown_state(
    hass: HomeAssistant, knx: KNXTestKit, restored_state: str
) -> None:
    """Test a valve doesn't restore a non-numeric position."""
    mock_restore_cache(
        hass,
        (
            State(
                "valve.test",
                restored_state,
                {ValveEntityStateAttribute.CURRENT_POSITION: 40},
            ),
        ),
    )
    await knx.setup_integration(
        {
            ValveSchema.PLATFORM: {
                CONF_NAME: "test",
                ValveSchema.CONF_MOVE_LONG_ADDRESS: "1/0/0",
                ValveSchema.CONF_STOP_ADDRESS: "1/0/1",
            }
        }
    )
    await knx.assert_no_telegram()
    knx.assert_state(
        "valve.test",
        STATE_UNKNOWN,
        current_position=None,
        assumed_state=True,
    )


async def test_valve_restore_readable(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Test a readable valve shows the restored state until the bus read completes."""
    mock_restore_cache(
        hass,
        (
            State(
                "valve.test",
                ValveState.CLOSED,
                {ValveEntityStateAttribute.CURRENT_POSITION: 0},
            ),
        ),
    )
    await knx.setup_integration(
        {
            ValveSchema.PLATFORM: {
                CONF_NAME: "test",
                ValveSchema.CONF_MOVE_LONG_ADDRESS: "1/0/0",
                ValveSchema.CONF_POSITION_STATE_ADDRESS: "1/0/2",
                ValveSchema.CONF_POSITION_ADDRESS: "1/0/3",
            }
        }
    )
    # restored value bridges the gap until the bus read completes - it is
    # assumed as long as it hasn't been confirmed by the bus
    knx.assert_state(
        "valve.test",
        ValveState.CLOSED,
        current_position=0,
        assumed_state=True,
    )
    # bus confirms position - no longer assumed
    await knx.assert_read("1/0/2", response=(0xFF,))
    knx.assert_state(
        "valve.test",
        ValveState.CLOSED,
        current_position=0,
        assumed_state=None,
    )


async def test_valve_restore_set_same_position(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Test moving a restored valve to the position it was restored to."""
    mock_restore_cache(
        hass,
        (
            State(
                "valve.test",
                ValveState.OPEN,
                {ValveEntityStateAttribute.CURRENT_POSITION: 40},
            ),
        ),
    )
    await knx.setup_integration(
        {
            ValveSchema.PLATFORM: {
                CONF_NAME: "test",
                ValveSchema.CONF_MOVE_LONG_ADDRESS: "1/0/0",
                ValveSchema.CONF_POSITION_ADDRESS: "1/0/3",
            }
        }
    )
    await knx.assert_no_telegram()
    # the restored position is only assumed - it doesn't suppress the command
    await hass.services.async_call(
        "valve",
        "set_valve_position",
        {"position": 40},
        target={"entity_id": "valve.test"},
        blocking=True,
    )
    await knx.assert_write("1/0/3", (0x99,))
    knx.assert_state(
        "valve.test",
        ValveState.OPEN,
        current_position=40,
        assumed_state=None,
    )


@pytest.mark.usefixtures("recorder_mock")
async def test_valve_assumed_state_not_recorded(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Test `assumed_state` is excluded from recording.

    It toggles when the restored state is confirmed by the bus, which would
    otherwise write a new attributes row for every entity shortly after startup.
    """
    start_time = dt_util.utcnow()
    mock_restore_cache(
        hass,
        (
            State(
                "valve.test",
                ValveState.CLOSED,
                {ValveEntityStateAttribute.CURRENT_POSITION: 0},
            ),
        ),
    )
    await knx.setup_integration(
        {
            ValveSchema.PLATFORM: {
                CONF_NAME: "test",
                ValveSchema.CONF_MOVE_LONG_ADDRESS: "1/0/0",
                ValveSchema.CONF_POSITION_STATE_ADDRESS: "1/0/2",
                ValveSchema.CONF_POSITION_ADDRESS: "1/0/3",
            }
        }
    )
    knx.assert_state("valve.test", ValveState.CLOSED, assumed_state=True)
    await knx.assert_read("1/0/2", response=(0x00,))
    knx.assert_state("valve.test", ValveState.OPEN, assumed_state=None)

    await async_wait_recording_done(hass)
    states = await hass.async_add_executor_job(
        get_significant_states, hass, start_time, None, ["valve.test"]
    )
    recorded_states = states["valve.test"]
    assert [state.state for state in recorded_states] == [
        ValveState.CLOSED,
        ValveState.OPEN,
    ]
    for state in recorded_states:
        assert EntityStateAttribute.ASSUMED_STATE not in state.attributes
        assert ValveEntityStateAttribute.CURRENT_POSITION in state.attributes


@pytest.mark.parametrize(
    ("knx_data", "read_responses", "initial_state", "supported_features", "assumed"),
    [
        (
            {
                "ga_up_down": {"write": "1/0/1"},
                "sync_state": True,
            },
            {},
            STATE_UNKNOWN,
            ValveEntityFeature.OPEN | ValveEntityFeature.CLOSE,
            True,
        ),
        (
            {
                "ga_position_set": {"write": "2/0/1"},
                "ga_position_state": {"state": "2/0/0"},
                "sync_state": True,
            },
            {"2/0/0": (0x00,)},
            ValveState.OPEN,
            ValveEntityFeature.OPEN
            | ValveEntityFeature.CLOSE
            | ValveEntityFeature.SET_POSITION,
            None,
        ),
        (
            {
                "ga_up_down": {"write": "3/0/1", "passive": []},
                "ga_stop": {"write": "3/0/2", "passive": []},
                "ga_position_set": {"write": "3/1/1", "passive": []},
                "ga_position_state": {"state": "3/1/0", "passive": []},
                "ga_angle": {"write": "3/2/1", "state": "3/2/0", "passive": []},
                "travelling_time_down": 16.0,
                "travelling_time_up": 16.0,
                "invert_angle": True,
                "sync_state": True,
            },
            {"3/1/0": (0x00,), "3/2/0": (0x00,)},
            ValveState.OPEN,
            ValveEntityFeature.CLOSE
            | ValveEntityFeature.OPEN
            | ValveEntityFeature.SET_POSITION
            | ValveEntityFeature.SET_TILT_POSITION
            | ValveEntityFeature.STOP
            | ValveEntityFeature.STOP_TILT,
            None,
        ),
    ],
)
async def test_valve_ui_create(
    knx: KNXTestKit,
    create_ui_entity: KnxEntityGenerator,
    knx_data: dict[str, Any],
    read_responses: dict[str, int | tuple[int]],
    initial_state: str,
    supported_features: int,
    assumed: bool | None,
) -> None:
    """Test creating a valve."""
    await knx.setup_integration()
    await create_ui_entity(
        platform=Platform.VALVE,
        entity_data={"name": "test"},
        knx_data=knx_data,
    )
    # created entity sends read-request to KNX bus
    for ga, value in read_responses.items():
        await knx.assert_read(ga, response=value, ignore_order=True)
    knx.assert_state(
        "valve.test",
        initial_state,
        supported_features=supported_features,
        assumed_state=assumed,
    )


async def test_valve_ui_load(knx: KNXTestKit) -> None:
    """Test loading a valve from storage."""
    await knx.setup_integration(config_store_fixture="config_store_valve.json")

    await knx.assert_read("2/0/0", response=(0xFF,), ignore_order=True)
    await knx.assert_read("3/1/0", response=(0xFF,), ignore_order=True)
    await knx.assert_read("3/2/0", response=(0xFF,), ignore_order=True)
    await knx.assert_read("4/2/0", response=(0xFF,), ignore_order=True)

    knx.assert_state(
        "valve.minimal",
        STATE_UNKNOWN,
        supported_features=ValveEntityFeature.CLOSE | ValveEntityFeature.OPEN,
        assumed_state=True,
    )
    knx.assert_state(
        "valve.position_only",
        ValveState.OPEN,
        supported_features=ValveEntityFeature.CLOSE
        | ValveEntityFeature.OPEN
        | ValveEntityFeature.SET_POSITION,
    )
