"""Test ESPHome timer lists."""

from datetime import timedelta
from typing import Any
from unittest.mock import ANY, AsyncMock, call, patch

from aioesphomeapi import (
    APIClient,
    APIConnectionError,
    APIVersion,
    DeviceInfo,
    VoiceAssistantFeature,
    VoiceAssistantTimerEventType,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache_with_extra_data,
)

from homeassistant.components import voice_support
from homeassistant.components.esphome.assist_satellite import EsphomeAssistSatellite
from homeassistant.components.esphome.const import DOMAIN
from homeassistant.components.timer_list import DOMAIN as TIMER_LIST_DOMAIN
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, Platform, TargetKey
from homeassistant.core import CoreState, HomeAssistant, State
from homeassistant.helpers import device_registry as dr, entity_registry as er, intent

from .common import get_satellite_entity
from .conftest import (
    MockESPHomeDevice,
    MockESPHomeDeviceType,
    reconnect_with_updated_entity_info,
)

TIMER_FLAGS = VoiceAssistantFeature.VOICE_ASSISTANT | VoiceAssistantFeature.TIMERS
STARTED = VoiceAssistantTimerEventType.VOICE_ASSISTANT_TIMER_STARTED
UPDATED = VoiceAssistantTimerEventType.VOICE_ASSISTANT_TIMER_UPDATED
CANCELLED = VoiceAssistantTimerEventType.VOICE_ASSISTANT_TIMER_CANCELLED
FINISHED = VoiceAssistantTimerEventType.VOICE_ASSISTANT_TIMER_FINISHED
# How many finished and cancelled timers a timer list keeps
MAX_ARCHIVED_TIMERS = 10


AUDIO_TRANSPORTS = pytest.mark.parametrize(
    "timer_flags",
    [
        pytest.param(TIMER_FLAGS, id="udp"),
        pytest.param(TIMER_FLAGS | VoiceAssistantFeature.API_AUDIO, id="api_audio"),
    ],
)


@pytest.fixture
def timer_flags() -> VoiceAssistantFeature:
    """Return the voice assistant features of the satellite."""
    return TIMER_FLAGS


@pytest.fixture
async def mock_device(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
    timer_flags: VoiceAssistantFeature,
) -> MockESPHomeDevice:
    """Set up an ESPHome voice satellite that supports timers."""
    device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={"voice_assistant_feature_flags": timer_flags},
    )
    await hass.async_block_till_done()
    return device


def _timer_list_entity_id(hass: HomeAssistant, device: MockESPHomeDevice) -> str | None:
    """Return the entity id of the device's timer list."""
    return er.async_get(hass).async_get_entity_id(
        Platform.TIMER_LIST, DOMAIN, f"{device.device_info.mac_address}-timer_list"
    )


def _device_id(hass: HomeAssistant, device: MockESPHomeDevice) -> str:
    """Return the device registry id of the ESPHome device."""
    assert device.entry.unique_id is not None
    device_entry = dr.async_get(hass).async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, device.entry.unique_id), device.entry.entry_id
    )
    assert device_entry is not None
    return device_entry.id


async def _handle(
    hass: HomeAssistant, device: MockESPHomeDevice, intent_type: str, **slots: Any
) -> None:
    """Handle a timer intent spoken on the device."""
    await intent.async_handle(
        hass,
        "test",
        intent_type,
        {name: {"value": value} for name, value in slots.items()},
        device_id=_device_id(hass, device),
    )


async def _call(hass: HomeAssistant, entity_id: str, service: str, **data: Any) -> Any:
    """Call a timer list action."""
    result = await hass.services.async_call(
        TIMER_LIST_DOMAIN,
        service,
        data,
        target={TargetKey.ENTITY_ID: entity_id},
        blocking=True,
        return_response=service in ("create_timer", "get_timers"),
    )
    return result[entity_id] if result else None


