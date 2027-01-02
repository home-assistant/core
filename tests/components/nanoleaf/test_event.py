"""Tests for the Nanoleaf event platform."""

import logging
from unittest.mock import AsyncMock

from aionanoleaf2 import TouchEvent
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant

from . import setup_integration


@pytest.mark.parametrize(
    ("gesture_id", "gesture", "panel_id"),
    [
        pytest.param(0, "single_tap", 7, id="single_tap"),
        pytest.param(1, "double_tap", 7, id="double_tap"),
        pytest.param(2, "swipe_up", -1, id="swipe_up"),
        pytest.param(3, "swipe_down", -1, id="swipe_down"),
        pytest.param(4, "swipe_left", -1, id="swipe_left"),
        pytest.param(5, "swipe_right", -1, id="swipe_right"),
    ],
)
async def test_touch_events(
    hass: HomeAssistant,
    mock_nanoleaf: AsyncMock,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    gesture_id: int,
    gesture: str,
    panel_id: int,
) -> None:
    """Test documented gestures update the entity state."""
    mock_nanoleaf.model = "NL42"
    await setup_integration(hass, mock_config_entry)

    touch_callback = mock_nanoleaf.listen_events.call_args.kwargs["touch_callback"]
    await touch_callback(TouchEvent({"gesture": gesture_id, "panelId": panel_id}))
    await hass.async_block_till_done()

    state = hass.states.get("event.nanoleaf_touch_gesture")
    assert state is not None
    assert state.state != STATE_UNKNOWN
    assert state.attributes["event_type"] == gesture
    assert "Received unknown touch gesture" not in caplog.text


async def test_unknown_touch_event(
    hass: HomeAssistant,
    mock_nanoleaf: AsyncMock,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an undocumented gesture preserves the last event and is logged."""
    mock_nanoleaf.model = "NL42"
    await setup_integration(hass, mock_config_entry)

    touch_callback = mock_nanoleaf.listen_events.call_args.kwargs["touch_callback"]
    await touch_callback(TouchEvent({"gesture": 2, "panelId": -1}))
    await hass.async_block_till_done()

    previous_state = hass.states.get("event.nanoleaf_touch_gesture")
    assert previous_state is not None
    assert previous_state.state != STATE_UNKNOWN
    assert previous_state.attributes["event_type"] == "swipe_up"

    caplog.set_level(logging.DEBUG, logger="homeassistant.components.nanoleaf")
    await touch_callback(TouchEvent({"gesture": 6, "panelId": 7}))
    await hass.async_block_till_done()

    assert hass.states.get("event.nanoleaf_touch_gesture") == previous_state
    records = [
        record
        for record in caplog.records
        if record.getMessage() == "Received unknown touch gesture ID 6"
    ]
    assert len(records) == 1
    assert records[0].levelno == logging.DEBUG
