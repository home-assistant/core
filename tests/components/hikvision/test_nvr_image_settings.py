"""Test the Hikvision image settings of the cameras attached to an NVR."""

import asyncio
from collections.abc import Callable
import contextlib
from datetime import timedelta
import logging
import threading
from typing import Any
from unittest.mock import MagicMock, patch
import uuid

from freezegun.api import FrozenDateTimeFactory
from pyhik.constants import NVR_DEVICE
from pyhik.image import (
    ImageChannelInfo,
    ImageSetting,
    ImageWriteResult,
    parse_image_capabilities,
)
from pyhik.isapi import (
    ISAPIAuthError,
    ISAPIConnectionError,
    ISAPIError,
    ISAPINotSupportedError,
    RawResponse,
)
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
    async_load_fixture,
)
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.hikvision import (
    _CAMERAS_READ,
    _CHANNEL_TURNS,
    _SLOW_CHANNELS,
    IMAGE_SETTINGS_RETRY_INTERVAL,
    NVR_DISCOVERY_TIME,
)
from homeassistant.components.hikvision.const import (
    CONF_CAMERA_ENDPOINTS,
    CONF_CONFIRMED_ID,
    CONF_RANDOM_ID,
    CONF_RECORDER,
    CONF_RECORDER_ID,
    DOMAIN,
    EVENT_IMAGE_SETTING_CHANGED,
)
from homeassistant.components.hikvision.coordinator import (
    NVR_SCAN_INTERVAL,
    SCAN_INTERVAL,
)
from homeassistant.components.hikvision.diagnostics import (
    DIAGNOSTICS_TIME,
    async_get_config_entry_diagnostics,
)
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_HOST,
    CONF_PASSWORD,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    Platform,
    TargetKey,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    label_registry as lr,
)

from . import setup_integration
from .conftest import TEST_DEVICE_ID

HLC_1 = "switch.front_camera_channel_1_highlight_compensation"
HLC_2 = "switch.front_camera_channel_2_highlight_compensation"
SMART_LIGHT_2 = "switch.front_camera_channel_2_smart_supplement_light"
BLC_MODE_1 = "select.front_camera_channel_1_backlight_compensation_mode"
BLC_MODE_2 = "select.front_camera_channel_2_backlight_compensation_mode"

IMAGE_CHANNELS = [
    ImageChannelInfo(1, True, 1),
    ImageChannelInfo(2, True, 2),
    # Listed by the NVR, but nothing is connected.
    ImageChannelInfo(3, False, None),
]
PROXY_ERROR = ISAPIError("Request failed with status 503", 503, "serviceUnavailable")


@pytest.fixture
def platforms() -> list[Platform]:
    """Return platforms to load during test."""
    return [Platform.SWITCH]


@pytest.fixture
def amount_of_channels() -> int:
    """Return the amount of video channels of the NVR."""
    return 2


@pytest.fixture
async def settings(hass: HomeAssistant) -> list[ImageSetting]:
    """Return the image settings of an attached camera."""
    return parse_image_capabilities(
        await async_load_fixture(hass, "image_capabilities.xml", DOMAIN),
        await async_load_fixture(hass, "image_values.xml", DOMAIN),
    )


@pytest.fixture
def mock_nvr_image_settings(
    mock_isapi_client: MagicMock,
    settings: list[ImageSetting],
    image_values: dict[str, str],
) -> MagicMock:
    """Make the mocked client list and read the cameras attached to an NVR."""
    client = mock_isapi_client.return_value
    client.get_image_channels.side_effect = None
    client.get_image_channels.return_value = IMAGE_CHANNELS
    client.get_image_settings.side_effect = lambda channel=1, proxy=False: settings
    client.get_image_values.side_effect = lambda channel=1, proxy=False: dict(
        image_values
    )
    client.set_image_setting.return_value = ImageWriteResult(True, 200, "ok")
    client.set_image_linked_setting.return_value = ImageWriteResult(True, 200, "ok")
    return client


@pytest.fixture
def camera_endpoint_error() -> ISAPIError:
    """Return how a recorder answers the camera endpoints: busy, by default."""
    return ISAPIError("Request failed with status 503", 503, "serviceUnavailable")


@pytest.fixture
def recorder_with_camera_type(
    mock_nvr_image_settings: MagicMock,
    settings: list[ImageSetting],
    camera_endpoint_error: ISAPIError,
) -> MagicMock:
    """Make the mocked client a recorder that reports the type of a camera.

    It answers the camera endpoints with an error, and lists the cameras
    attached to it on the NVR's.
    """

    def get_image_settings(channel: int = 1, proxy: bool = False) -> list[ImageSetting]:
        for error in () if proxy else (camera_endpoint_error,):
            raise error
        return settings

    mock_nvr_image_settings.get_image_settings.side_effect = get_image_settings
    return mock_nvr_image_settings


def warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Return the warnings the integration logged."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == "homeassistant.components.hikvision"
        and record.levelno == logging.WARNING
    ]


@pytest.mark.parametrize("platforms", [[Platform.SWITCH, Platform.BINARY_SENSOR]])
@pytest.mark.usefixtures("mock_nvr_image_settings")
async def test_image_entities_share_the_device_of_the_channel_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hik_nvr: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the image entities of a channel are on the device the channel uses.

    The image channel ID is assumed to be the video channel the other entities
    of the channel are named after, so both must land on the same device.
    """
    mock_hik_nvr.return_value.current_event_states = {
        "Motion": [(False, 1), (False, 2)]
    }
    await setup_integration(hass, mock_config_entry)

    for channel, entity_id in ((1, HLC_1), (2, HLC_2)):
        image_entity = entity_registry.async_get(entity_id)
        others = [
            entity
            for entity in er.async_entries_for_config_entry(
                entity_registry, mock_config_entry.entry_id
            )
            if entity.domain == Platform.BINARY_SENSOR
            and entity.unique_id.endswith(f"_{channel}")
        ]
        assert others
        assert {entity.device_id for entity in others} == {image_entity.device_id}


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_an_unexpected_error_listing_the_cameras_leaves_out_their_settings(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the recorder is set up without image settings if listing them breaks.

    They are optional: the video and the events go on.
    """
    mock_nvr_image_settings.get_image_channels.side_effect = ValueError("bad XML")

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(HLC_1) is None
    assert "Unexpected error listing the image channels" in caplog.text


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_an_unexpected_error_reading_a_camera_leaves_out_only_its_settings(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    settings: list[ImageSetting],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a camera whose settings cannot be parsed is left out, not the recorder.

    The other cameras get theirs, and the video and the events go on.
    """

    def _get_image_settings(
        channel: int = 1, proxy: bool = False
    ) -> list[ImageSetting]:
        for error in () if channel == 1 else (ValueError("bad XML"),):
            raise error
        return settings

    mock_nvr_image_settings.get_image_settings.side_effect = _get_image_settings

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(HLC_1).state == STATE_ON
    assert hass.states.get(HLC_2) is None
    assert "Unexpected error reading the image settings of channel 2" in caplog.text


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_the_retry_does_not_ask_again_a_camera_without_the_settings(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
) -> None:
    """Test a camera refused for good is not asked by the retry of a busy one.

    Each retry would be refused, and logged, again. A reload by the user asks it
    again: its permissions or its firmware may have changed.
    """
    errors = {
        1: ISAPINotSupportedError("not supported", 403, "notSupport"),
        2: ISAPIError("busy", 503, "serviceUnavailable"),
    }
    asked: list[int] = []

    def _get_image_settings(
        channel: int = 1, proxy: bool = False
    ) -> list[ImageSetting]:
        asked.append(channel)
        raise errors[channel]

    mock_nvr_image_settings.get_image_settings.side_effect = _get_image_settings
    await setup_integration(hass, mock_config_entry)
    assert sorted(asked) == [1, 2]

    asked.clear()
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert asked == [2]

    asked.clear()
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert sorted(asked) == [1, 2]


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_an_unexpected_error_of_one_camera_does_not_stop_the_retry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    settings: list[ImageSetting],
) -> None:
    """Test the retry reads the other cameras when one fails unexpectedly.

    It would end the retry each time, before the cameras behind it.
    """
    errors = {
        1: [ISAPIConnectionError("timeout"), ValueError("bad XML")],
        2: [ISAPIConnectionError("timeout")],
    }

    def _get_image_settings(
        channel: int = 1, proxy: bool = False
    ) -> list[ImageSetting]:
        for error in errors[channel][:1]:
            errors[channel].remove(error)
            raise error
        return settings

    mock_nvr_image_settings.get_image_settings.side_effect = _get_image_settings
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(HLC_2) is None

    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(HLC_2).state == STATE_ON


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_the_reload_of_a_recovered_retry_does_not_ask_a_camera_without_them(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    settings: list[ImageSetting],
) -> None:
    """Test the reload a recovered retry starts skips a camera refused for good.

    As the retry itself does: it would be refused, and logged, again.
    """
    errors = {
        1: [ISAPINotSupportedError("not supported", 403, "notSupport")] * 3,
        2: [ISAPIError("busy", 503, "serviceUnavailable")],
    }
    asked: list[int] = []

    def _get_image_settings(
        channel: int = 1, proxy: bool = False
    ) -> list[ImageSetting]:
        asked.append(channel)
        for error in errors[channel][:1]:
            errors[channel].remove(error)
            raise error
        return settings

    mock_nvr_image_settings.get_image_settings.side_effect = _get_image_settings
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(HLC_2) is None

    asked.clear()
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(HLC_2).state == STATE_ON
    assert set(asked) == {2}


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_each_attached_camera_gets_its_own_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the cameras are read through the NVR and get a device each."""
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_nvr_image_settings.get_image_channels.assert_called_once_with(proxy=True)
    assert {
        call.args[0] for call in mock_nvr_image_settings.get_image_settings.mock_calls
    } == {1, 2}
    assert all(
        call.kwargs == {"proxy": True}
        for call in mock_nvr_image_settings.get_image_settings.mock_calls
    )
    assert hass.states.get(HLC_1).state == STATE_ON
    assert hass.states.get(HLC_2).state == STATE_ON

    # The entities are on the device of their channel, linked to the NVR, the
    # same device the camera and the binary sensors of the channel use.
    nvr = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_DEVICE_ID), mock_config_entry.entry_id
    )
    for channel, entity_id in ((1, HLC_1), (2, HLC_2)):
        entity = entity_registry.async_get(entity_id)
        assert entity.unique_id == (
            f"{TEST_DEVICE_ID}_{channel}_image_highlight_compensation"
        )
        device = device_registry.async_get(entity.device_id)
        assert device.identifiers == {(DOMAIN, f"{TEST_DEVICE_ID}_{channel}")}
        assert device.via_device_id == nvr.id
    # Nothing is connected to channel 3, so it gets no entities.
    assert not channel_entities(entity_registry, mock_config_entry, 3)


def channel_entities(
    entity_registry: er.EntityRegistry, entry: MockConfigEntry, channel: int
) -> list[str]:
    """Return the entities of a channel."""
    return [
        entity.entity_id
        for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
        if f"_{channel}_image_" in entity.unique_id
    ]


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_values_are_polled_for_each_camera(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
) -> None:
    """Test the values of every camera are read through the NVR."""
    await setup_integration(hass, mock_config_entry)

    assert {
        (call.args, tuple(call.kwargs.items()))
        for call in mock_nvr_image_settings.get_image_values.mock_calls
    } == {
        ((), (("channel", 1), ("proxy", True))),
        ((), (("channel", 2), ("proxy", True))),
    }


@pytest.mark.usefixtures("mock_hik_nvr")
@pytest.mark.parametrize(
    ("service", "value"),
    [(SwitchService.TURN_OFF, "false"), (SwitchService.TURN_ON, "true")],
)
async def test_changes_go_to_the_camera_through_the_nvr(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    image_values: dict[str, str],
    service: str,
    value: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a change is written to its own camera, and only there."""
    caplog.set_level(logging.DEBUG, "homeassistant.components.hikvision")
    await setup_integration(hass, mock_config_entry)
    mock_nvr_image_settings.get_image_values.side_effect = (
        lambda channel=1, proxy=False: {
            **image_values,
            "HLC/enabled": value,
        }
    )

    await hass.services.async_call(
        SWITCH_DOMAIN, service, {ATTR_ENTITY_ID: HLC_2}, blocking=True
    )

    mock_nvr_image_settings.set_image_setting.assert_called_once_with(
        "HLC/enabled", value, channel=2, proxy=True
    )
    assert hass.states.get(HLC_2).state == (STATE_ON if value == "true" else STATE_OFF)
    assert hass.states.get(HLC_1).state == STATE_ON
    # The log names the camera the change went to.
    assert (
        f"{mock_config_entry.title} channel 2: set HLC/enabled to {value}"
        in caplog.text
    )


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_other_settings_changed_to_make_room_are_logged_for_the_camera(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
) -> None:
    """Test the logbook entry links to the entity of the camera that was changed."""
    await setup_integration(hass, mock_config_entry)
    events = async_capture_events(hass, EVENT_IMAGE_SETTING_CHANGED)
    mock_nvr_image_settings.set_image_setting.return_value = ImageWriteResult(
        True, 200, "ok", {"HLC/enabled": "false"}
    )

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        {TargetKey.ENTITY_ID: SMART_LIGHT_2},
        blocking=True,
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert [(e.data["name"], e.data.get("entity_id")) for e in events] == [
        ("Front Camera channel 2 Highlight compensation", HLC_2)
    ]
    # The entry is the camera's: the device of its channel.
    channel = device_registry.async_get(events[0].data["device_id"])
    assert (DOMAIN, f"{TEST_DEVICE_ID}_2") in channel.identifiers


@pytest.mark.usefixtures("mock_hik_nvr")
@pytest.mark.parametrize(
    ("error", "retried"),
    [
        # Busy: read again later, as the camera may answer then.
        (ISAPINotSupportedError("not supported", 503, "serviceUnavailable"), True),
        (ISAPINotSupportedError("not supported", 404, "notSupport"), False),
    ],
    ids=["service_unavailable", "not_supported"],
)
async def test_camera_that_cannot_be_proxied_is_skipped(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    settings: list[ImageSetting],
    caplog: pytest.LogCaptureFixture,
    error: ISAPINotSupportedError,
    retried: bool,
) -> None:
    """Test a camera the NVR lists but cannot proxy does not stop the others."""
    asked: list[int] = []

    def get_image_settings(channel: int = 1, proxy: bool = False):
        asked.append(channel)
        if channel == 2:
            raise error
        return settings

    mock_nvr_image_settings.get_image_settings.side_effect = get_image_settings

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(HLC_1).state == STATE_ON
    assert hass.states.get(HLC_2) is None
    assert not warnings(caplog)
    asked.clear()
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (2 in asked) is retried


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_camera_that_fails_is_skipped_with_a_warning(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    settings: list[ImageSetting],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an error on one camera is reported and does not stop the others."""

    def get_image_settings(channel: int = 1, proxy: bool = False):
        if channel == 2:
            raise ISAPIError("Request failed with status 500", 500)
        return settings

    mock_nvr_image_settings.get_image_settings.side_effect = get_image_settings

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(HLC_1).state == STATE_ON
    assert warnings(caplog) == [
        "Unable to read the image settings of channel 2 of 192.168.1.100: "
        "Request failed with status 500"
    ]


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_unreadable_values_of_one_camera_are_skipped(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    image_values: dict[str, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a first read of the values that fails only skips that camera."""

    def get_image_values(channel: int = 1, proxy: bool = False) -> dict[str, str]:
        if channel == 2:
            raise ISAPIError("timeout")
        return dict(image_values)

    mock_nvr_image_settings.get_image_values.side_effect = get_image_values

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(HLC_1).state == STATE_ON
    assert hass.states.get(HLC_2) is None
    assert warnings(caplog) == [
        "Unable to read the image values of channel 2 of 192.168.1.100: "
        "Unable to read the image settings"
    ]


@pytest.mark.usefixtures("mock_hik_nvr")
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        pytest.param(ISAPINotSupportedError("not supported", 404), [], id="not_found"),
        pytest.param(
            ISAPIAuthError("Insufficient permissions", 403),
            [
                "Not allowed to read the image settings of 192.168.1.100: "
                "Insufficient permissions"
            ],
            id="not_allowed",
        ),
        pytest.param(
            PROXY_ERROR,
            [
                "Unable to read the image settings of 192.168.1.100: "
                "Request failed with status 503"
            ],
            id="error",
        ),
    ],
)
async def test_nvr_without_readable_image_channels_still_loads(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    caplog: pytest.LogCaptureFixture,
    error: ISAPIError,
    expected: list[str],
) -> None:
    """Test failing to list the cameras never stops the NVR loading."""
    mock_nvr_image_settings.get_image_channels.side_effect = error

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert not mock_config_entry.runtime_data.image_coordinators
    mock_nvr_image_settings.close.assert_called_once()
    assert warnings(caplog) == expected


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_rejected_password_while_reading_an_attached_camera_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
) -> None:
    """Test a rejected password on the first read asks for new credentials."""
    mock_nvr_image_settings.get_image_values.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    mock_nvr_image_settings.close.assert_called_once()
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


@pytest.mark.parametrize("failing", ["get_image_channels", "get_image_settings"])
async def test_rejected_password_while_discovering_the_cameras_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hik_nvr: MagicMock,
    mock_nvr_image_settings: MagicMock,
    failing: str,
) -> None:
    """Test a rejected password on the discovery asks for new credentials."""
    getattr(mock_nvr_image_settings, failing).side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    mock_nvr_image_settings.close.assert_called_once()
    # The event stream would otherwise keep trying the rejected password.
    mock_hik_nvr.return_value.disconnect.assert_called()
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


@pytest.mark.usefixtures("mock_hik_nvr")
@pytest.mark.parametrize("failing", ["get_image_channels", "get_image_values"])
async def test_attached_cameras_are_tried_again_after_a_connection_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    failing: str,
) -> None:
    """Test an NVR that was busy gets the image entities without a manual reload."""
    working = getattr(mock_nvr_image_settings, failing).side_effect
    getattr(mock_nvr_image_settings, failing).side_effect = ISAPIConnectionError(
        "Timeout"
    )

    await setup_integration(hass, mock_config_entry)
    assert not mock_config_entry.runtime_data.image_coordinators

    getattr(mock_nvr_image_settings, failing).side_effect = working
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(HLC_1).state == STATE_ON
    assert hass.states.get(HLC_2).state == STATE_ON


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_one_camera_that_stays_out_of_reach_does_not_reload_the_entry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_nvr_image_settings: MagicMock,
    image_values: dict[str, str],
) -> None:
    """Test the cameras that work are not interrupted by the one that does not."""
    offline = True

    def get_image_values(channel: int = 1, proxy: bool = False) -> dict[str, str]:
        if channel == 2 and offline:
            raise ISAPIConnectionError("Timeout")
        return dict(image_values)

    mock_nvr_image_settings.get_image_values.side_effect = get_image_values
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(HLC_1).state == STATE_ON
    assert hass.states.get(HLC_2) is None

    for _ in range(3):
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    # Only the camera that failed was asked again, and the entry was not reloaded.
    assert mock_hikcamera.call_count == 1
    mock_hikcamera.return_value.disconnect.assert_not_called()
    assert mock_nvr_image_settings.get_image_channels.call_count == 1
    assert hass.states.get(HLC_1).state == STATE_ON

    offline = False
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_hikcamera.call_count == 2
    assert hass.states.get(HLC_2).state == STATE_ON


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_a_retry_stops_asking_once_a_camera_answered(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
) -> None:
    """Test the cameras left are not asked once one answered: the reload reads them.

    Each would take up to a timeout first, as one out of reach does.
    """
    working = mock_nvr_image_settings.get_image_settings.side_effect
    offline = {1, 2}
    asked: list[int] = []

    def get_image_settings(channel: int = 1, proxy: bool = False) -> object:
        asked.append(channel)
        if channel in offline:
            raise ISAPIConnectionError("Timeout")
        return working(channel, proxy=proxy)

    mock_nvr_image_settings.get_image_settings.side_effect = get_image_settings
    await setup_integration(hass, mock_config_entry)
    assert sorted(asked) == [1, 2]

    offline.discard(1)
    asked.clear()
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert asked == [1]
    reload.assert_called_once_with(mock_config_entry.entry_id)


@pytest.mark.usefixtures("mock_hik_nvr", "mock_nvr_image_settings")
async def test_cameras_left_after_the_discovery_time_are_tried_again_later(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test cameras that do not answer do not hold the setup for each of them.

    Past the time, the others are read by the retry.
    """
    with patch("homeassistant.components.hikvision.NVR_DISCOVERY_TIME", timedelta(0)):
        await setup_integration(hass, mock_config_entry)

    assert [
        coordinator.channel
        for coordinator in mock_config_entry.runtime_data.image_coordinators
    ] == [1]
    assert hass.states.get(HLC_1).state == STATE_ON
    assert hass.states.get(HLC_2) is None

    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(HLC_2).state == STATE_ON


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_the_list_of_cameras_is_tried_again_after_a_connection_error(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_nvr_image_settings: MagicMock,
) -> None:
    """Test an NVR that was busy is read again, without reloading the entry."""
    working = mock_nvr_image_settings.get_image_channels.return_value
    mock_nvr_image_settings.get_image_channels.return_value = None
    mock_nvr_image_settings.get_image_channels.side_effect = ISAPIConnectionError(
        "Timeout"
    )
    await setup_integration(hass, mock_config_entry)

    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_hikcamera.call_count == 1

    mock_nvr_image_settings.get_image_channels.side_effect = None
    mock_nvr_image_settings.get_image_channels.return_value = working
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_hikcamera.call_count == 2
    assert hass.states.get(HLC_1).state == STATE_ON
    # A device that says it is an NVR needs no record of it.
    assert CONF_RECORDER not in mock_config_entry.data


async def test_a_recorder_that_reports_a_camera_type_is_tried_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_nvr_image_settings: MagicMock,
    settings: list[ImageSetting],
) -> None:
    """Test a timeout listing the cameras is retried when the type says camera."""
    assert mock_hikcamera.return_value.get_type == "Camera"

    def get_image_settings(channel: int = 1, proxy: bool = False):
        if not proxy:
            raise PROXY_ERROR
        return settings

    working = mock_nvr_image_settings.get_image_channels.return_value
    mock_nvr_image_settings.get_image_settings.side_effect = get_image_settings
    mock_nvr_image_settings.get_image_channels.return_value = None
    mock_nvr_image_settings.get_image_channels.side_effect = ISAPIConnectionError(
        "Timeout"
    )
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(HLC_1) is None

    mock_nvr_image_settings.get_image_channels.side_effect = None
    mock_nvr_image_settings.get_image_channels.return_value = working
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    # One reload, set up as an NVR at once.
    assert mock_hikcamera.call_count == 2
    assert mock_config_entry.data[CONF_RECORDER] is True
    assert hass.states.get(HLC_1).state == STATE_ON


@pytest.mark.usefixtures("mock_hikcamera")
async def test_a_recorder_found_as_the_settings_change_is_not_recorded(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    settings: list[ImageSetting],
) -> None:
    """Test the retry records nothing about a device it may no longer talk to.

    The connection settings changed while it listed the cameras.
    """

    def get_image_settings(channel: int = 1, proxy: bool = False):
        if not proxy:
            raise PROXY_ERROR
        return settings

    working = mock_nvr_image_settings.get_image_channels.return_value
    mock_nvr_image_settings.get_image_settings.side_effect = get_image_settings
    mock_nvr_image_settings.get_image_channels.return_value = None
    mock_nvr_image_settings.get_image_channels.side_effect = ISAPIConnectionError(
        "Timeout"
    )
    await setup_integration(hass, mock_config_entry)

    def get_image_channels(*args: Any, **kwargs: Any) -> list[ImageChannelInfo]:
        hass.loop.call_soon_threadsafe(
            lambda: hass.config_entries.async_update_entry(
                mock_config_entry,
                data={**mock_config_entry.data, CONF_HOST: "192.168.1.200"},
            )
        )
        return working

    mock_nvr_image_settings.get_image_channels.side_effect = get_image_channels
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert CONF_RECORDER not in mock_config_entry.data
    reload.assert_not_called()


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_a_camera_left_by_a_slow_one_is_read_first_by_the_retry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    settings: list[ImageSetting],
) -> None:
    """Test the setups after one that ran out of time get to the cameras left.

    The first camera takes the time of all, at each setup: read first again, it
    would leave the second without entities for good.
    """

    def _get_image_settings(channel: int = 1, proxy: bool = False) -> object:
        if channel == 1:
            freezer.tick(NVR_DISCOVERY_TIME + timedelta(seconds=10))
        return settings

    mock_nvr_image_settings.get_image_settings.side_effect = _get_image_settings
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(HLC_1).state == STATE_ON
    assert hass.states.get(HLC_2) is None

    for _ in range(2):
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(HLC_1).state == STATE_ON
    assert hass.states.get(HLC_2).state == STATE_ON


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_the_cameras_that_fail_take_turns_at_the_setups(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
) -> None:
    """Test each setup out of time tries the camera tried longest ago first.

    Once all failed, all are slow: tried in the same order, the first would take
    the time of every setup.
    """
    tried: list[int] = []

    def _get_image_settings(channel: int = 1, proxy: bool = False) -> object:
        tried.append(channel)
        freezer.tick(timedelta(seconds=15))
        raise PROXY_ERROR

    mock_nvr_image_settings.get_image_settings.side_effect = _get_image_settings
    with patch(
        "homeassistant.components.hikvision.NVR_DISCOVERY_TIME", timedelta(seconds=5)
    ):
        await setup_integration(hass, mock_config_entry)
        firsts = [tried[0]]
        for _ in range(3):
            before = len(tried)
            await hass.config_entries.async_reload(mock_config_entry.entry_id)
            await hass.async_block_till_done()
            firsts.append(tried[before])

    assert firsts == [1, 2, 1, 2]


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_a_camera_read_without_some_detections_is_read_again_first(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
) -> None:
    """Test a camera whose detections were not all reached is not left for last.

    Kept as it was read, it would come after the others: those out of reach would
    take the time of every setup, and its detections would never be found.
    """
    asked: list[int] = []

    def _get_detection_enabled(detection: str, channel: int = 1) -> bool:
        raise {2: ISAPIConnectionError("timed out")}.get(
            channel, ISAPINotSupportedError("not supported", 403, "notSupport")
        )

    def _get_image_settings(channel: int = 1, proxy: bool = False) -> object:
        asked.append(channel)
        freezer.tick(timedelta(seconds=15))
        raise PROXY_ERROR

    mock_nvr_image_settings.get_detection_enabled.side_effect = _get_detection_enabled
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(HLC_2) is not None

    mock_nvr_image_settings.get_image_settings.side_effect = _get_image_settings
    with patch(
        "homeassistant.components.hikvision.NVR_DISCOVERY_TIME", timedelta(seconds=5)
    ):
        await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert asked[0] == 2


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_the_cameras_a_setup_out_of_time_left_all_get_entities(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    settings: list[ImageSetting],
    image_values: dict[str, str],
) -> None:
    """Test cameras none of which is slow all get entities, then are not read again.

    Each takes too long for all to fit in one setup: those left are read later.
    The next setups read the one read longest ago, and keep the others as they
    are now, also unavailable.
    """
    asked: list[int] = []

    def _get_image_settings(channel: int = 1, proxy: bool = False) -> object:
        asked.append(channel)
        freezer.tick(timedelta(seconds=5))
        return settings

    mock_nvr_image_settings.get_image_settings.side_effect = _get_image_settings
    with patch(
        "homeassistant.components.hikvision.NVR_DISCOVERY_TIME", timedelta(seconds=5)
    ):
        await setup_integration(hass, mock_config_entry)
        assert hass.states.get(HLC_1).state == STATE_ON
        assert hass.states.get(HLC_2) is None

        for _ in range(2):
            freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)

        assert hass.states.get(HLC_1).state == STATE_ON
        assert hass.states.get(HLC_2).state == STATE_ON
        # Kept as it is now, not as it was read.
        turned_off = {
            path: "false" if value == "true" else value
            for path, value in image_values.items()
        }
        mock_nvr_image_settings.get_image_values.side_effect = (
            lambda channel=1, proxy=False: dict(
                {2: turned_off}.get(channel, image_values)
            )
        )
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: HLC_2},
            blocking=True,
        )
        await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        assert hass.states.get(HLC_2).state == STATE_OFF
        assert asked[-1] == 1
        # The first camera stops answering its polls.
        mock_nvr_image_settings.get_image_values.side_effect = (
            lambda channel=1, proxy=False: dict(
                {1: None, 2: turned_off}.get(channel) or _no_answer()
            )
        )
        freezer.tick(NVR_SCAN_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(HLC_1).state == STATE_UNAVAILABLE
        await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        assert asked[-1] == 2
        assert hass.states.get(HLC_1).state == STATE_UNAVAILABLE
        reads = mock_nvr_image_settings.get_image_settings.call_count
        freezer.tick(timedelta(hours=6))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    # Nothing left: none is read again.
    assert mock_nvr_image_settings.get_image_settings.call_count == reads


@pytest.mark.usefixtures("mock_hik_nvr")
@pytest.mark.parametrize(
    ("failing", "error"),
    [
        (
            "get_image_settings",
            ISAPINotSupportedError("not supported", 403, "notSupport"),
        ),
        ("get_image_settings", ISAPIAuthError("Forbidden", 403)),
    ],
    ids=["no_image_settings", "settings_forbidden"],
)
async def test_cameras_without_image_settings_are_not_tried_again_and_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    failing: str,
    error: Exception,
) -> None:
    """Test cameras whose image settings fail for good are each tried once.

    Too slow for one setup: once all were tried, nothing is left to read, and no
    reload interrupts the video and events again.
    """
    tried: list[int] = []

    def _fails(channel: int = 1, proxy: bool = False) -> object:
        tried.append(channel)
        freezer.tick(NVR_DISCOVERY_TIME + timedelta(seconds=10))
        raise error

    getattr(mock_nvr_image_settings, failing).side_effect = _fails
    await setup_integration(hass, mock_config_entry)
    for _ in range(4):
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert sorted(tried) == [1, 2]


@pytest.mark.usefixtures("mock_hik_nvr")
@pytest.mark.parametrize("failing", ["get_image_settings", "get_image_values"])
async def test_a_camera_that_failed_its_read_is_not_kept_as_read_before(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    settings: list[ImageSetting],
    image_values: dict[str, str],
    failing: str,
) -> None:
    """Test a setup out of time does not show what a failed read replaced.

    The second camera's read fails: a later setup out of time would otherwise show
    its earlier values, available.
    """
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(HLC_2).state == STATE_ON

    def _fails_for_2(channel: int = 1, proxy: bool = False) -> object:
        if channel == 2:
            raise ISAPIConnectionError("Timeout")
        return settings if failing == "get_image_settings" else dict(image_values)

    getattr(mock_nvr_image_settings, failing).side_effect = _fails_for_2
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    # The next one has time for the first camera only, as it reads it first.
    mock_nvr_image_settings.get_image_settings.side_effect = _slow_channel_1(
        freezer, lambda channel: settings
    )
    getattr(mock_nvr_image_settings, failing).side_effect = (
        _slow_channel_1(freezer, _fails_for_2)
        if failing == "get_image_settings"
        else _fails_for_2
    )
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(HLC_2) is None or (
        hass.states.get(HLC_2).state == STATE_UNAVAILABLE
    )


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_the_cameras_read_are_kept_for_a_recorder_that_makes_up_its_id(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    settings: list[ImageSetting],
) -> None:
    """Test a recorder that gives a new made-up ID at each setup keeps its cameras.

    The next setup out of time would read them all again, and never get further.
    """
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
    assert hass.states.get(HLC_2).state == STATE_ON

    mock_hikcamera.return_value.get_id = uuid.uuid4()
    mock_nvr_image_settings.get_image_settings.side_effect = _slow_channel_1(
        freezer, lambda channel: settings
    )
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(HLC_2).state == STATE_ON


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_cameras_with_no_image_entity_on_are_not_polled(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the cameras whose image entities are all disabled are not polled.

    What is kept of them for the next setup must not keep the polling on: it
    would hold the client, and the writes of the others, for nothing.
    """
    await setup_integration(hass, mock_config_entry)
    for entity in er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    ):
        if "_image_" in entity.unique_id:
            entity_registry.async_update_entity(
                entity.entity_id, disabled_by=er.RegistryEntryDisabler.USER
            )
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    polls = mock_nvr_image_settings.get_image_values.call_count

    freezer.tick(NVR_SCAN_INTERVAL * 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_nvr_image_settings.get_image_values.call_count == polls


@pytest.mark.usefixtures("mock_hik_nvr", "mock_nvr_image_settings")
async def test_what_is_kept_for_the_next_setups_goes_with_the_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a removed entry leaves nothing kept for its next setups.

    What was read of its cameras is kept with the settings it was read with,
    password included.
    """
    await setup_integration(hass, mock_config_entry)
    kept = (_CAMERAS_READ, _CHANNEL_TURNS, _SLOW_CHANNELS)
    assert all(mock_config_entry.entry_id in hass.data[key] for key in kept)

    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert not any(mock_config_entry.entry_id in hass.data[key] for key in kept)


INTRUSION_2 = "switch.front_camera_channel_2_intrusion_detection"


def _only_intrusion(detection: str, channel: int | str = 1) -> bool:
    """Have the intrusion detection only, turned on."""
    if detection != "fieldDetection":
        raise ISAPINotSupportedError("not supported", 403, "notSupport")
    return True


def _slow_channel_1(
    freezer: FrozenDateTimeFactory, read: Callable[[int], object]
) -> Callable[..., object]:
    """Make the first camera take the time of the whole setup."""

    def _read(channel: int = 1, proxy: bool = False) -> object:
        if channel == 1:
            freezer.tick(NVR_DISCOVERY_TIME + timedelta(seconds=10))
        return read(channel)

    return _read


def _set_up_as_an_nvr(hass: HomeAssistant, entry: MockConfigEntry) -> bool:
    """Return whether the entry's cameras have devices of their own, as an NVR's.

    Each linked through the recorder, with the image settings of its camera on it.
    """
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    channels = [
        device
        for device in dr.async_entries_for_config_entry(dev_reg, entry.entry_id)
        if device.via_device_id is not None
    ]
    if not channels:
        return False
    for channel in channels:
        recorder = dev_reg.async_get(channel.via_device_id)
        assert recorder is not None
        assert recorder.via_device_id is None
    image = ent_reg.async_get(HLC_1)
    assert image is not None
    assert image.device_id in {channel.id for channel in channels}
    return True


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_a_camera_left_by_a_slow_one_gets_its_detections_by_the_retry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    settings: list[ImageSetting],
) -> None:
    """Test a camera left without its image settings for good gets its detections.

    The retry of its image settings alone would end, not supported, without its
    detections ever read.
    """

    def _image_settings(channel: int) -> object:
        if channel == 2:
            raise ISAPINotSupportedError("not supported", 403, "notSupport")
        return settings

    mock_nvr_image_settings.get_image_settings.side_effect = _slow_channel_1(
        freezer, _image_settings
    )
    mock_nvr_image_settings.get_detection_enabled.side_effect = _only_intrusion
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(INTRUSION_2) is None

    for _ in range(2):
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(INTRUSION_2).state == STATE_ON


def _not_supported() -> list[ImageSetting]:
    """Answer that the camera has no image settings."""
    raise ISAPINotSupportedError("not supported", 403, "notSupport")


def _none_listed() -> list[ImageSetting]:
    """Answer with no image setting."""
    return []


