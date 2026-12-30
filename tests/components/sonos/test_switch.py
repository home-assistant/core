"""Tests for the Sonos Alarm switch platform."""

from collections.abc import Callable, Coroutine
from copy import copy
from datetime import timedelta
import logging
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest
from pytest_homeassistant.common import async_fire_time_changed
from soco.exceptions import SoCoUPnPException

from homeassistant.components.sonos.const import (
    DOMAIN,
    MODEL_SONOS_ARC_ULTRA,
    MODEL_SONOS_BEAM_ULTRA,
    SCAN_INTERVAL,
)
from homeassistant.components.sonos.services import SonosService, SonosServiceArgument
from homeassistant.components.sonos.switch import (
    ATTR_DURATION,
    ATTR_ID,
    ATTR_INCLUDE_LINKED_ZONES,
    ATTR_PLAY_MODE,
    ATTR_RECURRENCE,
    ATTR_SPEECH_ENHANCEMENT,
    ATTR_SPEECH_ENHANCEMENT_ENABLED,
    ATTR_TV_AUTOPLAY,
    ATTR_TV_UNGROUP_AUTOPLAY,
    ATTR_VOLUME,
)
from homeassistant.components.ssdp import SsdpChange
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.config_entries import RELOAD_AFTER_UPDATE_DELAY
from homeassistant.const import (
    ATTR_TIME,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_component import async_update_entity
from homeassistant.helpers.service_info.ssdp import ATTR_UPNP_UDN, SsdpServiceInfo
from homeassistant.util import dt as dt_util

from .conftest import (
    MockSoCo,
    SoCoMockFactory,
    SonosMockAlarmClock,
    SonosMockEvent,
    create_rendering_control_event,
    group_speakers,
)

ALARM_14_UNIQUE_ID = "alarm-test_household_id:14"
ALARM_15_UNIQUE_ID = "alarm-test_household_id:15"


async def test_entity_registry(
    hass: HomeAssistant, async_autosetup_sonos, entity_registry: er.EntityRegistry
) -> None:
    """Test sonos device with alarm registered in the device registry."""
    assert "media_player.zone_a" in entity_registry.entities
    assert "switch.zone_a_daily_alarm_07_00" in entity_registry.entities
    assert "switch.zone_a_status_light" in entity_registry.entities
    assert "switch.zone_a_loudness" in entity_registry.entities
    assert "switch.zone_a_night_sound" in entity_registry.entities
    assert "switch.zone_a_speech_enhancement" in entity_registry.entities
    assert "switch.zone_a_subwoofer_enabled" in entity_registry.entities
    assert "switch.zone_a_surround_enabled" in entity_registry.entities
    assert "switch.zone_a_touch_controls" in entity_registry.entities


async def test_switch_attributes(
    hass: HomeAssistant,
    async_autosetup_sonos,
    soco,
    fire_zgs_event,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test for correct Sonos switch states."""
    alarm = entity_registry.entities["switch.zone_a_daily_alarm_07_00"]
    alarm_state = hass.states.get(alarm.entity_id)
    assert alarm_state.state == STATE_ON
    assert alarm_state.attributes.get(ATTR_TIME) == "07:00:00"
    assert alarm_state.attributes.get(ATTR_ID) == "14"
    assert alarm_state.attributes.get(ATTR_DURATION) == "02:00:00"
    assert alarm_state.attributes.get(ATTR_RECURRENCE) == "DAILY"
    assert alarm_state.attributes.get(ATTR_VOLUME) == 0.25
    assert alarm_state.attributes.get(ATTR_PLAY_MODE) == "SHUFFLE_NOREPEAT"
    assert not alarm_state.attributes.get(ATTR_INCLUDE_LINKED_ZONES)

    surround_music_full_volume = entity_registry.entities[
        "switch.zone_a_surround_music_full_volume"
    ]
    surround_music_full_volume_state = hass.states.get(
        surround_music_full_volume.entity_id
    )
    assert surround_music_full_volume_state.state == STATE_ON

    night_sound = entity_registry.entities["switch.zone_a_night_sound"]
    night_sound_state = hass.states.get(night_sound.entity_id)
    assert night_sound_state.state == STATE_ON

    loudness = entity_registry.entities["switch.zone_a_loudness"]
    loudness_state = hass.states.get(loudness.entity_id)
    assert loudness_state.state == STATE_ON

    speech_enhancement = entity_registry.entities["switch.zone_a_speech_enhancement"]
    speech_enhancement_state = hass.states.get(speech_enhancement.entity_id)
    assert speech_enhancement_state.state == STATE_ON

    crossfade = entity_registry.entities["switch.zone_a_crossfade"]
    crossfade_state = hass.states.get(crossfade.entity_id)
    assert crossfade_state.state == STATE_ON

    # Ensure switches are disabled
    status_light = entity_registry.entities["switch.zone_a_status_light"]
    assert hass.states.get(status_light.entity_id) is None

    touch_controls = entity_registry.entities["switch.zone_a_touch_controls"]
    assert hass.states.get(touch_controls.entity_id) is None

    sub_switch = entity_registry.entities["switch.zone_a_subwoofer_enabled"]
    sub_switch_state = hass.states.get(sub_switch.entity_id)
    assert sub_switch_state.state == STATE_OFF

    surround_switch = entity_registry.entities["switch.zone_a_surround_enabled"]
    surround_switch_state = hass.states.get(surround_switch.entity_id)
    assert surround_switch_state.state == STATE_ON

    # Enable disabled switches
    for entity in (status_light, touch_controls):
        entity_registry.async_update_entity(
            entity_id=entity.entity_id, disabled_by=None
        )
    await hass.async_block_till_done()

    # Fire event to cancel poll timer and avoid triggering errors during time jump
    service = soco.contentDirectory
    empty_event = SonosMockEvent(soco, service, {})
    subscription = service.subscribe.return_value
    subscription.callback(event=empty_event)
    await hass.async_block_till_done()

    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1)
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    # Trigger subscription callback for speaker discovery
    await fire_zgs_event()
    await hass.async_block_till_done(wait_background_tasks=True)

    status_light_state = hass.states.get(status_light.entity_id)
    assert status_light_state.state == STATE_ON

    touch_controls = entity_registry.entities["switch.zone_a_touch_controls"]
    touch_controls_state = hass.states.get(touch_controls.entity_id)
    assert touch_controls_state.state == STATE_ON


@pytest.mark.parametrize(
    ("model", "attribute"),
    [
        ("Sonos One SL", ATTR_SPEECH_ENHANCEMENT),
        (MODEL_SONOS_ARC_ULTRA.lower(), ATTR_SPEECH_ENHANCEMENT_ENABLED),
        (MODEL_SONOS_BEAM_ULTRA.lower(), ATTR_SPEECH_ENHANCEMENT_ENABLED),
    ],
)
async def test_switch_speech_enhancement(
    hass: HomeAssistant,
    async_setup_sonos,
    soco: MockSoCo,
    speaker_info: dict[str, str],
    entity_registry: er.EntityRegistry,
    model: str,
    attribute: str,
) -> None:
    """Tests speech enhancement switch and attribute substitution."""
    entity_id = "switch.zone_a_speech_enhancement"
    speaker_info["model_name"] = model
    soco.get_speaker_info.return_value = speaker_info
    setattr(soco, attribute, True)
    await async_setup_sonos()
    switch = entity_registry.entities[entity_id]
    state = hass.states.get(switch.entity_id)
    assert state.state == STATE_ON

    event = create_rendering_control_event(soco)
    event.variables[attribute] = False
    soco.renderingControl.subscribe.return_value._callback(event)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(switch.entity_id)
    assert state.state == STATE_OFF

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert getattr(soco, attribute) is True


@pytest.mark.parametrize(
    ("service", "expected_result"),
    [
        (SwitchService.TURN_OFF, "0"),
        (SwitchService.TURN_ON, "1"),
    ],
)
async def test_switch_alarm_turn_on(
    hass: HomeAssistant,
    async_setup_sonos,
    soco: MockSoCo,
    service: str,
    expected_result: str,
) -> None:
    """Test enabling and disabling of alarm."""
    await async_setup_sonos()

    await hass.services.async_call(
        SWITCH_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: "switch.zone_a_daily_alarm_07_00"},
        blocking=True,
    )

    assert soco.alarmClock.UpdateAlarm.call_count == 1
    call_args = soco.alarmClock.UpdateAlarm.call_args[0]
    assert call_args[0][0] == ("ID", "14")
    assert call_args[0][4] == ("Enabled", expected_result)


async def test_alarm_create_delete(
    hass: HomeAssistant,
    async_setup_sonos,
    soco,
    alarm_clock,
    alarm_clock_extended,
    alarm_event,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test for correct creation and deletion of alarms during runtime."""
    one_alarm = copy(alarm_clock.ListAlarms.return_value)
    two_alarms = copy(alarm_clock_extended.ListAlarms.return_value)

    await async_setup_sonos()

    assert entity_registry.async_get_entity_id(
        SWITCH_DOMAIN, DOMAIN, ALARM_14_UNIQUE_ID
    )
    assert not entity_registry.async_get_entity_id(
        SWITCH_DOMAIN, DOMAIN, ALARM_15_UNIQUE_ID
    )

    subscription = alarm_clock.subscribe.return_value
    sub_callback = subscription.callback

    alarm_clock.ListAlarms.return_value = two_alarms

    alarm_event.variables["alarm_list_version"] = two_alarms["CurrentAlarmListVersion"]

    sub_callback(event=alarm_event)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entity_registry.async_get_entity_id(
        SWITCH_DOMAIN, DOMAIN, ALARM_14_UNIQUE_ID
    )
    assert entity_registry.async_get_entity_id(
        SWITCH_DOMAIN, DOMAIN, ALARM_15_UNIQUE_ID
    )

    one_alarm["CurrentAlarmListVersion"] = alarm_event.increment_variable(
        "alarm_list_version"
    )

    alarm_clock.ListAlarms.return_value = one_alarm

    sub_callback(event=alarm_event)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entity_registry.async_get_entity_id(
        SWITCH_DOMAIN, DOMAIN, ALARM_14_UNIQUE_ID
    )
    assert not entity_registry.async_get_entity_id(
        SWITCH_DOMAIN, DOMAIN, ALARM_15_UNIQUE_ID
    )


async def test_alarm_change_device(
    hass: HomeAssistant,
    async_setup_sonos: Callable[[], Coroutine[Any, Any, None]],
    alarm_clock: SonosMockAlarmClock,
    alarm_clock_extended: SonosMockAlarmClock,
    alarm_event: SonosMockEvent,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    soco_factory: SoCoMockFactory,
    discover: MagicMock,
) -> None:
    """Test Sonos Alarm being moved to a different speaker.

    This test simulates a scenario where an alarm is created on one speaker
    and then moved to another speaker. It checks that the entity is correctly
    created on the new speaker and removed from the old one.
    """

    await async_setup_sonos()

    entity_id = "switch.zone_a_daily_alarm_07_00"

    # Verify the alarm starts on the initially discovered speaker.
    assert entity_id in entity_registry.entities
    entity = entity_registry.async_get(entity_id)
    device = device_registry.async_get(entity.device_id)
    assert device.name == "Zone A"

    # Discover a second speaker that the alarm can move to.
    soco_br = soco_factory.cache_mock(MockSoCo(), "10.10.10.2", "Bedroom")
    discover.call_args.args[1](
        SsdpServiceInfo(
            ssdp_location=f"http://{soco_br.ip_address}/",
            ssdp_st="urn:schemas-upnp-org:device:ZonePlayer:1",
            ssdp_usn=f"uuid:{soco_br.uid}_MR::urn:schemas-upnp-org:service:GroupRenderingControl:1",
            upnp={ATTR_UPNP_UDN: f"uuid:{soco_br.uid}"},
        ),
        SsdpChange.ALIVE,
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    # Simulate the alarm being moved to the soco_br speaker
    alarm_update = copy(alarm_clock_extended.ListAlarms.return_value)
    alarm_update["CurrentAlarmList"] = alarm_update["CurrentAlarmList"].replace(
        "RINCON_test", f"{soco_br.uid}"
    )
    alarm_clock.ListAlarms.return_value = alarm_update

    # Update the alarm_list_version so it gets processed.
    alarm_event.variables["alarm_list_version"] = "RINCON_test:1000"
    alarm_update["CurrentAlarmListVersion"] = alarm_event.increment_variable(
        "alarm_list_version"
    )

    alarm_clock.subscribe.return_value.callback(event=alarm_event)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entity_id in entity_registry.entities
    alarm_14 = entity_registry.async_get(entity_id)
    device = device_registry.async_get(alarm_14.device_id)
    assert device.name == soco_br.get_speaker_info()["zone_name"]


async def test_tv_autoplay_switch(
    hass: HomeAssistant,
    async_setup_sonos,
    soco: MockSoCo,
    speaker_info: dict[str, str],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test TV autoplay switch creation, state and turn on/off for HT devices."""
    entity_id = f"switch.zone_a_{ATTR_TV_AUTOPLAY}"

    speaker_info["model_name"] = "Sonos Beam"
    soco.get_speaker_info.return_value = speaker_info
    soco.deviceProperties.GetAutoplayRoomUUID = Mock(
        return_value={"RoomUUID": soco.uid, "Source": "TV"}
    )
    await async_setup_sonos()

    assert entity_registry.entities.get(entity_id) is not None

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON

    # Turn off: should call SetAutoplayRoomUUID with empty RoomUUID
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    soco.deviceProperties.SetAutoplayRoomUUID.assert_called_once_with(
        [("RoomUUID", ""), ("Source", "TV")]
    )
    soco.deviceProperties.SetAutoplayRoomUUID.reset_mock()

    # Turn on: should call SetAutoplayRoomUUID with speaker's own UID
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    soco.deviceProperties.SetAutoplayRoomUUID.assert_called_once_with(
        [("RoomUUID", soco.uid), ("Source", "TV")]
    )


async def test_tv_autoplay_poll_state(
    hass: HomeAssistant,
    async_setup_sonos,
    soco: MockSoCo,
    speaker_info: dict[str, str],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that TV autoplay switch polls state from device."""
    entity_id = f"switch.zone_a_{ATTR_TV_AUTOPLAY}"

    speaker_info["model_name"] = "Sonos Beam"
    soco.get_speaker_info.return_value = speaker_info
    soco.deviceProperties.GetAutoplayRoomUUID = Mock(
        return_value={"RoomUUID": "", "Source": "TV"}
    )
    await async_setup_sonos()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_OFF

    # Simulate poll returning enabled
    soco.deviceProperties.GetAutoplayRoomUUID = Mock(
        return_value={"RoomUUID": soco.uid, "Source": "TV"}
    )
    await async_update_entity(hass, entity_id)

    state = hass.states.get(entity_id)
    assert state.state == STATE_ON


@pytest.mark.parametrize(
    ("attribute", "method_name"),
    [
        (ATTR_TV_AUTOPLAY, "GetAutoplayRoomUUID"),
        (ATTR_TV_UNGROUP_AUTOPLAY, "GetAutoplayLinkedZones"),
    ],
)
@pytest.mark.parametrize(
    "error",
    [
        pytest.param(OSError("Host is down"), id="connection_error"),
        pytest.param(SoCoUPnPException("Poll failed", 500, ""), id="upnp_error"),
    ],
)
async def test_tv_autoplay_poll_error(
    hass: HomeAssistant,
    async_setup_sonos: Callable[[], Coroutine[Any, Any, None]],
    soco: MockSoCo,
    speaker_info: dict[str, str],
    caplog: pytest.LogCaptureFixture,
    attribute: str,
    method_name: str,
    error: OSError | SoCoUPnPException,
) -> None:
    """Test that polling errors can be logged from the entity worker thread."""
    entity_id = f"switch.zone_a_{attribute}"
    speaker_info["model_name"] = "Sonos Beam"
    soco.get_speaker_info.return_value = speaker_info
    soco.deviceProperties.GetAutoplayRoomUUID.side_effect = None
    soco.deviceProperties.GetAutoplayRoomUUID.return_value = {
        "RoomUUID": "",
        "Source": "TV",
    }
    soco.deviceProperties.GetAutoplayLinkedZones.side_effect = None
    soco.deviceProperties.GetAutoplayLinkedZones.return_value = {
        "IncludeLinkedZones": "1",
        "Source": "TV",
    }
    await async_setup_sonos()

    caplog.clear()
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.sonos.entity")
    getattr(soco.deviceProperties, method_name).side_effect = error
    await async_update_entity(hass, entity_id)

    assert f"Could not poll: {error}" in caplog.text
    assert hass.states.get(entity_id).state == STATE_OFF


async def test_tv_autoplay_not_created_for_non_ht(
    hass: HomeAssistant,
    async_autosetup_sonos,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that TV autoplay switch is not created when device raises SoCoUPnPException.

    Non-HT devices don't support the GetAutoplayRoomUUID action and raise
    SoCoUPnPException, which is the capability check we rely on. The conftest
    mock raises SoCoUPnPException by default to simulate non-HT devices.
    """
    entity_id = f"switch.zone_a_{ATTR_TV_AUTOPLAY}"
    assert entity_id not in entity_registry.entities


async def test_tv_autoplay_toggle_failure_raises(
    hass: HomeAssistant,
    async_setup_sonos,
    soco: MockSoCo,
    speaker_info: dict[str, str],
) -> None:
    """Test that HomeAssistantError is raised when TV autoplay toggle fails."""
    entity_id = f"switch.zone_a_{ATTR_TV_AUTOPLAY}"

    speaker_info["model_name"] = "Sonos Beam"
    soco.get_speaker_info.return_value = speaker_info
    soco.deviceProperties.GetAutoplayRoomUUID = Mock(
        return_value={"RoomUUID": "", "Source": "TV"}
    )
    await async_setup_sonos()

    soco.deviceProperties.SetAutoplayRoomUUID = Mock(
        side_effect=SoCoUPnPException("Toggle failed", 500, "")
    )
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )


async def test_tv_ungroup_autoplay_switch(
    hass: HomeAssistant,
    async_setup_sonos,
    soco: MockSoCo,
    speaker_info: dict[str, str],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test ungroup-on-autoplay switch creation, state and turn on/off."""
    entity_id = f"switch.zone_a_{ATTR_TV_UNGROUP_AUTOPLAY}"

    speaker_info["model_name"] = "Sonos Beam"
    soco.get_speaker_info.return_value = speaker_info
    soco.deviceProperties.GetAutoplayRoomUUID = Mock(
        return_value={"RoomUUID": soco.uid, "Source": "TV"}
    )
    # IncludeLinkedZones=0 means "don't include linked zones" = ungroup = ON
    soco.deviceProperties.GetAutoplayLinkedZones = Mock(
        return_value={"IncludeLinkedZones": "0", "Source": "TV"}
    )
    await async_setup_sonos()

    assert entity_registry.entities.get(entity_id) is not None

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON

    # Turn off: should send IncludeLinkedZones=1 (include group = stop ungrouping)
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    soco.deviceProperties.SetAutoplayLinkedZones.assert_called_once_with(
        [("IncludeLinkedZones", "1"), ("Source", "TV")]
    )
    soco.deviceProperties.SetAutoplayLinkedZones.reset_mock()

    # Turn on: should send IncludeLinkedZones=0 (don't include group = ungroup)
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    soco.deviceProperties.SetAutoplayLinkedZones.assert_called_once_with(
        [("IncludeLinkedZones", "0"), ("Source", "TV")]
    )


async def test_tv_ungroup_autoplay_available_independently_of_tv_autoplay(
    hass: HomeAssistant,
    async_setup_sonos,
    soco: MockSoCo,
    speaker_info: dict[str, str],
    entity_registry: er.EntityRegistry,
) -> None:
    """Test ungroup-on-autoplay reflects device state regardless of TV autoplay state.

    The device manages the dependency between the two settings. HA should poll
    the actual device value and not force the switch unavailable or off.
    """
    ungroup_id = f"switch.zone_a_{ATTR_TV_UNGROUP_AUTOPLAY}"

    speaker_info["model_name"] = "Sonos Beam"
    soco.get_speaker_info.return_value = speaker_info
    # TV autoplay is disabled — the scenario we're testing
    soco.deviceProperties.GetAutoplayRoomUUID = Mock(
        return_value={"RoomUUID": "", "Source": "TV"}
    )
    # IncludeLinkedZones=0 means ungroup = ON, even when TV autoplay is disabled.
    soco.deviceProperties.GetAutoplayLinkedZones = Mock(
        return_value={"IncludeLinkedZones": "0", "Source": "TV"}
    )
    await async_setup_sonos()

    state = hass.states.get(ungroup_id)
    assert state is not None
    assert state.state == STATE_ON
    assert state.state != STATE_UNAVAILABLE

    # Simulate the device reporting ungroup as off while TV autoplay remains
    # disabled. The switch should show OFF, not unavailable.
    soco.deviceProperties.GetAutoplayRoomUUID = Mock(
        return_value={"RoomUUID": "", "Source": "TV"}
    )
    soco.deviceProperties.GetAutoplayLinkedZones = Mock(
        return_value={"IncludeLinkedZones": "1", "Source": "TV"}
    )
    await async_update_entity(hass, ungroup_id)

    state = hass.states.get(ungroup_id)
    assert state is not None
    assert state.state == STATE_OFF
    assert state.state != STATE_UNAVAILABLE


async def test_tv_ungroup_autoplay_unavailable_when_linked_zones_missing(
    hass: HomeAssistant,
    async_setup_sonos,
    soco: MockSoCo,
    speaker_info: dict[str, str],
) -> None:
    """Test ungroup-on-autoplay unavailable without IncludeLinkedZones."""
    entity_id = f"switch.zone_a_{ATTR_TV_UNGROUP_AUTOPLAY}"

    speaker_info["model_name"] = "Sonos Beam"
    soco.get_speaker_info.return_value = speaker_info
    soco.deviceProperties.GetAutoplayRoomUUID = Mock(
        return_value={"RoomUUID": soco.uid, "Source": "TV"}
    )
    soco.deviceProperties.GetAutoplayLinkedZones = Mock(
        return_value={"IncludeLinkedZones": "0", "Source": "TV"}
    )
    await async_setup_sonos()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON

    # Simulate a poll where the response is missing IncludeLinkedZones
    soco.deviceProperties.GetAutoplayLinkedZones = Mock(return_value={"Source": "TV"})
    await async_update_entity(hass, entity_id)

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def test_tv_ungroup_autoplay_toggle_failure_raises(
    hass: HomeAssistant,
    async_setup_sonos,
    soco: MockSoCo,
    speaker_info: dict[str, str],
) -> None:
    """Test that HomeAssistantError is raised when ungroup-on-autoplay toggle fails."""
    entity_id = f"switch.zone_a_{ATTR_TV_UNGROUP_AUTOPLAY}"

    speaker_info["model_name"] = "Sonos Beam"
    soco.get_speaker_info.return_value = speaker_info
    soco.deviceProperties.GetAutoplayRoomUUID = Mock(
        return_value={"RoomUUID": soco.uid, "Source": "TV"}
    )
    soco.deviceProperties.GetAutoplayLinkedZones = Mock(
        return_value={"IncludeLinkedZones": "0", "Source": "TV"}
    )
    await async_setup_sonos()

    soco.deviceProperties.SetAutoplayLinkedZones = Mock(
        side_effect=SoCoUPnPException("Toggle failed", 500, "")
    )
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )


async def test_tv_ungroup_autoplay_not_created_for_non_ht(
    hass: HomeAssistant,
    async_autosetup_sonos,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test ungroup-on-autoplay switch not created on SoCoUPnPException.

    Non-HT devices don't support the GetAutoplayLinkedZones action and raise
    SoCoUPnPException, which is the capability check we rely on. The conftest
    mock raises SoCoUPnPException by default to simulate non-HT devices.
    """
    entity_id = f"switch.zone_a_{ATTR_TV_UNGROUP_AUTOPLAY}"
    assert entity_id not in entity_registry.entities


async def test_alarms_multiple_households(
    hass: HomeAssistant,
    async_setup_sonos: Callable[[], Coroutine[Any, Any, None]],
    soco_factory: SoCoMockFactory,
    alarm_clock: SonosMockAlarmClock,
    discover: MagicMock,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test alarms with the same ID in two households are kept separate."""
    soco_b = soco_factory.cache_mock(MockSoCo(), "10.10.10.2", "Bedroom")
    soco_b.household_id = "household_b"
    soco_b.alarmClock = SonosMockAlarmClock(
        {
            "CurrentAlarmListVersion": f"{soco_b.uid}:3",
            "CurrentAlarmList": "<Alarms>"
            '<Alarm ID="14" StartTime="08:00:00" Duration="02:00:00" '
            f'Recurrence="DAILY" Enabled="0" RoomUUID="{soco_b.uid}" '
            'ProgramURI="x-rincon-buzzer:0" ProgramMetaData="" '
            'PlayMode="SHUFFLE_NOREPEAT" Volume="25" IncludeLinkedZones="0"/>'
            "</Alarms>",
        },
        soco_b.ip_address,
    )
    await async_setup_sonos()

    discover.call_args.args[1](
        SsdpServiceInfo(
            ssdp_location=f"http://{soco_b.ip_address}/",
            ssdp_st="urn:schemas-upnp-org:device:ZonePlayer:1",
            ssdp_usn=f"uuid:{soco_b.uid}_MR::urn:schemas-upnp-org:service:GroupRenderingControl:1",
            upnp={ATTR_UPNP_UDN: f"uuid:{soco_b.uid}"},
        ),
        SsdpChange.ALIVE,
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entity_registry.async_get_entity_id(
        SWITCH_DOMAIN, DOMAIN, ALARM_14_UNIQUE_ID
    )
    assert entity_registry.async_get_entity_id(
        SWITCH_DOMAIN, DOMAIN, "alarm-household_b:14"
    )
    assert hass.states.get("switch.zone_a_daily_alarm_07_00").state == STATE_ON
    assert hass.states.get("switch.bedroom_daily_alarm_08_00").state == STATE_OFF

    # When subscriptions fail, each household only polls its own speakers.
    alarm_clock.ListAlarms.reset_mock()
    soco_b.alarmClock.ListAlarms.reset_mock()
    caplog.clear()
    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL)
    await hass.async_block_till_done(wait_background_tasks=True)
    # Let the debounced household poll run.
    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL * 2)
    await hass.async_block_till_done(wait_background_tasks=True)

    alarm_clock.ListAlarms.assert_called_once()
    soco_b.alarmClock.ListAlarms.assert_called_once()
    assert "Could not refresh" not in caplog.text

    # update_alarm works for each household, and toggling that household's
    # alarm switch keeps the updated time.
    for media_player, switch, alarm_clock_mock in (
        ("media_player.zone_a", "switch.zone_a_daily_alarm_07_00", alarm_clock),
        ("media_player.bedroom", "switch.bedroom_daily_alarm_08_00", soco_b.alarmClock),
    ):
        await hass.services.async_call(
            DOMAIN,
            SonosService.UPDATE_ALARM,
            {
                TargetKey.ENTITY_ID: media_player,
                SonosServiceArgument.ALARM_ID: 14,
                SonosServiceArgument.TIME: "09:30:00",
            },
            blocking=True,
        )
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TOGGLE,
            {TargetKey.ENTITY_ID: switch},
            blocking=True,
        )
        assert alarm_clock_mock.UpdateAlarm.call_count == 2
        sent = dict(alarm_clock_mock.UpdateAlarm.call_args.args[0])
        assert sent["StartLocalTime"] == "09:30:00"


async def test_alarm_setup_for_undiscovered_speaker(
    hass: HomeAssistant,
    async_setup_sonos,
    alarm_clock,
    entity_registry: er.EntityRegistry,
    soco_factory: SoCoMockFactory,
    discover,
) -> None:
    """Test alarm creation on a speaker discovered after setup."""

    soco_bedroom = soco_factory.cache_mock(MockSoCo(), "10.10.10.2", "Bedroom")
    one_alarm = copy(alarm_clock.ListAlarms.return_value)
    one_alarm["CurrentAlarmList"] = one_alarm["CurrentAlarmList"].replace(
        "RINCON_test", soco_bedroom.uid
    )
    alarm_clock.ListAlarms.return_value = one_alarm
    await async_setup_sonos()

    # Switch should not be created since the speaker isn't discovered yet
    assert "switch.bedroom_daily_alarm_07_00" not in entity_registry.entities

    # Simulate discovery of the bedroom speaker
    discover.call_args.args[1](
        SsdpServiceInfo(
            ssdp_location=f"http://{soco_bedroom.ip_address}/",
            ssdp_st="urn:schemas-upnp-org:device:ZonePlayer:1",
            ssdp_usn=f"uuid:{soco_bedroom.uid}_MR::urn:schemas-upnp-org:service:GroupRenderingControl:1",
            upnp={ATTR_UPNP_UDN: f"uuid:{soco_bedroom.uid}"},
        ),
        SsdpChange.ALIVE,
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert "switch.bedroom_daily_alarm_07_00" in entity_registry.entities


async def test_disable_crossfade(
    hass: HomeAssistant, sonos_setup_two_speakers: list[MockSoCo]
) -> None:
    """Send crossfade changes to the group coordinator."""
    coordinator, member = sonos_setup_two_speakers
    group_speakers(coordinator, member)
    await hass.async_block_till_done(wait_background_tasks=True)
    member.group.coordinator = coordinator
    coordinator.cross_fade = member.cross_fade = True
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {"entity_id": "switch.bedroom_crossfade"},
        blocking=True,
    )
    assert coordinator.cross_fade is False
    assert member.cross_fade is True


@pytest.mark.usefixtures("async_autosetup_sonos")
async def test_unchanged_alarm_version(
    hass: HomeAssistant, soco: MockSoCo, alarm_event: SonosMockEvent
) -> None:
    """Ignore a clock update if the alarm version has already been loaded."""
    service = soco.alarmClock
    alarm_event.variables["alarm_list_version"] = service.ListAlarms.return_value[
        "CurrentAlarmListVersion"
    ]
    service.ListAlarms.reset_mock()
    service.subscribe.return_value.callback(alarm_event)
    await hass.async_block_till_done(wait_background_tasks=True)
    service.ListAlarms.assert_not_called()
    assert hass.states.get("switch.zone_a_daily_alarm_07_00").state == STATE_ON
