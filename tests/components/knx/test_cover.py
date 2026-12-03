"""Test KNX cover."""

from typing import Any

import probatio
import pytest
from pytest_homeassistant.common import async_capture_events, mock_restore_cache
from pytest_homeassistant.components.recorder.common import async_wait_recording_done
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.cover import (
    ATTR_CURRENT_POSITION,
    ATTR_CURRENT_TILT_POSITION,
    CoverEntityFeature,
    CoverState,
)
from homeassistant.components.knx.const import CONF_SYNC_STATE, CoverConf
from homeassistant.components.knx.schema import CoverSchema
from homeassistant.components.recorder.history import get_significant_states
from homeassistant.const import (
    ATTR_ASSUMED_STATE,
    CONF_NAME,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util

from . import KnxEntityGenerator
from .conftest import KNXTestKit


async def test_cover_basic(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Test KNX cover basic."""
    await knx.setup_integration(
        {
            CoverSchema.PLATFORM: {
                CONF_NAME: "test",
                CoverSchema.CONF_MOVE_LONG_ADDRESS: "1/0/0",
                CoverSchema.CONF_MOVE_SHORT_ADDRESS: "1/0/1",
                CoverSchema.CONF_POSITION_STATE_ADDRESS: "1/0/2",
                CoverSchema.CONF_POSITION_ADDRESS: "1/0/3",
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

    # open cover
    await hass.services.async_call(
        "cover", "open_cover", target={"entity_id": "cover.test"}, blocking=True
    )
    await knx.assert_write("1/0/0", False)

    assert len(events) == 1
    events.pop()

    # close cover
    await hass.services.async_call(
        "cover", "close_cover", target={"entity_id": "cover.test"}, blocking=True
    )
    await knx.assert_write("1/0/0", True)

    assert len(events) == 1
    events.pop()

    # stop cover
    await hass.services.async_call(
        "cover", "stop_cover", target={"entity_id": "cover.test"}, blocking=True
    )
    await knx.assert_write("1/0/1", True)

    assert len(events) == 1
    events.pop()

    # set cover position
    await hass.services.async_call(
        "cover",
        "set_cover_position",
        {"position": 25},
        target={"entity_id": "cover.test"},
        blocking=True,
    )

    # in KNX this will result in a payload of 191, percent values
    # are encoded from 0 to 255. We need to transpile the position
    # by using 100 - position due to the way KNX actuators work
    await knx.assert_write("1/0/3", (0xBF,))

    knx.assert_state(
        "cover.test",
        CoverState.CLOSING,
        assumed_state=None,
    )

    assert len(events) == 1
    events.pop()


async def test_cover_tilt_absolute(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Test KNX cover tilt."""
    await knx.setup_integration(
        {
            CoverSchema.PLATFORM: {
                CONF_NAME: "test",
                CoverSchema.CONF_MOVE_LONG_ADDRESS: "1/0/0",
                CoverSchema.CONF_MOVE_SHORT_ADDRESS: "1/0/1",
                CoverSchema.CONF_POSITION_STATE_ADDRESS: "1/0/2",
                CoverSchema.CONF_POSITION_ADDRESS: "1/0/3",
                CoverSchema.CONF_ANGLE_STATE_ADDRESS: "1/0/4",
                CoverSchema.CONF_ANGLE_ADDRESS: "1/0/5",
            }
        }
    )
    events = async_capture_events(hass, "state_changed")

    # read position state address and angle state address
    await knx.assert_read("1/0/2")
    await knx.assert_read("1/0/4")
    # StateUpdater initialize state
    await knx.receive_response("1/0/2", (0x0F,))
    await knx.receive_response("1/0/4", (0x30,))
    events.clear()

    # set cover tilt position
    await hass.services.async_call(
        "cover",
        "set_cover_tilt_position",
        {"tilt_position": 25},
        target={"entity_id": "cover.test"},
        blocking=True,
    )

    # in KNX this will result in a payload of 191, percent values
    # are encoded from 0 to 255. We need to transpile the position
    # by using 100 - position due to the way KNX actuators work
    await knx.assert_write("1/0/5", (0xBF,))

    assert len(events) == 1
    events.pop()

    # close cover tilt
    await hass.services.async_call(
        "cover", "close_cover_tilt", target={"entity_id": "cover.test"}, blocking=True
    )
    await knx.assert_write("1/0/5", (0xFF,))

    assert len(events) == 1
    events.pop()

    # open cover tilt
    await hass.services.async_call(
        "cover", "open_cover_tilt", target={"entity_id": "cover.test"}, blocking=True
    )
    await knx.assert_write("1/0/5", (0x00,))


@pytest.mark.parametrize(
    (
        "tilt_config",
        "angle_state",
        "open_tilt_position",
        "closed_tilt_positions",
        "close_payload",
        "open_payload",
    ),
    [
        pytest.param({}, (0x30,), 100, [0], (0xFF,), (0x00,), id="default"),
        pytest.param(
            {CoverConf.OPEN_TILT_POSITION: 0, CoverConf.CLOSED_TILT_POSITIONS: 100},
            (0x30,),
            0,
            [100],
            (0x00,),
            (0xFF,),
            id="open_at_0",
        ),
        pytest.param(
            {CoverConf.OPEN_TILT_POSITION: 50},
            (0x30,),
            50,
            [0],
            (0xFF,),
            (0x80,),
            id="open_at_50_closed_at_0",
        ),
        pytest.param(
            {
                CoverConf.OPEN_TILT_POSITION: 50,
                CoverConf.CLOSED_TILT_POSITIONS: [100, 0],
            },
            (0x30,),
            50,
            [0, 100],
            (0x00,),
            (0x80,),
            id="venetian_tilt_above_50",
        ),
        pytest.param(
            {
                CoverConf.OPEN_TILT_POSITION: 50,
                CoverConf.CLOSED_TILT_POSITIONS: [0, 100],
            },
            (0xCF,),
            50,
            [0, 100],
            (0xFF,),
            (0x80,),
            id="venetian_tilt_below_50",
        ),
    ],
)
async def test_cover_tilt_positions(
    hass: HomeAssistant,
    knx: KNXTestKit,
    tilt_config: dict[str, Any],
    angle_state: tuple[int],
    open_tilt_position: int,
    closed_tilt_positions: list[int],
    close_payload: tuple[int],
    open_payload: tuple[int],
) -> None:
    """Test open and closed tilt positions of a KNX cover."""
    await knx.setup_integration(
        {
            CoverSchema.PLATFORM: {
                CONF_NAME: "test",
                CoverSchema.CONF_MOVE_LONG_ADDRESS: "1/0/0",
                CoverSchema.CONF_MOVE_SHORT_ADDRESS: "1/0/1",
                CoverSchema.CONF_ANGLE_STATE_ADDRESS: "1/0/4",
                CoverSchema.CONF_ANGLE_ADDRESS: "1/0/5",
            }
            | tilt_config
        }
    )
    await knx.assert_read("1/0/4", response=angle_state)
    knx.assert_state(
        "cover.test",
        STATE_UNKNOWN,
        open_tilt_position=open_tilt_position,
        closed_tilt_positions=closed_tilt_positions,
    )

    await hass.services.async_call(
        "cover", "close_cover_tilt", target={"entity_id": "cover.test"}, blocking=True
    )
    await knx.assert_write("1/0/5", close_payload)

    # the tilt is closed, so toggling opens it
    await hass.services.async_call(
        "cover", "toggle_cover_tilt", target={"entity_id": "cover.test"}, blocking=True
    )
    await knx.assert_write("1/0/5", open_payload)

    await hass.services.async_call(
        "cover", "open_cover_tilt", target={"entity_id": "cover.test"}, blocking=True
    )
    await knx.assert_write("1/0/5", open_payload)


@pytest.mark.parametrize(
    ("tilt_config", "error"),
    [
        pytest.param(
            {CoverConf.CLOSED_TILT_POSITIONS: [0, 100]},
            "Open tilt position 100 can not be a closed tilt position",
            id="default_open_position_closed",
        ),
        pytest.param(
            {CoverConf.OPEN_TILT_POSITION: 0, CoverConf.CLOSED_TILT_POSITIONS: 0},
            "Open tilt position 0 can not be a closed tilt position",
            id="open_position_closed",
        ),
        pytest.param(
            {CoverConf.OPEN_TILT_POSITION: 101},
            "value must be at most 100",
            id="open_position_out_of_range",
        ),
        pytest.param(
            {CoverConf.OPEN_TILT_POSITION: 50.0},
            "expected int",
            id="open_position_float",
        ),
        pytest.param(
            {CoverConf.CLOSED_TILT_POSITIONS: [0.0]},
            "expected int",
            id="closed_position_float",
        ),
        pytest.param(
            {CoverConf.CLOSED_TILT_POSITIONS: [True]},
            "value must be one of",
            id="closed_position_bool",
        ),
        pytest.param(
            {CoverConf.CLOSED_TILT_POSITIONS: [50]},
            "value must be one of",
            id="closed_position_not_at_end",
        ),
        pytest.param(
            {CoverConf.CLOSED_TILT_POSITIONS: []},
            "length of value must be at least 1",
            id="no_closed_position",
        ),
    ],
)
def test_cover_tilt_positions_invalid(tilt_config: dict[str, Any], error: str) -> None:
    """Test invalid open and closed tilt positions of a KNX cover."""
    with pytest.raises(probatio.Invalid, match=error):
        CoverSchema.ENTITY_SCHEMA(
            {
                CONF_NAME: "test",
                CoverSchema.CONF_MOVE_LONG_ADDRESS: "1/0/0",
                CoverSchema.CONF_ANGLE_ADDRESS: "1/0/5",
            }
            | tilt_config
        )


async def test_cover_tilt_move_short(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Test KNX cover tilt."""
    await knx.setup_integration(
        {
            CoverSchema.PLATFORM: {
                CONF_NAME: "test",
                CoverSchema.CONF_MOVE_LONG_ADDRESS: "1/0/0",
                CoverSchema.CONF_MOVE_SHORT_ADDRESS: "1/0/1",
            }
        }
    )

    # close cover tilt
    await hass.services.async_call(
        "cover", "close_cover_tilt", target={"entity_id": "cover.test"}, blocking=True
    )
    await knx.assert_write("1/0/1", 1)

    # open cover tilt
    await hass.services.async_call(
        "cover", "open_cover_tilt", target={"entity_id": "cover.test"}, blocking=True
    )
    await knx.assert_write("1/0/1", 0)


async def test_cover_restore_assumed_state(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Test a cover without position feedback restores its state and is assumed."""
    mock_restore_cache(
        hass,
        (
            State(
                "cover.test",
                CoverState.OPEN,
                {ATTR_CURRENT_POSITION: 40, ATTR_CURRENT_TILT_POSITION: 60},
            ),
        ),
    )
    await knx.setup_integration(
        {
            CoverSchema.PLATFORM: {
                CONF_NAME: "test",
                CoverSchema.CONF_MOVE_LONG_ADDRESS: "1/0/0",
                CoverSchema.CONF_STOP_ADDRESS: "1/0/1",
                CoverSchema.CONF_ANGLE_ADDRESS: "1/0/2",
            }
        }
    )
    # position and tilt can't be read from the bus - no telegrams are sent
    await knx.assert_no_telegram()
    knx.assert_state(
        "cover.test",
        CoverState.OPEN,
        current_position=40,
        current_tilt_position=60,
        assumed_state=True,
    )


@pytest.mark.parametrize(
    "restored_state",
    [STATE_UNKNOWN, STATE_UNAVAILABLE],
)
async def test_cover_restore_unknown_state(
    hass: HomeAssistant, knx: KNXTestKit, restored_state: str
) -> None:
    """Test a cover doesn't restore a non-numeric position."""
    mock_restore_cache(
        hass,
        (State("cover.test", restored_state, {ATTR_CURRENT_POSITION: 40}),),
    )
    await knx.setup_integration(
        {
            CoverSchema.PLATFORM: {
                CONF_NAME: "test",
                CoverSchema.CONF_MOVE_LONG_ADDRESS: "1/0/0",
                CoverSchema.CONF_STOP_ADDRESS: "1/0/1",
            }
        }
    )
    await knx.assert_no_telegram()
    knx.assert_state(
        "cover.test",
        STATE_UNKNOWN,
        current_position=None,
        assumed_state=True,
    )


async def test_cover_restore_readable(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Test a readable cover shows the restored state until the bus read completes."""
    mock_restore_cache(
        hass,
        (State("cover.test", CoverState.CLOSED, {ATTR_CURRENT_POSITION: 0}),),
    )
    await knx.setup_integration(
        {
            CoverSchema.PLATFORM: {
                CONF_NAME: "test",
                CoverSchema.CONF_MOVE_LONG_ADDRESS: "1/0/0",
                CoverSchema.CONF_POSITION_STATE_ADDRESS: "1/0/2",
                CoverSchema.CONF_POSITION_ADDRESS: "1/0/3",
            }
        }
    )
    # restored value bridges the gap until the bus read completes - it is
    # assumed as long as it hasn't been confirmed by the bus
    knx.assert_state(
        "cover.test",
        CoverState.CLOSED,
        current_position=0,
        assumed_state=True,
    )
    # bus confirms position - no longer assumed
    await knx.assert_read("1/0/2", response=(0xFF,))
    knx.assert_state(
        "cover.test",
        CoverState.CLOSED,
        current_position=0,
        assumed_state=None,
    )


async def test_cover_restore_set_same_position(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Test moving a restored cover to the position it was restored to."""
    mock_restore_cache(
        hass,
        (State("cover.test", CoverState.OPEN, {ATTR_CURRENT_POSITION: 40}),),
    )
    await knx.setup_integration(
        {
            CoverSchema.PLATFORM: {
                CONF_NAME: "test",
                CoverSchema.CONF_MOVE_LONG_ADDRESS: "1/0/0",
                CoverSchema.CONF_POSITION_ADDRESS: "1/0/3",
            }
        }
    )
    await knx.assert_no_telegram()
    # the restored position is only assumed - it doesn't suppress the command
    await hass.services.async_call(
        "cover",
        "set_cover_position",
        {"position": 40},
        target={"entity_id": "cover.test"},
        blocking=True,
    )
    await knx.assert_write("1/0/3", (0x99,))
    knx.assert_state(
        "cover.test",
        CoverState.OPEN,
        current_position=40,
        assumed_state=None,
    )


@pytest.mark.usefixtures("recorder_mock")
async def test_cover_assumed_state_not_recorded(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Test `assumed_state` is excluded from recording.

    It toggles when the restored state is confirmed by the bus, which would
    otherwise write a new attributes row for every entity shortly after startup.
    """
    start_time = dt_util.utcnow()
    mock_restore_cache(
        hass,
        (State("cover.test", CoverState.CLOSED, {ATTR_CURRENT_POSITION: 0}),),
    )
    await knx.setup_integration(
        {
            CoverSchema.PLATFORM: {
                CONF_NAME: "test",
                CoverSchema.CONF_MOVE_LONG_ADDRESS: "1/0/0",
                CoverSchema.CONF_POSITION_STATE_ADDRESS: "1/0/2",
                CoverSchema.CONF_POSITION_ADDRESS: "1/0/3",
            }
        }
    )
    knx.assert_state("cover.test", CoverState.CLOSED, assumed_state=True)
    await knx.assert_read("1/0/2", response=(0x00,))
    knx.assert_state("cover.test", CoverState.OPEN, assumed_state=None)

    await async_wait_recording_done(hass)
    states = await hass.async_add_executor_job(
        get_significant_states, hass, start_time, None, ["cover.test"]
    )
    recorded_states = states["cover.test"]
    assert [state.state for state in recorded_states] == [
        CoverState.CLOSED,
        CoverState.OPEN,
    ]
    for state in recorded_states:
        assert ATTR_ASSUMED_STATE not in state.attributes
        assert ATTR_CURRENT_POSITION in state.attributes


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
            CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE,
            True,
        ),
        (
            {
                "ga_position_set": {"write": "2/0/1"},
                "ga_position_state": {"state": "2/0/0"},
                "sync_state": True,
            },
            {"2/0/0": (0x00,)},
            CoverState.OPEN,
            CoverEntityFeature.OPEN
            | CoverEntityFeature.CLOSE
            | CoverEntityFeature.SET_POSITION,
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
            CoverState.OPEN,
            CoverEntityFeature.CLOSE
            | CoverEntityFeature.OPEN
            | CoverEntityFeature.SET_POSITION
            | CoverEntityFeature.SET_TILT_POSITION
            | CoverEntityFeature.STOP
            | CoverEntityFeature.STOP_TILT,
            None,
        ),
    ],
)
async def test_cover_ui_create(
    knx: KNXTestKit,
    create_ui_entity: KnxEntityGenerator,
    knx_data: dict[str, Any],
    read_responses: dict[str, int | tuple[int]],
    initial_state: str,
    supported_features: int,
    assumed: bool | None,
) -> None:
    """Test creating a cover."""
    await knx.setup_integration()
    await create_ui_entity(
        platform=Platform.COVER,
        entity_data={"name": "test"},
        knx_data=knx_data,
    )
    # created entity sends read-request to KNX bus
    for ga, value in read_responses.items():
        await knx.assert_read(ga, response=value, ignore_order=True)
    knx.assert_state(
        "cover.test",
        initial_state,
        supported_features=supported_features,
        assumed_state=assumed,
    )


async def test_cover_ui_tilt_positions(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
    create_ui_entity: KnxEntityGenerator,
) -> None:
    """Test open and closed tilt positions of a cover created from the UI."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)
    await create_ui_entity(
        platform=Platform.COVER,
        entity_data={"name": "test"},
        knx_data={
            "ga_up_down": {"write": "1/0/0"},
            "ga_step": {"write": "1/0/1"},
            "ga_angle": {"write": "1/0/5", "state": "1/0/4"},
            # values as sent by the frontend selectors
            "open_tilt_position": 50.0,
            "closed_tilt_positions": ["100", "0"],
            "sync_state": True,
        },
    )
    await knx.assert_read("1/0/4", response=(0x30,))
    knx.assert_state(
        "cover.test",
        STATE_UNKNOWN,
        open_tilt_position=50,
        closed_tilt_positions=[0, 100],
    )

    await hass.services.async_call(
        "cover", "open_cover_tilt", target={"entity_id": "cover.test"}, blocking=True
    )
    await knx.assert_write("1/0/5", (0x80,))

    # the stored values have to match the selectors when the entity is edited
    await client.send_json_auto_id(
        {"type": "knx/get_entity_config", "entity_id": "cover.test"}
    )
    res = await client.receive_json()
    assert res["success"], res
    assert res["result"]["data"]["knx"]["open_tilt_position"] == 50
    assert res["result"]["data"]["knx"]["closed_tilt_positions"] == ["100", "0"]

    await hass.services.async_call(
        "cover", "close_cover_tilt", target={"entity_id": "cover.test"}, blocking=True
    )
    await knx.assert_write("1/0/5", (0xFF,))


async def test_cover_ui_load(knx: KNXTestKit) -> None:
    """Test loading a cover from storage."""
    await knx.setup_integration(config_store_fixture="config_store_cover.json")

    await knx.assert_read("2/0/0", response=(0xFF,), ignore_order=True)
    await knx.assert_read("3/1/0", response=(0xFF,), ignore_order=True)
    await knx.assert_read("3/2/0", response=(0xFF,), ignore_order=True)
    await knx.assert_read("4/2/0", response=(0xFF,), ignore_order=True)

    knx.assert_state(
        "cover.minimal",
        STATE_UNKNOWN,
        supported_features=CoverEntityFeature.CLOSE | CoverEntityFeature.OPEN,
        assumed_state=True,
    )
    knx.assert_state(
        "cover.position_only",
        CoverState.OPEN,
        supported_features=CoverEntityFeature.CLOSE
        | CoverEntityFeature.OPEN
        | CoverEntityFeature.SET_POSITION,
    )
    knx.assert_state(
        "cover.tiltable",
        CoverState.CLOSED,
        supported_features=CoverEntityFeature.CLOSE
        | CoverEntityFeature.OPEN
        | CoverEntityFeature.SET_POSITION
        | CoverEntityFeature.SET_TILT_POSITION
        | CoverEntityFeature.STOP
        | CoverEntityFeature.STOP_TILT,
    )
    knx.assert_state(
        "cover.venetian",
        STATE_UNKNOWN,
        open_tilt_position=50,
        closed_tilt_positions=[0, 100],
    )