@pytest.mark.usefixtures("mock_hik_nvr")
@pytest.mark.parametrize(
    "second_camera", [_not_supported, _none_listed], ids=["refused", "empty"]
)
async def test_a_camera_with_its_detections_only_is_kept_for_the_next_setups(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    settings: list[ImageSetting],
    second_camera: Callable[[], list[ImageSetting]],
) -> None:
    """Test a camera the NVR cannot read the image settings of is kept.

    Its detections only, read by a setup: one out of time later keeps them. Also
    when the NVR answers that it has none.
    """

    def _image_settings(channel: int) -> object:
        if channel == 2:
            return second_camera()
        return settings

    mock_nvr_image_settings.get_image_settings.side_effect = (
        lambda channel=1, proxy=False: _image_settings(channel)
    )
    mock_nvr_image_settings.get_detection_enabled.side_effect = _only_intrusion
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(INTRUSION_2).state == STATE_ON

    # The second camera last: the setup gets no time left for it.
    mock_nvr_image_settings.get_image_settings.side_effect = _slow_channel_1(
        freezer, _image_settings
    )
    mock_nvr_image_settings.get_detection_enabled.side_effect = ISAPIConnectionError(
        "Timeout"
    )
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(INTRUSION_2).state == STATE_ON


@pytest.mark.usefixtures("mock_hik_nvr")
@pytest.mark.parametrize("amount_of_channels", [2])
async def test_a_camera_kept_unlisted_is_read_once_the_nvr_lists_it(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    settings: list[ImageSetting],
) -> None:
    """Test a camera kept with its detections only gets its image settings.

    The NVR did not list it then: kept as it was, it would never be read for them.
    """
    mock_nvr_image_settings.get_image_channels.return_value = IMAGE_CHANNELS[:1]
    mock_nvr_image_settings.get_detection_enabled.side_effect = _only_intrusion
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(INTRUSION_2).state == STATE_ON
    assert hass.states.get(HLC_2) is None

    mock_nvr_image_settings.get_image_channels.return_value = IMAGE_CHANNELS
    mock_nvr_image_settings.get_image_settings.side_effect = _slow_channel_1(
        freezer, lambda channel: settings
    )
    with patch(
        "homeassistant.components.hikvision.NVR_DISCOVERY_TIME", timedelta(seconds=5)
    ):
        await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get(HLC_2).state == STATE_ON


def _no_answer() -> dict[str, str]:
    """Fail as a camera that does not answer."""
    raise ISAPIConnectionError("Timeout")


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_a_client_that_failed_to_close_is_closed_by_the_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
) -> None:
    """Test the client of an NVR with no camera to read is closed again later.

    Nothing else keeps it once its close failed.
    """
    mock_nvr_image_settings.get_image_settings.side_effect = ISAPINotSupportedError(
        "Not supported"
    )
    mock_nvr_image_settings.close.side_effect = [OSError("stuck"), None]
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_nvr_image_settings.close.call_count == 1

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_nvr_image_settings.close.call_count == 2


@pytest.mark.usefixtures("mock_hik_nvr")
@pytest.mark.parametrize(
    ("failing", "error"),
    [
        ("get_image_settings", ISAPIConnectionError("Timeout")),
        ("get_image_values", ISAPIConnectionError("Timeout")),
        # It has none: it would hold back the others at every setup.
        ("get_image_settings", ISAPINotSupportedError("Not supported")),
    ],
)
async def test_a_camera_left_by_one_that_fails_fast_is_read_first_by_the_retry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    failing: str,
    error: Exception,
) -> None:
    """Test a camera that fails, even quickly, is read after the others next time.

    Its settings, or its values: it used up the time of the setup, and read first
    again, it would leave the next camera without entities for good.
    """
    method = getattr(mock_nvr_image_settings, failing)
    read = method.side_effect

    def _slow(channel: int = 1, proxy: bool = False) -> object:
        freezer.tick(timedelta(seconds=5))
        if channel == 1:
            raise error
        return read(channel, proxy)

    method.side_effect = _slow
    with patch(
        "homeassistant.components.hikvision.NVR_DISCOVERY_TIME", timedelta(seconds=5)
    ):
        await setup_integration(hass, mock_config_entry)
        assert hass.states.get(HLC_2) is None

        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(HLC_2).state == STATE_ON


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_cameras_that_fail_together_are_tried_again_by_one_retry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
) -> None:
    """Test each camera that fails does not start a retry of its own."""
    mock_nvr_image_settings.get_image_settings.side_effect = ISAPIConnectionError(
        "Timeout"
    )
    with patch(
        "homeassistant.components.hikvision.async_track_time_interval",
        return_value=lambda: None,
    ) as track:
        await setup_integration(hass, mock_config_entry)

    assert track.call_count == 1


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_an_nvr_that_lists_no_camera_on_a_retry_is_set_up_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
) -> None:
    """Test the list of an NVR that answers at last is read, even with no camera.

    Its cameras may be connected later: the reload reads the list once more.
    """
    mock_nvr_image_settings.get_image_channels.side_effect = ISAPIConnectionError(
        "Timeout"
    )
    await setup_integration(hass, mock_config_entry)

    mock_nvr_image_settings.get_image_channels.side_effect = None
    mock_nvr_image_settings.get_image_channels.return_value = [
        ImageChannelInfo(1, False, None)
    ]
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    reload.assert_called_once_with(mock_config_entry.entry_id)


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_a_camera_that_is_still_busy_on_a_retry_is_not_set_up_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    settings: list[ImageSetting],
) -> None:
    """Test the entry is reloaded only once the camera gives its settings."""

    def get_image_settings(channel: int = 1, proxy: bool = False):
        if channel == 2:
            raise PROXY_ERROR
        return settings

    mock_nvr_image_settings.get_image_settings.side_effect = get_image_settings
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(HLC_2) is None

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        reload.assert_not_called()

        mock_nvr_image_settings.get_image_settings.side_effect = (
            lambda channel=1, proxy=False: settings
        )
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    reload.assert_called_once_with(mock_config_entry.entry_id)


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_a_camera_that_refuses_the_read_does_not_stop_the_others(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    settings: list[ImageSetting],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a camera the user may not read is not taken for a rejected password."""

    def get_image_settings(channel: int = 1, proxy: bool = False):
        if channel == 1:
            raise ISAPIAuthError("Insufficient permissions", 403)
        return settings

    mock_nvr_image_settings.get_image_settings.side_effect = get_image_settings
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(HLC_1) is None
    assert hass.states.get(HLC_2).state == STATE_ON
    assert not hass.config_entries.flow.async_progress()
    assert warnings(caplog) == [
        "Unable to read the image settings of channel 1 of 192.168.1.100: "
        "Insufficient permissions"
    ]


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_no_camera_sends_the_password_again_once_it_was_rejected(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    image_values: dict[str, str],
) -> None:
    """Test the cameras of an NVR share the login, so all of them stop together."""
    await setup_integration(hass, mock_config_entry)

    def get_image_values(channel: int = 1, proxy: bool = False) -> dict[str, str]:
        if channel == 1:
            raise ISAPIAuthError("Invalid credentials", 401)
        return dict(image_values)

    mock_nvr_image_settings.get_image_values.side_effect = get_image_values
    mock_nvr_image_settings.get_image_values.reset_mock()
    freezer.tick(NVR_SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert hass.states.get(HLC_1).state == STATE_UNAVAILABLE
    assert hass.states.get(HLC_2).state == STATE_UNAVAILABLE

    # Nothing is sent with the rejected password until the new one is entered, not
    # by a write that was already waiting either.
    mock_nvr_image_settings.get_image_values.reset_mock()
    coordinator = mock_config_entry.runtime_data.image_coordinators[1]
    with pytest.raises(HomeAssistantError, match="rejected the username or password"):
        await coordinator.async_set_setting("HLC/enabled", "false")
    freezer.tick(NVR_SCAN_INTERVAL * 3)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_nvr_image_settings.get_image_values.assert_not_called()
    mock_nvr_image_settings.set_image_setting.assert_not_called()


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_a_write_goes_before_the_polls_of_the_other_cameras(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
) -> None:
    """Test a write waits for the poll under way only, not for those due with it.

    Each poll of a camera that does not answer waits for the client's timeout.
    """
    await setup_integration(hass, mock_config_entry)
    calls: list[str] = []
    started = threading.Event()
    release = threading.Event()
    values = mock_nvr_image_settings.get_image_values.side_effect

    def _poll(channel: int = 1, proxy: bool = False) -> dict[str, str]:
        calls.append(f"poll {channel}")
        started.set()
        release.wait(5)
        return values(channel, proxy=proxy)

    def _write(*args: object, **kwargs: object) -> ImageWriteResult:
        calls.append("write")
        return ImageWriteResult(True, 200, "ok")

    mock_nvr_image_settings.get_image_values.side_effect = _poll
    mock_nvr_image_settings.set_image_setting.side_effect = _write
    freezer.tick(NVR_SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    assert await hass.async_add_executor_job(started.wait, 5)
    write = hass.async_create_task(
        hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: HLC_2},
            blocking=True,
        )
    )
    for _ in range(20):
        await asyncio.sleep(0)
    release.set()
    await write
    await hass.async_block_till_done(wait_background_tasks=True)

    assert len(calls) >= 3
    assert calls[0].startswith("poll")
    assert calls[1] == "write"


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_a_write_rejected_on_one_camera_stops_the_others(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
) -> None:
    """Test a 401 on a write stops the polling of every camera of the NVR."""
    await setup_integration(hass, mock_config_entry)
    mock_nvr_image_settings.set_image_setting.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )

    with pytest.raises(HomeAssistantError, match="rejected the username or password"):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: HLC_2},
            blocking=True,
        )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert len(hass.config_entries.flow.async_progress()) == 1
    assert hass.states.get(HLC_1).state == STATE_UNAVAILABLE
    assert hass.states.get(HLC_2).state == STATE_UNAVAILABLE
    mock_nvr_image_settings.get_image_values.reset_mock()
    freezer.tick(NVR_SCAN_INTERVAL * 3)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_nvr_image_settings.get_image_values.assert_not_called()


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_a_rejection_deferred_by_a_failed_unload_is_dealt_with_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a 401 during an unload that fails is dealt with once for the NVR.

    Its cameras share the login: each would say it again, for all of them.
    """
    await setup_integration(hass, mock_config_entry)
    mock_nvr_image_settings.set_image_setting.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )

    async def _unload_platforms(*args: object) -> None:
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(
                SWITCH_DOMAIN,
                SwitchService.TURN_OFF,
                {TargetKey.ENTITY_ID: HLC_2},
                blocking=True,
            )
        raise HomeAssistantError("boom")

    with patch.object(
        hass.config_entries, "async_unload_platforms_or_raise", _unload_platforms
    ):
        await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.FAILED_UNLOAD
    assert [
        record.getMessage()
        for record in caplog.records
        if record.levelname == "WARNING"
        and "rejected the username or password" in record.getMessage()
    ] == [
        "Front Camera rejected the username or password: nothing more is sent to"
        " it until it is reauthenticated"
    ]
    assert hass.states.get(HLC_1).state == STATE_UNAVAILABLE
    assert hass.states.get(HLC_2).state == STATE_UNAVAILABLE
    assert all(
        not coordinator.unloading
        for coordinator in mock_config_entry.runtime_data.image_coordinators
    )
    mock_nvr_image_settings.get_image_values.reset_mock()
    freezer.tick(NVR_SCAN_INTERVAL * 3)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_nvr_image_settings.get_image_values.assert_not_called()


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_a_camera_whose_last_poll_failed_is_shown_rejected_too(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
) -> None:
    """Test a rejection on one camera reaches another whose last poll failed.

    A poll that was cancelled records that it failed without telling the entities.
    """
    await setup_integration(hass, mock_config_entry)
    first = mock_config_entry.runtime_data.image_coordinators[0]
    # As a cancelled poll leaves it.
    first.last_update_success = False
    assert hass.states.get(HLC_1).state == STATE_ON
    mock_nvr_image_settings.set_image_setting.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_OFF,
            {TargetKey.ENTITY_ID: HLC_2},
            blocking=True,
        )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(HLC_1).state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_a_poll_rejected_on_one_camera_stops_the_others(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    image_values: dict[str, str],
) -> None:
    """Test a 401 on one camera's poll makes every camera of the NVR unavailable.

    They share the login: none of them can be reached with it now. The first
    camera's poll, just before, worked.
    """
    await setup_integration(hass, mock_config_entry)

    def get_image_values(channel: int = 1, proxy: bool = False) -> dict[str, str]:
        if channel == 2:
            raise ISAPIAuthError("Invalid credentials", 401)
        return dict(image_values)

    mock_nvr_image_settings.get_image_values.side_effect = get_image_values
    freezer.tick(NVR_SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(HLC_1).state == STATE_UNAVAILABLE
    assert hass.states.get(HLC_2).state == STATE_UNAVAILABLE
    assert len(hass.config_entries.flow.async_progress()) == 1


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_the_cameras_of_an_nvr_are_polled_slowly(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
) -> None:
    """Test the cameras share one client, so they are not all read every 30 seconds."""
    await setup_integration(hass, mock_config_entry)
    mock_nvr_image_settings.get_image_values.reset_mock()

    freezer.tick(SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_nvr_image_settings.get_image_values.assert_not_called()

    freezer.tick(NVR_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_nvr_image_settings.get_image_values.call_count == 2


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_a_camera_that_does_not_allow_the_values_is_not_tried_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    image_values: dict[str, str],
) -> None:
    """Test a refusal is not retried by reloading the entry, which stops the events."""

    def get_image_values(channel: int = 1, proxy: bool = False) -> dict[str, str]:
        if channel == 2:
            raise ISAPIAuthError("Forbidden", 403)
        return dict(image_values)

    mock_nvr_image_settings.get_image_values.side_effect = get_image_values
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get(HLC_1).state == STATE_ON
    mock_nvr_image_settings.get_image_channels.reset_mock()

    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_nvr_image_settings.get_image_channels.assert_not_called()


@pytest.mark.usefixtures("mock_hik_nvr")
@pytest.mark.parametrize(
    "reject",
    [
        # A camera that worked is rejected before the retry is due.
        lambda data: setattr(data.image_coordinators[0], "credentials_rejected", True),
        # Or a worker got a 401 the loop has not dealt with yet.
        lambda data: setattr(data, "rejected_in_a_worker", True),
    ],
    ids=["recorded", "in_a_worker"],
)
async def test_no_reload_is_scheduled_once_the_password_was_rejected(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    image_values: dict[str, str],
    reject: Callable[[Any], None],
) -> None:
    """Test a retry that was waiting does not reload the entry with the old password."""

    def get_image_values(channel: int = 1, proxy: bool = False) -> dict[str, str]:
        if channel == 2:
            raise ISAPIConnectionError("Timeout")
        return dict(image_values)

    mock_nvr_image_settings.get_image_values.side_effect = get_image_values
    await setup_integration(hass, mock_config_entry)
    reject(mock_config_entry.runtime_data)
    mock_nvr_image_settings.get_image_channels.reset_mock()

    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    mock_nvr_image_settings.get_image_channels.assert_not_called()


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_a_rejection_after_a_cancelled_setup_is_recorded_before_the_next_request(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    settings: list[ImageSetting],
) -> None:
    """Test a 401 that comes back once the setup was cancelled is still recorded.

    The diagnostics of a camera found so far wait for the request: they must not
    send the rejected password again once it ends. New credentials are asked for,
    though the cancelled setup raises no error that would ask for them.
    """
    started = threading.Event()
    release = threading.Event()

    def get_image_settings(channel: int = 1, proxy: bool = False) -> list:
        if channel == 2:
            started.set()
            release.wait(5)
            raise ISAPIAuthError("Invalid credentials", 401)
        return settings

    mock_nvr_image_settings.get_image_settings.side_effect = get_image_settings
    mock_config_entry.add_to_hass(hass)
    setup = hass.async_create_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id)
    )
    await hass.async_add_executor_job(started.wait, 5)
    # The camera of channel 1 is found; its diagnostics wait for the client.
    download = hass.async_create_task(
        async_get_config_entry_diagnostics(hass, mock_config_entry)
    )
    for _ in range(10):
        await asyncio.sleep(0)
    setup.cancel()
    await asyncio.sleep(0)
    release.set()
    with contextlib.suppress(asyncio.CancelledError):
        await setup
    await download
    await hass.async_block_till_done()

    mock_nvr_image_settings.request_raw.assert_not_called()
    assert mock_config_entry.runtime_data.login_rejected
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_diagnostics_do_not_send_a_rejected_password_again(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
) -> None:
    """Test the raw documents are not requested once the device rejected the login."""
    await setup_integration(hass, mock_config_entry)
    mock_config_entry.runtime_data.image_coordinators[0].credentials_rejected = True

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    mock_nvr_image_settings.request_raw.assert_not_called()
    for channel in ("1", "2"):
        assert result["channel_image_settings"][channel]["raw_documents"] == {
            "capabilities": "error: credentials rejected",
            "values": "error: credentials rejected",
        }


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_an_unload_during_a_download_stops_the_cameras_not_read_yet(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
) -> None:
    """Test a download the entry unloads under asks the next camera for nothing.

    Each camera refuses a request once its entry unloads, and the client is closed
    after the request that was running.
    """
    await setup_integration(hass, mock_config_entry)
    started = threading.Event()
    finish = threading.Event()

    def _slow_read(method: str, endpoint: str) -> RawResponse:
        started.set()
        finish.wait(5)
        return RawResponse(200, b"<ImageChannel/>")

    mock_nvr_image_settings.request_raw.side_effect = _slow_read
    download = hass.async_create_task(
        async_get_config_entry_diagnostics(hass, mock_config_entry)
    )
    await hass.async_add_executor_job(started.wait, 5)
    unload = hass.async_create_task(
        hass.config_entries.async_unload(mock_config_entry.entry_id)
    )
    for _ in range(10):
        await asyncio.sleep(0)
    finish.set()
    result = await download
    assert await unload

    channel_2 = "/ISAPI/ContentMgmt/ImageProxy/channels/2"
    assert not [
        call
        for call in mock_nvr_image_settings.request_raw.call_args_list
        if call.args[1].startswith(channel_2)
    ]
    assert result["channel_image_settings"]["2"]["raw_documents"] == {
        "capabilities": "error: the image settings client is closing",
        "values": "error: the image settings client is closing",
    }
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    mock_nvr_image_settings.close.assert_called_once()


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_the_diagnostics_describe_the_cameras_left_from_the_cache(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
) -> None:
    """Test a download that runs out of time reads no more cameras.

    Each that does not answer waits for the timeout, holding the client: the
    others are described from what the polls got.
    """
    await setup_integration(hass, mock_config_entry)
    values = mock_nvr_image_settings.get_image_values.side_effect

    def _slow_values(channel: int = 1, proxy: bool = False) -> dict[str, str]:
        freezer.tick(DIAGNOSTICS_TIME + timedelta(seconds=1))
        return values(channel, proxy)

    mock_nvr_image_settings.get_image_values.reset_mock()
    mock_nvr_image_settings.get_image_values.side_effect = _slow_values
    mock_nvr_image_settings.request_raw.side_effect = lambda method, endpoint: (
        RawResponse(200, b"<ImageChannel/>")
    )

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    assert result["channel_image_settings"]["1"]["values_source"] == "camera"
    left = result["channel_image_settings"]["2"]
    assert left["values_source"] == "cached"
    assert set(left["raw_documents"].values()) == {
        "error: not read, the download took too long"
    }
    assert mock_nvr_image_settings.get_image_values.call_count == 1


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_the_client_is_shared_and_closed_once_on_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    mock_isapi_client: MagicMock,
) -> None:
    """Test all the cameras of an NVR use one client, which unloading closes."""
    await setup_integration(hass, mock_config_entry)
    mock_isapi_client.assert_called_once()
    assert len(mock_config_entry.runtime_data.image_coordinators) == 2
    mock_nvr_image_settings.close.assert_not_called()

    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    mock_nvr_image_settings.close.assert_called_once()


