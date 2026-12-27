"""Test the Sunricher DALI event platform."""

from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from PySrDaliGateway import CallbackEventType
from PySrDaliGateway.types import PanelEventType, PanelStatus
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    SnapshotAssertion,
    snapshot_platform,
)

from homeassistant.components.event import ButtonEventType, EventEntityStateAttribute
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, Platform
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event

from . import find_device_listener, trigger_availability_callback

TEST_BUTTON_1_ENTITY_ID = "event.2_key_panel_0000_30_button_1"
TEST_BUTTON_2_ENTITY_ID = "event.2_key_panel_0000_30_button_2"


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


@pytest.mark.usefixtures("init_integration")
async def test_setup_entry(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_panel_device: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test async_setup_entry creates button event entities without polling."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)
    mock_panel_device.read_status.assert_not_called()


@pytest.mark.parametrize(
    ("dev_type", "expected_button_count"),
    [
        pytest.param("0302", 2, id="2_key_panel"),
        pytest.param("0304", 4, id="4_key_panel"),
        pytest.param("0306", 6, id="6_key_panel"),
        pytest.param("0308", 8, id="8_key_panel"),
        pytest.param("0300", 0, id="rotary_panel_ignored"),
    ],
)
@pytest.mark.usefixtures("mock_gateway")
async def test_panel_models(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_panel_device: MagicMock,
    dev_type: str,
    expected_button_count: int,
) -> None:
    """Test supported 2/4/6/8-key panels create per-button entities and ignore rotary panels."""
    mock_panel_device.dev_type = dev_type
    mock_config_entry.add_to_hass(hass)

    with patch("homeassistant.components.sunricher_dali._PLATFORMS", [Platform.EVENT]):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert [entry.unique_id for entry in entries] == [
        f"{mock_panel_device.unique_id}_button_{i}"
        for i in range(1, expected_button_count + 1)
    ]


@pytest.mark.parametrize(
    ("panel_event_type", "expected_event_type", "expected_press_count"),
    [
        pytest.param(
            PanelEventType.PRESS, ButtonEventType.SINGLE_PRESS, None, id="press"
        ),
        pytest.param(
            PanelEventType.DOUBLE_PRESS,
            ButtonEventType.MULTI_PRESS,
            2,
            id="double_press",
        ),
        pytest.param(
            PanelEventType.HOLD, ButtonEventType.LONG_PRESS_START, None, id="hold"
        ),
        pytest.param(
            PanelEventType.RELEASE,
            ButtonEventType.LONG_PRESS_END,
            None,
            id="release",
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_panel_button_events(
    hass: HomeAssistant,
    mock_panel_device: MagicMock,
    panel_event_type: PanelEventType,
    expected_event_type: ButtonEventType,
    expected_press_count: int | None,
) -> None:
    """Test panel events map to ButtonEventType and isolate sibling buttons."""
    panel_callback = find_device_listener(
        mock_panel_device, CallbackEventType.PANEL_STATUS
    )

    panel_callback(_make_panel_status(2, panel_event_type))
    await hass.async_block_till_done()

    state = hass.states.get(TEST_BUTTON_2_ENTITY_ID)
    assert state is not None
    assert state.state != STATE_UNKNOWN
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == expected_event_type
    assert (
        state.attributes.get(EventEntityStateAttribute.PRESS_COUNT)
        == expected_press_count
    )

    sibling_state = hass.states.get(TEST_BUTTON_1_ENTITY_ID)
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

    state = hass.states.get(TEST_BUTTON_1_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNKNOWN


@pytest.mark.usefixtures("init_integration")
async def test_rapid_consecutive_events_preserved_in_order(
    hass: HomeAssistant,
    mock_panel_device: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test rapid repeated presses and hold/release arrive in order without drops."""
    freezer.move_to("2026-01-01T00:00:00+00:00")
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
                new_state.attributes.get(EventEntityStateAttribute.PRESS_COUNT),
            )
        )

    async_track_state_change_event(hass, TEST_BUTTON_1_ENTITY_ID, _record_button_1)
    async_track_state_change_event(hass, TEST_BUTTON_2_ENTITY_ID, _record_button_2)

    panel_callback(_make_panel_status(1, PanelEventType.PRESS))
    panel_callback(_make_panel_status(1, PanelEventType.PRESS))
    panel_callback(_make_panel_status(1, PanelEventType.HOLD))
    panel_callback(_make_panel_status(1, PanelEventType.RELEASE))
    panel_callback(_make_panel_status(2, PanelEventType.DOUBLE_PRESS))
    await hass.async_block_till_done()

    assert button_1_events == [
        ("2026-01-01T00:00:00.000+00:00", ButtonEventType.SINGLE_PRESS),
        ("2026-01-01T00:00:00.001+00:00", ButtonEventType.SINGLE_PRESS),
        ("2026-01-01T00:00:00.002+00:00", ButtonEventType.LONG_PRESS_START),
        ("2026-01-01T00:00:00.003+00:00", ButtonEventType.LONG_PRESS_END),
    ]
    assert button_2_events == [(ButtonEventType.MULTI_PRESS, 2)]


@pytest.mark.usefixtures("init_integration")
async def test_availability(
    hass: HomeAssistant,
    mock_panel_device: MagicMock,
) -> None:
    """Test availability changes are reflected in panel button event entities."""
    trigger_availability_callback(mock_panel_device, False)
    await hass.async_block_till_done()

    state = hass.states.get(TEST_BUTTON_1_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    trigger_availability_callback(mock_panel_device, True)
    await hass.async_block_till_done()

    state = hass.states.get(TEST_BUTTON_1_ENTITY_ID)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE
