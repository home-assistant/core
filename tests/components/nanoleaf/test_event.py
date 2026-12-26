"""Tests for the Nanoleaf event platform."""

import logging
from unittest.mock import AsyncMock

from aionanoleaf2 import TouchEvent
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_capture_events

from homeassistant.components.event import (
    ButtonEventType,
    EventDeviceClass,
    EventEntityCapabilityAttribute,
    EventEntityStateAttribute,
)
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_FRIENDLY_NAME,
    EVENT_STATE_CHANGED,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration

PANEL_ID = 8906
PANEL_ENTITY_ID = f"event.nanoleaf_panel_{PANEL_ID}"
PANEL_UNIQUE_ID = f"ABCDEF123456_panel_{PANEL_ID}"
OTHER_PANEL_ID = 13262
OTHER_PANEL_ENTITY_ID = f"event.nanoleaf_panel_{OTHER_PANEL_ID}"
GESTURE_ENTITY_ID = "event.nanoleaf_touch_gesture"
SINGLE_TAP = 0
DOUBLE_TAP = 1
SWIPE_LEFT = 4


@pytest.fixture
async def setup_touch_panels(
    hass: HomeAssistant,
    mock_nanoleaf: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Set up a Nanoleaf Elements controller, which has touch panels."""
    mock_nanoleaf.model = "NL52"
    await setup_integration(hass, mock_config_entry)


async def touch(
    hass: HomeAssistant,
    mock_nanoleaf: AsyncMock,
    gesture_id: int,
    panel_id: int = PANEL_ID,
) -> None:
    """Send a touch event from the controller through the integration."""
    touch_callback = mock_nanoleaf.listen_events.call_args.kwargs["touch_callback"]
    await touch_callback(TouchEvent({"gesture": gesture_id, "panelId": panel_id}))
    await hass.async_block_till_done()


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

    state = hass.states.get(GESTURE_ENTITY_ID)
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

    previous_state = hass.states.get(GESTURE_ENTITY_ID)
    assert previous_state is not None
    assert previous_state.state != STATE_UNKNOWN
    assert previous_state.attributes["event_type"] == "swipe_up"

    caplog.set_level(logging.DEBUG, logger="homeassistant.components.nanoleaf")
    await touch_callback(TouchEvent({"gesture": 6, "panelId": 7}))
    await hass.async_block_till_done()

    assert hass.states.get(GESTURE_ENTITY_ID) == previous_state
    records = [
        record
        for record in caplog.records
        if record.getMessage() == "Received unknown touch gesture ID 6"
    ]
    assert len(records) == 1
    assert records[0].levelno == logging.DEBUG


@pytest.mark.usefixtures("setup_touch_panels")
async def test_panel_tap_creates_panel_entity(
    hass: HomeAssistant,
    mock_nanoleaf: AsyncMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the first tap on a panel creates its entity and fires a single press."""
    assert hass.states.get(PANEL_ENTITY_ID) is None
    state_changes = async_capture_events(hass, EVENT_STATE_CHANGED)

    await touch(hass, mock_nanoleaf, SINGLE_TAP)

    # The tap comes after the entity's first state, so triggers on it see a change.
    panel_changes = [
        change.data
        for change in state_changes
        if change.data["entity_id"] == PANEL_ENTITY_ID
    ]
    assert len(panel_changes) == 2
    assert panel_changes[0]["old_state"] is None
    assert panel_changes[1]["old_state"] is not None

    state = hass.states.get(PANEL_ENTITY_ID)
    assert state is not None
    assert state.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE)
    assert (
        state.attributes[EventEntityStateAttribute.EVENT_TYPE]
        == ButtonEventType.SINGLE_PRESS
    )
    assert state.attributes[EventEntityCapabilityAttribute.EVENT_TYPES] == [
        ButtonEventType.SINGLE_PRESS
    ]
    assert state.attributes[ATTR_DEVICE_CLASS] == EventDeviceClass.BUTTON
    assert state.attributes[ATTR_FRIENDLY_NAME] == f"Nanoleaf Panel {PANEL_ID}"
    assert EventEntityStateAttribute.PRESS_COUNT not in state.attributes
    entity_entry = entity_registry.async_get(PANEL_ENTITY_ID)
    assert entity_entry is not None
    assert entity_entry.unique_id == PANEL_UNIQUE_ID

    # The device-level entity keeps receiving every gesture.
    gesture_state = hass.states.get(GESTURE_ENTITY_ID)
    assert gesture_state is not None
    assert (
        gesture_state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "single_tap"
    )


