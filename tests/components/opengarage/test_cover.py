"""Test OpenGarage cover entity."""

from datetime import timedelta
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverEntityStateAttribute,
    CoverService,
    CoverState,
)
from homeassistant.const import (
    STATE_CLOSED,
    STATE_CLOSING,
    STATE_OPEN,
    STATE_OPENING,
    STATE_UNKNOWN,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util


async def _simulate_door_state(
    hass: HomeAssistant,
    mock_opengarage: MagicMock,
    door_state: int,
) -> None:
    """Simulate the OpenGarage device reporting a new door state."""
    mock_opengarage.update_state.return_value = {"door": door_state, "name": "abcdef"}
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("door_state", "expected_state", "expected_position"),
    [
        (0, STATE_CLOSED, 0),
        (1, STATE_OPEN, 100),
    ],
    ids=["closed", "open"],
)
async def test_cover_position(
    hass: HomeAssistant,
    mock_opengarage: MagicMock,
    init_integration: MockConfigEntry,
    door_state: int,
    expected_state: str,
    expected_position: int,
) -> None:
    """Test that current_cover_position reflects the door state."""
    mock_opengarage.push_button.return_value = 1
    await _simulate_door_state(hass, mock_opengarage, door_state)

    state = hass.states.get("cover.garage_abcdef")
    assert state.state == expected_state
    assert (
        state.attributes[CoverEntityStateAttribute.CURRENT_POSITION]
        == expected_position
    )


@pytest.mark.parametrize(
    ("door_state", "expected_state", "expected_position"),
    [
        (2, STATE_OPEN, None),
        (3, STATE_CLOSING, None),
        (4, STATE_OPENING, None),
        (5, STATE_UNKNOWN, None),
    ],
    ids=["stopped", "closing", "opening", "unknown"],
)
async def test_cover_extended_door_states(
    hass: HomeAssistant,
    mock_opengarage: MagicMock,
    init_integration: MockConfigEntry,
    door_state: int,
    expected_state: str,
    expected_position: int | None,
) -> None:
    """Test door states reported by firmware 1.2.x beyond open and closed."""
    await _simulate_door_state(hass, mock_opengarage, door_state)

    state = hass.states.get("cover.garage_abcdef")
    assert state.state == expected_state
    assert (
        state.attributes.get(CoverEntityStateAttribute.CURRENT_POSITION)
        == expected_position
    )


@pytest.mark.parametrize(
    ("door_states", "expected_states"),
    [
        ([0, 4, 1], [STATE_CLOSED, STATE_OPENING, STATE_OPEN]),
        ([1, 3, 0], [STATE_OPEN, STATE_CLOSING, STATE_CLOSED]),
        ([1, 3, 2], [STATE_OPEN, STATE_CLOSING, STATE_OPEN]),
    ],
    ids=["opening", "closing", "stopped_while_closing"],
)
async def test_cover_external_movement(
    hass: HomeAssistant,
    mock_opengarage: MagicMock,
    init_integration: MockConfigEntry,
    door_states: list[int],
    expected_states: list[str],
) -> None:
    """Test a door moved outside HA never passes through unknown."""
    for door_state, expected_state in zip(door_states, expected_states, strict=True):
        await _simulate_door_state(hass, mock_opengarage, door_state)
        assert hass.states.get("cover.garage_abcdef").state == expected_state


@pytest.mark.parametrize(
    ("service", "moving_door_state", "moving_state", "final_door_state", "final_state"),
    [
        (CoverService.OPEN, 4, STATE_OPENING, 1, STATE_OPEN),
        (CoverService.CLOSE, 3, STATE_CLOSING, 0, STATE_CLOSED),
    ],
    ids=["open", "close"],
)
async def test_cover_command_from_stopped(
    hass: HomeAssistant,
    mock_opengarage: MagicMock,
    init_integration: MockConfigEntry,
    service: str,
    moving_door_state: int,
    moving_state: str,
    final_door_state: int,
    final_state: str,
) -> None:
    """Test a door stopped mid-travel can be opened or closed."""
    mock_opengarage.push_button.return_value = 1
    await _simulate_door_state(hass, mock_opengarage, 2)
    assert hass.states.get("cover.garage_abcdef").state == STATE_OPEN

    await hass.services.async_call(
        COVER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: "cover.garage_abcdef"},
        blocking=True,
    )
    assert mock_opengarage.push_button.call_count == 1
    assert hass.states.get("cover.garage_abcdef").state == moving_state

    await _simulate_door_state(hass, mock_opengarage, moving_door_state)
    assert hass.states.get("cover.garage_abcdef").state == moving_state

    await _simulate_door_state(hass, mock_opengarage, final_door_state)
    assert hass.states.get("cover.garage_abcdef").state == final_state


