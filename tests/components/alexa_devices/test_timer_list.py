"""Tests for the Alexa Devices timer list platform."""

from copy import deepcopy
from unittest.mock import AsyncMock, patch

from aioamazondevices.const.schedules import TIMER_STATUS_PAUSED, TIMER_STATUS_RUNNING
from aioamazondevices.structures import AmazonTimer
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration
from .const import (
    TEST_DEVICE_1_SN,
    TEST_TIMER_PAUSED_ID,
    TEST_TIMER_RUNNING_ID,
    TEST_TIMERS,
)

ENTITY_ID = "timer_list.echo_test_timers"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    with patch(
        "homeassistant.components.alexa_devices.PLATFORMS", [Platform.TIMER_LIST]
    ):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_timer_list_state(
    hass: HomeAssistant,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the timer list state counts the running timers."""
    await setup_integration(hass, mock_config_entry)

    # One running and one paused timer -> one active
    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == "1"


@pytest.mark.freeze_time("2023-10-01 07:05:00+00:00")
async def test_timer_list_pushed_events(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test timer changes pushed by the Amazon API are mirrored as events."""
    await setup_integration(hass, mock_config_entry)

    ws_client = await hass_ws_client(hass)
    await ws_client.send_json_auto_id(
        {"type": "timer_list/item/subscribe", "entity_id": ENTITY_ID}
    )
    msg = await ws_client.receive_json()
    assert msg["success"]

    # The two already-running timers arrive as the initial snapshot
    msg = await ws_client.receive_json()
    assert msg["event"]["type"] == "timers"
    assert {timer["timer_id"] for timer in msg["event"]["timers"]} == {
        TEST_TIMER_RUNNING_ID,
        TEST_TIMER_PAUSED_ID,
    }

    event_handler = mock_amazon_devices_client.on_timers_event.append.call_args.args[0]

    # Cumulative state the Amazon API reports, mutated step by step
    timers = deepcopy(TEST_TIMERS)
    running = timers[TEST_DEVICE_1_SN][0]

    # Pause the running timer
    running.status = TIMER_STATUS_PAUSED
    running.finishes_at = None
    running.remaining_duration = 60
    await event_handler(deepcopy(timers))
    msg = await ws_client.receive_json()
    assert msg["event"]["event_type"] == "paused"
    assert msg["event"]["timer"]["timer_id"] == TEST_TIMER_RUNNING_ID

    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == "0"

    # Resume the timer
    running.status = TIMER_STATUS_RUNNING
    running.finishes_at = TEST_TIMERS[TEST_DEVICE_1_SN][0].finishes_at
    running.remaining_duration = None
    await event_handler(deepcopy(timers))
    msg = await ws_client.receive_json()
    assert msg["event"]["event_type"] == "unpaused"
    assert msg["event"]["timer"]["timer_id"] == TEST_TIMER_RUNNING_ID

    # Add five minutes to the running timer
    running.finishes_at = running.finishes_at.replace(minute=15)
    await event_handler(deepcopy(timers))
    msg = await ws_client.receive_json()
    assert msg["event"]["event_type"] == "time_changed"
    assert msg["event"]["delta"] == 300.0

    # A new timer appears
    timers[TEST_DEVICE_1_SN].append(
        AmazonTimer(
            id="timer_new_id",
            status=TIMER_STATUS_RUNNING,
            label="Tea",
            original_duration=180,
            created_at=running.created_at,
            finishes_at=running.finishes_at,
            remaining_duration=None,
        )
    )
    await event_handler(deepcopy(timers))
    msg = await ws_client.receive_json()
    assert msg["event"]["event_type"] == "created"
    assert msg["event"]["timer"]["timer_id"] == "timer_new_id"

    # Amazon drops finished and cancelled timers, surfaced as removed
    await event_handler({TEST_DEVICE_1_SN: []})
    removed = [
        (await ws_client.receive_json())["event"]["event_type"] for _ in range(3)
    ]
    assert removed == ["removed", "removed", "removed"]

    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == "0"


async def test_timer_list_not_created_without_notifications(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_amazon_devices_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test no timer list is created for a device without notification support."""
    device = deepcopy(mock_amazon_devices_client.get_devices_data.return_value)
    device[TEST_DEVICE_1_SN].notifications_supported = False
    mock_amazon_devices_client.get_devices_data.return_value = device

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(ENTITY_ID) is None
