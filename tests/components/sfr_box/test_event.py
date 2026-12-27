"""Test the SFR Box events."""

from collections.abc import Generator
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed, snapshot_platform
from sfrbox_api.models import VoipCallHistoryCall, VoipCallHistoryList
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.event import EventEntityStateAttribute
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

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

    entity_id = "event.sfr_box_voip_call_history"
    assert hass.states.get(entity_id).state == STATE_UNKNOWN

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNKNOWN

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
    state = hass.states.get(entity_id)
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
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "2026-01-01T12:03:00.000+00:00"
    assert state.attributes[EventEntityStateAttribute.EVENT_TYPE] == "missed"
    assert state.attributes["type"] == "voip"
    assert state.attributes["direction"] == "incoming"
    assert state.attributes["number"] == "0234567890"
    assert state.attributes["length"] == -1
    assert state.attributes["date"] == 1774309800