@pytest.mark.usefixtures("freezer")
async def test_voice_timer_events(
    hass: HomeAssistant, mock_client: APIClient, mock_device: MockESPHomeDevice
) -> None:
    """Test changes to a voice timer are sent to the device."""
    entity_id = _timer_list_entity_id(hass, mock_device)
    assert entity_id == "timer_list.test_timers"

    await _handle(
        hass,
        mock_device,
        intent.INTENT_START_TIMER,
        name="test timer",
        hours=1,
        minutes=2,
        seconds=3,
    )
    await _handle(hass, mock_device, intent.INTENT_INCREASE_TIMER, minutes=5)
    await _handle(hass, mock_device, intent.INTENT_PAUSE_TIMER)
    await _handle(hass, mock_device, intent.INTENT_UNPAUSE_TIMER)
    await _handle(hass, mock_device, intent.INTENT_DECREASE_TIMER, minutes=10)
    await _handle(hass, mock_device, intent.INTENT_CANCEL_TIMER)

    assert hass.states.get(entity_id).state == "0"
    assert mock_client.send_voice_assistant_timer_event.mock_calls == [
        call(STARTED, ANY, "test timer", 3723, 3723, True),
        # Added time raises the total
        call(UPDATED, ANY, "test timer", 4023, 4023, True),
        call(UPDATED, ANY, "test timer", 4023, 4023, False),
        call(UPDATED, ANY, "test timer", 4023, 4023, True),
        # Removed time does not lower it
        call(UPDATED, ANY, "test timer", 4023, 3423, True),
        call(CANCELLED, ANY, "test timer", 4023, 0, False),
    ]
    timer_ids = {
        event.args[1]
        for event in mock_client.send_voice_assistant_timer_event.mock_calls
    }
    assert len(timer_ids) == 1


@pytest.mark.usefixtures("freezer")
@pytest.mark.parametrize(
    ("duration_seconds", "expected_seconds"), [(0.4, 1), (10.2, 11)]
)
async def test_fractional_duration_timer_event(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_device: MockESPHomeDevice,
    duration_seconds: float,
    expected_seconds: int,
) -> None:
    """Round fractional durations up consistently in device timer events."""
    entity_id = _timer_list_entity_id(hass, mock_device)
    assert entity_id is not None

    result = await _call(
        hass, entity_id, "create_timer", duration={"seconds": duration_seconds}
    )

    mock_client.send_voice_assistant_timer_event.assert_called_once_with(
        STARTED, result["timer_id"], None, expected_seconds, expected_seconds, True
    )


async def test_pause_unpause_fractional_second(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_client: APIClient,
    mock_device: MockESPHomeDevice,
) -> None:
    """Keep positive remaining time visible when pausing and resuming a timer."""
    entity_id = _timer_list_entity_id(hass, mock_device)
    assert entity_id is not None
    result = await _call(hass, entity_id, "create_timer", duration={"seconds": 1})
    timer_id = result["timer_id"]
    mock_client.send_voice_assistant_timer_event.reset_mock()

    freezer.tick(timedelta(milliseconds=600))
    await _call(hass, entity_id, "pause_timer", timer_id=timer_id)
    freezer.tick(timedelta(seconds=1))
    await _call(hass, entity_id, "unpause_timer", timer_id=timer_id)

    assert mock_client.send_voice_assistant_timer_event.mock_calls == [
        call(UPDATED, timer_id, None, 1, 1, False),
        call(UPDATED, timer_id, None, 1, 1, True),
    ]


async def test_timer_finished(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_client: APIClient,
    mock_device: MockESPHomeDevice,
) -> None:
    """Test the device is told when a timer finishes, so it rings."""
    entity_id = _timer_list_entity_id(hass, mock_device)
    assert entity_id is not None
    result = await _call(hass, entity_id, "create_timer", duration={"seconds": 60})
    mock_client.send_voice_assistant_timer_event.reset_mock()

    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_client.send_voice_assistant_timer_event.assert_called_once_with(
        FINISHED, result["timer_id"], None, 60, 0, False
    )


@pytest.mark.usefixtures("freezer")
@pytest.mark.parametrize(
    ("setup_services", "expected_calls"),
    [
        pytest.param([], [call(CANCELLED, ANY, None, 60, 0, False)], id="active"),
        pytest.param(
            ["pause_timer"], [call(CANCELLED, ANY, None, 60, 0, False)], id="paused"
        ),
        pytest.param(["cancel_timer"], [], id="cancelled"),
        pytest.param(["finish_timer"], [], id="finished"),
    ],
)
async def test_remove_timer(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_device: MockESPHomeDevice,
    setup_services: list[str],
    expected_calls: list[Any],
) -> None:
    """Test removing a timer the device still shows cancels it there."""
    entity_id = _timer_list_entity_id(hass, mock_device)
    assert entity_id is not None
    result = await _call(hass, entity_id, "create_timer", duration={"seconds": 60})
    for service in setup_services:
        await _call(hass, entity_id, service, timer_id=result["timer_id"])
    mock_client.send_voice_assistant_timer_event.reset_mock()

    await _call(hass, entity_id, "remove_timer", timer_id=result["timer_id"])

    assert mock_client.send_voice_assistant_timer_event.mock_calls == expected_calls