@pytest.mark.parametrize(
    ("door_state", "service", "moving_state", "door_state_name"),
    [
        (2, CoverService.OPEN, STATE_OPENING, STATE_OPEN),
        (2, CoverService.CLOSE, STATE_CLOSING, STATE_OPEN),
        (0, CoverService.OPEN, STATE_OPENING, STATE_CLOSED),
        (1, CoverService.CLOSE, STATE_CLOSING, STATE_OPEN),
    ],
    ids=["open_from_stopped", "close_from_stopped", "open", "close"],
)
async def test_cover_command_without_movement(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_opengarage: MagicMock,
    init_integration: MockConfigEntry,
    door_state: int,
    service: str,
    moving_state: str,
    door_state_name: str,
) -> None:
    """Test a command that never moves the door does not leave it moving."""
    mock_opengarage.push_button.return_value = 1
    await _simulate_door_state(hass, mock_opengarage, door_state)

    await hass.services.async_call(
        COVER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: "cover.garage_abcdef"},
        blocking=True,
    )
    assert hass.states.get("cover.garage_abcdef").state == moving_state

    # The door may not start moving straight away.
    freezer.tick(timedelta(seconds=50))
    await _simulate_door_state(hass, mock_opengarage, door_state)
    assert hass.states.get("cover.garage_abcdef").state == moving_state

    freezer.tick(timedelta(seconds=11))
    await _simulate_door_state(hass, mock_opengarage, door_state)
    assert hass.states.get("cover.garage_abcdef").state == door_state_name


async def test_cover_command_with_firmware_transition(
    hass: HomeAssistant,
    mock_opengarage: MagicMock,
    init_integration: MockConfigEntry,
) -> None:
    """Test a close command while the firmware reports the closing state."""
    mock_opengarage.push_button.return_value = 1
    await _simulate_door_state(hass, mock_opengarage, 1)

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.CLOSE,
        {TargetKey.ENTITY_ID: "cover.garage_abcdef"},
        blocking=True,
    )
    assert hass.states.get("cover.garage_abcdef").state == STATE_CLOSING

    await _simulate_door_state(hass, mock_opengarage, 3)
    assert hass.states.get("cover.garage_abcdef").state == STATE_CLOSING

    await _simulate_door_state(hass, mock_opengarage, 0)
    state = hass.states.get("cover.garage_abcdef")
    assert state.state == STATE_CLOSED
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0


async def test_cover_position_during_transition(
    hass: HomeAssistant,
    mock_opengarage: MagicMock,
    init_integration: MockConfigEntry,
) -> None:
    """Test that current_cover_position is None during opening/closing transition."""
    mock_opengarage.push_button.return_value = 1
    await _simulate_door_state(hass, mock_opengarage, 0)

    # Open the cover - will be in OPENING state before update
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.OPEN,
        {TargetKey.ENTITY_ID: "cover.garage_abcdef"},
        blocking=True,
    )

    state = hass.states.get("cover.garage_abcdef")
    assert state.state == CoverState.OPENING
    assert CoverEntityStateAttribute.CURRENT_POSITION not in state.attributes


