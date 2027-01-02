"""Test the SFR Box events."""

from collections.abc import Generator
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    async_capture_events,
    async_fire_time_changed,
    snapshot_platform,
)
from sfrbox_api.exceptions import SFRBoxError
from sfrbox_api.models import VoipCallHistoryCall, VoipCallHistoryList
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.event import EventEntityStateAttribute
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import (
    EVENT_STATE_CHANGED,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

ENTITY_ID = "event.sfr_box_voip_call_history"

# Newest first, to check that the calls are sorted
NEW_CALLS = VoipCallHistoryList(
    calls=[
        VoipCallHistoryCall(
            type="voip",
            direction="incoming",
            number="0234567890",
            length=10,
            date=1774309800,
        ),
        VoipCallHistoryCall(
            type="voip",
            direction="incoming",
            number="0123456789",
            length=10,
            date=1774309700,
        ),
    ]
)

pytestmark = pytest.mark.usefixtures(
    "system_get_info",
    "dsl_get_info",
    "voip_get_info",
    "voip_get_call_history_list",
    "wan_get_info",
)


@pytest.fixture(autouse=True)
def override_platforms() -> Generator[None]:
    """Override PLATFORMS."""
    with (
        patch("homeassistant.components.sfr_box.PLATFORMS", [Platform.EVENT]),
        patch("homeassistant.components.sfr_box.coordinator.SFRBox.authenticate"),
    ):
        yield


async def test_events(
    hass: HomeAssistant,
    config_entry_with_auth: ConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test for SFR Box events."""
    await hass.config_entries.async_setup(config_entry_with_auth.entry_id)
    await hass.async_block_till_done()

    await snapshot_platform(
        hass, entity_registry, snapshot, config_entry_with_auth.entry_id
    )


@pytest.mark.freeze_time("2026-01-01 12:00:00+00:00")
async def test_events_trigger_on_coordinator_update(
    hass: HomeAssistant,
    config_entry_with_auth: ConfigEntry,
    freezer: FrozenDateTimeFactory,
    voip_get_call_history_list: AsyncMock,
) -> None:
    """Test that new calls are detected through coordinator polling."""
    await hass.config_entries.async_setup(config_entry_with_auth.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_UNKNOWN

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_UNKNOWN

    outgoing_call = VoipCallHistoryCall(
        type="voip",
        direction="outgoing",
        number="0123456789",
        length=120,
        date=1774309700,
    )
    voip_get_call_history_list.return_value = VoipCallHistoryList(calls=[outgoing_call])
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == "2026-01-01T12:02:00.000+00:00"
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "outgoing"
    assert state.attributes["type"] == "voip"
    assert state.attributes["direction"] == "outgoing"
    assert state.attributes["number"] == "0123456789"
    assert state.attributes["length"] == 120
    assert state.attributes["date"] == 1774309700

    voip_get_call_history_list.return_value = VoipCallHistoryList(
        calls=[
            outgoing_call,
            VoipCallHistoryCall(
                type="voip",
                direction="incoming",
                number="0234567890",
                length=-1,
                date=1774309800,
            ),
        ]
    )
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == "2026-01-01T12:03:00.000+00:00"
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "missed"
    assert state.attributes["type"] == "voip"
    assert state.attributes["direction"] == "incoming"
    assert state.attributes["number"] == "0234567890"
    assert state.attributes["length"] == -1
    assert state.attributes["date"] == 1774309800


async def test_multiple_new_calls(
    hass: HomeAssistant,
    config_entry_with_auth: ConfigEntry,
    freezer: FrozenDateTimeFactory,
    voip_get_call_history_list: AsyncMock,
) -> None:
    """Test that each new call is recorded, from oldest to newest."""
    await hass.config_entries.async_setup(config_entry_with_auth.entry_id)
    await hass.async_block_till_done()

    state_changes = async_capture_events(hass, EVENT_STATE_CHANGED)
    voip_get_call_history_list.return_value = NEW_CALLS
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert [
        event.data["new_state"].attributes["number"] for event in state_changes
    ] == ["0123456789", "0234567890"]


async def test_new_calls_after_unavailable(
    hass: HomeAssistant,
    config_entry_with_auth: ConfigEntry,
    freezer: FrozenDateTimeFactory,
    voip_get_call_history_list: AsyncMock,
) -> None:
    """Test that the entity recovers before new calls are recorded."""
    await hass.config_entries.async_setup(config_entry_with_auth.entry_id)
    await hass.async_block_till_done()

    voip_get_call_history_list.side_effect = SFRBoxError
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    state_changes = async_capture_events(hass, EVENT_STATE_CHANGED)
    voip_get_call_history_list.side_effect = None
    voip_get_call_history_list.return_value = NEW_CALLS
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Triggers ignore the first change, as it comes from unavailable
    assert [
        event.data["new_state"].attributes.get("number") for event in state_changes
    ] == [None, "0123456789", "0234567890"]


async def test_availability_without_calls(
    hass: HomeAssistant,
    config_entry_with_auth: ConfigEntry,
    freezer: FrozenDateTimeFactory,
    voip_get_call_history_list: AsyncMock,
) -> None:
    """Test that availability is updated when the call history is empty."""
    voip_get_call_history_list.return_value = VoipCallHistoryList(calls=[])
    await hass.config_entries.async_setup(config_entry_with_auth.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_UNKNOWN

    voip_get_call_history_list.side_effect = SFRBoxError
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    voip_get_call_history_list.side_effect = None
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_UNKNOWN


async def test_initial_failure(
    hass: HomeAssistant,
    config_entry_with_auth: ConfigEntry,
    freezer: FrozenDateTimeFactory,
    voip_get_call_history_list: AsyncMock,
) -> None:
    """Test that a failure at startup does not block the setup."""
    voip_get_call_history_list.side_effect = SFRBoxError
    await hass.config_entries.async_setup(config_entry_with_auth.entry_id)
    await hass.async_block_till_done()
    assert config_entry_with_auth.state is ConfigEntryState.LOADED
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    # The first calls received are not new
    voip_get_call_history_list.side_effect = None
    voip_get_call_history_list.return_value = VoipCallHistoryList(
        calls=NEW_CALLS.calls[1:]
    )
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == STATE_UNKNOWN

    state_changes = async_capture_events(hass, EVENT_STATE_CHANGED)
    voip_get_call_history_list.return_value = NEW_CALLS
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert [
        event.data["new_state"].attributes["number"] for event in state_changes
    ] == ["0234567890"]
