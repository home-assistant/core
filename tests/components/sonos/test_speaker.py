"""Tests for common SonosSpeaker behavior."""

from collections.abc import Callable, Coroutine
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    load_json_value_fixture,
)
from soco.exceptions import SoCoException

from homeassistant.components.media_player import (
    DOMAIN as MP_DOMAIN,
    MediaPlayerService,
)
from homeassistant.components.sonos import DOMAIN
from homeassistant.components.sonos.const import (
    AVAILABILITY_TIMEOUT,
    BATTERY_SCAN_INTERVAL,
    SCAN_INTERVAL,
    UPNP_ST,
)
from homeassistant.components.sonos.speaker import RESUB_COOLDOWN_SECONDS
from homeassistant.components.ssdp import SsdpChange
from homeassistant.const import STATE_OFF, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.service_info.ssdp import ATTR_UPNP_UDN, SsdpServiceInfo
from homeassistant.util import dt as dt_util

from .conftest import MockSoCo, SonosMockEvent, group_speakers, ungroup_speakers


@pytest.mark.usefixtures("async_autosetup_sonos")
async def test_fallback_to_polling(hass: HomeAssistant, soco: MockSoCo) -> None:
    """Poll volume and cancel subscriptions when events stop arriving."""
    subscription = soco.renderingControl.subscribe.return_value
    subscription.unsubscribe = AsyncMock()
    soco.volume = 42
    soco.get_current_transport_info.return_value = {
        "current_transport_state": "STOPPED"
    }
    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL)
    await hass.async_block_till_done(wait_background_tasks=True)
    subscription.unsubscribe.assert_awaited_once()
    assert hass.states.get("media_player.zone_a").attributes["volume_level"] == 0.42


async def test_subscription_creation_fails(
    hass: HomeAssistant,
    async_setup_sonos: Callable[[], Coroutine[Any, Any, None]],
    soco: MockSoCo,
    freezer: FrozenDateTimeFactory,
    discover: MagicMock,
) -> None:
    """A new SSDP advertisement restores subscriptions after a connection failure."""
    subscribe = soco.renderingControl.subscribe
    subscribe.side_effect = ConnectionError("Took too long")
    await async_setup_sonos()
    assert hass.states.get("media_player.zone_a").state == STATE_UNAVAILABLE
    subscribe.side_effect = None
    subscribe.reset_mock()
    freezer.tick(RESUB_COOLDOWN_SECONDS + 1)
    callback = discover.call_args.args[1]
    callback(
        SsdpServiceInfo(
            ssdp_location=f"http://{soco.ip_address}/",
            ssdp_st=UPNP_ST,
            ssdp_usn=f"uuid:{soco.uid}::{UPNP_ST}",
            upnp={ATTR_UPNP_UDN: f"uuid:{soco.uid}"},
        ),
        SsdpChange.ALIVE,
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    subscribe.assert_awaited_once()
    assert hass.states.get("media_player.zone_a").state != STATE_UNAVAILABLE


def _create_avtransport_sonos_event(
    fixture_file: str, soco: MockSoCo
) -> SonosMockEvent:
    """Create a Sonos Event for an AVTransport update."""
    variables = load_json_value_fixture(fixture_file, DOMAIN)
    return SonosMockEvent(soco, soco.avTransport, variables)


async def _media_play(hass: HomeAssistant, entity: str) -> None:
    """Call media play service."""
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.MEDIA_PLAY,
        {
            "entity_id": entity,
        },
        blocking=True,
    )