@pytest.mark.parametrize(
    "camera_endpoint_error",
    [
        ISAPIError("Request failed with status 503", 503, "serviceUnavailable"),
        ISAPIAuthError("Forbidden", 403),
    ],
    ids=["error", "forbidden"],
)
@pytest.mark.parametrize("platforms", [[Platform.SWITCH, Platform.BINARY_SENSOR]])
@pytest.mark.usefixtures("recorder_with_camera_type")
async def test_recorder_that_reports_a_camera_type_is_set_up_as_an_nvr(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_hik_get_channels: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
    mock_nvr_image_settings: MagicMock,
) -> None:
    """Test an NVR that reports itself as a camera is found by its errors.

    It is recorded as a recorder, and set up again as an NVR: its events and its
    video go on the device of each camera, as its image settings do.
    """
    camera = mock_hikcamera.return_value
    assert camera.get_type == "Camera"
    camera.current_event_states = {"Motion": [(False, 1), (False, 2)]}

    with caplog.at_level(logging.INFO):
        await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.data[CONF_RECORDER] is True
    assert mock_config_entry.data[CONF_RECORDER_ID] == TEST_DEVICE_ID
    assert "reports the type of a camera but is a recorder" in caplog.text
    data = mock_config_entry.runtime_data
    assert data.is_nvr
    # The video of each camera is asked for by its channel.
    assert camera.device_type == NVR_DEVICE
    assert [c.channel for c in data.image_coordinators] == [1, 2]
    # The second setup reads the channels as for an NVR.
    mock_hik_get_channels.assert_called_once()
    # The first, as a camera, did not look for the camera's detections: it is set
    # up again at once. Only the channels' are asked for.
    asked = mock_nvr_image_settings.get_detection_enabled.call_args_list
    assert sorted(call.args[1] for call in asked) == [1] * 8 + [2] * 8
    entity = entity_registry.async_get(HLC_1)
    assert entity.unique_id == f"{TEST_DEVICE_ID}_1_image_highlight_compensation"
    device = device_registry.async_get(entity.device_id)
    assert device.identifiers == {(DOMAIN, f"{TEST_DEVICE_ID}_1")}
    # The events of the camera are on its device too.
    motion = [
        entry
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
        if entry.domain == Platform.BINARY_SENSOR and entry.unique_id.endswith("_1")
    ]
    assert motion
    assert {entry.device_id for entry in motion} == {device.id}
    assert not warnings(caplog)


@pytest.mark.usefixtures("mock_hik_get_channels")
@pytest.mark.usefixtures("recorder_with_camera_type")
@pytest.mark.parametrize("camera_endpoint_error", [ISAPIAuthError("Forbidden", 403)])
async def test_a_device_that_makes_up_its_id_is_not_set_up_again_as_a_recorder(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
) -> None:
    """Test a device that makes up a new ID at each connection is not reloaded.

    The entry keeps none of its own to put them under: set up again as an NVR,
    its entities would be registered under yet another ID.
    """
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    with patch.object(
        hass.config_entries, "async_schedule_reload"
    ) as mock_schedule_reload:
        await setup_integration(hass, mock_config_entry)

    mock_schedule_reload.assert_not_called()
    assert CONF_RECORDER not in mock_config_entry.data


@pytest.mark.usefixtures("mock_hik_get_channels")
@pytest.mark.parametrize(
    ("unique_id", "data"),
    [
        (None, {}),
        (uuid.uuid4(), {CONF_RANDOM_ID: True, CONF_CONFIRMED_ID: True}),
    ],
    ids=["kept_now", "uuid_object"],
)
@pytest.mark.usefixtures("recorder_with_camera_type")
@pytest.mark.parametrize("camera_endpoint_error", [ISAPIAuthError("Forbidden", 403)])
async def test_a_device_whose_made_up_id_the_entry_kept_is_set_up_as_a_recorder(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    unique_id: uuid.UUID | None,
    data: dict[str, object],
) -> None:
    """Test an entry that keeps a made-up ID still finds a recorder.

    Its entities are under the ID kept, which a recorder's setup uses too: the
    first made up for an entry without one, or the one confirmed for an entry
    from before the user flow stored its ID as text, which kept pyHik's UUID
    object.
    """
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=unique_id,
        data={**mock_config_entry.data, **data},
    )
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    with patch.object(
        hass.config_entries, "async_schedule_reload"
    ) as mock_schedule_reload:
        await setup_integration(hass, mock_config_entry)

    mock_schedule_reload.assert_called_once_with(mock_config_entry.entry_id)
    assert mock_config_entry.data[CONF_RECORDER]


