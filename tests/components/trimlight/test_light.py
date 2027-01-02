"""Tests for the Trimlight light platform."""

import asyncio
from dataclasses import replace
from unittest.mock import MagicMock

from aiotrimlight import TrimlightConnectionError, TrimlightICType, TrimlightLightState
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.components.trimlight.const import SCAN_INTERVAL
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .conftest import ENTITY_ID

pytestmark = pytest.mark.usefixtures("init_integration")


@pytest.mark.parametrize(
    "ic_type",
    [
        pytest.param(TrimlightICType.RGB, id="rgb"),
        pytest.param(TrimlightICType.RGBW, id="rgbw"),
        pytest.param(TrimlightICType.RGBCW, id="rgbww"),
    ],
)
async def test_light(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test IC-specific capabilities, read colors, and the entity registration."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("service", "on", "initial_is_on", "expected_state"),
    [
        pytest.param(LightService.TURN_ON, True, False, STATE_ON, id="on"),
        pytest.param(LightService.TURN_OFF, False, True, STATE_OFF, id="off"),
    ],
)
async def test_turn_on_off(
    hass: HomeAssistant,
    mock_trimlight: MagicMock,
    service: str,
    on: bool,
    expected_state: str,
) -> None:
    """Test power actions change the opposite state optimistically."""
    assert hass.states.get(ENTITY_ID).state != expected_state

    await hass.services.async_call(
        LIGHT_DOMAIN, service, {TargetKey.ENTITY_ID: ENTITY_ID}, blocking=True
    )

    mock_trimlight.set_light_state.assert_awaited_once_with(
        on=on,
        brightness=None,
        red=None,
        green=None,
        blue=None,
        warm_white=None,
        cold_white=None,
    )
    assert hass.states.get(ENTITY_ID).state == expected_state


@pytest.mark.parametrize(
    (
        "ic_type",
        "service_argument",
        "state_attribute",
        "color",
        "warm_white",
        "cold_white",
    ),
    [
        pytest.param(
            TrimlightICType.RGB,
            LightServiceArgument.RGB_COLOR,
            LightEntityStateAttribute.RGB_COLOR,
            (40, 50, 60),
            None,
            None,
            id="rgb",
        ),
        pytest.param(
            TrimlightICType.RGBW,
            LightServiceArgument.RGBW_COLOR,
            LightEntityStateAttribute.RGBW_COLOR,
            (40, 50, 60, 70),
            70,
            None,
            id="rgbw",
        ),
        pytest.param(
            TrimlightICType.RGBCW,
            LightServiceArgument.RGBWW_COLOR,
            LightEntityStateAttribute.RGBWW_COLOR,
            (40, 50, 60, 70, 80),
            80,
            70,
            id="rgbww",
        ),
    ],
)
async def test_color(
    hass: HomeAssistant,
    mock_trimlight: MagicMock,
    service_argument: str,
    state_attribute: str,
    color: tuple[int, ...],
    warm_white: int | None,
    cold_white: int | None,
) -> None:
    """Test brightness and native colors, including RGBWW cold/warm ordering."""
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            LightServiceArgument.BRIGHTNESS: 80,
            service_argument: color,
        },
        blocking=True,
    )

    mock_trimlight.set_light_state.assert_awaited_once_with(
        on=True,
        brightness=80,
        red=40,
        green=50,
        blue=60,
        warm_white=warm_white,
        cold_white=cold_white,
    )
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 80
    assert state.attributes[state_attribute] == color