async def test_zgs_event_group_speakers(
    hass: HomeAssistant, sonos_setup_two_speakers: list[MockSoCo]
) -> None:
    """Tests grouping and ungrouping two speakers."""
    # When Sonos speakers are grouped; one of the speakers is the coordinator
    # and is in charge of playback across both speakers. Hence, service calls
    # to play or pause on media_players
    # that are part of the group are routed to the coordinator.
    soco_lr = sonos_setup_two_speakers[0]
    soco_br = sonos_setup_two_speakers[1]

    # Test 1 - Initial state - speakers are not grouped
    state = hass.states.get("media_player.living_room")
    assert state.attributes["group_members"] == ["media_player.living_room"]
    state = hass.states.get("media_player.bedroom")
    assert state.attributes["group_members"] == ["media_player.bedroom"]
    # Each speaker is its own coordinator and calls should route to their SoCos
    await _media_play(hass, "media_player.living_room")
    assert soco_lr.play.call_count == 1
    await _media_play(hass, "media_player.bedroom")
    assert soco_br.play.call_count == 1

    soco_lr.play.reset_mock()
    soco_br.play.reset_mock()

    # Test 2 - Group the speakers, living room is the coordinator
    group_speakers(soco_lr, soco_br)

    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get("media_player.living_room")
    assert state.attributes["group_members"] == [
        "media_player.living_room",
        "media_player.bedroom",
    ]
    state = hass.states.get("media_player.bedroom")
    assert state.attributes["group_members"] == [
        "media_player.living_room",
        "media_player.bedroom",
    ]
    # Play calls should route to the living room SoCo
    await _media_play(hass, "media_player.living_room")
    await _media_play(hass, "media_player.bedroom")
    assert soco_lr.play.call_count == 2
    assert soco_br.play.call_count == 0

    soco_lr.play.reset_mock()
    soco_br.play.reset_mock()

    # Test 3 - Ungroup the speakers
    ungroup_speakers(soco_lr, soco_br)

    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get("media_player.living_room")
    assert state.attributes["group_members"] == ["media_player.living_room"]
    state = hass.states.get("media_player.bedroom")
    assert state.attributes["group_members"] == ["media_player.bedroom"]
    # Calls should route to each speakers Soco
    await _media_play(hass, "media_player.living_room")
    assert soco_lr.play.call_count == 1
    await _media_play(hass, "media_player.bedroom")
    assert soco_br.play.call_count == 1


async def test_zgs_avtransport_group_speakers(
    hass: HomeAssistant, sonos_setup_two_speakers: list[MockSoCo]
) -> None:
    """Test processing avtransport and zgs events to change group membership."""
    soco_lr = sonos_setup_two_speakers[0]
    soco_br = sonos_setup_two_speakers[1]

    # Test 1 - Send a transport event changing the coordinator
    # for the living room speaker to the bedroom speaker.
    event = _create_avtransport_sonos_event("av_transport.json", soco_lr)
    soco_lr.avTransport.subscribe.return_value._callback(event)
    await hass.async_block_till_done(wait_background_tasks=True)
    # Call should route to the new coodinator which is the bedroom
    await _media_play(hass, "media_player.living_room")
    assert soco_lr.play.call_count == 0
    assert soco_br.play.call_count == 1

    soco_lr.play.reset_mock()
    soco_br.play.reset_mock()

    # Test 2- Send a zgs event to return living room to its own coordinator
    ungroup_speakers(soco_lr, soco_br)
    await hass.async_block_till_done(wait_background_tasks=True)
    # Call should route to the living room
    await _media_play(hass, "media_player.living_room")
    assert soco_lr.play.call_count == 1
    assert soco_br.play.call_count == 0