async def test_a_recorded_recorder_is_set_up_as_an_nvr_at_once(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_hik_get_channels: MagicMock,
    mock_nvr_image_settings: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a device known to be a recorder is not read as a camera first."""
    assert mock_hikcamera.return_value.get_type == "Camera"
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
            CONF_RECORDER: True,
            CONF_RECORDER_ID: TEST_DEVICE_ID,
        },
    )

    with patch.object(
        hass.config_entries, "async_schedule_reload"
    ) as mock_schedule_reload:
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    mock_schedule_reload.assert_not_called()
    assert _set_up_as_an_nvr(hass, mock_config_entry)
    assert mock_hikcamera.return_value.device_type == NVR_DEVICE
    # Its events are read as for an NVR, though it reports some as a camera.
    mock_hikcamera.return_value.get_event_triggers.assert_called_once()
    mock_hik_get_channels.assert_called_once()
    for call in mock_nvr_image_settings.get_image_settings.call_args_list:
        assert call.kwargs["proxy"] is True
    # A device for each camera, with its image settings.
    for channel in (1, 2):
        device = device_registry.async_get_device_by_identifier(
            (DOMAIN, f"{TEST_DEVICE_ID}_{channel}"), mock_config_entry.entry_id
        )
        assert device is not None
        assert er.async_entries_for_device(entity_registry, device.id)


@pytest.mark.parametrize(
    ("recorder_id", "is_nvr"),
    [(TEST_DEVICE_ID, True), ("another-device", False), (None, False)],
    # Recorded under a made-up ID: a device that gives its own is found out again.
    ids=["same_device", "another_device", "recorded_with_a_made_up_id"],
)
@pytest.mark.usefixtures("mock_image_settings")
async def test_a_recorder_flag_is_kept_for_the_device_it_was_found_on(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    recorder_id: str | None,
    is_nvr: bool,
) -> None:
    """Test a camera that replaced the recorder at its address is set up as one."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
            CONF_RECORDER: True,
            **({} if recorder_id is None else {CONF_RECORDER_ID: recorder_id}),
        },
    )

    with patch.object(hass.config_entries, "async_schedule_reload"):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    # Its video and events are asked for as from an NVR.
    assert (mock_hikcamera.return_value.device_type == NVR_DEVICE) is is_nvr
    assert (CONF_RECORDER in mock_config_entry.data) is is_nvr
    assert (CONF_RECORDER_ID in mock_config_entry.data) is is_nvr


@pytest.mark.usefixtures("mock_image_settings")
async def test_a_device_with_a_made_up_id_is_not_the_recorder_whose_id_is_known(
    hass: HomeAssistant,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a device that makes up its ID where the recorder gave its own is not it.

    A camera that replaced the recorder at its address: set up as a camera.
    """
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
            CONF_RECORDER: True,
            CONF_RECORDER_ID: TEST_DEVICE_ID,
        },
    )
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    with patch.object(hass.config_entries, "async_schedule_reload"):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert not _set_up_as_an_nvr(hass, mock_config_entry)
    assert CONF_RECORDER not in mock_config_entry.data


@pytest.mark.usefixtures("mock_hik_get_channels")
async def test_a_recorder_with_a_made_up_id_keeps_its_cameras_entities(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    recorder_with_camera_type: MagicMock,
    mock_hikcamera: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the settings of a recorder's cameras stay on them with a made-up ID.

    It reports a camera type, so its device has the model of a camera: the entry
    still knows it is a recorder, whose cameras are its channels.
    """
    own = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=own,
        data={**mock_config_entry.data, CONF_RANDOM_ID: True, CONF_RECORDER: True},
    )
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    recorder = device_registry.async_get_device_by_identifier(
        (DOMAIN, own), mock_config_entry.entry_id
    )
    first = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{own}_1"), mock_config_entry.entry_id
    )
    assert recorder is not None
    assert recorder.model == "Camera"
    assert first is not None
    assert first.via_device_id == recorder.id
    switches = [
        entity
        for entity in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
        if entity.unique_id.startswith(f"{own}_1_")
    ]
    assert switches
    assert {entity.device_id for entity in switches} == {first.id}
    # Its busy camera endpoints are not asked again: its channels confirm it.
    await _async_check_read_again(hass, freezer, recorder_with_camera_type, False)


@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.parametrize(
    ("recorded_for", "probed"),
    [
        # A camera failing for now: not taken for a recorder.
        (TEST_DEVICE_ID, False),
        # Another device answered the camera endpoints: this one may be a recorder.
        ("DS-ANOTHER0000000000", True),
        # Under a made-up ID: this one, which gives its own, may be a recorder.
        (True, True),
    ],
)
async def test_a_camera_whose_endpoints_worked_is_not_probed_as_a_recorder(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
    recorded_for: str | bool,
    probed: bool,
) -> None:
    """Test a camera that answered before is not reclassified after an error.

    Its setup records the ID of the device whose camera endpoints answered.
    """
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.data[CONF_CAMERA_ENDPOINTS] == TEST_DEVICE_ID
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={**mock_config_entry.data, CONF_CAMERA_ENDPOINTS: recorded_for},
    )
    mock_image_settings.get_image_settings.side_effect = ISAPINotSupportedError(
        "Not supported"
    )

    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_image_settings.get_image_channels.called is probed


@pytest.mark.usefixtures("mock_hikcamera")
async def test_camera_is_read_directly_before_the_nvr_endpoints_are_tried(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_image_settings: MagicMock,
) -> None:
    """Test a camera that works never goes through the NVR endpoints."""
    await setup_integration(hass, mock_config_entry)

    mock_image_settings.get_image_channels.assert_not_called()
    [coordinator] = mock_config_entry.runtime_data.image_coordinators
    assert coordinator.channel is None


@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.parametrize(
    "error",
    [
        pytest.param(ISAPIAuthError("Invalid credentials", 401), id="not_allowed"),
        pytest.param(ISAPIConnectionError("Timeout"), id="unreachable"),
    ],
)
async def test_nvr_endpoints_are_not_tried_after_an_auth_or_connection_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    error: ISAPIError,
) -> None:
    """Test other endpoints are not tried when they would fail the same way."""
    mock_isapi_client.return_value.get_image_settings.side_effect = error

    await setup_integration(hass, mock_config_entry)

    mock_isapi_client.return_value.get_image_channels.assert_not_called()


@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.parametrize(
    "error",
    [
        pytest.param(ISAPINotSupportedError("not supported", 404), id="not_found"),
        pytest.param(PROXY_ERROR, id="error"),
    ],
)
async def test_camera_without_image_settings_tries_the_nvr_endpoints_once(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    error: ISAPIError,
) -> None:
    """Test a failing camera is probed once, and still loads without entities."""
    mock_isapi_client.return_value.get_image_settings.side_effect = error

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert not mock_config_entry.runtime_data.image_coordinators
    mock_isapi_client.return_value.get_image_channels.assert_called_once_with(
        proxy=True
    )


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_diagnostics_report_every_attached_camera(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
) -> None:
    """Test the diagnostics hold the settings and documents of each camera."""
    mock_nvr_image_settings.request_raw.side_effect = lambda method, endpoint: (
        RawResponse(200, f"<{endpoint}/>".encode())
    )
    await setup_integration(hass, mock_config_entry)
    mock_nvr_image_settings.get_image_values.reset_mock()

    result = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    assert result["image_settings"] is None
    assert set(result["channel_image_settings"]) == {"1", "2"}
    # The current values are read through the NVR, as a poll reads them.
    assert sorted(
        call.kwargs["channel"]
        for call in mock_nvr_image_settings.get_image_values.call_args_list
        if call.kwargs["proxy"]
    ) == [1, 2]
    for channel in ("1", "2"):
        camera = result["channel_image_settings"][channel]
        assert camera["values_source"] == "camera"
        assert camera["settings"]["HLC/enabled"]["value"] == "true"
        proxy = f"/ISAPI/ContentMgmt/ImageProxy/channels/{channel}"
        assert camera["raw_documents"] == {
            "capabilities": f"<{proxy}/capabilities/>",
            "values": f"<{proxy}/>",
        }


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_discovery_requests_take_their_turn_on_the_shared_client(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    settings: list[ImageSetting],
) -> None:
    """Test each camera is read under the lock its coordinators already use.

    The cameras found so far can be reached, by the diagnostics for one, while
    the next ones are read.
    """
    locked: list[bool] = []

    def get_image_settings(channel: int = 1, proxy: bool = False):
        coordinators = mock_config_entry.runtime_data.image_coordinators
        if coordinators:
            locked.append(coordinators[0].lock.locked())
        return settings

    mock_nvr_image_settings.get_image_settings.side_effect = get_image_settings

    await setup_integration(hass, mock_config_entry)

    assert locked == [True]
    assert len(mock_config_entry.runtime_data.image_coordinators) == 2


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_a_request_waiting_on_a_rejected_discovery_is_not_sent(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    settings: list[ImageSetting],
) -> None:
    """Test a diagnostics download queued behind a read that got a 401 sends nothing.

    It is next on the shared client, before the client is closed.
    """
    downloads: list[asyncio.Task] = []

    def get_image_settings(channel: int = 1, proxy: bool = False):
        if channel == 1:
            return settings
        # A download of the first camera's diagnostics now waits for this read.
        hass.loop.call_soon_threadsafe(
            lambda: downloads.append(
                hass.async_create_task(
                    async_get_config_entry_diagnostics(hass, mock_config_entry)
                )
            )
        )
        for _ in range(20):
            asyncio.run_coroutine_threadsafe(asyncio.sleep(0), hass.loop).result()
        raise ISAPIAuthError("Invalid credentials", 401)

    mock_nvr_image_settings.get_image_settings.side_effect = get_image_settings
    await setup_integration(hass, mock_config_entry)
    [download] = downloads
    await download

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    # Only the first refresh of the first camera read its values.
    assert mock_nvr_image_settings.get_image_values.call_count == 1
    mock_nvr_image_settings.request_raw.assert_not_called()


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_discovery_stops_once_another_request_got_the_password_rejected(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    image_values: dict[str, str],
) -> None:
    """Test the next camera is not read with a password a request got rejected.

    Here the first camera's coordinator gets the 401, as a diagnostics download
    would while the second camera waits to be read.
    """

    def get_image_values(channel: int = 1, proxy: bool = False):
        # The read is done; the rejection comes from another request.
        mock_config_entry.runtime_data.image_coordinators[
            0
        ].shared.credentials_rejected = True
        return dict(image_values)

    mock_nvr_image_settings.get_image_values.side_effect = get_image_values

    await setup_integration(hass, mock_config_entry)

    assert [
        call.args[0]
        for call in mock_nvr_image_settings.get_image_settings.call_args_list
    ] == [1]
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_a_failed_discovery_closes_the_client_once_a_request_ends(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    settings: list[ImageSetting],
) -> None:
    """Test the clean-up of a discovery does not close the client under a request.

    The first camera can be reached, by the diagnostics for one, while the second
    is read; the second then gets the password rejected.
    """
    release = asyncio.Event()
    holding = asyncio.Event()

    async def _hold_the_lock() -> None:
        # A request of the first camera, queued behind the discovery's own.
        [coordinator] = mock_config_entry.runtime_data.image_coordinators
        async with coordinator.lock:
            holding.set()
            await release.wait()

    def get_image_settings(channel: int = 1, proxy: bool = False):
        if channel == 1:
            return settings
        hass.loop.call_soon_threadsafe(hass.async_create_task, _hold_the_lock())
        raise ISAPIAuthError("Invalid credentials", 401)

    mock_nvr_image_settings.get_image_settings.side_effect = get_image_settings
    mock_config_entry.add_to_hass(hass)
    setup = hass.async_create_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id)
    )
    try:
        async with asyncio.timeout(5):
            await holding.wait()
        for _ in range(10):
            await asyncio.sleep(0)
        mock_nvr_image_settings.close.assert_not_called()
    finally:
        release.set()
    assert await setup is False
    await hass.async_block_till_done()

    mock_nvr_image_settings.close.assert_called_once()


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_a_setting_without_an_entity_is_named_after_its_channel(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
) -> None:
    """Test a setting whose entity is disabled names its camera in the logbook.

    The device of its channel, as its entity would: changes of two cameras would
    otherwise read the same.
    """
    await setup_integration(hass, mock_config_entry)
    entity_registry.async_update_entity(
        HLC_2, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(HLC_2) is None
    channel = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{TEST_DEVICE_ID}_2"), mock_config_entry.entry_id
    )
    assert channel is not None
    events = async_capture_events(hass, EVENT_IMAGE_SETTING_CHANGED)
    mock_nvr_image_settings.set_image_setting.return_value = ImageWriteResult(
        True, 200, "ok", {"HLC/enabled": "false"}
    )

    async def _turn_on_the_smart_light() -> None:
        await hass.services.async_call(
            SWITCH_DOMAIN,
            SwitchService.TURN_ON,
            {TargetKey.ENTITY_ID: SMART_LIGHT_2},
            blocking=True,
        )
        await hass.async_block_till_done(wait_background_tasks=True)

    await _turn_on_the_smart_light()
    device_registry.async_update_device(channel.id, name_by_user="Gate")
    await hass.async_block_till_done()
    await _turn_on_the_smart_light()

    # Linked to the entity of the change that made room, on the channel's device.
    assert [
        (e.data["name"], e.data.get("entity_id"), e.data["device_id"]) for e in events
    ] == [
        ("Front Camera channel 2 Highlight compensation", SMART_LIGHT_2, channel.id),
        ("Gate Highlight compensation", SMART_LIGHT_2, channel.id),
    ]