@pytest.mark.usefixtures("freezer")
async def test_timers_kept_while_disconnected(
    hass: HomeAssistant, mock_client: APIClient, mock_device: MockESPHomeDevice
) -> None:
    """Test timers keep running while the device is disconnected."""
    entity_id = _timer_list_entity_id(hass, mock_device)
    assert entity_id is not None
    result = await _call(hass, entity_id, "create_timer", duration={"seconds": 60})
    mock_client.send_voice_assistant_timer_event.reset_mock()

    await mock_device.mock_disconnect(expected_disconnect=False)
    await hass.async_block_till_done()
    await _call(
        hass,
        entity_id,
        "add_time",
        timer_id=result["timer_id"],
        duration={"seconds": 30},
    )

    mock_client.send_voice_assistant_timer_event.assert_not_called()
    assert hass.states.get(entity_id).state == "1"

    await mock_device.mock_connect()
    await hass.async_block_till_done()
    await _call(hass, entity_id, "pause_timer", timer_id=result["timer_id"])

    assert hass.states.get(entity_id).state == "0"
    assert mock_client.send_voice_assistant_timer_event.mock_calls == [
        # The change missed while disconnected
        call(UPDATED, result["timer_id"], None, 90, 90, True),
        call(UPDATED, result["timer_id"], None, 90, 90, False),
    ]


@AUDIO_TRANSPORTS
async def test_timers_resent_on_reconnect(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_client: APIClient,
    mock_device: MockESPHomeDevice,
) -> None:
    """Test the device gets its running timers again when it reconnects."""
    entity_id = _timer_list_entity_id(hass, mock_device)
    assert entity_id is not None
    cancelled = await _call(
        hass, entity_id, "create_timer", name="cancelled", duration={"seconds": 60}
    )
    finished = await _call(
        hass, entity_id, "create_timer", name="finished", duration={"seconds": 60}
    )
    ran_out = await _call(
        hass, entity_id, "create_timer", name="ran out", duration={"seconds": 20}
    )
    removed = await _call(
        hass, entity_id, "create_timer", name="removed", duration={"seconds": 60}
    )
    paused = await _call(
        hass, entity_id, "create_timer", name="paused", duration={"seconds": 120}
    )
    kept = await _call(
        hass, entity_id, "create_timer", name="kept", duration={"seconds": 300}
    )

    await mock_device.mock_disconnect(expected_disconnect=False)
    await hass.async_block_till_done()
    await _call(hass, entity_id, "cancel_timer", timer_id=cancelled["timer_id"])
    await _call(hass, entity_id, "finish_timer", timer_id=finished["timer_id"])
    await _call(hass, entity_id, "remove_timer", timer_id=removed["timer_id"])
    await _call(hass, entity_id, "pause_timer", timer_id=paused["timer_id"])
    new = await _call(
        hass, entity_id, "create_timer", name="new", duration={"seconds": 30}
    )
    freezer.tick(timedelta(seconds=25))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    mock_client.send_voice_assistant_timer_event.reset_mock()

    await mock_device.mock_connect()
    await hass.async_block_till_done()

    assert mock_client.send_voice_assistant_timer_event.mock_calls == [
        # Ended while disconnected: the ones that ran out ring late, the
        # others are dropped without a ring
        call(CANCELLED, cancelled["timer_id"], "cancelled", 0, 0, False),
        call(FINISHED, finished["timer_id"], "finished", 60, 0, False),
        call(FINISHED, ran_out["timer_id"], "ran out", 20, 0, False),
        call(CANCELLED, removed["timer_id"], "removed", 0, 0, False),
        call(UPDATED, paused["timer_id"], "paused", 120, 120, False),
        call(UPDATED, kept["timer_id"], "kept", 300, 275, True),
        call(UPDATED, new["timer_id"], "new", 30, 5, True),
    ]

    # Only what changed is sent on the next reconnect
    await mock_device.mock_disconnect(expected_disconnect=False)
    await hass.async_block_till_done()
    mock_client.send_voice_assistant_timer_event.reset_mock()
    await mock_device.mock_connect()
    await hass.async_block_till_done()

    assert mock_client.send_voice_assistant_timer_event.mock_calls == [
        call(UPDATED, paused["timer_id"], "paused", 120, 120, False),
        call(UPDATED, kept["timer_id"], "kept", 300, 275, True),
        call(UPDATED, new["timer_id"], "new", 30, 5, True),
    ]


