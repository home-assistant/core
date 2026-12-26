"""Test the switches that turn the detections of a Hikvision camera on and off."""

import asyncio
from datetime import timedelta
import threading
from typing import Any
from unittest.mock import MagicMock, patch
import uuid

from freezegun.api import FrozenDateTimeFactory
from pyhik.image import ImageChannelInfo, ImageWriteResult
from pyhik.isapi import (
    DETECTIONS,
    ISAPIAuthError,
    ISAPIConnectionError,
    ISAPIError,
    ISAPINotSupportedError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.hikvision import IMAGE_SETTINGS_RETRY_INTERVAL
from homeassistant.components.hikvision.const import CONF_RANDOM_ID, DOMAIN
from homeassistant.components.hikvision.coordinator import (
    NVR_SCAN_INTERVAL,
    SCAN_INTERVAL,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_PASSWORD,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import setup_integration
from .conftest import TEST_DEVICE_ID

MOTION = "switch.front_camera_motion_detection"
LINE = "switch.front_camera_line_crossing_detection"
INTRUSION = "switch.front_camera_intrusion_detection"
TAMPERING = "switch.front_camera_video_tampering_detection"
SCENE_CHANGE = "switch.front_camera_scene_change_detection"
HLC = "switch.front_camera_highlight_compensation"
CHANNEL_1_INTRUSION = "switch.front_camera_channel_1_intrusion_detection"
CHANNEL_2_INTRUSION = "switch.front_camera_channel_2_intrusion_detection"
CHANNEL_1_HLC = "switch.front_camera_channel_1_highlight_compensation"


@pytest.fixture
def platforms() -> list[Platform]:
    """Return platforms to load during test."""
    return [Platform.SWITCH]


async def _async_poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def _async_unload_during_a_read(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entry: MockConfigEntry,
    client: MagicMock,
    asked: list[str],
) -> tuple[threading.Event, asyncio.Task[bool]]:
    """Start a poll whose first read waits, and unload the entry while it does.

    Return what lets the read go on, and the unload, which waits for the poll.
    """
    read = client.get_detection_enabled.side_effect
    started = threading.Event()
    release = threading.Event()

    def _read(detection: str, channel: int | str = 1) -> bool:
        asked.append(detection)
        started.set()
        release.wait(5)
        return read(detection, channel)

    client.get_detection_enabled.side_effect = _read
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    assert await hass.async_add_executor_job(started.wait, 5)
    unload = hass.async_create_task(hass.config_entries.async_unload(entry.entry_id))
    for _ in range(100):
        if entry.state is ConfigEntryState.UNLOAD_IN_PROGRESS:
            break
        await asyncio.sleep(0)
    assert entry.state is ConfigEntryState.UNLOAD_IN_PROGRESS
    return release, unload


@pytest.mark.usefixtures("mock_hikcamera", "mock_image_settings")
async def test_no_switch_without_detections(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a camera that has none of the detections gets no detection switch."""
    await setup_integration(hass, mock_config_entry)

    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert entries
    assert not any(entry.unique_id.endswith("_detection") for entry in entries)


@pytest.mark.usefixtures("mock_hikcamera", "mock_detections")
@pytest.mark.parametrize(
    ("service", "entity_id", "detection", "enabled", "state"),
    [
        (SwitchService.TURN_OFF, INTRUSION, "fieldDetection", False, STATE_OFF),
        (SwitchService.TURN_ON, SCENE_CHANGE, "sceneChangeDetection", True, STATE_ON),
    ],
)
async def test_turn_on_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    service: str,
    entity_id: str,
    detection: str,
    enabled: bool,
    state: str,
) -> None:
    """Test a switch turns its detection on or off, and shows it."""
    await setup_integration(hass, mock_config_entry)
    polls = mock_image_settings.get_image_values.call_count

    await hass.services.async_call(
        SWITCH_DOMAIN, service, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_image_settings.set_detection_enabled.assert_called_once_with(
        detection, enabled, channel=1
    )
    assert hass.states.get(entity_id).state == state
    # Read again after the change, as for an image setting.
    assert mock_image_settings.get_image_values.call_count == polls + 1


@pytest.mark.usefixtures("mock_hikcamera", "mock_detections")
async def test_follows_the_camera(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    detections: dict[str, bool],
) -> None:
    """Test a change made on the camera shows at the next poll."""
    await setup_integration(hass, mock_config_entry)

    detections["tamperDetection"] = True
    await _async_poll(hass, freezer)

    assert hass.states.get(TAMPERING).state == STATE_ON


@pytest.mark.usefixtures("mock_hikcamera", "mock_detections")
async def test_only_the_detections_the_camera_has_are_read_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a poll does not ask again for the detections the camera does not have."""
    await setup_integration(hass, mock_config_entry)
    asked = mock_image_settings.get_detection_enabled
    # The first poll asked for all of them.
    assert asked.call_count == 8
    asked.reset_mock()

    await _async_poll(hass, freezer)

    assert sorted(call.args[0] for call in asked.call_args_list) == sorted(
        [
            "motionDetection",
            "lineDetection",
            "fieldDetection",
            "tamperDetection",
            "sceneChangeDetection",
        ]
    )
    assert {call.args[1] for call in asked.call_args_list} == {1}


@pytest.mark.usefixtures("mock_hikcamera", "mock_detections")
@pytest.mark.parametrize(
    "error",
    [
        ISAPIError("Request failed with status 500", 500, "deviceError"),
        ISAPINotSupportedError("not supported", 403, "notSupport"),
        ISAPIAuthError("Insufficient permissions", 403, "lowPrivilege"),
    ],
)
async def test_unavailable_while_it_cannot_be_read(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    error: ISAPIError,
) -> None:
    """Test a detection that cannot be read is unavailable, and the others are not.

    It comes back once it can be read again.
    """
    await setup_integration(hass, mock_config_entry)
    read = mock_image_settings.get_detection_enabled.side_effect

    def _read(detection: str, channel: int | str = 1) -> bool:
        if detection == "lineDetection":
            raise error
        return read(detection, channel)

    mock_image_settings.get_detection_enabled.side_effect = _read
    await _async_poll(hass, freezer)

    assert hass.states.get(LINE).state == STATE_UNAVAILABLE
    assert hass.states.get(MOTION).state == STATE_ON
    # An image setting is not touched by a detection's error.
    assert hass.states.get(HLC).state == STATE_ON

    mock_image_settings.get_detection_enabled.side_effect = read
    await _async_poll(hass, freezer)

    assert hass.states.get(LINE).state == STATE_ON


@pytest.mark.usefixtures("mock_hikcamera", "mock_detections")
async def test_kept_when_the_first_read_fails(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a detection that failed to answer the first poll still gets its switch.

    The camera has it: only "not supported" or a refusal leaves one out.
    """
    read = mock_image_settings.get_detection_enabled.side_effect
    failing = True

    def _read(detection: str, channel: int | str = 1) -> bool:
        if failing and detection == "fieldDetection":
            raise ISAPIError("Request failed with status 500", 500, "deviceError")
        return read(detection, channel)

    mock_image_settings.get_detection_enabled.side_effect = _read
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(INTRUSION).state == STATE_UNAVAILABLE

    failing = False
    await _async_poll(hass, freezer)

    assert hass.states.get(INTRUSION).state == STATE_ON


@pytest.mark.usefixtures("mock_hikcamera", "mock_detections")
async def test_not_allowed_is_left_out(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a detection the user may not read gets no switch, and is not a reauth."""
    read = mock_image_settings.get_detection_enabled.side_effect

    def _read(detection: str, channel: int | str = 1) -> bool:
        if detection == "motionDetection":
            raise ISAPIAuthError("Insufficient permissions", 403, "lowPrivilege")
        return read(detection, channel)

    mock_image_settings.get_detection_enabled.side_effect = _read
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(MOTION) is None
    assert hass.states.get(LINE).state == STATE_ON
    assert not hass.config_entries.flow.async_progress()


@pytest.mark.usefixtures("mock_detections")
async def test_rejected_password_while_reading_starts_reauth(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a 401 for a detection stops everything and asks for new credentials.

    The other detections are not asked with the rejected password.
    """
    await setup_integration(hass, mock_config_entry)
    asked: list[str] = []

    def _read(detection: str, channel: int | str = 1) -> bool:
        asked.append(detection)
        raise ISAPIAuthError("Invalid credentials", 401)

    mock_image_settings.get_detection_enabled.side_effect = _read
    await _async_poll(hass, freezer)

    assert asked == ["motionDetection"]
    mock_hikcamera.return_value.disconnect.assert_called_once()
    assert hass.states.get(MOTION).state == STATE_UNAVAILABLE
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


@pytest.mark.usefixtures("mock_hikcamera", "mock_detections")
async def test_refused_change(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a change the camera refuses is an error, and nothing changes."""
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.set_detection_enabled.side_effect = None
    mock_image_settings.set_detection_enabled.return_value = ImageWriteResult(
        False, 400, "badParameters"
    )

    with pytest.raises(HomeAssistantError, match="badParameters") as err:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: LINE},
            blocking=True,
        )

    # A detection is not an image setting: the message does not say so.
    assert err.value.translation_key == "setting_refused"
    assert hass.states.get(LINE).state == STATE_ON


@pytest.mark.usefixtures("mock_hikcamera", "mock_detections")
@pytest.mark.parametrize(
    ("result", "error", "key"),
    [
        (ImageWriteResult(False, 403, "lowPrivilege"), None, "setting_not_allowed"),
        (None, ISAPIAuthError("Insufficient permissions", 403), "setting_not_allowed"),
        (None, ISAPIError("Invalid XML"), "setting_error"),
    ],
)
async def test_change_errors_are_about_the_setting(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    result: ImageWriteResult | None,
    error: ISAPIError | None,
    key: str,
) -> None:
    """Test the errors of a detection change are not those of an image setting."""
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.set_detection_enabled.side_effect = error
    mock_image_settings.set_detection_enabled.return_value = result

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: LINE},
            blocking=True,
        )

    assert err.value.translation_key == key
    assert hass.states.get(LINE).state == STATE_ON


@pytest.mark.usefixtures("mock_hikcamera", "mock_detections")
async def test_change_while_closed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a change once the settings are being reloaded says so, for any setting."""
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    coordinator.closed = True

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: LINE},
            blocking=True,
        )

    assert err.value.translation_key == "settings_closed"
    mock_image_settings.set_detection_enabled.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera", "mock_detections")
async def test_change_queued_when_new_credentials_are_saved(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a change the worker finds replaced says so, not as an image setting.

    Checked before it is sent: a busy executor starts the request later.
    """
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    add_job = hass.async_add_executor_job

    def _queue(target: Any, *args: Any) -> asyncio.Future[Any]:
        # The request is the job queued while the client's lock is held.
        if coordinator.lock.locked():
            hass.config_entries.async_update_entry(
                mock_config_entry,
                data={**mock_config_entry.data, CONF_PASSWORD: "corrected"},
            )
        return add_job(target, *args)

    with (
        patch.object(hass, "async_add_executor_job", _queue),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: LINE},
            blocking=True,
        )

    assert err.value.translation_key == "settings_closed"
    mock_image_settings.set_detection_enabled.assert_not_called()