@pytest.mark.parametrize(
    (
        "initial_door_state",
        "initial_state",
        "initial_position",
        "final_door_state",
        "final_state",
        "final_position",
    ),
    [
        (0, STATE_CLOSED, 0, 1, STATE_OPEN, 100),
        (1, STATE_OPEN, 100, 0, STATE_CLOSED, 0),
    ],
    ids=["closed_to_open", "open_to_closed"],
)
async def test_toggle_cover(
    hass: HomeAssistant,
    mock_opengarage: MagicMock,
    init_integration: MockConfigEntry,
    initial_door_state: int,
    initial_state: str,
    initial_position: int,
    final_door_state: int,
    final_state: str,
    final_position: int,
) -> None:
    """Test toggling the cover switches it to the opposite state."""
    mock_opengarage.push_button.return_value = 1
    await _simulate_door_state(hass, mock_opengarage, initial_door_state)

    state = hass.states.get("cover.garage_abcdef")
    assert state.state == initial_state
    assert (
        state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == initial_position
    )

    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.TOGGLE,
        {TargetKey.ENTITY_ID: "cover.garage_abcdef"},
        blocking=True,
    )

    assert mock_opengarage.push_button.call_count == 1

    await _simulate_door_state(hass, mock_opengarage, final_door_state)

    state = hass.states.get("cover.garage_abcdef")
    assert state.state == final_state
    assert (
        state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == final_position
    )


async def test_toggle_does_not_reuse_stale_close_direction(
    hass: HomeAssistant,
    mock_opengarage: MagicMock,
    init_integration: MockConfigEntry,
) -> None:
    """Test toggle direction is derived from position, not a stale cached direction.

    This is the regression test for issue #115827. A previous close records
    the "closing" direction internally; if a later toggle relies on that
    cached direction instead of the current position, it would incorrectly
    open an already-open cover instead of closing it.
    """
    mock_opengarage.push_button.return_value = 1
    await _simulate_door_state(hass, mock_opengarage, 1)

    state = hass.states.get("cover.garage_abcdef")
    assert state.state == STATE_OPEN

    # Toggle while open should close, recording the close direction.
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.TOGGLE,
        {TargetKey.ENTITY_ID: "cover.garage_abcdef"},
        blocking=True,
    )
    assert mock_opengarage.push_button.call_count == 1

    state = hass.states.get("cover.garage_abcdef")
    assert state.state == CoverState.CLOSING

    # Door still reports open while physically closing.
    await _simulate_door_state(hass, mock_opengarage, 1)

    state = hass.states.get("cover.garage_abcdef")
    assert state.state == CoverState.CLOSING

    # Door finishes closing.
    await _simulate_door_state(hass, mock_opengarage, 0)

    state = hass.states.get("cover.garage_abcdef")
    assert state.state == STATE_CLOSED

    # Someone reopens the door outside of HA.
    await _simulate_door_state(hass, mock_opengarage, 1)

    state = hass.states.get("cover.garage_abcdef")
    assert state.state == STATE_OPEN

    # Toggling now must close again, not reuse the stale close direction.
    await hass.services.async_call(
        COVER_DOMAIN,
        CoverService.TOGGLE,
        {TargetKey.ENTITY_ID: "cover.garage_abcdef"},
        blocking=True,
    )
    assert mock_opengarage.push_button.call_count == 2

    state = hass.states.get("cover.garage_abcdef")
    assert state.state == CoverState.CLOSING


@pytest.mark.parametrize(
    (
        "initial_door_state",
        "service",
        "final_door_state",
        "final_state",
        "final_position",
    ),
    [
        (0, CoverService.OPEN, 1, STATE_OPEN, 100),
        (1, CoverService.CLOSE, 0, STATE_CLOSED, 0),
    ],
    ids=["open", "close"],
)
async def test_cover_command(
    hass: HomeAssistant,
    mock_opengarage: MagicMock,
    init_integration: MockConfigEntry,
    initial_door_state: int,
    service: str,
    final_door_state: int,
    final_state: str,
    final_position: int,
) -> None:
    """Test explicit open/close commands."""
    mock_opengarage.push_button.return_value = 1
    await _simulate_door_state(hass, mock_opengarage, initial_door_state)

    await hass.services.async_call(
        COVER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: "cover.garage_abcdef"},
        blocking=True,
    )

    assert mock_opengarage.push_button.call_count == 1

    await _simulate_door_state(hass, mock_opengarage, final_door_state)

    state = hass.states.get("cover.garage_abcdef")
    assert state.state == final_state
    assert (
        state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == final_position
    )
