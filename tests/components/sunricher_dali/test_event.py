"""Test the Sunricher DALI event platform."""

from unittest.mock import MagicMock

from PySrDaliGateway import CallbackEventType
from PySrDaliGateway.types import PanelEventType, PanelStatus
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    SnapshotAssertion,
    snapshot_platform,
)

from homeassistant.components.event import (
    ATTR_PRESS_COUNT,
    ButtonEventType,
    EventEntityStateAttribute,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event

from . import find_device_listener, trigger_availability_callback

TEST_6_KEY_BUTTON_1_ENTITY_ID = "event.6_key_panel_0000_32_button_1"
TEST_6_KEY_BUTTON_2_ENTITY_ID = "event.6_key_panel_0000_32_button_2"


@pytest.fixture
def mock_devices(mock_panel_device: MagicMock) -> list[MagicMock]:
    """Override mock_devices to use a panel device only."""
    return [mock_panel_device]


@pytest.fixture
def platforms() -> list[Platform]:
    """Fixture to specify which platforms to test."""
    return [Platform.EVENT]


def _make_panel_status(key_no: int, event_type: PanelEventType) -> PanelStatus:
    """Build a PanelStatus callback payload."""
    return {
        "event_name": f"button_{key_no}_{event_type.value}",
        "key_no": key_no,
        "event_type": event_type,
        "rotate_value": None,
    }


@pytest.mark.parametrize(
    "panel_dev_type",
    [
        pytest.param("0302", id="2_key_panel"),
        pytest.param("0304", id="4_key_panel"),
        pytest.param("0306", id="6_key_panel"),
        pytest.param("0308", id="8_key_panel"),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_setup_entry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_panel_device: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test async_setup_entry creates one event entity per button for 2/4/6/8-key panels."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)
    mock_panel_device.read_status.assert_not_called()


@pytest.mark.parametrize("panel_dev_type", [pytest.param("0300", id="rotary_panel")])
@pytest.mark.usefixtures("init_integration")
async def test_rotary_panel_ignored(
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test rotary knob panels (0300) do not create button event entities."""
    assert (
        er.async_entries_for_config_entry(entity_registry, mock_config_entry.entry_id)
        == []
    )


@pytest.mark.parametrize(
    (
        "panel_dev_type",
        "key_no",
        "entity_id",
        "sibling_entity_id",
        "panel_event_type",
        "expected_event_type",
        "expected_press_count",
    ),
    [
        pytest.param(
            "0302",
            2,
            "event.2_key_panel_0000_30_button_2",
            "event.2_key_panel_0000_30_button_1",
            PanelEventType.PRESS,
            ButtonEventType.SINGLE_PRESS,
            None,
            id="2_key_press",
        ),
        pytest.param(
            "0304",
            4,
            "event.4_key_panel_0000_31_button_4",
            "event.4_key_panel_0000_31_button_1",
            PanelEventType.DOUBLE_PRESS,
            ButtonEventType.MULTI_PRESS,
            2,
            id="4_key_double_press",
        ),
        pytest.param(
            "0306",
            6,
            "event.6_key_panel_0000_32_button_6",
            TEST_6_KEY_BUTTON_1_ENTITY_ID,
            PanelEventType.HOLD,
            ButtonEventType.LONG_PRESS_START,
            None,
            id="6_key_hold",
        ),
        pytest.param(
            "0308",
            8,
            "event.8_key_panel_0000_33_button_8",
            "event.8_key_panel_0000_33_button_1",
            PanelEventType.RELEASE,
            ButtonEventType.LONG_PRESS_END,
            None,
            id="8_key_release",
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_panel_button_events(
    hass: HomeAssistant,
    mock_panel_device: MagicMock,
    key_no: int,
    entity_id: str,
    sibling_entity_id: str,
    panel_event_type: PanelEventType,
    expected_event_type: ButtonEventType,
    expected_press_count: int | None,
) -> None:
    """Test panel events map to standard ButtonEventType and target only the matching button."""
    panel_callback = find_device_listener(
        mock_panel_device, CallbackEventType.PANEL_STATUS
    )

    panel_callback(_make_panel_status(key_no, panel_event_type))
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state != STATE_UNKNOWN
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == expected_event_type
    assert state.attributes.get(ATTR_PRESS_COUNT) == expected_press_count

    sibling_state = hass.states.get(sibling_entity_id)
    assert sibling_state is not None
    assert sibling_state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("key_no", "panel_event_type"),
    [
        pytest.param(1, PanelEventType.ROTATE, id="unsupported_rotate"),
        pytest.param(99, PanelEventType.PRESS, id="out_of_range_key"),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_ignored_panel_events(
    hass: HomeAssistant,
    mock_panel_device: MagicMock,
    key_no: int,
    panel_event_type: PanelEventType,
) -> None:
    """Test unsupported event types and out-of-range button numbers are ignored."""
    panel_callback = find_device_listener(
        mock_panel_device, CallbackEventType.PANEL_STATUS
    )

    panel_callback(_make_panel_status(key_no, panel_event_type))
    await hass.async_block_till_done()

    state = hass.states.get(TEST_6_KEY_BUTTON_1_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNKNOWN


@pytest.mark.usefixtures("init_integration")
async def test_rapid_consecutive_events_preserved_in_order(
    hass: HomeAssistant,
    mock_panel_device: MagicMock,
) -> None:
    """Test rapid repeated presses and hold/release arrive in order without drops."""
    panel_callback = find_device_listener(
        mock_panel_device, CallbackEventType.PANEL_STATUS
    )

    button_1_events: list[tuple[str, str | None]] = []
    button_2_events: list[tuple[str | None, int | None]] = []

    @callback
    def _record_button_1(event: Event[EventStateChangedData]) -> None:
        new_state = event.data["new_state"]
        assert new_state is not None
        button_1_events.append(
            (
                new_state.state,
                new_state.attributes[EventEntityStateAttribute.EVENT_TYPE],
            )
        )

    @callback
    def _record_button_2(event: Event[EventStateChangedData]) -> None:
        new_state = event.data["new_state"]
        assert new_state is not None
        button_2_events.append(
            (
                new_state.attributes[EventEntityStateAttribute.EVENT_TYPE],
                new_state.attributes.get(ATTR_PRESS_COUNT),
            )
        )

    async_track_state_change_event(
        hass, TEST_6_KEY_BUTTON_1_ENTITY_ID, _record_button_1
    )
    async_track_state_change_event(
        hass, TEST_6_KEY_BUTTON_2_ENTITY_ID, _record_button_2
    )

    panel_callback(_make_panel_status(1, PanelEventType.PRESS))
    panel_callback(_make_panel_status(1, PanelEventType.PRESS))
    panel_callback(_make_panel_status(1, PanelEventType.HOLD))
    panel_callback(_make_panel_status(1, PanelEventType.RELEASE))
    panel_callback(_make_panel_status(2, PanelEventType.DOUBLE_PRESS))
    await hass.async_block_till_done()

    assert [event_type for _, event_type in button_1_events] == [
        ButtonEventType.SINGLE_PRESS,
        ButtonEventType.SINGLE_PRESS,
        ButtonEventType.LONG_PRESS_START,
        ButtonEventType.LONG_PRESS_END,
    ]
    assert len({timestamp for timestamp, _ in button_1_events}) == 4
    assert button_2_events == [(ButtonEventType.MULTI_PRESS, 2)]


@pytest.mark.usefixtures("init_integration")
async def test_availability(
    hass: HomeAssistant,
    mock_panel_device: MagicMock,
) -> None:
    """Test availability changes are reflected in panel button event entities."""
    trigger_availability_callback(mock_panel_device, False)
    await hass.async_block_till_done()

    state = hass.states.get(TEST_6_KEY_BUTTON_1_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    trigger_availability_callback(mock_panel_device, True)
    await hass.async_block_till_done()

    state = hass.states.get(TEST_6_KEY_BUTTON_1_ENTITY_ID)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE


@pytest.mark.usefixtures("mock_gateway")
async def test_unload_unregisters_listeners(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_panel_device: MagicMock,
) -> None:
    """Test unloading the config entry unregisters all panel listeners."""
    unsub_callbacks: list[MagicMock] = []

    def _register_listener(*_args: object) -> MagicMock:
        unsub = MagicMock()
        unsub_callbacks.append(unsub)
        return unsub

    mock_panel_device.register_listener.side_effect = _register_listener
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert len(unsub_callbacks) == 12

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    for unsub in unsub_callbacks:
        unsub.assert_called_once()