async def test_async_offline_without_subscription_lock(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    soco: MockSoCo,
) -> None:
    """Test unloading entry works when subscription lock was never created.

    This can happen when a speaker is discovered but setup() fails early
    before async_setup() is scheduled. The integration should handle this
    gracefully during unload.
    """
    # Make play_mode raise an exception to cause setup() to fail early.
    # The speaker is added to discovered before setup() is called in _add_speaker,
    # so this creates a speaker in discovered without _subscription_lock being created.
    # Using PropertyMock to only affect this specific test's soco instance.
    with patch.object(
        type(soco),
        "play_mode",
        new_callable=lambda: property(
            fget=lambda self: (_ for _ in ()).throw(SoCoException("Connection failed"))
        ),
    ):
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        # Unload should succeed without AssertionError even though
        # _subscription_lock was never created
        assert await hass.config_entries.async_unload(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.usefixtures("async_autosetup_sonos")
async def test_renewal_failure(hass: HomeAssistant, soco: MockSoCo) -> None:
    """Concurrent renewal failures take the speaker offline only once."""
    subscription = soco.renderingControl.subscribe.return_value
    subscription.unsubscribe = AsyncMock()
    for service in (soco.renderingControl, soco.avTransport):
        service.subscribe.return_value.auto_renew_fail(TimeoutError())
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("media_player.zone_a").state == STATE_UNAVAILABLE
    subscription.unsubscribe.assert_awaited_once()


@pytest.mark.usefixtures("async_autosetup_sonos")
@pytest.mark.parametrize(
    ("reason", "offline"),
    [
        pytest.param("sleeping", True, id="sleeping"),
        pytest.param("future reason", False, id="unknown"),
    ],
)
async def test_vanished_speaker(
    hass: HomeAssistant, soco: MockSoCo, reason: str, offline: bool
) -> None:
    """Only recognized disappearance reasons make a player unavailable."""
    service = soco.zoneGroupTopology
    xml = (
        "<ZoneGroupState><ZoneGroups/><VanishedDevices>"
        f'<Device UUID="{soco.uid}" ZoneName="Zone A" Reason="{reason}"/>'
        "</VanishedDevices></ZoneGroupState>"
    )
    service.subscribe.return_value.callback(
        SonosMockEvent(soco, service, {"zone_group_state": xml})
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (
        hass.states.get("media_player.zone_a").state == STATE_UNAVAILABLE
    ) is offline


@pytest.mark.usefixtures("async_autosetup_sonos")
async def test_rendering_control_channels(hass: HomeAssistant, soco: MockSoCo) -> None:
    """Master volume and stereo balance are independent."""
    service = soco.renderingControl
    service.subscribe.return_value.callback(
        SonosMockEvent(
            soco,
            service,
            {
                "volume": {"Master": "0", "LF": "0", "RF": "100"},
                "loudness": {"Master": "0"},
                "mute": {"Master": "1"},
            },
        )
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    player = hass.states.get("media_player.zone_a")
    assert player.attributes["volume_level"] == 0
    assert player.attributes["is_volume_muted"] is True
    assert hass.states.get("number.zone_a_balance").state == "100"
    assert hass.states.get("switch.zone_a_loudness").state == STATE_OFF


@pytest.mark.usefixtures("async_autosetup_sonos")
async def test_unreachable_after_inactivity(
    hass: HomeAssistant,
    soco: MockSoCo,
    freezer: FrozenDateTimeFactory,
    device_properties_event: SonosMockEvent,
) -> None:
    """Mark a silent speaker unavailable after the active probe fails."""
    soco.deviceProperties.subscribe.return_value.callback(device_properties_event)
    await hass.async_block_till_done(wait_background_tasks=True)
    soco.renderingControl.GetVolume.reset_mock()
    soco.renderingControl.GetVolume.side_effect = OSError("Offline")
    freezer.tick(AVAILABILITY_TIMEOUT + 1)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    soco.renderingControl.GetVolume.assert_called_once()
    assert hass.states.get("media_player.zone_a").state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("async_autosetup_sonos")
async def test_battery_poll_failure(
    hass: HomeAssistant,
    soco: MockSoCo,
    freezer: FrozenDateTimeFactory,
    device_properties_event: SonosMockEvent,
) -> None:
    """Keep the previous level when a periodic battery poll fails."""
    soco.deviceProperties.subscribe.return_value.callback(device_properties_event)
    await hass.async_block_till_done(wait_background_tasks=True)
    soco.get_battery_info.reset_mock()
    soco.get_battery_info.side_effect = OSError("Offline")
    freezer.tick(BATTERY_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    soco.get_battery_info.assert_called_once_with()
    assert hass.states.get("sensor.zone_a_battery").state == "100"