@pytest.mark.usefixtures("mock_detections")
async def test_rejected_password_while_changing_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a 401 for a change stops everything and asks for new credentials."""
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.set_detection_enabled.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )

    with pytest.raises(HomeAssistantError, match="rejected the username or password"):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: TAMPERING},
            blocking=True,
        )
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_hikcamera.return_value.disconnect.assert_called_once()
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


@pytest.mark.usefixtures("mock_hik_nvr", "mock_detections")
@pytest.mark.parametrize("amount_of_channels", [2])
async def test_nvr_camera_detections(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the detections of an NVR's camera are read and set with its channel.

    The switches are on the device of the channel.
    """
    client = mock_image_settings
    settings = client.get_image_settings.return_value
    values = client.get_image_values.return_value
    client.get_image_channels.side_effect = None
    client.get_image_channels.return_value = [ImageChannelInfo(2, True, 2)]
    client.get_image_settings.side_effect = lambda channel=1, proxy=False: settings
    client.get_image_values.side_effect = lambda channel=1, proxy=False: dict(values)

    await setup_integration(hass, mock_config_entry)

    entity_id = "switch.front_camera_channel_2_intrusion_detection"
    assert hass.states.get(entity_id).state == STATE_ON
    # The video channel the image list leaves out is asked too.
    assert {call.args[1] for call in client.get_detection_enabled.call_args_list} == {
        1,
        2,
    }
    assert (
        hass.states.get("switch.front_camera_channel_1_intrusion_detection").state
        == STATE_ON
    )
    entry = entity_registry.async_get(entity_id)
    assert entry is not None
    assert entry.unique_id == f"{TEST_DEVICE_ID}_2_intrusion_detection"
    device = device_registry.async_get(entry.device_id)
    assert device is not None
    assert (
        "hikvision",
        f"{TEST_DEVICE_ID}_2",
    ) in device.identifiers

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    client.set_detection_enabled.assert_called_once_with(
        "fieldDetection", False, channel=2
    )
    freezer.tick(NVR_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_OFF


@pytest.mark.usefixtures("mock_hik_nvr", "mock_detections")
@pytest.mark.parametrize("amount_of_channels", [2])
async def test_the_detections_of_an_nvr_with_a_made_up_id_stay_on_their_camera(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the detection switches of a channel are not moved onto the recorder.

    The entry keeps its made-up ID, and links its entities once the platforms are
    set up: a switch's unique ID names its channel.
    """
    client = mock_image_settings
    settings = client.get_image_settings.return_value
    values = client.get_image_values.return_value
    client.get_image_channels.side_effect = None
    client.get_image_channels.return_value = [ImageChannelInfo(2, True, 2)]
    client.get_image_settings.side_effect = lambda channel=1, proxy=False: settings
    client.get_image_values.side_effect = lambda channel=1, proxy=False: dict(values)
    stored = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=stored,
        data={**mock_config_entry.data, CONF_RANDOM_ID: True},
    )
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entry = entity_registry.async_get(
        "switch.front_camera_channel_2_intrusion_detection"
    )
    assert entry is not None
    assert entry.unique_id == f"{stored}_2_intrusion_detection"
    device = device_registry.async_get(entry.device_id)
    assert device is not None
    assert device.identifiers == {(DOMAIN, f"{stored}_2")}


@pytest.mark.usefixtures("mock_hik_nvr", "mock_detections")
@pytest.mark.parametrize("amount_of_channels", [2])
async def test_a_listed_camera_whose_video_is_off_gets_no_detections(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    mock_channels: list[MagicMock],
) -> None:
    """Test a camera the NVR turned off has no switches, even if its image is listed.

    It has no camera entity either. One whose video the NVR does not report is
    kept: only its image settings are known.
    """
    client = mock_image_settings
    settings = client.get_image_settings.return_value
    values = client.get_image_values.return_value
    client.get_image_channels.side_effect = None
    client.get_image_channels.return_value = [
        ImageChannelInfo(2, True, 2),
        ImageChannelInfo(3, True, 3),
    ]
    client.get_image_settings.side_effect = lambda channel=1, proxy=False: settings
    client.get_image_values.side_effect = lambda channel=1, proxy=False: dict(values)
    mock_channels[1].enabled = False

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("switch.front_camera_channel_2_intrusion_detection") is None
    assert {call.args[1] for call in client.get_detection_enabled.call_args_list} == {
        1,
        3,
    }


@pytest.mark.usefixtures("mock_hik_nvr")
@pytest.mark.parametrize("amount_of_channels", [2])
async def test_a_camera_with_nothing_to_read_is_not_asked_by_the_retry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a camera found with neither image settings nor detections is left out.

    The retry another camera recovered by reloads the entry: the setup would ask it
    all again, and be refused, and log it, again.
    """
    client = mock_image_settings
    settings = client.get_image_settings.return_value
    values = client.get_image_values.return_value
    # Refused for good, and busy once.
    errors = {
        1: [ISAPINotSupportedError("not supported", 403, "notSupport")] * 3,
        2: [ISAPIError("busy", 503, "serviceUnavailable")],
    }
    asked: list[int] = []

    def _get_image_settings(channel: int = 1, proxy: bool = False) -> Any:
        asked.append(channel)
        for error in errors[channel][:1]:
            errors[channel].remove(error)
            raise error
        return settings

    client.get_image_channels.side_effect = None
    client.get_image_channels.return_value = [
        ImageChannelInfo(1, True, 1),
        ImageChannelInfo(2, True, 2),
    ]
    client.get_image_settings.side_effect = _get_image_settings
    client.get_image_values.side_effect = lambda channel=1, proxy=False: dict(values)
    client.get_detection_enabled.side_effect = ISAPINotSupportedError(
        "not supported", 403, "notSupport"
    )
    await setup_integration(hass, mock_config_entry)
    asked.clear()
    client.get_detection_enabled.reset_mock()

    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("switch.front_camera_channel_2_highlight_compensation")
    assert 1 not in asked
    assert 1 not in {
        call.args[1] for call in client.get_detection_enabled.call_args_list
    }


@pytest.mark.usefixtures("mock_hik_nvr", "mock_detections")
@pytest.mark.parametrize("amount_of_channels", [2])
async def test_a_setup_out_of_time_keeps_the_detections_read_before(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a camera an earlier setup read keeps its detections, read or not now.

    Its switches would be gone until a setup has the time to read it again.
    """
    client = mock_image_settings
    settings = client.get_image_settings.return_value
    values = client.get_image_values.return_value
    client.get_image_channels.side_effect = None
    client.get_image_channels.return_value = [ImageChannelInfo(2, True, 2)]
    client.get_image_settings.side_effect = lambda channel=1, proxy=False: settings
    client.get_image_values.side_effect = lambda channel=1, proxy=False: dict(values)
    enabled = client.get_detection_enabled.side_effect

    def _slow(*args: Any, **kwargs: Any) -> bool:
        freezer.tick(timedelta(seconds=5))
        return enabled(*args, **kwargs)

    client.get_detection_enabled.side_effect = _slow
    with patch(
        "homeassistant.components.hikvision.NVR_DISCOVERY_TIME", timedelta(seconds=5)
    ):
        await setup_integration(hass, mock_config_entry)
        assert hass.states.get(CHANNEL_2_INTRUSION).state == STATE_ON
        assert hass.states.get(CHANNEL_1_INTRUSION) is None

        for _ in range(2):
            freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(CHANNEL_1_INTRUSION).state == STATE_ON
    assert hass.states.get(CHANNEL_2_INTRUSION).state == STATE_ON


@pytest.mark.usefixtures("mock_hik_nvr", "mock_detections")
@pytest.mark.parametrize("amount_of_channels", [2])
async def test_a_camera_the_nvr_disabled_gets_no_detections_from_its_video_input(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a camera the NVR lists as disabled is not read from its video input."""
    client = mock_image_settings
    client.get_image_channels.side_effect = None
    client.get_image_channels.return_value = [ImageChannelInfo(2, False, 2)]

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(CHANNEL_1_INTRUSION).state == STATE_ON
    assert hass.states.get(CHANNEL_2_INTRUSION) is None


@pytest.mark.usefixtures("mock_hik_nvr", "mock_detections")
@pytest.mark.parametrize("amount_of_channels", [2])
async def test_a_camera_kept_without_its_image_settings_gets_them_later(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a camera read only for its detections is not kept as read.

    A later setup out of time would restore it without its image settings, and
    no retry would read them.
    """
    client = mock_image_settings
    settings = client.get_image_settings.return_value
    values = client.get_image_values.return_value
    client.get_image_channels.side_effect = None
    client.get_image_channels.return_value = [
        ImageChannelInfo(1, True, 1),
        ImageChannelInfo(2, True, 2),
    ]
    reachable = False

    def _get_image_settings(channel: int = 1, proxy: bool = False) -> object:
        if channel == 1 and not reachable:
            raise ISAPIConnectionError("timeout")
        return settings

    client.get_image_settings.side_effect = _get_image_settings
    client.get_image_values.side_effect = lambda channel=1, proxy=False: dict(values)
    enabled = client.get_detection_enabled.side_effect

    def _slow(*args: Any, **kwargs: Any) -> bool:
        freezer.tick(timedelta(seconds=5))
        return enabled(*args, **kwargs)

    client.get_detection_enabled.side_effect = _slow
    with patch(
        "homeassistant.components.hikvision.NVR_DISCOVERY_TIME", timedelta(seconds=5)
    ):
        await setup_integration(hass, mock_config_entry)
        assert hass.states.get(CHANNEL_1_INTRUSION).state == STATE_ON
        reachable = True
        for _ in range(4):
            freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(CHANNEL_1_HLC) is not None


def _have_detections(client: MagicMock, detections: dict[str, bool]) -> None:
    """Make the mocked device have the detections, without image settings."""

    def _get(detection: str, channel: int | str = 1) -> bool:
        if detection not in detections:
            raise ISAPINotSupportedError("not supported", 403, "notSupport")
        return detections[detection]

    client.get_detection_enabled.side_effect = _get


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_camera_without_image_settings_still_gets_its_detections(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    detections: dict[str, bool],
) -> None:
    """Test the detections do not need the image settings.

    No image values are read for a camera that has none, and its client stays open.
    """
    client = mock_isapi_client.return_value
    _have_detections(client, detections)

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(INTRUSION).state == STATE_ON
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    assert coordinator.settings == []
    client.get_image_values.assert_not_called()
    client.close.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera", "mock_detections")
@pytest.mark.parametrize(
    "error",
    [
        ISAPIError("busy", 503),
        # Not tried again by the setup.
        ISAPIAuthError("Insufficient permissions", 403, "lowPrivilege"),
    ],
)
async def test_detections_when_the_image_values_cannot_be_read(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    image_values: dict[str, str],
    error: ISAPIError,
) -> None:
    """Test a camera whose first image read fails keeps its detections.

    And its image settings, unavailable until the polls read them: the detections
    are found first, not left out with the camera.
    """
    mock_image_settings.get_image_values.side_effect = [error, image_values]

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(INTRUSION).state == STATE_ON
    assert hass.states.get(HLC).state == STATE_UNAVAILABLE

    await _async_poll(hass, freezer)

    assert hass.states.get(HLC).state == STATE_ON


@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.parametrize(
    "error",
    [
        ISAPIConnectionError("timed out"),
        ISAPIError("Request failed with status 500", 500, "deviceError"),
        ISAPINotSupportedError("busy", 503, "serviceUnavailable"),
    ],
)
async def test_a_poll_that_reads_no_detection_fails(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    detections: dict[str, bool],
    error: ISAPIError,
) -> None:
    """Test a camera with only detections fails its poll when none can be read.

    As the poll of the image settings does, until one can be read again.
    """
    client = mock_isapi_client.return_value
    _have_detections(client, detections)
    await setup_integration(hass, mock_config_entry)
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    read = client.get_detection_enabled.side_effect

    client.get_detection_enabled.side_effect = error
    await _async_poll(hass, freezer)

    assert not coordinator.last_update_success
    assert hass.states.get(INTRUSION).state == STATE_UNAVAILABLE

    client.get_detection_enabled.side_effect = read
    await _async_poll(hass, freezer)

    assert coordinator.last_update_success
    assert hass.states.get(INTRUSION).state == STATE_ON


@pytest.mark.usefixtures("mock_hikcamera", "mock_detections")
async def test_a_busy_detection_at_setup_gets_its_switch(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a detection the camera is too busy to read at setup is not left out.

    A 503 is a busy camera, not one without it: unavailable until it is read.
    """
    read = mock_image_settings.get_detection_enabled.side_effect
    # Busy at the first read only.
    busy = {
        "fieldDetection": [ISAPINotSupportedError("busy", 503, "serviceUnavailable")]
    }

    def _read(detection: str, channel: int | str = 1) -> bool:
        for error in busy.pop(detection, []):
            raise error
        return read(detection, channel)

    mock_image_settings.get_detection_enabled.side_effect = _read
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(INTRUSION).state == STATE_UNAVAILABLE

    await _async_poll(hass, freezer)

    assert hass.states.get(INTRUSION).state == STATE_ON


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_camera_not_reached_gets_no_detection(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
) -> None:
    """Test detections that cannot be reached at setup are not taken as there.

    The setup that follows the camera coming back finds them.
    """
    client = mock_isapi_client.return_value
    client.get_image_settings.side_effect = ISAPIConnectionError("timeout")
    client.get_detection_enabled.side_effect = ISAPIConnectionError("timeout")

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.runtime_data.image_coordinators == []
    assert not hass.states.async_entity_ids(SWITCH_DOMAIN)
    client.close.assert_called_once()


@pytest.mark.usefixtures("mock_hik_nvr")
@pytest.mark.parametrize("amount_of_channels", [2])
@pytest.mark.parametrize(
    ("listing_error", "listed"),
    [
        pytest.param(
            None,
            [ImageChannelInfo(1, True, 1), ImageChannelInfo(2, True, 2)],
            id="listed_without_image_settings",
        ),
        pytest.param(
            ISAPINotSupportedError("not supported", 403, "notSupport"),
            [],
            id="not_listed",
        ),
    ],
)
async def test_nvr_cameras_without_image_settings_get_their_detections(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    detections: dict[str, bool],
    listing_error: ISAPIError | None,
    listed: list[ImageChannelInfo],
) -> None:
    """Test each camera of an NVR gets its detections without image settings.

    Listed, but the NVR cannot proxy their image settings, or not listed at all:
    the video channels of the NVR are used.
    """
    client = mock_isapi_client.return_value
    client.get_image_channels.side_effect = listing_error
    client.get_image_channels.return_value = listed
    _have_detections(client, detections)

    await setup_integration(hass, mock_config_entry)

    for channel in (1, 2):
        state = hass.states.get(
            f"switch.front_camera_channel_{channel}_intrusion_detection"
        )
        assert state is not None
        assert state.state == STATE_ON
    assert {call.args[1] for call in client.get_detection_enabled.call_args_list} == {
        1,
        2,
    }


@pytest.mark.usefixtures("mock_hik_nvr")
@pytest.mark.parametrize("amount_of_channels", [2])
async def test_a_disabled_channel_the_nvr_does_not_list_gets_no_detection(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    mock_channels: list[MagicMock],
    detections: dict[str, bool],
) -> None:
    """Test a disabled video channel is not read for its detections.

    Its camera has no entity either.
    """
    mock_channels[1].enabled = False
    client = mock_isapi_client.return_value
    client.get_image_channels.side_effect = ISAPINotSupportedError(
        "not supported", 403, "notSupport"
    )
    _have_detections(client, detections)

    await setup_integration(hass, mock_config_entry)

    assert hass.states.get("switch.front_camera_channel_1_intrusion_detection")
    assert {call.args[1] for call in client.get_detection_enabled.call_args_list} == {1}


@pytest.mark.usefixtures("mock_hikcamera", "mock_detections")
async def test_the_detections_work_while_the_image_values_cannot_be_read(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    image_values: dict[str, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an error of the image values leaves the detections available.

    Only the image entities are unavailable until the values can be read again.
    """
    await setup_integration(hass, mock_config_entry)
    mock_image_settings.get_image_values.side_effect = ISAPIError(
        "Request failed with status 503", 503, "serviceUnavailable"
    )

    await _async_poll(hass, freezer)

    assert hass.states.get(MOTION).state == STATE_ON
    assert hass.states.get(HLC).state == STATE_UNAVAILABLE
    assert caplog.text.count("unable to read the image settings") == 1

    await _async_poll(hass, freezer)
    assert caplog.text.count("unable to read the image settings") == 1

    mock_image_settings.get_image_values.side_effect = None
    mock_image_settings.get_image_values.return_value = image_values
    await _async_poll(hass, freezer)

    assert hass.states.get(HLC).state != STATE_UNAVAILABLE
    assert "the image settings can be read again" in caplog.text


@pytest.mark.usefixtures("mock_hikcamera", "mock_detections")
@pytest.mark.parametrize(
    "error",
    [
        ISAPIConnectionError("timeout"),
        ISAPIAuthError("Invalid credentials", 401),
    ],
)
async def test_a_camera_out_of_reach_makes_the_detections_unavailable_too(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    error: ISAPIError,
) -> None:
    """Test the detections are not read when the camera is out of reach.

    It would not answer them either, and a rejected password is not sent again.
    """
    await setup_integration(hass, mock_config_entry)
    reads = mock_image_settings.get_detection_enabled.call_count
    mock_image_settings.get_image_values.side_effect = error

    await _async_poll(hass, freezer)

    assert hass.states.get(MOTION).state == STATE_UNAVAILABLE
    assert mock_image_settings.get_detection_enabled.call_count == reads


@pytest.mark.usefixtures("mock_hikcamera", "mock_detections")
async def test_a_detection_out_of_reach_at_setup_is_found_later(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a detection the camera did not answer at setup gets its switch later.

    The image settings were read, so no setup follows by itself: the detection is
    read again later, and the entry set up again once the camera answers it.
    """
    get = mock_image_settings.get_detection_enabled.side_effect
    reachable = False

    def _get(detection: str, channel: int | str = 1) -> bool:
        if detection == "lineDetection" and not reachable:
            raise ISAPIConnectionError("timeout")
        return get(detection, channel)

    mock_image_settings.get_detection_enabled.side_effect = _get
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(MOTION).state == STATE_ON
    assert hass.states.get(LINE) is None

    # Still out of reach: nothing is set up again.
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(LINE) is None

    reachable = True
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(LINE).state == STATE_ON


@pytest.mark.usefixtures("mock_hikcamera", "mock_detections")
async def test_a_poll_stops_asking_once_the_camera_is_out_of_reach(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the detections after one the camera did not answer are not asked.

    Each would wait as long, holding the client's lock. They are unavailable until
    the next poll; the ones read before keep their value.
    """
    await setup_integration(hass, mock_config_entry)
    read = mock_image_settings.get_detection_enabled.side_effect
    asked: list[str] = []
    reachable = False

    def _read(detection: str, channel: int | str = 1) -> bool:
        asked.append(detection)
        if detection == "lineDetection" and not reachable:
            raise ISAPIConnectionError("timeout")
        return read(detection, channel)

    mock_image_settings.get_detection_enabled.side_effect = _read
    await _async_poll(hass, freezer)

    assert asked == ["motionDetection", "lineDetection"]
    assert hass.states.get(MOTION).state == STATE_ON
    assert hass.states.get(LINE).state == STATE_UNAVAILABLE
    assert hass.states.get(INTRUSION).state == STATE_UNAVAILABLE

    reachable = True
    await _async_poll(hass, freezer)

    assert hass.states.get(INTRUSION).state == STATE_ON


@pytest.mark.usefixtures("mock_hikcamera", "mock_detections")
async def test_a_poll_stops_asking_once_the_entry_unloads(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the detections after an unload began are not asked.

    The unload waits for the poll, holding the client's lock, and the reload may
    bring new credentials the rest would be asked with.
    """
    await setup_integration(hass, mock_config_entry)
    asked: list[str] = []
    release, unload = await _async_unload_during_a_read(
        hass, freezer, mock_config_entry, mock_image_settings, asked
    )

    release.set()
    assert await unload
    await hass.async_block_till_done(wait_background_tasks=True)

    assert asked == ["motionDetection"]


@pytest.mark.usefixtures("mock_hikcamera", "mock_detections")
async def test_a_first_poll_out_of_reach_leaves_the_rest_to_the_retry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the detections a first poll did not ask are read again by the retry.

    Not taken as there, nor as missing: the retry of the setup asks them again.
    """
    read = mock_image_settings.get_detection_enabled.side_effect
    asked: list[str] = []

    def _read(detection: str, channel: int | str = 1) -> bool:
        asked.append(detection)
        if detection == "lineDetection":
            raise ISAPIConnectionError("timeout")
        return read(detection, channel)

    mock_image_settings.get_detection_enabled.side_effect = _read
    await setup_integration(hass, mock_config_entry)

    assert asked == ["motionDetection", "lineDetection"]
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    assert coordinator.detections == ["motionDetection"]
    assert coordinator.unreached_detections == list(DETECTIONS[1:])
    assert hass.states.get(INTRUSION) is None


@pytest.mark.usefixtures("mock_hikcamera", "mock_detections")
@pytest.mark.parametrize(
    "detections", [{"motionDetection": True, "lineDetection": True}]
)
async def test_a_busy_detection_keeps_the_retry_of_the_setup(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a detection out of reach at setup, then busy, is still found.

    The camera has it: the retry sets the entry up again, which gets its switch.
    """
    read = mock_image_settings.get_detection_enabled.side_effect
    failures = {
        "lineDetection": [
            ISAPIConnectionError("timeout"),
            ISAPINotSupportedError("busy", 503, "serviceUnavailable"),
        ]
    }

    def _read(detection: str, channel: int | str = 1) -> bool:
        for error in failures.get(detection, [])[:1]:
            failures[detection].remove(error)
            raise error
        return read(detection, channel)

    mock_image_settings.get_detection_enabled.side_effect = _read
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(LINE) is None

    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(LINE).state == STATE_ON


@pytest.mark.usefixtures("mock_detections")
async def test_the_retry_stops_between_detections_once_the_password_is_refused(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test no detection is asked once the stream is refused the password.

    One that the camera does not have makes the retry ask the next: it must not
    send the refused password again.
    """
    read = mock_image_settings.get_detection_enabled.side_effect
    asked: list[str] = []
    retrying = False

    def _read(detection: str, channel: int | str = 1) -> bool:
        asked.append(detection)
        if detection == "lineDetection":
            if retrying:
                mock_hikcamera.return_value.stream_auth_failed = True
                raise ISAPINotSupportedError("notSupport")
            raise ISAPIConnectionError("timeout")
        return read(detection, channel)

    mock_image_settings.get_detection_enabled.side_effect = _read
    await setup_integration(hass, mock_config_entry)
    asked.clear()
    retrying = True

    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert [detection for detection in asked if detection != "motionDetection"] == [
        "lineDetection"
    ]


@pytest.mark.usefixtures("mock_hikcamera", "mock_detections")
async def test_the_retry_stops_at_the_first_detection_out_of_reach(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test the retry asks no more detections once one times out.

    Each would wait as long, delaying the other probes of the retry.
    """
    read = mock_image_settings.get_detection_enabled.side_effect
    asked: list[str] = []

    def _read(detection: str, channel: int | str = 1) -> bool:
        asked.append(detection)
        if detection == "lineDetection":
            raise ISAPIConnectionError("timeout")
        return read(detection, channel)

    mock_image_settings.get_detection_enabled.side_effect = _read
    await setup_integration(hass, mock_config_entry)
    asked.clear()

    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # The polls ask the detection the first poll found; the retry the others.
    assert [detection for detection in asked if detection != "motionDetection"] == [
        "lineDetection"
    ]
