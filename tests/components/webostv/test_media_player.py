"""The tests for the LG webOS TV media player platform."""

from collections.abc import Awaitable, Callable
from datetime import timedelta
from functools import partial
from http import HTTPStatus
from typing import Any
from unittest.mock import MagicMock

from aiowebostv import (
    WebOsTvCommandError,
    WebOsTvConnectionError,
    WebOsTvInfo,
    WebOsTvPairError,
    WebOsTvRegistrationError,
    WebOsTvWakeError,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    async_capture_events,
    async_fire_time_changed,
    mock_restore_cache,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import props

from homeassistant.components import automation
from homeassistant.components.media_player import (
    DOMAIN as MP_DOMAIN,
    MediaPlayerEntityCapabilityAttribute,
    MediaPlayerEntityFeature,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaPlayerState,
    MediaType,
)
from homeassistant.components.webostv.const import (
    ATTR_SOUND_OUTPUT,
    CONF_SOURCES,
    DOMAIN,
    LIVE_TV_APP_ID,
    WebOsTvService,
    WebOsTvServiceArgument,
)
from homeassistant.components.webostv.media_player import (
    SUPPORT_WEBOSTV,
    SUPPORT_WEBOSTV_VOLUME,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    CONF_CLIENT_SECRET,
    ENTITY_MATCH_NONE,
    EVENT_HOMEASSISTANT_STARTED,
    EVENT_HOMEASSISTANT_STOP,
    STATE_OFF,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import CoreState, HomeAssistant, ServiceCall, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component

from . import setup_webostv
from .const import CHANNEL_2, ENTITY_ID, FAKE_UUID, TV_MODEL, TV_NAME

MAC_ADDRESS = "aa:bb:cc:dd:ee:ff"


async def mock_scan_interval(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Mock update interval to force an update."""
    freezer.tick(timedelta(seconds=11))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("service", "attr_data", "client_call"),
    [
        (
            MediaPlayerService.VOLUME_MUTE,
            {MediaPlayerServiceArgument.IS_VOLUME_MUTED: True},
            ("set_mute", True),
        ),
        (
            MediaPlayerService.VOLUME_MUTE,
            {MediaPlayerServiceArgument.IS_VOLUME_MUTED: False},
            ("set_mute", False),
        ),
        (
            MediaPlayerService.VOLUME_SET,
            {MediaPlayerServiceArgument.VOLUME_LEVEL: 1.00},
            ("set_volume", 100),
        ),
        (
            MediaPlayerService.VOLUME_SET,
            {MediaPlayerServiceArgument.VOLUME_LEVEL: 0.54},
            ("set_volume", 54),
        ),
        (
            MediaPlayerService.VOLUME_SET,
            {MediaPlayerServiceArgument.VOLUME_LEVEL: 0.0},
            ("set_volume", 0),
        ),
    ],
)
async def test_services_with_parameters(
    hass: HomeAssistant, client, service, attr_data, client_call
) -> None:
    """Test services that has parameters in calls."""
    await setup_webostv(hass)

    data = {TargetKey.ENTITY_ID: ENTITY_ID, **attr_data}
    await hass.services.async_call(MP_DOMAIN, service, data, True)

    getattr(client, client_call[0]).assert_called_once_with(client_call[1])


@pytest.mark.parametrize(
    ("service", "client_call"),
    [
        (MediaPlayerService.TURN_OFF, "power_off"),
        (MediaPlayerService.VOLUME_UP, "volume_up"),
        (MediaPlayerService.VOLUME_DOWN, "volume_down"),
        (MediaPlayerService.MEDIA_PLAY, "play"),
        (MediaPlayerService.MEDIA_PAUSE, "pause"),
        (MediaPlayerService.MEDIA_STOP, "stop"),
    ],
)
async def test_services(hass: HomeAssistant, client, service, client_call) -> None:
    """Test simple services without parameters."""
    await setup_webostv(hass)

    data = {TargetKey.ENTITY_ID: ENTITY_ID}
    await hass.services.async_call(MP_DOMAIN, service, data, True)

    getattr(client, client_call).assert_called_once()


async def test_media_play_pause(hass: HomeAssistant, client) -> None:
    """Test media play pause service."""
    await setup_webostv(hass)

    data = {TargetKey.ENTITY_ID: ENTITY_ID}

    # After init state is playing - check pause call
    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.MEDIA_PLAY_PAUSE, data, True
    )

    client.pause.assert_called_once()
    client.play.assert_not_called()

    # After pause state is paused - check play call
    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.MEDIA_PLAY_PAUSE, data, True
    )

    client.play.assert_called_once()
    client.pause.assert_called_once()


@pytest.mark.parametrize(
    ("service", "client_call"),
    [
        (MediaPlayerService.MEDIA_NEXT_TRACK, ("fast_forward", "channel_up")),
        (MediaPlayerService.MEDIA_PREVIOUS_TRACK, ("rewind", "channel_down")),
    ],
)
async def test_media_next_previous_track(
    hass: HomeAssistant, client, service, client_call
) -> None:
    """Test media next/previous track services."""
    await setup_webostv(hass)

    # check channel up/down for live TV channels
    data = {TargetKey.ENTITY_ID: ENTITY_ID}
    await hass.services.async_call(MP_DOMAIN, service, data, True)

    getattr(client, client_call[0]).assert_not_called()
    getattr(client, client_call[1]).assert_called_once()

    # check next/previous for not Live TV channels
    client.tv_state.current_app_id = "in1"
    data = {TargetKey.ENTITY_ID: ENTITY_ID}
    await hass.services.async_call(MP_DOMAIN, service, data, True)

    getattr(client, client_call[0]).assert_called_once()
    getattr(client, client_call[1]).assert_called_once()


async def test_select_source_with_empty_source_list(
    hass: HomeAssistant, client
) -> None:
    """Ensure we don't call client methods when we don't have sources."""
    await setup_webostv(hass)
    await client.mock_state_update()

    data = {
        TargetKey.ENTITY_ID: ENTITY_ID,
        MediaPlayerServiceArgument.SOURCE: "nonexistent",
    }
    with pytest.raises(
        HomeAssistantError,
        match=f"Source nonexistent not found in the sources list for {ENTITY_ID}",
    ):
        await hass.services.async_call(
            MP_DOMAIN, MediaPlayerService.SELECT_SOURCE, data, True
        )

    client.launch_app.assert_not_called()
    client.set_input.assert_not_called()


async def test_select_app_source(hass: HomeAssistant, client) -> None:
    """Test select app source."""
    await setup_webostv(hass)
    await client.mock_state_update()

    data = {
        TargetKey.ENTITY_ID: ENTITY_ID,
        MediaPlayerServiceArgument.SOURCE: "Live TV",
    }
    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.SELECT_SOURCE, data, True
    )

    client.launch_app.assert_called_once_with(LIVE_TV_APP_ID)
    client.set_input.assert_not_called()


async def test_select_input_source(hass: HomeAssistant, client) -> None:
    """Test select input source."""
    await setup_webostv(hass)
    await client.mock_state_update()

    data = {
        TargetKey.ENTITY_ID: ENTITY_ID,
        MediaPlayerServiceArgument.SOURCE: "Input01",
    }
    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.SELECT_SOURCE, data, True
    )

    client.launch_app.assert_not_called()
    client.set_input.assert_called_once_with("in1")


async def test_button(hass: HomeAssistant, client) -> None:
    """Test generic button functionality."""
    await setup_webostv(hass)

    data = {
        TargetKey.ENTITY_ID: ENTITY_ID,
        WebOsTvServiceArgument.BUTTON: "test",
    }
    await hass.services.async_call(DOMAIN, WebOsTvService.BUTTON, data, True)
    await hass.async_block_till_done()
    client.button.assert_called_once()
    client.button.assert_called_with("test")


async def test_command(
    hass: HomeAssistant,
    client,
    snapshot: SnapshotAssertion,
) -> None:
    """Test generic command functionality."""
    await setup_webostv(hass)
    client.request.return_value = {
        "returnValue": True,
        "scenario": "mastervolume_tv_speaker_ext",
        "volume": 1,
        "muted": False,
    }

    data = {
        TargetKey.ENTITY_ID: ENTITY_ID,
        WebOsTvServiceArgument.COMMAND: "audio/getVolume",
    }
    response = await hass.services.async_call(
        DOMAIN, WebOsTvService.COMMAND, data, True, return_response=True
    )
    await hass.async_block_till_done()
    client.request.assert_called_with("audio/getVolume", payload=None)
    assert response == snapshot


async def test_command_with_optional_arg(hass: HomeAssistant, client) -> None:
    """Test generic command functionality."""
    await setup_webostv(hass)

    data = {
        TargetKey.ENTITY_ID: ENTITY_ID,
        WebOsTvServiceArgument.COMMAND: "test",
        WebOsTvServiceArgument.PAYLOAD: {"target": "https://www.google.com"},
    }
    await hass.services.async_call(DOMAIN, WebOsTvService.COMMAND, data, True)
    await hass.async_block_till_done()
    client.request.assert_called_with(
        "test", payload={"target": "https://www.google.com"}
    )


async def test_select_sound_output(
    hass: HomeAssistant,
    client,
    snapshot: SnapshotAssertion,
) -> None:
    """Test select sound output service."""
    await setup_webostv(hass)
    client.change_sound_output.return_value = {
        "returnValue": True,
        "method": "setSystemSettings",
    }

    data = {
        TargetKey.ENTITY_ID: ENTITY_ID,
        WebOsTvServiceArgument.SOUND_OUTPUT: "external_speaker",
    }
    response = await hass.services.async_call(
        DOMAIN,
        WebOsTvService.SELECT_SOUND_OUTPUT,
        data,
        True,
        return_response=True,
    )
    await hass.async_block_till_done()
    client.change_sound_output.assert_called_once_with("external_speaker")
    assert response == snapshot


async def test_device_info_startup_off(
    hass: HomeAssistant,
    client: MagicMock,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test device info when device is off at startup."""
    tv_info = client.tv_info
    client.tv_info = WebOsTvInfo()
    client.mac_addresses = {}
    client.tv_state.is_on = False
    entry = await setup_webostv(hass)
    await client.mock_state_update()

    assert hass.states.get(ENTITY_ID).state == STATE_OFF

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, entry.unique_id), entry.entry_id
    )

    assert device
    assert device.identifiers == {(DOMAIN, entry.unique_id)}
    assert device.manufacturer == "LG"
    assert device.name == TV_NAME
    assert device.sw_version is None
    assert device.model is None
    assert device.serial_number is None
    assert device.connections == set()

    # Device info is received when the client connects to the TV
    client.tv_info = tv_info
    client.mac_addresses = {
        "wired": "aa:bb:cc:dd:ee:01",
        "wifi": "aa:bb:cc:dd:ee:02",
    }
    client.is_connected.return_value = False
    await mock_scan_interval(hass, freezer)

    device = device_registry.async_get(device.id)
    assert device.sw_version == "major.minor"
    assert device.model == TV_MODEL
    assert device.serial_number == "1234567890"
    assert device.connections == {
        (dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:dd:ee:01"),
        (dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:dd:ee:02"),
    }


async def test_entity_attributes(
    hass: HomeAssistant,
    client,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test entity attributes."""
    entry = await setup_webostv(hass)
    await client.mock_state_update()

    # Attributes when device is on
    state = hass.states.get(ENTITY_ID)
    assert state == snapshot(exclude=props("entity_picture"))

    # Volume level not available
    client.tv_state.volume = None
    await client.mock_state_update()
    attrs = hass.states.get(ENTITY_ID).attributes

    assert attrs.get(MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL) is None

    # Sound output without volume control reports volume -1
    client.tv_state.volume = -1
    await client.mock_state_update()
    attrs = hass.states.get(ENTITY_ID).attributes

    assert attrs.get(MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL) is None

    # Channel change
    client.tv_state.current_channel = CHANNEL_2
    await client.mock_state_update()
    attrs = hass.states.get(ENTITY_ID).attributes

    assert attrs[MediaPlayerEntityStateAttribute.MEDIA_TITLE] == "Channel Name 2"

    # Device Info
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, entry.unique_id), entry.entry_id
    )
    assert device == snapshot

    # Sound output when off
    client.tv_state.sound_output = None
    client.tv_state.is_on = False
    await client.mock_state_update()
    state = hass.states.get(ENTITY_ID)

    assert state.state == STATE_OFF
    assert state.attributes.get(ATTR_SOUND_OUTPUT) is None


async def test_service_entity_id_none(hass: HomeAssistant, client) -> None:
    """Test service call with none as entity id."""
    await setup_webostv(hass)

    data = {
        TargetKey.ENTITY_ID: ENTITY_MATCH_NONE,
        WebOsTvServiceArgument.SOUND_OUTPUT: "external_speaker",
    }
    await hass.services.async_call(
        DOMAIN, WebOsTvService.SELECT_SOUND_OUTPUT, data, True
    )

    client.change_sound_output.assert_not_called()


@pytest.mark.parametrize(
    ("media_id", "ch_id"),
    [
        ("Channel 1", "ch1id"),  # Perfect Match by channel name
        ("Name 2", "ch2id"),  # Partial Match by channel name
        ("20", "ch2id"),  # Perfect Match by channel number
    ],
)
async def test_play_media(hass: HomeAssistant, client, media_id, ch_id) -> None:
    """Test play media service."""
    await setup_webostv(hass)
    await client.mock_state_update()

    data = {
        TargetKey.ENTITY_ID: ENTITY_ID,
        MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.CHANNEL,
        MediaPlayerServiceArgument.MEDIA_CONTENT_ID: media_id,
    }
    await hass.services.async_call(MP_DOMAIN, MediaPlayerService.PLAY_MEDIA, data, True)

    client.set_channel.assert_called_once_with(ch_id)


async def test_play_media_channel_name_over_number(hass: HomeAssistant, client) -> None:
    """Test that an exact channel name match takes precedence over a channel number match."""
    await setup_webostv(hass)
    await client.mock_state_update()

    client.tv_state.channels = [
        {"channelNumber": "1", "channelName": "20", "channelId": "ch_name_match"},
        {"channelNumber": "20", "channelName": "Ch 20", "channelId": "ch_number_match"},
    ]

    data = {
        TargetKey.ENTITY_ID: ENTITY_ID,
        MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.CHANNEL,
        MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "20",
    }
    await hass.services.async_call(MP_DOMAIN, MediaPlayerService.PLAY_MEDIA, data, True)

    client.set_channel.assert_called_once_with("ch_name_match")


async def test_play_media_duplicate_channel_number_selects_first(
    hass: HomeAssistant, client
) -> None:
    """Test that the first channel is selected when two channels share the same number."""
    await setup_webostv(hass)
    await client.mock_state_update()

    client.tv_state.channels = [
        {"channelNumber": "5", "channelName": "TV Channel", "channelId": "ch_first"},
        {"channelNumber": "5", "channelName": "Radio Channel", "channelId": "ch_last"},
    ]

    data = {
        TargetKey.ENTITY_ID: ENTITY_ID,
        MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.CHANNEL,
        MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "5",
    }
    await hass.services.async_call(MP_DOMAIN, MediaPlayerService.PLAY_MEDIA, data, True)

    client.set_channel.assert_called_once_with("ch_first")


async def test_update_sources_live_tv_find(hass: HomeAssistant, client) -> None:
    """Test finding live TV app id in update sources."""
    await setup_webostv(hass)
    await client.mock_state_update()

    # Live TV found in app list
    sources = hass.states.get(ENTITY_ID).attributes[
        MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST
    ]

    assert "Live TV" in sources
    assert len(sources) == 3

    # Live TV is current app
    client.tv_state.apps = {
        LIVE_TV_APP_ID: {
            "title": "Live TV",
            "id": "some_id",
        },
    }
    client.tv_state.current_app_id = "some_id"
    await client.mock_state_update()
    sources = hass.states.get(ENTITY_ID).attributes[
        MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST
    ]

    assert "Live TV" in sources
    assert len(sources) == 3

    # Live TV is is in inputs
    client.tv_state.inputs = {
        LIVE_TV_APP_ID: {
            "label": "Live TV",
            "id": "some_id",
            "appId": LIVE_TV_APP_ID,
        },
    }
    await client.mock_state_update()
    sources = hass.states.get(ENTITY_ID).attributes[
        MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST
    ]

    assert "Live TV" in sources
    assert len(sources) == 1

    # Live TV is current input
    client.tv_state.inputs = {
        LIVE_TV_APP_ID: {
            "label": "Live TV",
            "id": "some_id",
            "appId": "some_id",
        },
    }
    await client.mock_state_update()
    sources = hass.states.get(ENTITY_ID).attributes[
        MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST
    ]

    assert "Live TV" in sources
    assert len(sources) == 1

    # Live TV not found
    client.tv_state.current_app_id = "other_id"
    await client.mock_state_update()
    sources = hass.states.get(ENTITY_ID).attributes[
        MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST
    ]

    assert "Live TV" in sources
    assert len(sources) == 1

    # Live TV not found in sources/apps but is current app
    client.tv_state.apps = {}
    client.tv_state.current_app_id = LIVE_TV_APP_ID
    await client.mock_state_update()
    sources = hass.states.get(ENTITY_ID).attributes[
        MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST
    ]

    assert "Live TV" in sources
    assert len(sources) == 1

    # Bad update, keep old update
    client.tv_state.inputs = {}
    await client.mock_state_update()
    sources = hass.states.get(ENTITY_ID).attributes[
        MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST
    ]

    assert "Live TV" in sources
    assert len(sources) == 1


async def test_source_unlisted_current_app(hass: HomeAssistant, client) -> None:
    """Test source is cleared when the current app is not in the lists."""
    await setup_webostv(hass)
    await client.mock_state_update()

    assert (
        hass.states.get(ENTITY_ID).attributes[
            MediaPlayerEntityStateAttribute.INPUT_SOURCE
        ]
        == "Live TV"
    )

    # home screen and screen saver are not in the apps or inputs lists
    client.tv_state.current_app_id = "com.webos.app.home"
    await client.mock_state_update()

    attributes = hass.states.get(ENTITY_ID).attributes
    assert MediaPlayerEntityStateAttribute.INPUT_SOURCE not in attributes
    assert attributes[MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST] == [
        "Input01",
        "Input02",
        "Live TV",
    ]


async def test_source_cleared_with_filtered_out_sources(
    hass: HomeAssistant, client
) -> None:
    """Test source is cleared when configured sources match nothing."""
    client.tv_state.inputs = {}
    await setup_webostv(hass, options={CONF_SOURCES: ["Netflix"]})
    await client.mock_state_update()

    assert (
        hass.states.get(ENTITY_ID).attributes[
            MediaPlayerEntityStateAttribute.INPUT_SOURCE
        ]
        == "Live TV"
    )

    client.tv_state.current_app_id = "com.webos.app.home"
    await client.mock_state_update()

    assert (
        MediaPlayerEntityStateAttribute.INPUT_SOURCE
        not in hass.states.get(ENTITY_ID).attributes
    )


async def test_app_id(hass: HomeAssistant, client) -> None:
    """Test app_id follows the foreground app id reported by the TV."""
    await setup_webostv(hass)
    await client.mock_state_update()

    assert (
        hass.states.get(ENTITY_ID).attributes[MediaPlayerEntityStateAttribute.APP_ID]
        == LIVE_TV_APP_ID
    )

    # apps outside the source list still get a usable app id
    client.tv_state.current_app_id = "com.webos.app.home"
    await client.mock_state_update()

    assert (
        hass.states.get(ENTITY_ID).attributes[MediaPlayerEntityStateAttribute.APP_ID]
        == "com.webos.app.home"
    )


@pytest.mark.parametrize(
    "side_effect",
    [
        pytest.param(
            WebOsTvConnectionError("Timed out connecting to ws://1.2.3.4:3000"),
            id="connection_error",
        ),
        pytest.param(
            WebOsTvRegistrationError("400 prevent registering your device with TV"),
            id="registration_error",
        ),
    ],
)
async def test_client_disconnected(
    hass: HomeAssistant,
    client,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    side_effect: Exception,
) -> None:
    """Test error not raised when client is disconnected."""
    await setup_webostv(hass)

    # Support turn on
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "webostv.turn_on",
                        "entity_id": ENTITY_ID,
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": ENTITY_ID,
                            "id": "{{ trigger.id }}",
                        },
                    },
                },
            ],
        },
    )

    client.is_connected.return_value = False
    client.tv_state.is_on = False
    client.connect.side_effect = side_effect

    await mock_scan_interval(hass, freezer)

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.OFF
    assert type(side_effect).__name__ not in caplog.text


async def test_client_key_update_on_connect(
    hass: HomeAssistant, client, freezer: FrozenDateTimeFactory
) -> None:
    """Test client key update upon connect."""
    config_entry = await setup_webostv(hass)

    assert config_entry.data[CONF_CLIENT_SECRET] == client.client_key

    client.is_connected.return_value = False
    client.client_key = "new_key"

    await mock_scan_interval(hass, freezer)

    assert config_entry.data[CONF_CLIENT_SECRET] == client.client_key

    # validate that the key is not updated if the client is already connected
    client.is_connected.return_value = True
    client.client_key = "old_key"

    await mock_scan_interval(hass, freezer)

    assert config_entry.data[CONF_CLIENT_SECRET] == "new_key"


@pytest.mark.parametrize(
    ("is_on", "exception", "error_message"),
    [
        (
            True,
            WebOsTvCommandError("Some error"),
            "Communication error while calling async_media_play"
            f" for device {TV_NAME}: Some error",
        ),
        (
            True,
            WebOsTvCommandError("Some other error"),
            "Communication error while calling async_media_play"
            f" for device {TV_NAME}: Some other error",
        ),
        (
            False,
            None,
            f"Error calling async_media_play for device {TV_NAME}:"
            " Device is off and cannot be controlled",
        ),
    ],
)
async def test_control_error_handling(
    hass: HomeAssistant,
    client,
    is_on: bool,
    exception: Exception,
    error_message: str,
) -> None:
    """Test control errors handling."""
    await setup_webostv(hass)
    client.play.side_effect = exception
    client.tv_state.is_on = is_on
    await client.mock_state_update()

    data = {TargetKey.ENTITY_ID: ENTITY_ID}
    with pytest.raises(HomeAssistantError, match=error_message):
        await hass.services.async_call(
            MP_DOMAIN, MediaPlayerService.MEDIA_PLAY, data, True
        )

    assert client.play.call_count == int(is_on)


async def test_turn_off_when_device_is_off(hass: HomeAssistant, client) -> None:
    """Test no error when turning off device that is already off."""
    await setup_webostv(hass)
    client.is_on = False
    await client.mock_state_update()

    data = {TargetKey.ENTITY_ID: ENTITY_ID}
    await hass.services.async_call(MP_DOMAIN, MediaPlayerService.TURN_OFF, data, True)
    assert client.power_off.call_count == 1


async def test_supported_features(hass: HomeAssistant, client: MagicMock) -> None:
    """Test test supported features."""
    client.mac_addresses = {}
    client.tv_state.sound_output = "lineout"
    await setup_webostv(hass)
    await client.mock_state_update()

    # No sound control support
    supported = SUPPORT_WEBOSTV
    attrs = hass.states.get(ENTITY_ID).attributes

    assert attrs[EntityStateAttribute.SUPPORTED_FEATURES] == supported

    # Support volume mute, step
    client.tv_state.sound_output = "external_speaker"
    await client.mock_state_update()
    supported = supported | SUPPORT_WEBOSTV_VOLUME
    attrs = hass.states.get(ENTITY_ID).attributes

    assert attrs[EntityStateAttribute.SUPPORTED_FEATURES] == supported

    # Support volume mute, step, set
    client.tv_state.sound_output = "speaker"
    await client.mock_state_update()
    supported = supported | SUPPORT_WEBOSTV_VOLUME | MediaPlayerEntityFeature.VOLUME_SET
    attrs = hass.states.get(ENTITY_ID).attributes

    assert attrs[EntityStateAttribute.SUPPORTED_FEATURES] == supported

    # Support turn on
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "webostv.turn_on",
                        "entity_id": ENTITY_ID,
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": ENTITY_ID,
                            "id": "{{ trigger.id }}",
                        },
                    },
                },
            ],
        },
    )
    supported |= MediaPlayerEntityFeature.TURN_ON
    await client.mock_state_update()
    attrs = hass.states.get(ENTITY_ID).attributes

    assert attrs[EntityStateAttribute.SUPPORTED_FEATURES] == supported


WEBOS_24_ARC_NOT_SYNCABLE = {
    "volumeLimitable": False,
    "activeStatus": True,
    "maxVolume": 100,
    "ossActivate": False,
    "volumeLimiter": "none",
    "soundOutput": "external_arc",
    "volume": 31,
    "dedicatedSpeakerConnected": False,
    "mode": "normal",
    "externalDeviceControl": True,
    "muteStatus": False,
    "volumeSyncable": False,
    "adjustVolume": True,
}
WEBOS_22_ARC_SYNCABLE = {
    "volumeLimitable": False,
    "activeStatus": True,
    "maxVolume": 100,
    "ossActivate": False,
    "volumeLimiter": "none",
    "soundOutput": "external_arc_sound_mode_sync",
    "volume": 10,
    "mode": "normal",
    "externalDeviceControl": True,
    "muteStatus": False,
    "volumeSyncable": True,
    "adjustVolume": True,
}
WEBOS_23_TV_SPEAKER_SYNCABLE = {
    "volumeLimitable": True,
    "activeStatus": True,
    "maxVolume": 100,
    "ossActivate": False,
    "volumeLimiter": "none",
    "soundOutput": "tv_speaker",
    "volume": 18,
    "mode": "normal",
    "externalDeviceControl": False,
    "muteStatus": False,
    "volumeSyncable": True,
    "adjustVolume": True,
}
WEBOS_24_TV_AND_OPTICAL_NOT_SYNCABLE = {
    "volumeLimitable": True,
    "activeStatus": True,
    "maxVolume": 100,
    "ossActivate": False,
    "volumeLimiter": "none",
    "soundOutput": "tv_external_speaker",
    "volume": 1,
    "dedicatedSpeakerConnected": False,
    "mode": "normal",
    "externalDeviceControl": False,
    "muteStatus": False,
    "volumeSyncable": False,
    "adjustVolume": True,
}
WEBOS_4_ARC_NO_SUPPORT_VOLUME = {
    "returnValue": True,
    "volumeMax": 100,
    "scenario": "mastervolume_ext_speaker_arc",
    "subscribed": True,
    "volume": 15,
    "action": "requested",
    "supportvolume": False,
    "slider": False,
    "active": False,
    "mute": False,
}
WEBOS_4_TV_SPEAKER_SUPPORT_VOLUME = {
    "returnValue": True,
    "volumeMax": 100,
    "scenario": "mastervolume_tv_speaker_ext",
    "subscribed": True,
    "volume": 12,
    "action": "requested",
    "supportvolume": True,
    "slider": False,
    "active": False,
    "mute": False,
}
WEBOS_4_OPTICAL_NO_VOLUME_CONTROL = {
    "returnValue": True,
    "volumeMax": 100,
    "scenario": "mastervolume_ext_speaker_optical",
    "muted": False,
    "subscribed": True,
    "volume": -1,
    "action": "requested",
    "supportvolume": False,
    "slider": False,
    "active": False,
}
WEBOS_6_ARC_UNKNOWN = {
    "activeStatus": True,
    "adjustVolume": True,
    "maxVolume": 100,
    "muteStatus": False,
    "volume": 10,
    "mode": "normal",
    "soundOutput": "external_arc",
}
SUPPORT_WEBOSTV_VOLUME_SET = (
    SUPPORT_WEBOSTV | SUPPORT_WEBOSTV_VOLUME | MediaPlayerEntityFeature.VOLUME_SET
)


@pytest.mark.parametrize(
    ("sound_output", "volume_status", "expected"),
    [
        pytest.param(
            "external_arc",
            WEBOS_24_ARC_NOT_SYNCABLE,
            SUPPORT_WEBOSTV | SUPPORT_WEBOSTV_VOLUME,
            id="webos_22_not_syncable",
        ),
        pytest.param(
            "external_arc_sound_mode_sync",
            WEBOS_22_ARC_SYNCABLE,
            SUPPORT_WEBOSTV_VOLUME_SET,
            id="webos_22_syncable",
        ),
        pytest.param(
            "tv_speaker",
            WEBOS_23_TV_SPEAKER_SYNCABLE,
            SUPPORT_WEBOSTV_VOLUME_SET,
            id="webos_23_tv_speaker",
        ),
        pytest.param(
            "tv_external_speaker",
            WEBOS_24_TV_AND_OPTICAL_NOT_SYNCABLE,
            SUPPORT_WEBOSTV_VOLUME_SET,
            id="webos_24_tv_and_optical_not_syncable",
        ),
        pytest.param(
            "tv_speaker",
            WEBOS_24_ARC_NOT_SYNCABLE,
            SUPPORT_WEBOSTV | SUPPORT_WEBOSTV_VOLUME,
            id="webos_22_not_syncable_stale_sound_output",
        ),
        pytest.param(
            "external_arc",
            WEBOS_4_ARC_NO_SUPPORT_VOLUME,
            SUPPORT_WEBOSTV | SUPPORT_WEBOSTV_VOLUME,
            id="webos_4_no_support_volume",
        ),
        pytest.param(
            "tv_speaker",
            WEBOS_4_TV_SPEAKER_SUPPORT_VOLUME,
            SUPPORT_WEBOSTV_VOLUME_SET,
            id="webos_4_support_volume",
        ),
        pytest.param(
            "external_optical",
            WEBOS_4_OPTICAL_NO_VOLUME_CONTROL,
            SUPPORT_WEBOSTV,
            id="webos_4_no_volume_control",
        ),
        pytest.param(
            "external_arc",
            WEBOS_6_ARC_UNKNOWN,
            SUPPORT_WEBOSTV_VOLUME_SET,
            id="webos_6_unknown",
        ),
        pytest.param(
            "external_speaker",
            WEBOS_22_ARC_SYNCABLE,
            SUPPORT_WEBOSTV | SUPPORT_WEBOSTV_VOLUME,
            id="external_speaker",
        ),
        pytest.param(
            "lineout",
            WEBOS_22_ARC_SYNCABLE,
            SUPPORT_WEBOSTV,
            id="lineout",
        ),
    ],
)
async def test_supported_features_volume_status(
    hass: HomeAssistant,
    client: MagicMock,
    sound_output: str,
    volume_status: dict[str, Any],
    expected: MediaPlayerEntityFeature,
) -> None:
    """Test volume set support follows the volume status reported by the TV."""
    client.mac_addresses = {}
    client.tv_state.sound_output = sound_output
    client.tv_state.volume_status = volume_status
    await setup_webostv(hass)
    await client.mock_state_update()

    attrs = hass.states.get(ENTITY_ID).attributes
    assert attrs[EntityStateAttribute.SUPPORTED_FEATURES] == expected


async def test_supported_features_volume_status_update(
    hass: HomeAssistant, client: MagicMock
) -> None:
    """Test volume set support is updated when the volume status changes."""
    client.mac_addresses = {}
    client.tv_state.sound_output = "external_arc"
    await setup_webostv(hass)
    await client.mock_state_update()

    attrs = hass.states.get(ENTITY_ID).attributes
    assert attrs[EntityStateAttribute.SUPPORTED_FEATURES] == SUPPORT_WEBOSTV_VOLUME_SET

    client.tv_state.volume_status = WEBOS_24_ARC_NOT_SYNCABLE
    await client.mock_state_update()

    attrs = hass.states.get(ENTITY_ID).attributes
    assert (
        attrs[EntityStateAttribute.SUPPORTED_FEATURES]
        == SUPPORT_WEBOSTV | SUPPORT_WEBOSTV_VOLUME
    )

    client.tv_state.sound_output = "tv_speaker"
    client.tv_state.volume_status = {}
    await client.mock_state_update()

    attrs = hass.states.get(ENTITY_ID).attributes
    assert attrs[EntityStateAttribute.SUPPORTED_FEATURES] == SUPPORT_WEBOSTV_VOLUME_SET


async def test_cached_supported_features(
    hass: HomeAssistant, client: MagicMock
) -> None:
    """Test test supported features."""
    client.mac_addresses = {}
    client.tv_state.is_on = False
    client.tv_state.sound_output = None
    supported = (
        SUPPORT_WEBOSTV | SUPPORT_WEBOSTV_VOLUME | MediaPlayerEntityFeature.TURN_ON
    )
    mock_restore_cache(
        hass,
        [
            State(
                ENTITY_ID,
                STATE_OFF,
                attributes={
                    EntityStateAttribute.SUPPORTED_FEATURES: supported,
                },
            )
        ],
    )
    await setup_webostv(hass)
    await client.mock_state_update()

    # TV off, restored state supports mute, step
    # validate MediaPlayerEntityFeature.TURN_ON is not cached
    attrs = hass.states.get(ENTITY_ID).attributes

    assert (
        attrs[EntityStateAttribute.SUPPORTED_FEATURES]
        == supported & ~MediaPlayerEntityFeature.TURN_ON
    )

    # TV on, support volume mute, step
    client.tv_state.is_on = True
    client.tv_state.sound_output = "external_speaker"
    await client.mock_state_update()

    supported = SUPPORT_WEBOSTV | SUPPORT_WEBOSTV_VOLUME
    attrs = hass.states.get(ENTITY_ID).attributes

    assert attrs[EntityStateAttribute.SUPPORTED_FEATURES] == supported

    # TV off, support volume mute, step
    client.tv_state.is_on = False
    client.tv_state.sound_output = None
    await client.mock_state_update()

    supported = SUPPORT_WEBOSTV | SUPPORT_WEBOSTV_VOLUME
    attrs = hass.states.get(ENTITY_ID).attributes

    assert attrs[EntityStateAttribute.SUPPORTED_FEATURES] == supported

    # TV on, support volume mute, step, set
    client.tv_state.is_on = True
    client.tv_state.sound_output = "speaker"
    await client.mock_state_update()

    supported = (
        SUPPORT_WEBOSTV | SUPPORT_WEBOSTV_VOLUME | MediaPlayerEntityFeature.VOLUME_SET
    )
    attrs = hass.states.get(ENTITY_ID).attributes

    assert attrs[EntityStateAttribute.SUPPORTED_FEATURES] == supported

    # TV off, support volume mute, step, set
    client.tv_state.is_on = False
    client.tv_state.sound_output = None
    await client.mock_state_update()

    supported = (
        SUPPORT_WEBOSTV | SUPPORT_WEBOSTV_VOLUME | MediaPlayerEntityFeature.VOLUME_SET
    )
    attrs = hass.states.get(ENTITY_ID).attributes

    assert attrs[EntityStateAttribute.SUPPORTED_FEATURES] == supported

    # Test support turn on is updated on cached state
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "webostv.turn_on",
                        "entity_id": ENTITY_ID,
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": ENTITY_ID,
                            "id": "{{ trigger.id }}",
                        },
                    },
                },
            ],
        },
    )
    await client.mock_state_update()

    attrs = hass.states.get(ENTITY_ID).attributes

    assert (
        attrs[EntityStateAttribute.SUPPORTED_FEATURES]
        == supported | MediaPlayerEntityFeature.TURN_ON
    )


async def test_supported_features_no_cache(
    hass: HomeAssistant, client: MagicMock
) -> None:
    """Test supported features if device is off and no cache."""
    client.mac_addresses = {}
    client.tv_state.is_on = False
    client.tv_state.sound_output = None
    await setup_webostv(hass)

    supported = (
        SUPPORT_WEBOSTV | SUPPORT_WEBOSTV_VOLUME | MediaPlayerEntityFeature.VOLUME_SET
    )
    attrs = hass.states.get(ENTITY_ID).attributes

    assert attrs[EntityStateAttribute.SUPPORTED_FEATURES] == supported


async def test_supported_features_ignore_cache(
    hass: HomeAssistant, client: MagicMock
) -> None:
    """Test ignore cached supported features if device is on at startup."""
    client.mac_addresses = {}
    mock_restore_cache(
        hass,
        [
            State(
                ENTITY_ID,
                STATE_OFF,
                attributes={
                    EntityStateAttribute.SUPPORTED_FEATURES: SUPPORT_WEBOSTV
                    | SUPPORT_WEBOSTV_VOLUME,
                },
            )
        ],
    )
    await setup_webostv(hass)

    supported = (
        SUPPORT_WEBOSTV | SUPPORT_WEBOSTV_VOLUME | MediaPlayerEntityFeature.VOLUME_SET
    )
    attrs = hass.states.get(ENTITY_ID).attributes

    assert attrs[EntityStateAttribute.SUPPORTED_FEATURES] == supported


async def test_get_image_http(
    hass: HomeAssistant,
    client,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test get image via http."""
    url = "http://something/valid_icon"
    client.tv_state.apps[LIVE_TV_APP_ID]["icon"] = url
    await setup_webostv(hass)
    await client.mock_state_update()

    attrs = hass.states.get(ENTITY_ID).attributes
    assert "entity_picture_local" not in attrs

    aioclient_mock.get(url, text="image")
    client = await hass_client_no_auth()

    resp = await client.get(attrs["entity_picture"])
    content = await resp.read()

    assert content == b"image"


async def test_get_image_http_error(
    hass: HomeAssistant,
    client,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test get image via http error."""
    url = "http://something/icon_error"
    client.tv_state.apps[LIVE_TV_APP_ID]["icon"] = url
    await setup_webostv(hass)
    await client.mock_state_update()

    attrs = hass.states.get(ENTITY_ID).attributes
    assert "entity_picture_local" not in attrs

    aioclient_mock.get(url, exc=TimeoutError())
    client = await hass_client_no_auth()

    resp = await client.get(attrs["entity_picture"])
    content = await resp.read()

    assert resp.status == HTTPStatus.NOT_FOUND
    assert f"Error retrieving proxied image from {url}" in caplog.text
    assert content == b""


async def test_get_image_https(
    hass: HomeAssistant,
    client,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test get image via http."""
    url = "https://something/valid_icon_https"
    client.tv_state.apps[LIVE_TV_APP_ID]["icon"] = url
    await setup_webostv(hass)
    await client.mock_state_update()

    attrs = hass.states.get(ENTITY_ID).attributes
    assert "entity_picture_local" not in attrs

    aioclient_mock.get(url, text="https_image")
    client = await hass_client_no_auth()

    resp = await client.get(attrs["entity_picture"])
    content = await resp.read()

    assert content == b"https_image"


async def test_reauth_reconnect(
    hass: HomeAssistant, client, freezer: FrozenDateTimeFactory
) -> None:
    """Test reauth flow triggered by reconnect."""
    entry = await setup_webostv(hass)
    client.is_connected.return_value = False
    client.connect.side_effect = WebOsTvPairError

    assert entry.state is ConfigEntryState.LOADED

    await mock_scan_interval(hass, freezer)

    assert entry.state is ConfigEntryState.LOADED

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1

    flow = flows[0]
    assert flow.get("step_id") == "reauth_confirm"
    assert flow.get("handler") == DOMAIN

    assert "context" in flow
    assert flow["context"].get("source") == SOURCE_REAUTH
    assert flow["context"].get("entry_id") == entry.entry_id


async def test_update_media_state(hass: HomeAssistant, client) -> None:
    """Test updating media state."""
    client.tv_state.media_state = []
    await setup_webostv(hass)

    # on but no media state, assumed state is set
    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == MediaPlayerState.ON
    assert state.attributes.get(EntityStateAttribute.ASSUMED_STATE)

    # playing state, assumed state is not set
    client.tv_state.media_state = [{"playState": "playing"}]
    await client.mock_state_update()
    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == MediaPlayerState.PLAYING
    assert not state.attributes.get(EntityStateAttribute.ASSUMED_STATE)

    # paused state, assumed state is not set
    client.tv_state.media_state = [{"playState": "paused"}]
    await client.mock_state_update()
    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == MediaPlayerState.PAUSED
    assert not state.attributes.get(EntityStateAttribute.ASSUMED_STATE)

    # unloaded state, assumed state is not set
    client.tv_state.media_state = [{"playState": "unloaded"}]
    await client.mock_state_update()
    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == MediaPlayerState.IDLE
    assert not state.attributes.get(EntityStateAttribute.ASSUMED_STATE)

    # off state, assumed state is not set
    client.tv_state.is_on = False
    await client.mock_state_update()
    assert (state := hass.states.get(ENTITY_ID))
    assert state.state == MediaPlayerState.OFF
    assert not state.attributes.get(EntityStateAttribute.ASSUMED_STATE)


async def test_availability(
    hass: HomeAssistant,
    client: MagicMock,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that availability status changes are set and logged correctly."""
    client.mac_addresses = {}
    await setup_webostv(hass)

    # Initially available
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.ON

    # Make the entity go offline - should log unavailable message
    client.connect.side_effect = WebOsTvConnectionError
    client.is_connected.return_value = False
    await mock_scan_interval(hass, freezer)

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    unavailable_log = f"{TV_NAME} is unavailable"
    assert unavailable_log in caplog.text
    assert "Error fetching" not in caplog.text

    # Clear logs and update the offline entity again - should NOT log again
    caplog.clear()
    await mock_scan_interval(hass, freezer)

    assert unavailable_log not in caplog.text

    # Bring the entity back online - should log back online message
    client.connect.side_effect = None
    await mock_scan_interval(hass, freezer)

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.ON
    available_log = f"Fetching {TV_NAME} data recovered"
    assert available_log in caplog.text

    # Clear logs and make update again - should NOT log again
    caplog.clear()
    await mock_scan_interval(hass, freezer)

    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.ON
    assert available_log not in caplog.text

    # Test offline again to ensure the flag resets properly
    client.connect.side_effect = WebOsTvConnectionError
    await mock_scan_interval(hass, freezer)

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    assert unavailable_log in caplog.text

    # Test entity that supports turn on are considered available
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "trigger": {
                        "platform": "webostv.turn_on",
                        "entity_id": ENTITY_ID,
                    },
                    "action": {
                        "service": "test.automation",
                        "data_template": {
                            "some": ENTITY_ID,
                            "id": "{{ trigger.id }}",
                        },
                    },
                },
            ],
        },
    )
    await hass.async_block_till_done()

    # Available without waiting for the next poll
    assert hass.states.get(ENTITY_ID).state == MediaPlayerState.ON
    available_log = f"Fetching {TV_NAME} data recovered"
    assert available_log in caplog.text


async def test_availability_during_startup(
    hass: HomeAssistant,
    client: MagicMock,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test entity is not marked unavailable before Home Assistant is running."""
    client.mac_addresses = {}
    hass.set_state(CoreState.starting)
    await setup_webostv(hass)

    client.connect.side_effect = WebOsTvConnectionError
    client.is_connected.return_value = False
    client.tv_state.is_on = False
    await mock_scan_interval(hass, freezer)

    # turn_on trigger may not be attached yet
    assert hass.states.get(ENTITY_ID).state == STATE_OFF
    assert f"{TV_NAME} is unavailable" not in caplog.text

    hass.set_state(CoreState.running)
    await mock_scan_interval(hass, freezer)

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    assert f"{TV_NAME} is unavailable" in caplog.text


async def test_wake_after_restart(
    hass: HomeAssistant,
    client: MagicMock,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Use persisted registry addresses while the TV is unreachable at startup."""
    entry = await setup_webostv(hass)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, FAKE_UUID), entry.entry_id
    )
    assert device is not None
    device_registry.async_update_device(
        device.id, new_connections={(dr.CONNECTION_NETWORK_MAC, MAC_ADDRESS)}
    )
    client.mac_addresses = {}
    client.tv_state.is_on = False
    client.is_connected.return_value = False
    client.connect.side_effect = WebOsTvConnectionError
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await mock_scan_interval(hass, freezer)

    assert hass.states.get(ENTITY_ID).state == STATE_OFF
    assert (
        hass.states.get(ENTITY_ID).attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        & MediaPlayerEntityFeature.TURN_ON
    )
    await hass.services.async_call(
        "media_player",
        MediaPlayerService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    client.turn_on.assert_awaited_once_with([MAC_ADDRESS])


async def test_discover_mac(
    hass: HomeAssistant, client: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Enable wake-up after a TV without saved MACs connects."""
    client.mac_addresses = {}
    client.is_connected.return_value = False
    await setup_webostv(hass)
    assert (
        not hass.states.get(ENTITY_ID).attributes[
            EntityStateAttribute.SUPPORTED_FEATURES
        ]
        & MediaPlayerEntityFeature.TURN_ON
    )
    client.mac_addresses = {"wired": MAC_ADDRESS}
    await mock_scan_interval(hass, freezer)
    assert (
        hass.states.get(ENTITY_ID).attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        & MediaPlayerEntityFeature.TURN_ON
    )
    await hass.services.async_call(
        "media_player",
        MediaPlayerService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    client.turn_on.assert_awaited_once_with([MAC_ADDRESS])


@pytest.mark.parametrize(
    "macs",
    [
        pytest.param({}, id="no-mac"),
        pytest.param({"wired": MAC_ADDRESS}, id="known-mac"),
    ],
)
async def test_automation_priority(
    hass: HomeAssistant,
    client: MagicMock,
    service_calls: list[ServiceCall],
    macs: dict[str, str],
) -> None:
    """Always prefer the user's turn-on automation."""
    client.mac_addresses = macs
    await setup_webostv(
        hass,
        options={
            "wake_on_lan": {
                "mac": "11:22:33:44:55:66",
                "broadcast_address": "192.168.10.255",
            }
        },
    )
    client.tv_state.is_on = False
    await client.mock_state_update()
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "triggers": [
                        {"trigger": "webostv.turn_on", "entity_id": ENTITY_ID}
                    ],
                    "actions": [{"action": "test.automation"}],
                }
            ]
        },
    )
    await hass.services.async_call(
        "media_player",
        MediaPlayerService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    assert service_calls[-1].service == "automation"
    client.turn_on.assert_not_awaited()


async def test_wake_error(hass: HomeAssistant, client: MagicMock) -> None:
    """Translate a library wake-up error for the action caller."""
    client.mac_addresses = {"wired": MAC_ADDRESS}
    await setup_webostv(hass)
    client.tv_state.is_on = False
    client.turn_on.side_effect = WebOsTvWakeError
    await client.mock_state_update()
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            "media_player",
            MediaPlayerService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    assert err.value.translation_key == "wake_failed"


@pytest.mark.parametrize(
    ("reported_macs", "wake_options", "expected_macs", "kwargs"),
    [
        pytest.param(
            {},
            {"mac": "11:22:33:44:55:66"},
            ["11:22:33:44:55:66"],
            {},
            id="manual-mac",
        ),
        pytest.param(
            {"wired": MAC_ADDRESS},
            {"mac": "11:22:33:44:55:66", "broadcast_address": "192.168.10.255"},
            ["11:22:33:44:55:66"],
            {"broadcast_address": "192.168.10.255"},
            id="override-both",
        ),
        pytest.param(
            {"wired": MAC_ADDRESS},
            {"broadcast_address": "192.168.10.255"},
            [MAC_ADDRESS],
            {"broadcast_address": "192.168.10.255"},
            id="broadcast-only",
        ),
    ],
)
async def test_wake_options(
    hass: HomeAssistant,
    client: MagicMock,
    issue_registry: ir.IssueRegistry,
    reported_macs: dict[str, str],
    wake_options: dict[str, str],
    expected_macs: list[str],
    kwargs: dict[str, str],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Use wake overrides even when the TV is unreachable."""
    client.mac_addresses = reported_macs
    entry = await setup_webostv(hass, options={"wake_on_lan": wake_options})
    assert (
        issue_registry.async_get_issue(DOMAIN, f"missing_mac_{entry.entry_id}") is None
    )
    client.tv_state.is_on = False
    client.is_connected.return_value = False
    client.connect.side_effect = WebOsTvConnectionError
    await mock_scan_interval(hass, freezer)
    assert hass.states.get(ENTITY_ID).state == STATE_OFF
    await hass.services.async_call(
        "media_player",
        MediaPlayerService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    client.turn_on.assert_awaited_once_with(expected_macs, **kwargs)


async def test_missing_mac_repair(
    hass: HomeAssistant, client: MagicMock, issue_registry: ir.IssueRegistry
) -> None:
    """Only suggest an automation once the TV has connected without a MAC."""
    client.mac_addresses = {}
    client.is_connected.return_value = False
    client.connect.side_effect = WebOsTvConnectionError
    entry = await setup_webostv(hass)
    issue_id = f"missing_mac_{entry.entry_id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    client.is_connected.return_value = True
    await client.mock_state_update()
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_placeholders == {"device": TV_NAME}

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: [
                {
                    "triggers": [
                        {"trigger": "webostv.turn_on", "entity_id": ENTITY_ID}
                    ],
                    "actions": [{"action": "test.automation"}],
                }
            ]
        },
    )
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    await hass.async_block_till_done()
    events = async_capture_events(hass, ir.EVENT_REPAIRS_ISSUE_REGISTRY_UPDATED)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert not [event for event in events if event.data["domain"] == DOMAIN]


async def test_wake_timeout_repair(
    hass: HomeAssistant,
    client: MagicMock,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A TV in standby must turn on within 30 seconds."""
    client.tv_state.is_on = False
    entry = await setup_webostv(hass)
    issue_id = f"wake_timeout_{entry.entry_id}"
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    freezer.tick(29)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    assert client.turn_on.await_count == 2
    freezer.tick(1)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None

    client.is_connected.return_value = False
    client.connect.side_effect = WebOsTvConnectionError
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is issue

    client.is_connected.return_value = True
    client.tv_state.is_on = True
    await client.mock_state_update()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_successful_wake(
    hass: HomeAssistant,
    client: MagicMock,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Turning off again after a successful wake does not cause a repair."""
    client.tv_state.is_on = False
    entry = await setup_webostv(hass)
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    client.tv_state.is_on = True
    await client.mock_state_update()
    client.tv_state.is_on = False
    await client.mock_state_update()
    freezer.tick(31)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (
        issue_registry.async_get_issue(DOMAIN, f"wake_timeout_{entry.entry_id}") is None
    )


async def test_unload_during_wake(
    hass: HomeAssistant,
    client: MagicMock,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Unloading while sending wake packets must not leave a timeout repair."""
    client.tv_state.is_on = False
    entry = await setup_webostv(hass)

    async def unload_during_send(_macs: list[str]) -> None:
        assert await hass.config_entries.async_unload(entry.entry_id)

    client.turn_on.side_effect = unload_during_send
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    client.turn_on.assert_awaited_once()
    freezer.tick(31)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (
        issue_registry.async_get_issue(DOMAIN, f"wake_timeout_{entry.entry_id}") is None
    )


async def test_stop_during_wake(
    hass: HomeAssistant, client: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Stopping Home Assistant must not reconnect to the TV to check if it woke up."""
    client.tv_state.is_on = False
    client.is_connected.return_value = False
    client.connect.side_effect = WebOsTvConnectionError
    await setup_webostv(hass, pref_disable_polling=True)
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    client.connect.reset_mock()

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    client.disconnect.assert_awaited_once()

    freezer.tick(30)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    client.connect.assert_not_called()


async def test_missing_mac_reload(
    hass: HomeAssistant, client: MagicMock, issue_registry: ir.IssueRegistry
) -> None:
    """Keep the repair while offline until a MAC address is configured."""
    client.mac_addresses = {}
    entry = await setup_webostv(hass)
    issue_id = f"missing_mac_{entry.entry_id}"
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None

    client.is_connected.return_value = False
    client.connect.side_effect = WebOsTvConnectionError
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is issue

    hass.config_entries.async_update_entry(
        entry, options={"wake_on_lan": {"mac": MAC_ADDRESS}}
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_disabled_media_player_missing_mac(
    hass: HomeAssistant,
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Skip wake repairs when the media player is disabled."""
    entity_registry.async_get_or_create(
        MP_DOMAIN, DOMAIN, FAKE_UUID, disabled_by=er.RegistryEntryDisabler.USER
    )
    client.mac_addresses = {}
    entry = await setup_webostv(hass)
    await client.mock_state_update()
    assert hass.states.get(ENTITY_ID) is None
    assert (
        issue_registry.async_get_issue(DOMAIN, f"missing_mac_{entry.entry_id}") is None
    )


async def test_missing_mac_after_startup(
    hass: HomeAssistant, client: MagicMock, issue_registry: ir.IssueRegistry
) -> None:
    """Check wake support when startup completes even without polling."""
    hass.set_state(CoreState.starting)
    client.mac_addresses = {}
    entry = await setup_webostv(hass, pref_disable_polling=True)
    issue_id = f"missing_mac_{entry.entry_id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None


async def test_disable_media_player_clears_repair(
    hass: HomeAssistant,
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Disabling the media player clears its existing wake repair."""
    client.mac_addresses = {}
    entry = await setup_webostv(hass)
    issue_id = f"missing_mac_{entry.entry_id}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    entity_registry.async_update_entity(
        ENTITY_ID, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(ENTITY_ID) is None
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def _reconnect_tv(
    _hass: HomeAssistant, client: MagicMock, _entry_id: str
) -> None:
    client.is_connected.return_value = True
    client.tv_state.is_on = True


async def _wake_then_turn_off(
    hass: HomeAssistant, client: MagicMock, entry_id: str
) -> None:
    await _reconnect_tv(hass, client, entry_id)
    await client.mock_state_update()
    client.tv_state.is_on = False
    await client.mock_state_update()


async def _unload_during_connect(
    hass: HomeAssistant, _client: MagicMock, entry_id: str
) -> None:
    assert await hass.config_entries.async_unload(entry_id)
    raise WebOsTvConnectionError


@pytest.mark.parametrize(
    ("on_connect", "expected_state"),
    [
        pytest.param(_reconnect_tv, ConfigEntryState.LOADED, id="tv-woke-up"),
        pytest.param(_wake_then_turn_off, ConfigEntryState.LOADED, id="woke-then-off"),
        pytest.param(
            _unload_during_connect, ConfigEntryState.NOT_LOADED, id="unloaded"
        ),
    ],
)
async def test_wake_timeout_refresh(
    hass: HomeAssistant,
    client: MagicMock,
    issue_registry: ir.IssueRegistry,
    freezer: FrozenDateTimeFactory,
    on_connect: Callable[[HomeAssistant, MagicMock, str], Awaitable[None]],
    expected_state: ConfigEntryState,
) -> None:
    """Skip the repair if the TV wakes or the entry unloads during the final refresh."""
    client.tv_state.is_on = False
    entry = await setup_webostv(hass, pref_disable_polling=True)
    client.is_connected.return_value = False
    client.connect.side_effect = partial(on_connect, hass, client, entry.entry_id)
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    freezer.tick(30)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    client.connect.assert_awaited_once()
    assert entry.state is expected_state
    assert (
        issue_registry.async_get_issue(DOMAIN, f"wake_timeout_{entry.entry_id}") is None
    )
