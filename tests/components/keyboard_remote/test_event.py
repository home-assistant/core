"""Tests for the Keyboard Remote event platform."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.event import ButtonEventType, EventEntityStateAttribute
from homeassistant.components.keyboard_remote.const import (
    CONF_KEYS,
    DOMAIN,
    EVENT_KEYBOARD_REMOTE_COMMAND_RECEIVED,
    KEY_VALUE,
)
from homeassistant.const import EVENT_STATE_CHANGED, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import (
    BTN_A,
    FAKE_DEVICE_NAME,
    FAKE_DEVICE_PATH,
    FAKE_DEVICE_REAL_PATH,
    KEY_A,
    KEY_PLAYPAUSE,
    UNNAMED_KEY,
    FakeInput,
)

KEY_A_ENTITY_ID = "event.test_keyboard_key_a"
KEY_PLAYPAUSE_ENTITY_ID = "event.test_keyboard_key_playpause"

KEY_DOWN = KEY_VALUE["key_down"]
KEY_HOLD = KEY_VALUE["key_hold"]
KEY_UP = KEY_VALUE["key_up"]


@pytest.fixture
def mock_config_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> MockConfigEntry:
    """Select keys of the keyboard to get an event entity."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={
            **mock_config_entry.options,
            CONF_KEYS: [str(KEY_A), str(KEY_PLAYPAUSE), str(BTN_A), str(UNNAMED_KEY)],
        },
    )
    return mock_config_entry


@pytest.fixture
async def kbd(
    hass: HomeAssistant, fake_input: FakeInput, mock_config_entry: MockConfigEntry
) -> MagicMock:
    """Set up the entry with its keyboard connected."""
    kbd = fake_input.add(FAKE_DEVICE_REAL_PATH, FAKE_DEVICE_NAME, link=FAKE_DEVICE_PATH)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await fake_input.settle()
    return kbd


@pytest.mark.usefixtures("kbd")
async def test_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test each selected key gets an event entity on the keyboard's device."""
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, mock_config_entry.entry_id), mock_config_entry.entry_id
        )
        == snapshot
    )
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("key_events", "expected_event_types"),
    [
        pytest.param(
            [(KEY_A, KEY_DOWN), (KEY_A, KEY_UP)],
            [ButtonEventType.PRESS_START, ButtonEventType.PRESS_END],
            id="press_and_release",
        ),
        pytest.param(
            [(KEY_A, KEY_DOWN), (KEY_A, KEY_HOLD), (KEY_A, KEY_HOLD), (KEY_A, KEY_UP)],
            [ButtonEventType.PRESS_START, ButtonEventType.PRESS_END],
            id="autorepeat_ignored",
        ),
        pytest.param(
            [(KEY_PLAYPAUSE, KEY_DOWN), (KEY_PLAYPAUSE, KEY_UP)],
            [],
            id="other_key_ignored",
        ),
    ],
)
async def test_key_event_mapping(
    hass: HomeAssistant,
    fake_input: FakeInput,
    kbd: MagicMock,
    key_events: list[tuple[int, int]],
    expected_event_types: list[ButtonEventType],
) -> None:
    """Test key events are mapped to standard button event types."""
    state_changes = async_capture_events(hass, EVENT_STATE_CHANGED)

    for code, value in key_events:
        await fake_input.press(kbd, code, value)

    assert [
        event.data["new_state"].attributes[EventEntityStateAttribute.EVENT_TYPE]
        for event in state_changes
        if event.data["entity_id"] == KEY_A_ENTITY_ID
    ] == expected_event_types


async def test_key_types_only_filter_bus_events(
    hass: HomeAssistant, fake_input: FakeInput, kbd: MagicMock
) -> None:
    """Test the key types option leaves the entity's event types alone.

    The entry only listens for key_up, yet the entity reports the press too.
    """
    commands = async_capture_events(hass, EVENT_KEYBOARD_REMOTE_COMMAND_RECEIVED)

    await fake_input.press(kbd, KEY_A, KEY_DOWN)

    assert commands == []
    state = hass.states.get(KEY_A_ENTITY_ID)
    assert state is not None
    assert (
        state.attributes[EventEntityStateAttribute.EVENT_TYPE]
        == ButtonEventType.PRESS_START
    )

    await fake_input.press(kbd, KEY_A, KEY_UP)

    assert [command.data["type"] for command in commands] == ["key_up"]


async def test_available_while_connected(
    hass: HomeAssistant, fake_input: FakeInput, mock_config_entry: MockConfigEntry
) -> None:
    """Test the entities are only available while the keyboard is connected."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await fake_input.settle()

    state = hass.states.get(KEY_A_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    await fake_input.plug(
        FAKE_DEVICE_REAL_PATH, FAKE_DEVICE_NAME, link=FAKE_DEVICE_PATH
    )

    state = hass.states.get(KEY_A_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNKNOWN

    await fake_input.unplug(FAKE_DEVICE_REAL_PATH)

    state = hass.states.get(KEY_A_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("kbd")
async def test_deselected_key_entity_is_removed(
    hass: HomeAssistant,
    fake_input: FakeInput,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test deselecting a key in the options removes its entity."""
    assert entity_registry.async_get(KEY_PLAYPAUSE_ENTITY_ID) is not None

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={**mock_config_entry.options, CONF_KEYS: [str(KEY_A)]},
    )
    await fake_input.settle()

    assert entity_registry.async_get(KEY_PLAYPAUSE_ENTITY_ID) is None
    assert hass.states.get(KEY_PLAYPAUSE_ENTITY_ID) is None
    assert hass.states.get(KEY_A_ENTITY_ID) is not None