async def test_brightness_and_poll(
    hass: HomeAssistant,
    mock_trimlight: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test immediate optimistic brightness, unchanged colors, and poll calibration."""

    async def check_optimistic_state(**kwargs: bool | int | None) -> None:
        # The target must be visible before the client finishes writing it.
        assert (
            hass.states.get(ENTITY_ID).attributes[LightEntityStateAttribute.BRIGHTNESS]
            == 80
        )

    mock_trimlight.set_light_state.side_effect = check_optimistic_state
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID, LightServiceArgument.BRIGHTNESS: 80},
        blocking=True,
    )

    mock_trimlight.set_light_state.assert_awaited_once_with(
        on=True,
        brightness=80,
        red=None,
        green=None,
        blue=None,
        warm_white=None,
        cold_white=None,
    )
    assert hass.states.get(ENTITY_ID).attributes[
        LightEntityStateAttribute.RGB_COLOR
    ] == (10, 20, 30)
    mock_trimlight.get_light_state.assert_awaited_once_with()

    mock_trimlight.get_light_state.return_value = replace(
        mock_trimlight.get_light_state.return_value, brightness=64
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_trimlight.get_light_state.await_count == 2
    assert (
        hass.states.get(ENTITY_ID).attributes[LightEntityStateAttribute.BRIGHTNESS]
        == 64
    )


async def test_commands_do_not_postpone_polling(
    hass: HomeAssistant,
    mock_trimlight: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test repeated commands leave the periodic state polling scheduled."""
    for expected_read_count in range(2, 5):
        for _ in range(2):
            freezer.tick(SCAN_INTERVAL / 2)
            async_fire_time_changed(hass)
            await hass.async_block_till_done()

            await hass.services.async_call(
                LIGHT_DOMAIN,
                LightService.TURN_ON,
                {
                    TargetKey.ENTITY_ID: ENTITY_ID,
                    LightServiceArgument.RGB_COLOR: (40, 50, 60),
                },
                blocking=True,
            )

        assert mock_trimlight.get_light_state.await_count == expected_read_count


async def test_command_during_poll(
    hass: HomeAssistant,
    mock_trimlight: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an older poll cannot replace a command, and the next poll reconciles."""
    poll_started = asyncio.Event()
    poll_returned = asyncio.Event()
    write_requested = asyncio.Event()
    reported_state = mock_trimlight.get_light_state.return_value

    async def get_state() -> TrimlightLightState:
        poll_started.set()
        await write_requested.wait()
        poll_returned.set()
        return reported_state

    async def set_state(**kwargs: bool | int | None) -> None:
        write_requested.set()
        # The library serializes the write behind the in-flight read.
        await poll_returned.wait()
        assert hass.states.get(ENTITY_ID).attributes[
            LightEntityStateAttribute.RGB_COLOR
        ] == (40, 50, 60)

    mock_trimlight.get_light_state.side_effect = get_state
    mock_trimlight.set_light_state.side_effect = set_state
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await poll_started.wait()

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID, LightServiceArgument.RGB_COLOR: (40, 50, 60)},
        blocking=True,
    )
    assert hass.states.get(ENTITY_ID).attributes[
        LightEntityStateAttribute.RGB_COLOR
    ] == (40, 50, 60)

    mock_trimlight.get_light_state.side_effect = None
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).attributes[
        LightEntityStateAttribute.RGB_COLOR
    ] == (10, 20, 30)


@pytest.mark.parametrize(
    ("ic_type", "attribute"),
    [
        pytest.param(
            TrimlightICType.RGB, LightEntityStateAttribute.RGB_COLOR, id="rgb"
        ),
        pytest.param(
            TrimlightICType.RGBW, LightEntityStateAttribute.RGBW_COLOR, id="rgbw"
        ),
        pytest.param(
            TrimlightICType.RGBCW, LightEntityStateAttribute.RGBWW_COLOR, id="rgbww"
        ),
    ],
)
async def test_unknown_output(
    hass: HomeAssistant,
    mock_trimlight: MagicMock,
    freezer: FrozenDateTimeFactory,
    attribute: str,
) -> None:
    """Test non-static output clears attributes and brightness cannot identify colors."""
    mock_trimlight.get_light_state.return_value = TrimlightLightState(is_on=True)
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] is ColorMode.UNKNOWN
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] is None
    assert state.attributes[attribute] is None

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID, LightServiceArgument.BRIGHTNESS: 80},
        blocking=True,
    )
    mock_trimlight.set_light_state.assert_awaited_once_with(
        on=True,
        brightness=80,
        red=None,
        green=None,
        blue=None,
        warm_white=None,
        cold_white=None,
    )

    state = hass.states.get(ENTITY_ID)
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] is ColorMode.UNKNOWN


@pytest.mark.parametrize(
    ("ic_type", "attribute", "warm_white", "cold_white"),
    [
        pytest.param(
            TrimlightICType.RGBW,
            LightEntityStateAttribute.RGBW_COLOR,
            None,
            50,
            id="rgbw",
        ),
        pytest.param(
            TrimlightICType.RGBCW,
            LightEntityStateAttribute.RGBWW_COLOR,
            40,
            None,
            id="rgbww",
        ),
    ],
)
async def test_missing_white_channel(
    hass: HomeAssistant,
    mock_trimlight: MagicMock,
    freezer: FrozenDateTimeFactory,
    attribute: str,
    warm_white: int | None,
    cold_white: int | None,
) -> None:
    """Test a missing native white channel makes the color mode unknown."""
    mock_trimlight.get_light_state.return_value = replace(
        mock_trimlight.get_light_state.return_value,
        warm_white=warm_white,
        cold_white=cold_white,
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.attributes[LightEntityStateAttribute.COLOR_MODE] is ColorMode.UNKNOWN
    assert state.attributes[attribute] is None


async def test_unavailable_and_recovery(
    hass: HomeAssistant,
    mock_trimlight: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test polling errors mark the entity unavailable until a successful poll."""
    mock_trimlight.get_light_state.side_effect = TrimlightConnectionError(
        "request failed"
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    mock_trimlight.get_light_state.side_effect = None
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_ON


async def test_command_error(
    hass: HomeAssistant,
    mock_trimlight: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test write errors reach the user and polling corrects the optimistic target."""
    mock_trimlight.set_light_state.side_effect = TrimlightConnectionError(
        "request failed"
    )

    with pytest.raises(
        HomeAssistantError,
        match="Failed to control Test controller: request failed",
    ):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            LightService.TURN_ON,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                LightServiceArgument.RGB_COLOR: (40, 50, 60),
            },
            blocking=True,
        )

    assert hass.states.get(ENTITY_ID).attributes[
        LightEntityStateAttribute.RGB_COLOR
    ] == (40, 50, 60)
    mock_trimlight.get_light_state.assert_awaited_once_with()

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).attributes[
        LightEntityStateAttribute.RGB_COLOR
    ] == (10, 20, 30)
    assert mock_trimlight.set_light_state.await_count == 1