@pytest.mark.usefixtures("setup_touch_panels")
async def test_double_tap_stays_on_device_entity(
    hass: HomeAssistant,
    mock_nanoleaf: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a double tap fires no panel entity and creates none."""
    await touch(hass, mock_nanoleaf, SINGLE_TAP)
    tapped_state = hass.states.get(PANEL_ENTITY_ID)

    await touch(hass, mock_nanoleaf, DOUBLE_TAP)
    await touch(hass, mock_nanoleaf, DOUBLE_TAP, panel_id=OTHER_PANEL_ID)

    assert hass.states.get(PANEL_ENTITY_ID) == tapped_state
    assert hass.states.get(OTHER_PANEL_ENTITY_ID) is None
    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert [entry.unique_id for entry in entries if entry.domain == Platform.EVENT] == [
        "ABCDEF123456_gesture",
        PANEL_UNIQUE_ID,
    ]
    gesture_state = hass.states.get(GESTURE_ENTITY_ID)
    assert gesture_state is not None
    assert (
        gesture_state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "double_tap"
    )


@pytest.mark.usefixtures("setup_touch_panels")
async def test_tap_fires_only_its_panel(
    hass: HomeAssistant,
    mock_nanoleaf: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test each panel gets its own entity and a tap fires only that one."""
    await touch(hass, mock_nanoleaf, SINGLE_TAP)
    first_state = hass.states.get(PANEL_ENTITY_ID)
    assert first_state is not None
    await touch(hass, mock_nanoleaf, SINGLE_TAP, panel_id=OTHER_PANEL_ID)
    other_state = hass.states.get(OTHER_PANEL_ENTITY_ID)
    assert other_state is not None

    freezer.tick()
    await touch(hass, mock_nanoleaf, SINGLE_TAP)

    state = hass.states.get(PANEL_ENTITY_ID)
    assert state is not None
    assert state.state != first_state.state
    assert hass.states.get(OTHER_PANEL_ENTITY_ID) == other_state


@pytest.mark.usefixtures("setup_touch_panels")
async def test_swipe_creates_no_panel_entity(
    hass: HomeAssistant,
    mock_nanoleaf: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test swipes, which carry no panel, stay on the device-level entity."""
    await touch(hass, mock_nanoleaf, SWIPE_LEFT, panel_id=-1)

    gesture_state = hass.states.get(GESTURE_ENTITY_ID)
    assert gesture_state is not None
    assert (
        gesture_state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "swipe_left"
    )
    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert [entry.unique_id for entry in entries if entry.domain == Platform.EVENT] == [
        "ABCDEF123456_gesture"
    ]


@pytest.mark.usefixtures("setup_touch_panels")
async def test_panel_entities_restored_after_reload(
    hass: HomeAssistant,
    mock_nanoleaf: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test panel entities come back on reload before their panel is tapped."""
    await touch(hass, mock_nanoleaf, SINGLE_TAP)
    tapped_state = hass.states.get(PANEL_ENTITY_ID)
    assert tapped_state is not None

    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(PANEL_ENTITY_ID)
    assert state is not None
    assert state.state == tapped_state.state
    assert (
        state.attributes[EventEntityStateAttribute.EVENT_TYPE]
        == ButtonEventType.SINGLE_PRESS
    )

    freezer.tick()
    await touch(hass, mock_nanoleaf, SINGLE_TAP)

    state = hass.states.get(PANEL_ENTITY_ID)
    assert state is not None
    assert state.state != tapped_state.state


@pytest.mark.usefixtures("setup_touch_panels")
async def test_disabled_panel_entity_ignores_taps(
    hass: HomeAssistant,
    mock_nanoleaf: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a tap on a panel whose entity is disabled creates and fires nothing."""
    await touch(hass, mock_nanoleaf, SINGLE_TAP)
    entity_registry.async_update_entity(
        PANEL_ENTITY_ID, disabled_by=er.RegistryEntryDisabler.USER
    )
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(PANEL_ENTITY_ID) is None

    await touch(hass, mock_nanoleaf, SINGLE_TAP)

    assert hass.states.get(PANEL_ENTITY_ID) is None
    entity_entry = entity_registry.async_get(PANEL_ENTITY_ID)
    assert entity_entry is not None
    assert entity_entry.disabled_by is er.RegistryEntryDisabler.USER
    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert [entry.unique_id for entry in entries if entry.domain == Platform.EVENT] == [
        "ABCDEF123456_gesture",
        PANEL_UNIQUE_ID,
    ]


@pytest.mark.usefixtures("setup_touch_panels")
async def test_deleted_panel_entity_returns_on_tap(
    hass: HomeAssistant,
    mock_nanoleaf: AsyncMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a panel whose entity was deleted gets a new one on its next tap."""
    await touch(hass, mock_nanoleaf, SINGLE_TAP)
    entity_registry.async_remove(PANEL_ENTITY_ID)
    await hass.async_block_till_done()
    assert hass.states.get(PANEL_ENTITY_ID) is None

    await touch(hass, mock_nanoleaf, SINGLE_TAP)

    state = hass.states.get(PANEL_ENTITY_ID)
    assert state is not None
    assert (
        state.attributes[EventEntityStateAttribute.EVENT_TYPE]
        == ButtonEventType.SINGLE_PRESS
    )
    entity_entry = entity_registry.async_get(PANEL_ENTITY_ID)
    assert entity_entry is not None
    assert entity_entry.unique_id == PANEL_UNIQUE_ID