async def test_finished_long_ago_dropped_on_reconnect(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_client: APIClient,
    mock_device: MockESPHomeDevice,
) -> None:
    """Test a timer that ran out long before the device is back does not ring."""
    entity_id = _timer_list_entity_id(hass, mock_device)
    assert entity_id is not None
    late = await _call(
        hass, entity_id, "create_timer", name="late", duration={"seconds": 20}
    )
    too_late = await _call(
        hass, entity_id, "create_timer", name="too late", duration={"seconds": 10}
    )
    await mock_device.mock_disconnect(expected_disconnect=False)
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    freezer.tick(timedelta(minutes=15, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    mock_client.send_voice_assistant_timer_event.reset_mock()

    await mock_device.mock_connect()
    await hass.async_block_till_done()

    assert mock_client.send_voice_assistant_timer_event.mock_calls == [
        # Ran out within the limit: still rings
        call(FINISHED, late["timer_id"], "late", 20, 0, False),
        # Ran out longer ago: no longer rings
        call(CANCELLED, too_late["timer_id"], "too late", 0, 0, False),
    ]


async def test_more_missed_timers_than_archived_ring_on_reconnect(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_client: APIClient,
    mock_device: MockESPHomeDevice,
) -> None:
    """Test every timer the device missed rings, also beyond the archive limit."""
    entity_id = _timer_list_entity_id(hass, mock_device)
    assert entity_id is not None
    timer_ids = [
        (await _call(hass, entity_id, "create_timer", duration={"seconds": 10 + i}))[
            "timer_id"
        ]
        for i in range(MAX_ARCHIVED_TIMERS + 1)
    ]
    await mock_device.mock_disconnect(expected_disconnect=False)
    await hass.async_block_till_done()
    for _ in range(30):
        freezer.tick(timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    mock_client.send_voice_assistant_timer_event.reset_mock()
    result = await _call(hass, entity_id, "get_timers")
    assert [timer["timer_id"] for timer in result["timers"]] == timer_ids[1:]

    await mock_device.mock_connect()
    await hass.async_block_till_done()

    assert mock_client.send_voice_assistant_timer_event.mock_calls == [
        call(FINISHED, timer_id, None, 10 + i, 0, False)
        for i, timer_id in enumerate(timer_ids)
    ]


@pytest.mark.usefixtures("freezer")
async def test_missed_timer_removed_before_reconnect(
    hass: HomeAssistant, mock_client: APIClient, mock_device: MockESPHomeDevice
) -> None:
    """Test a finished timer the user removed before the device is back does not ring."""
    entity_id = _timer_list_entity_id(hass, mock_device)
    assert entity_id is not None
    result = await _call(hass, entity_id, "create_timer", duration={"seconds": 60})
    timer_id = result["timer_id"]
    await mock_device.mock_disconnect(expected_disconnect=False)
    await hass.async_block_till_done()
    await _call(hass, entity_id, "finish_timer", timer_id=timer_id)
    await _call(hass, entity_id, "remove_timer", timer_id=timer_id)
    mock_client.send_voice_assistant_timer_event.reset_mock()

    await mock_device.mock_connect()
    await hass.async_block_till_done()

    mock_client.send_voice_assistant_timer_event.assert_called_once_with(
        CANCELLED, timer_id, None, 0, 0, False
    )


@pytest.mark.usefixtures("freezer")
@pytest.mark.parametrize(
    "timer_flags",
    [
        TIMER_FLAGS
        | VoiceAssistantFeature.API_AUDIO
        | VoiceAssistantFeature.WAKE_WORD_AUDIO
    ],
)
async def test_not_resent_when_subscribed_again_on_same_connection(
    hass: HomeAssistant, mock_client: APIClient, mock_device: MockESPHomeDevice
) -> None:
    """Test asking the device for wake word audio does not resend its timers."""
    entity_id = _timer_list_entity_id(hass, mock_device)
    assert entity_id is not None
    await _call(hass, entity_id, "create_timer", duration={"seconds": 60})
    mock_client.send_voice_assistant_timer_event.reset_mock()
    wanted = not mock_device.voice_assistant_wake_word_audio

    with patch.object(
        EsphomeAssistSatellite,
        "_wake_word_audio_wanted",
        property(lambda _self: wanted),
    ):
        voice_support._async_wake_words_changed(hass)
        await hass.async_block_till_done()

    assert mock_device.voice_assistant_wake_word_audio is wanted
    assert mock_device.entry.runtime_data.voice_assistant_subscribed
    mock_client.send_voice_assistant_timer_event.assert_not_called()


@AUDIO_TRANSPORTS
@pytest.mark.usefixtures("freezer")
async def test_cancel_retried_after_failed_send(
    hass: HomeAssistant, mock_client: APIClient, mock_device: MockESPHomeDevice
) -> None:
    """Test a cancellation that could not be sent is sent on the next reconnect."""
    entity_id = _timer_list_entity_id(hass, mock_device)
    assert entity_id is not None
    result = await _call(hass, entity_id, "create_timer", duration={"seconds": 60})
    timer_id = result["timer_id"]
    await mock_device.mock_disconnect(expected_disconnect=False)
    await hass.async_block_till_done()
    await _call(hass, entity_id, "cancel_timer", timer_id=timer_id)

    # The connection drops again while the cancellation is being sent
    mock_client.send_voice_assistant_timer_event.reset_mock()
    mock_client.send_voice_assistant_timer_event.side_effect = APIConnectionError(
        "Connection lost"
    )
    await mock_device.mock_connect()
    await hass.async_block_till_done()
    await mock_device.mock_disconnect(expected_disconnect=False)
    await hass.async_block_till_done()

    mock_client.send_voice_assistant_timer_event.side_effect = None
    mock_client.send_voice_assistant_timer_event.reset_mock()
    await mock_device.mock_connect()
    await hass.async_block_till_done()

    mock_client.send_voice_assistant_timer_event.assert_called_once_with(
        CANCELLED, timer_id, None, 0, 0, False
    )


@AUDIO_TRANSPORTS
@pytest.mark.usefixtures("freezer")
async def test_resent_after_the_satellite_subscribes(
    hass: HomeAssistant, mock_client: APIClient, mock_device: MockESPHomeDevice
) -> None:
    """Test timers are resent only once the satellite is subscribed again.

    The firmware drops timer events from a connection that is not subscribed to
    its voice assistant, and the satellite subscribes after the device is
    available again.
    """
    entity_id = _timer_list_entity_id(hass, mock_device)
    assert entity_id is not None
    result = await _call(hass, entity_id, "create_timer", duration={"seconds": 60})
    await mock_device.mock_disconnect(expected_disconnect=False)
    await hass.async_block_till_done()
    mock_client.send_voice_assistant_timer_event.reset_mock()

    order: list[str] = []
    subscribe = mock_client.subscribe_voice_assistant

    def _subscribe(**kwargs: Any) -> Any:
        order.append("subscribe")
        return subscribe(**kwargs)

    mock_client.subscribe_voice_assistant = _subscribe
    mock_client.send_voice_assistant_timer_event.side_effect = lambda *args: (
        order.append("send")
    )

    await mock_device.mock_connect()
    await hass.async_block_till_done()

    assert order == ["subscribe", "send"]
    mock_client.send_voice_assistant_timer_event.assert_called_once_with(
        UPDATED, result["timer_id"], None, 60, 60, True
    )


@pytest.mark.usefixtures("freezer")
async def test_nothing_sent_while_not_subscribed(
    hass: HomeAssistant, mock_client: APIClient, mock_device: MockESPHomeDevice
) -> None:
    """Test changes are kept for the next subscription while not subscribed."""
    entity_id = _timer_list_entity_id(hass, mock_device)
    assert entity_id is not None
    entry_data = mock_device.entry.runtime_data
    entry_data.async_set_voice_assistant_subscribed(False)

    result = await _call(hass, entity_id, "create_timer", duration={"seconds": 60})
    mock_client.send_voice_assistant_timer_event.assert_not_called()

    entry_data.async_set_voice_assistant_subscribed(True)
    mock_client.send_voice_assistant_timer_event.assert_called_once_with(
        UPDATED, result["timer_id"], None, 60, 60, True
    )


async def test_nothing_resent_without_timers(
    hass: HomeAssistant, mock_client: APIClient, mock_device: MockESPHomeDevice
) -> None:
    """Test a reconnect sends nothing when there are no timers."""
    await mock_device.mock_disconnect(expected_disconnect=False)
    await hass.async_block_till_done()
    await mock_device.mock_connect()
    await hass.async_block_till_done()

    mock_client.send_voice_assistant_timer_event.assert_not_called()


async def test_no_timer_list_without_timers(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test a voice satellite without timers has no timer list."""
    device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={
            "voice_assistant_feature_flags": VoiceAssistantFeature.VOICE_ASSISTANT
        },
    )
    await hass.async_block_till_done()

    assert _timer_list_entity_id(hass, device) is None
    assert Platform.TIMER_LIST not in device.entry.runtime_data.loaded_platforms
    satellite = get_satellite_entity(hass, device.device_info.mac_address)
    assert satellite is not None
    assert satellite.timer_list_entity_id is None


async def test_satellite_timer_list_entity_id(
    hass: HomeAssistant, mock_device: MockESPHomeDevice
) -> None:
    """Test the satellite names its device's timer list."""
    satellite = get_satellite_entity(hass, mock_device.device_info.mac_address)
    assert satellite is not None

    assert satellite.timer_list_entity_id == "timer_list.test_timers"


@pytest.mark.parametrize(
    "flags",
    [
        pytest.param(VoiceAssistantFeature.VOICE_ASSISTANT, id="timers_gone"),
        pytest.param(0, id="voice_assistant_gone"),
    ],
)
async def test_timer_list_follows_timers_feature(
    hass: HomeAssistant, mock_device: MockESPHomeDevice, flags: int
) -> None:
    """Test the timer list goes and comes back with the timers feature."""
    assert _timer_list_entity_id(hass, mock_device) is not None

    await reconnect_with_updated_entity_info(
        hass, mock_device, [], device_info={"voice_assistant_feature_flags": flags}
    )

    assert _timer_list_entity_id(hass, mock_device) is None
    assert Platform.TIMER_LIST not in mock_device.entry.runtime_data.loaded_platforms

    await reconnect_with_updated_entity_info(
        hass,
        mock_device,
        [],
        device_info={"voice_assistant_feature_flags": TIMER_FLAGS},
    )

    entity_id = _timer_list_entity_id(hass, mock_device)
    assert entity_id is not None
    assert hass.states.get(entity_id).state == "0"


@pytest.mark.freeze_time("2026-11-25T12:00:00+00:00")
async def test_timers_restored_after_restart(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test timers survive a restart and the device is brought up to date."""

    def stored(timer_id: str, status: str, **fields: Any) -> dict[str, Any]:
        return {
            "timer_id": timer_id,
            "name": timer_id,
            "status": status,
            "created_duration": 900.0,
            "created_at": "2026-11-25T11:50:00+00:00",
            "total_duration": 900.0,
            "finishes_at": None,
            "paused_remaining": None,
            "ended_at": None,
        } | fields

    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("timer_list.test_timers", "2"),
                {
                    "timers": [
                        stored(
                            "running", "active", finishes_at="2026-11-25T12:05:00+00:00"
                        ),
                        stored("paused", "paused", paused_remaining=120.0),
                        stored(
                            "overdue", "active", finishes_at="2026-11-25T11:58:00+00:00"
                        ),
                        stored(
                            "long overdue",
                            "active",
                            created_at="2026-11-25T11:20:00+00:00",
                            finishes_at="2026-11-25T11:35:00+00:00",
                        ),
                        stored(
                            "archived",
                            "cancelled",
                            ended_at="2026-11-25T11:55:00+00:00",
                        ),
                    ],
                    "device_timers": {
                        "running": "running",
                        "paused": "paused",
                        "overdue": "overdue",
                        "long overdue": "long overdue",
                    },
                },
            )
        ],
    )

    device = await mock_esphome_device(
        mock_client=mock_client,
        device_info={"voice_assistant_feature_flags": TIMER_FLAGS},
    )
    await hass.async_block_till_done()

    assert _timer_list_entity_id(hass, device) == "timer_list.test_timers"
    assert hass.states.get("timer_list.test_timers").state == "1"
    assert mock_client.send_voice_assistant_timer_event.mock_calls == [
        # Ran out long before the restart ended: dropped without ringing
        call(CANCELLED, "long overdue", "long overdue", 0, 0, False),
        call(UPDATED, "running", "running", 900, 300, True),
        call(UPDATED, "paused", "paused", 900, 120, False),
        # Ran out a little while ago: finishes late, so it rings
        call(UPDATED, "overdue", "overdue", 900, 0, True),
        call(FINISHED, "overdue", "overdue", 900, 0, False),
    ]


@pytest.mark.usefixtures("freezer")
async def test_timers_kept_on_reload(
    hass: HomeAssistant, mock_client: APIClient, mock_device: MockESPHomeDevice
) -> None:
    """Test reloading the integration keeps the timers."""
    entity_id = _timer_list_entity_id(hass, mock_device)
    assert entity_id is not None
    result = await _call(hass, entity_id, "create_timer", duration={"seconds": 60})
    mock_client.send_voice_assistant_timer_event.reset_mock()

    assert await hass.config_entries.async_reload(mock_device.entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == "1"
    mock_client.send_voice_assistant_timer_event.assert_called_once_with(
        UPDATED, result["timer_id"], None, 60, 60, True
    )


async def _setup_offline(
    hass: HomeAssistant,
    mock_client: APIClient,
    hass_storage: dict[str, Any],
    finishes_at: str,
) -> MockConfigEntry:
    """Set up a known satellite that is offline, with a stored running timer."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="11:22:33:44:55:aa",
        data={CONF_HOST: "test.local", CONF_PORT: 6053, CONF_PASSWORD: ""},
        title="test",
    )
    entry.add_to_hass(hass)
    storage_key = f"{DOMAIN}.{entry.entry_id}"
    hass_storage[storage_key] = {
        "version": 1,
        "minor_version": 1,
        "key": storage_key,
        "data": {
            "device_info": DeviceInfo(
                name="test",
                friendly_name="Test",
                mac_address="11:22:33:44:55:AA",
                esphome_version="1.0.0",
                voice_assistant_feature_flags=TIMER_FLAGS,
            ).to_dict(),
            "api_version": APIVersion(99, 99).to_dict(),
            "services": [],
        },
    }
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("timer_list.test_timers", "1"),
                {
                    "timers": [
                        {
                            "timer_id": "running",
                            "name": "running",
                            "status": "active",
                            "created_duration": 900.0,
                            "created_at": "2026-11-25T11:50:00+00:00",
                            "total_duration": 900.0,
                            "finishes_at": finishes_at,
                            "paused_remaining": None,
                            "ended_at": None,
                        }
                    ],
                    "device_timers": {"running": "running"},
                },
            )
        ],
    )
    mock_client.device_info_and_list_entities = AsyncMock(
        side_effect=APIConnectionError("offline for test")
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.mark.freeze_time("2026-11-25T12:00:00+00:00")
async def test_timers_restored_while_device_offline(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_client: APIClient,
    hass_storage: dict[str, Any],
) -> None:
    """Test a restart with the device offline restores and runs its timers."""
    await _setup_offline(hass, mock_client, hass_storage, "2026-11-25T12:05:00+00:00")

    assert hass.states.get("timer_list.test_timers").state == "1"

    # It finishes on schedule, with nothing to tell the offline device
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get("timer_list.test_timers").state == "0"
    mock_client.send_voice_assistant_timer_event.assert_not_called()


@pytest.mark.freeze_time("2026-11-25T12:00:00+00:00")
async def test_timer_ended_while_away_cancelled_after_restart(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test a timer the device still shows is cancelled there after a restart.

    It was cancelled while the device was disconnected, before the restart, so
    it was no longer running when the list was stored.
    """
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("timer_list.test_timers", "0"),
                {
                    "timers": [
                        {
                            "timer_id": "gone",
                            "name": "gone",
                            "status": "cancelled",
                            "created_duration": 900.0,
                            "created_at": "2026-11-25T11:50:00+00:00",
                            "total_duration": 900.0,
                            "finishes_at": None,
                            "paused_remaining": None,
                            "ended_at": "2026-11-25T11:55:00+00:00",
                        }
                    ],
                    "device_timers": {"gone": "gone"},
                },
            )
        ],
    )

    await mock_esphome_device(
        mock_client=mock_client,
        device_info={"voice_assistant_feature_flags": TIMER_FLAGS},
    )
    await hass.async_block_till_done()

    mock_client.send_voice_assistant_timer_event.assert_called_once_with(
        CANCELLED, "gone", "gone", 0, 0, False
    )

    # Told now, so not again on the next reconnect
    assert hass.states.get("timer_list.test_timers").state == "0"


@pytest.mark.freeze_time("2026-11-25T12:00:00+00:00")
@pytest.mark.parametrize(
    ("minutes_until_back", "expected_call"),
    [
        pytest.param(
            1, call(FINISHED, "running", "running", 900, 0, False), id="in_time"
        ),
        pytest.param(
            2, call(CANCELLED, "running", "running", 0, 0, False), id="too_late"
        ),
    ],
)
async def test_late_ring_limit_after_restart(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_client: APIClient,
    hass_storage: dict[str, Any],
    minutes_until_back: int,
    expected_call: Any,
) -> None:
    """Test the limit for ringing late counts from when the timer ran out.

    The timer ran out 14 minutes before the restart ended, which finished it,
    and the device comes back only after that.
    """
    entry = await _setup_offline(
        hass, mock_client, hass_storage, "2026-11-25T11:46:00+00:00"
    )
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("timer_list.test_timers").state == "0"

    freezer.tick(timedelta(minutes=minutes_until_back))
    entry.runtime_data.async_set_voice_assistant_subscribed(True)

    assert mock_client.send_voice_assistant_timer_event.mock_calls == [expected_call]


@pytest.mark.freeze_time("2026-11-25T12:00:00+00:00")
async def test_more_missed_timers_than_archived_ring_after_restart(
    hass: HomeAssistant,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test every timer the device missed before a restart still rings after it."""
    timer_ids = [f"timer {i:02}" for i in range(MAX_ARCHIVED_TIMERS + 1)]
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("timer_list.test_timers", "0"),
                {
                    "timers": [
                        {
                            "timer_id": timer_id,
                            "name": timer_id,
                            "status": "finished",
                            "created_duration": 60.0,
                            "created_at": "2026-11-25T11:58:00+00:00",
                            "total_duration": 60.0,
                            "finishes_at": None,
                            "paused_remaining": None,
                            "ended_at": "2026-11-25T11:59:00+00:00",
                        }
                        # The oldest is no longer in the archive
                        for timer_id in timer_ids[1:]
                    ],
                    "device_timers": {timer_id: timer_id for timer_id in timer_ids},
                    "missed_finishes": {
                        timer_id: {
                            "ended_at": "2026-11-25T11:59:00+00:00",
                            "total_seconds": 60,
                        }
                        for timer_id in timer_ids
                    },
                },
            )
        ],
    )

    await mock_esphome_device(
        mock_client=mock_client,
        device_info={"voice_assistant_feature_flags": TIMER_FLAGS},
    )
    await hass.async_block_till_done()

    assert mock_client.send_voice_assistant_timer_event.mock_calls == [
        call(FINISHED, timer_id, timer_id, 60, 0, False) for timer_id in timer_ids
    ]