@pytest.mark.usefixtures("mock_hik_nvr")
async def test_no_camera_is_read_once_home_assistant_stops(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_isapi_client: MagicMock,
    mock_nvr_image_settings: MagicMock,
) -> None:
    """Test the discovery sends nothing once Home Assistant began to stop.

    A request to a camera through the NVR could hold the stop until it times out.
    """

    async def _stop() -> None:
        hass.set_state(CoreState.stopping)

    def _make_client(*args: object) -> MagicMock:
        asyncio.run_coroutine_threadsafe(_stop(), hass.loop).result(5)
        return mock_nvr_image_settings

    mock_isapi_client.side_effect = _make_client

    await setup_integration(hass, mock_config_entry)
    hass.set_state(CoreState.running)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_nvr_image_settings.get_image_channels.assert_not_called()


@pytest.mark.usefixtures("mock_hik_nvr")
@pytest.mark.parametrize("platforms", [[Platform.SELECT]])
async def test_a_linked_change_goes_to_the_camera_through_the_nvr(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    image_values: dict[str, str],
) -> None:
    """Test a mode written with its flag goes to its own camera, and only there."""
    await setup_integration(hass, mock_config_entry)
    # What each camera answers once the change is made.
    changed = {1: {}, 2: {"BLC/BLCMode": "UP", "BLC/enabled": "true"}}
    mock_nvr_image_settings.get_image_values.side_effect = (
        lambda channel=1, proxy=False: {**image_values, **changed[channel]}
    )

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {TargetKey.ENTITY_ID: BLC_MODE_2, SelectServiceArgument.OPTION: "up"},
        blocking=True,
    )

    write = mock_nvr_image_settings.set_image_linked_setting.call_args
    assert mock_nvr_image_settings.set_image_linked_setting.call_count == 1
    assert write.args[0].path == "BLC/BLCMode"
    assert write.kwargs == {"channel": 2, "proxy": True}
    assert hass.states.get(BLC_MODE_2).state == "up"
    assert hass.states.get(BLC_MODE_1).state == "auto"


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.usefixtures("recorder_with_camera_type")
async def test_entities_a_disabled_recorder_disabled_stay_disabled_as_an_nvr(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the events a disabled recorder disabled stay so on its cameras' devices.

    Set up as an NVR, each camera gets a device of its own, enabled: the events
    registered on it would be enabled too.
    """
    camera = mock_hikcamera.return_value
    camera.current_event_states = {"Motion": [(False, 1)]}

    mock_config_entry.add_to_hass(hass)
    # Also the device of channel 4, as an earlier setup left it.
    recorder = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, TEST_DEVICE_ID), (DOMAIN, f"{TEST_DEVICE_ID}_4")},
    )
    # Not reported any more, and on the recorder's channel: they stay on it,
    # disabled by it.
    staying = [
        entity_registry.async_get_or_create(
            Platform.BINARY_SENSOR,
            DOMAIN,
            f"{TEST_DEVICE_ID}_Motion_{channel}",
            config_entry=mock_config_entry,
            device_id=recorder.id,
        )
        for channel in (3, 4)
    ]
    motion = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{TEST_DEVICE_ID}_Motion_1",
        config_entry=mock_config_entry,
        device_id=recorder.id,
    )
    device_registry.async_update_device(
        recorder.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    # A channel device from when it was set up as an NVR, disabled too: its
    # entity stays disabled by it, and is enabled with it.
    channel_2 = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{TEST_DEVICE_ID}_2")},
    )
    motion_2 = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{TEST_DEVICE_ID}_Motion_2",
        config_entry=mock_config_entry,
        device_id=channel_2.id,
    )
    device_registry.async_update_device(
        channel_2.id, disabled_by=dr.DeviceEntryDisabler.USER
    )

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.data[CONF_RECORDER] is True
    kept = entity_registry.async_get(motion.entity_id)
    channel = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{TEST_DEVICE_ID}_1"), mock_config_entry.entry_id
    )
    assert channel is not None
    assert kept.device_id == channel.id
    assert kept.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert entity_registry.async_get(motion_2.entity_id).disabled_by is (
        er.RegistryEntryDisabler.DEVICE
    )
    for entity in staying:
        left = entity_registry.async_get(entity.entity_id)
        assert left.device_id == recorder.id
        assert left.disabled_by is er.RegistryEntryDisabler.DEVICE


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.usefixtures("recorder_with_camera_type")
async def test_entities_of_an_enabled_channel_stay_enabled_when_found_again(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a recorder found out again keeps the events of its cameras enabled.

    As after a reauthentication with a made-up ID: set up as a camera first, its
    events go to the recorder's device, disabled, and would stay disabled.
    """
    camera = mock_hikcamera.return_value
    camera.current_event_states = {"Motion": [(False, 1)]}

    mock_config_entry.add_to_hass(hass)
    recorder = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, TEST_DEVICE_ID)},
    )
    device_registry.async_update_device(
        recorder.id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    channel = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{TEST_DEVICE_ID}_1")},
        via_device_id=recorder.id,
    )
    motion = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{TEST_DEVICE_ID}_Motion_1",
        config_entry=mock_config_entry,
        device_id=channel.id,
    )

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.data[CONF_RECORDER] is True
    kept = entity_registry.async_get(motion.entity_id)
    assert kept.device_id == channel.id
    assert kept.disabled_by is None


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
async def test_entities_a_disabled_recorder_disabled_stay_disabled_when_recorded(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_nvr_image_settings: MagicMock,
    settings: list[ImageSetting],
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a setup of an entry already recorded as a recorder keeps them disabled.

    As when the setup that found the recorder ended before the platforms of an NVR
    moved its entities, or found it while loaded, which then reloads it.
    """
    mock_hikcamera.return_value.current_event_states = {"Motion": [(False, 1)]}
    mock_nvr_image_settings.get_image_settings.return_value = settings
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
            CONF_RECORDER: True,
            CONF_RECORDER_ID: TEST_DEVICE_ID,
        },
    )
    recorder = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, TEST_DEVICE_ID)},
    )
    motion, staying = (
        entity_registry.async_get_or_create(
            Platform.BINARY_SENSOR,
            DOMAIN,
            f"{TEST_DEVICE_ID}_Motion_{channel}",
            config_entry=mock_config_entry,
            device_id=recorder.id,
        )
        for channel in (1, 3)
    )
    device_registry.async_update_device(
        recorder.id, disabled_by=dr.DeviceEntryDisabler.USER
    )

    await setup_integration(hass, mock_config_entry)

    channel = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{TEST_DEVICE_ID}_1"), mock_config_entry.entry_id
    )
    assert channel is not None
    kept = entity_registry.async_get(motion.entity_id)
    assert kept.device_id == channel.id
    assert kept.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    left = entity_registry.async_get(staying.entity_id)
    assert left.device_id == recorder.id
    assert left.disabled_by is er.RegistryEntryDisabler.DEVICE


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.usefixtures("recorder_with_camera_type")
async def test_entities_of_a_recorder_stay_in_its_area_as_an_nvr(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    area_registry: ar.AreaRegistry,
    label_registry: lr.LabelRegistry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the events in the recorder's area stay in it on their cameras' devices.

    Set up as an NVR, each camera gets a device of its own, which the platforms
    register in no area. One the user put in an area of its own stays in it.
    """
    camera = mock_hikcamera.return_value
    camera.current_event_states = {
        "Motion": [(False, 1)],
        "Line Crossing": [(False, 1)],
    }

    mock_config_entry.add_to_hass(hass)
    garage = area_registry.async_create("Garage")
    office = area_registry.async_create("Office")
    recorder = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, TEST_DEVICE_ID)},
    )
    label = label_registry.async_create("Outdoor")
    device_registry.async_update_device(
        recorder.id, area_id=garage.id, labels={label.label_id}
    )
    motion = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{TEST_DEVICE_ID}_Motion_1",
        config_entry=mock_config_entry,
        device_id=recorder.id,
    )
    line = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{TEST_DEVICE_ID}_Line Crossing_1",
        config_entry=mock_config_entry,
        device_id=recorder.id,
        original_name="Line crossing",
    )
    entity_registry.async_update_entity(line.entity_id, area_id=office.id)
    # A channel device from when it was set up as an NVR keeps its own area.
    channel_2 = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{TEST_DEVICE_ID}_2")},
    )
    device_registry.async_update_device(channel_2.id, area_id=office.id)
    # Of channels the recorder no longer reports: no device is made for them.
    for channel in (2, 3):
        entity_registry.async_get_or_create(
            Platform.BINARY_SENSOR,
            DOMAIN,
            f"{TEST_DEVICE_ID}_Motion_{channel}",
            config_entry=mock_config_entry,
            device_id=recorder.id,
        )

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.data[CONF_RECORDER] is True
    channel = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{TEST_DEVICE_ID}_1"), mock_config_entry.entry_id
    )
    assert channel is not None
    assert channel.area_id == garage.id
    assert channel.labels == {label.label_id}
    assert channel.via_device_id == recorder.id
    assert entity_registry.async_get(motion.entity_id).device_id == channel.id
    assert entity_registry.async_get(line.entity_id).area_id == office.id
    assert device_registry.async_get(channel_2.id).area_id == office.id
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, f"{TEST_DEVICE_ID}_3"), mock_config_entry.entry_id
        )
        is None
    )
    # A camera no longer reported has its event left on the recorder: the area
    # the user cleared is not given back at the next setup.
    device_registry.async_update_device(channel_2.id, area_id=None)
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert device_registry.async_get(channel_2.id).area_id is None


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.usefixtures("recorder_with_camera_type")
async def test_a_channel_device_registered_before_gets_the_recorder_s_area(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    area_registry: ar.AreaRegistry,
    label_registry: lr.LabelRegistry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the entities moved to a camera's device registered before stay targeted.

    It has no area or labels of its own: the events in the recorder's area would
    leave it.
    """
    mock_hikcamera.return_value.current_event_states = {"Motion": [(False, 1)]}

    mock_config_entry.add_to_hass(hass)
    garage = area_registry.async_create("Garage")
    label = label_registry.async_create("Outdoor")
    recorder = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, TEST_DEVICE_ID)},
    )
    device_registry.async_update_device(
        recorder.id, area_id=garage.id, labels={label.label_id}
    )
    earlier = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{TEST_DEVICE_ID}_1")},
    )
    motion = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{TEST_DEVICE_ID}_Motion_1",
        config_entry=mock_config_entry,
        device_id=recorder.id,
    )

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.data[CONF_RECORDER] is True
    assert entity_registry.async_get(motion.entity_id).device_id == earlier.id
    channel = device_registry.async_get(earlier.id)
    assert channel.area_id == garage.id
    assert channel.labels == {label.label_id}


@pytest.mark.parametrize(
    ("settings_error", "recorder", "retry"),
    [
        pytest.param(None, False, False, id="camera_endpoints_answer"),
        # Maybe only busy: still a recorder, and asked again as it lists no channel.
        pytest.param(
            ISAPIError("busy", 503, "serviceUnavailable"),
            True,
            True,
            id="camera_busy",
        ),
        # An answer that cannot be read will not change: the recorder setup goes on.
        pytest.param(ValueError("bad XML"), True, False, id="unexpected_error"),
    ],
)
async def test_a_camera_that_replaced_a_recorder_with_a_made_up_id_is_a_camera(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
    settings_error: Exception | None,
    recorder: bool,
    retry: bool,
) -> None:
    """Test a device set up as a recorder whose camera endpoints answer is a camera.

    The recorder was recorded under a made-up ID, and the camera that replaced it
    makes one up too: only its endpoints tell them apart.
    """
    mock_hikcamera.return_value.get_id = uuid.uuid4()
    mock_image_settings.get_image_settings.side_effect = settings_error
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=str(uuid.uuid4()),
        data={**mock_config_entry.data, CONF_RANDOM_ID: True, CONF_RECORDER: True},
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.data.get(CONF_RECORDER, False) is recorder
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.runtime_data.is_nvr is recorder
    await _async_check_read_again(hass, freezer, mock_image_settings, retry)


async def test_a_recorder_is_kept_if_new_settings_are_saved_while_it_is_checked(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test camera endpoints that answer after new settings were saved change nothing.

    The device the new settings reach may be another one.
    """
    mock_hikcamera.return_value.get_id = uuid.uuid4()
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=str(uuid.uuid4()),
        data={**mock_config_entry.data, CONF_RANDOM_ID: True, CONF_RECORDER: True},
    )
    settings = mock_image_settings.get_image_settings.return_value

    async def _save() -> None:
        hass.config_entries.async_update_entry(
            mock_config_entry,
            data={**mock_config_entry.data, CONF_PASSWORD: "new-password"},
        )

    def _answer_once_saved(*args: object, **kwargs: object) -> object:
        asyncio.run_coroutine_threadsafe(_save(), hass.loop).result(5)
        return settings

    mock_image_settings.get_image_settings.side_effect = _answer_once_saved

    with patch.object(hass.config_entries, "async_schedule_reload"):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.data[CONF_RECORDER] is True
    assert mock_config_entry.data[CONF_PASSWORD] == "new-password"