@pytest.mark.freeze_time("2026-11-25T12:00:00+00:00")
async def test_late_ring_limit_passed_during_startup(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_client: APIClient,
    mock_esphome_device: MockESPHomeDeviceType,
) -> None:
    """Test a connected device drops a timer that got too late during startup."""
    hass.set_state(CoreState.not_running)
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("timer_list.test_timers", "1"),
                {
                    "timers": [
                        {
                            "timer_id": "late",
                            "name": "late",
                            "status": "active",
                            "created_duration": 60.0,
                            "created_at": "2026-11-25T11:44:10+00:00",
                            "total_duration": 60.0,
                            "finishes_at": "2026-11-25T11:45:10+00:00",
                            "paused_remaining": None,
                            "ended_at": None,
                        }
                    ],
                    "device_timers": {"late": "late"},
                },
            )
        ],
    )
    await mock_esphome_device(
        mock_client=mock_client,
        device_info={"voice_assistant_feature_flags": TIMER_FLAGS},
    )
    await hass.async_block_till_done()
    mock_client.send_voice_assistant_timer_event.assert_called_once_with(
        UPDATED, "late", "late", 60, 0, True
    )
    mock_client.send_voice_assistant_timer_event.reset_mock()
    freezer.tick(timedelta(seconds=20))

    await hass.async_start()
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_client.send_voice_assistant_timer_event.assert_called_once_with(
        CANCELLED, "late", "late", 0, 0, False
    )


@pytest.mark.usefixtures("freezer")
async def test_missed_timer_rings_after_reload(
    hass: HomeAssistant, mock_client: APIClient, mock_device: MockESPHomeDevice
) -> None:
    """Test a finish the device missed before a reload still rings after it."""
    entity_id = _timer_list_entity_id(hass, mock_device)
    assert entity_id is not None
    result = await _call(hass, entity_id, "create_timer", duration={"seconds": 60})
    await mock_device.mock_disconnect(expected_disconnect=False)
    await hass.async_block_till_done()
    await _call(hass, entity_id, "finish_timer", timer_id=result["timer_id"])
    mock_client.send_voice_assistant_timer_event.reset_mock()

    assert await hass.config_entries.async_reload(mock_device.entry.entry_id)
    await hass.async_block_till_done()

    mock_client.send_voice_assistant_timer_event.assert_called_once_with(
        FINISHED, result["timer_id"], None, 60, 0, False
    )