async def _async_set_up_a_recorder_replaced_by_a_busy_camera(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Set up a recorder recorded under a made-up ID, whose camera endpoints are busy.

    Its replacement, a camera that makes up its ID too, lists no camera.
    """
    mock_hikcamera.return_value.get_id = uuid.uuid4()
    mock_image_settings.get_image_settings.side_effect = ISAPIError(
        "busy", 503, "serviceUnavailable"
    )
    mock_image_settings.get_image_channels.side_effect = None
    mock_image_settings.get_image_channels.return_value = []
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=str(uuid.uuid4()),
        data={**mock_config_entry.data, CONF_RANDOM_ID: True, CONF_RECORDER: True},
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.runtime_data.is_nvr


async def test_a_retry_that_reads_the_camera_settings_sets_a_recorder_up_as_one(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
) -> None:
    """Test a retry that reads the camera settings sets it up again as a camera.

    As the setup does: once its settings are read, also if its values are refused.
    """
    await _async_set_up_a_recorder_replaced_by_a_busy_camera(
        hass, mock_config_entry, mock_hikcamera, mock_image_settings
    )
    mock_image_settings.get_image_settings.side_effect = None
    mock_image_settings.get_image_values.side_effect = ISAPIAuthError(
        "Forbidden", 403, "notSupport"
    )

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert CONF_RECORDER not in mock_config_entry.data
    reload.assert_called_once_with(mock_config_entry.entry_id)


@pytest.mark.parametrize(
    "timeouts", [[], [ISAPIConnectionError("Timeout")]], ids=["first", "after_timeout"]
)
async def test_a_retry_that_lists_no_camera_does_not_reload_a_recorder(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_image_settings: MagicMock,
    timeouts: list[Exception],
) -> None:
    """Test an empty list, read after the camera endpoints failed, reloads nothing.

    Nothing changed: each retry would interrupt the events. Also when the list
    timed out at an earlier retry: the setup listed it.
    """
    await _async_set_up_a_recorder_replaced_by_a_busy_camera(
        hass, mock_config_entry, mock_hikcamera, mock_image_settings
    )
    lists = mock_image_settings.get_image_channels.call_count
    mock_image_settings.get_image_channels.side_effect = [*timeouts, []]

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        for _ in range(len(timeouts) + 1):
            freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_image_settings.get_image_channels.call_count == (
        lists + len(timeouts) + 1
    )
    reload.assert_not_called()


async def _async_check_read_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    client: MagicMock,
    read_again: bool,
) -> None:
    """Check whether the camera endpoints are read again once the retry is due."""
    reads = client.get_image_settings.call_count
    freezer.tick(IMAGE_SETTINGS_RETRY_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (client.get_image_settings.call_count > reads) is read_again


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.usefixtures("recorder_with_camera_type")
async def test_a_channel_device_of_a_made_up_id_gets_the_recorder_s_area(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    area_registry: ar.AreaRegistry,
    label_registry: lr.LabelRegistry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the cameras of a recorder with a made-up ID get its area and labels.

    The entry keeps its ID, and links the entities on the recorder to the camera's
    device registered before, ahead of the platforms: they were on the recorder.
    """
    mock_hikcamera.return_value.current_event_states = {"Motion": [(False, 1)]}
    mock_hikcamera.return_value.get_id = uuid.uuid4()

    stored = str(uuid.uuid4())
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        unique_id=stored,
        data={**mock_config_entry.data, CONF_RANDOM_ID: True, CONF_RECORDER: True},
    )
    garage = area_registry.async_create("Garage")
    label = label_registry.async_create("Outdoor")
    recorder = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, stored)},
    )
    device_registry.async_update_device(
        recorder.id, area_id=garage.id, labels={label.label_id}
    )
    earlier = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{stored}_1")},
        model="NVR channel",
    )
    motion = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{stored}_Motion_1",
        config_entry=mock_config_entry,
        device_id=recorder.id,
    )

    await setup_integration(hass, mock_config_entry)

    assert entity_registry.async_get(motion.entity_id).device_id == earlier.id
    channel = device_registry.async_get(earlier.id)
    assert channel.area_id == garage.id
    assert channel.labels == {label.label_id}


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.usefixtures("recorder_with_camera_type")
async def test_cameras_of_a_recorder_keep_an_area_or_labels_given_meanwhile(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    area_registry: ar.AreaRegistry,
    label_registry: lr.LabelRegistry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the recorder's area only goes where the user gave none; labels add up.

    The platforms register the devices of the channels before the image settings
    are discovered: the user can give them an area or labels meanwhile.
    """
    mock_hikcamera.return_value.current_event_states = {
        "Motion": [(False, 1), (False, 2), (False, 3)]
    }

    mock_config_entry.add_to_hass(hass)
    garage = area_registry.async_create("Garage")
    office = area_registry.async_create("Office")
    outdoor = label_registry.async_create("Outdoor")
    indoor = label_registry.async_create("Indoor")
    recorder = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, TEST_DEVICE_ID)},
    )
    device_registry.async_update_device(
        recorder.id, area_id=garage.id, labels={outdoor.label_id}
    )
    channels = {
        channel: device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={(DOMAIN, f"{TEST_DEVICE_ID}_{channel}")},
        )
        for channel in ("1", "2", "3")
    }
    device_registry.async_update_device(channels["1"].id, area_id=office.id)
    device_registry.async_update_device(channels["2"].id, labels={indoor.label_id})
    for channel in channels:
        entity_registry.async_get_or_create(
            Platform.BINARY_SENSOR,
            DOMAIN,
            f"{TEST_DEVICE_ID}_Motion_{channel}",
            config_entry=mock_config_entry,
            device_id=recorder.id,
        )

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.data[CONF_RECORDER] is True
    first, second, third = (
        device_registry.async_get(device.id) for device in channels.values()
    )
    assert (first.area_id, first.labels) == (office.id, {outdoor.label_id})
    # Automations that targeted the recorder's label still reach its entities.
    assert (second.area_id, second.labels) == (
        garage.id,
        {indoor.label_id, outdoor.label_id},
    )
    assert (third.area_id, third.labels) == (garage.id, {outdoor.label_id})


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
async def test_a_failed_setup_of_a_recorder_keeps_its_cameras_in_its_area(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    mock_nvr_image_settings: MagicMock,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a setup that fails after its platforms still places their devices.

    The next setup finds the devices, and no longer counts them as the recorder's.
    """
    mock_hikcamera.return_value.current_event_states = {"Motion": [(False, 1)]}
    mock_nvr_image_settings.get_image_channels.side_effect = ISAPIAuthError(
        "Invalid credentials", 401
    )
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
            CONF_RECORDER: True,
            CONF_RECORDER_ID: TEST_DEVICE_ID,
        },
    )
    garage = area_registry.async_create("Garage")
    recorder = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, TEST_DEVICE_ID)},
    )
    device_registry.async_update_device(recorder.id, area_id=garage.id)
    entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{TEST_DEVICE_ID}_Motion_1",
        config_entry=mock_config_entry,
        device_id=recorder.id,
    )

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    channel = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{TEST_DEVICE_ID}_1"), mock_config_entry.entry_id
    )
    assert channel is not None
    assert channel.area_id == garage.id


@pytest.mark.parametrize("platforms", [[Platform.SWITCH, Platform.BINARY_SENSOR]])
@pytest.mark.parametrize("listed", [True, False], ids=["settings", "none"])
@pytest.mark.usefixtures("mock_hikcamera")
@pytest.mark.usefixtures("recorder_with_camera_type")
async def test_a_camera_whose_settings_were_read_before_stays_a_camera(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nvr_image_settings: MagicMock,
    settings: list[ImageSetting],
    listed: bool,
) -> None:
    """Test a camera that is only busy is not taken for a recorder.

    Its camera endpoints answered before, also with no settings it has entities
    for: set up as an NVR, its entities would be replaced by new ones.
    """
    first = settings if listed else []
    mock_nvr_image_settings.get_image_settings.side_effect = (
        lambda channel=1, proxy=False: first
    )
    await setup_integration(hass, mock_config_entry)
    # Busy at the reload, as a recorder that reports a camera type would answer.
    mock_nvr_image_settings.get_image_settings.side_effect = PROXY_ERROR

    with patch.object(hass.config_entries, "async_schedule_reload"):
        assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert CONF_RECORDER not in mock_config_entry.data
    assert not mock_config_entry.runtime_data.is_nvr
    mock_nvr_image_settings.get_image_channels.assert_not_called()


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR]])
@pytest.mark.usefixtures("recorder_with_camera_type")
async def test_entities_of_a_recorder_keep_its_labels_as_an_nvr(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_hikcamera: MagicMock,
    label_registry: lr.LabelRegistry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the device of each camera gets the labels of a recorder in no area."""
    mock_hikcamera.return_value.current_event_states = {"Motion": [(False, 1)]}

    mock_config_entry.add_to_hass(hass)
    label = label_registry.async_create("Outdoor")
    recorder = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, TEST_DEVICE_ID)},
    )
    device_registry.async_update_device(recorder.id, labels={label.label_id})
    entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        f"{TEST_DEVICE_ID}_Motion_1",
        config_entry=mock_config_entry,
        device_id=recorder.id,
    )

    await setup_integration(hass, mock_config_entry)

    channel = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{TEST_DEVICE_ID}_1"), mock_config_entry.entry_id
    )
    assert channel is not None
    assert channel.area_id is None
    assert channel.labels == {label.label_id}
