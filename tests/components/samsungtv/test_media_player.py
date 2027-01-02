"""Tests for samsungtv component."""

from copy import deepcopy
from datetime import timedelta
import logging
from typing import Any
from unittest.mock import DEFAULT as DEFAULT_MOCK, AsyncMock, Mock, call, patch

from async_upnp_client.exceptions import (
    UpnpActionResponseError,
    UpnpCommunicationError,
    UpnpConnectionError,
    UpnpError,
    UpnpResponseError,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_object_fixture,
)
from samsungtvws.async_remote import SamsungTVWSAsyncRemote
from samsungtvws.command import SamsungTVSleepCommand
from samsungtvws.encrypted.remote import (
    SamsungTVEncryptedCommand,
    SamsungTVEncryptedWSAsyncRemote,
)
from samsungtvws.exceptions import (
    ConnectionFailure,
    HttpApiError,
    ResponseError,
    UnauthorizedError,
)
from samsungtvws.remote import ChannelEmitCommand, SendRemoteKey
from websockets.exceptions import ConnectionClosedError, WebSocketException

from homeassistant.components import automation
from homeassistant.components.media_player import (
    DOMAIN as MP_DOMAIN,
    MediaPlayerDeviceClass,
    MediaPlayerEntityFeature,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaType,
)
from homeassistant.components.remote import DOMAIN as REMOTE_DOMAIN
from homeassistant.components.samsungtv.const import (
    CONF_SSDP_RENDERING_CONTROL_LOCATION,
    DOMAIN,
    ENCRYPTED_WEBSOCKET_PORT,
    ENTRY_RELOAD_COOLDOWN,
    METHOD_ENCRYPTED_WEBSOCKET,
    METHOD_WEBSOCKET,
    TIMEOUT_WEBSOCKET,
)
from homeassistant.components.samsungtv.media_player import SUPPORT_SAMSUNGTV
from homeassistant.const import (
    CONF_HOST,
    CONF_MAC,
    CONF_METHOD,
    CONF_MODEL,
    CONF_NAME,
    CONF_PORT,
    CONF_TIMEOUT,
    CONF_TOKEN,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceNotSupported
from homeassistant.setup import async_setup_component

from . import setup_samsungtv_entry
from .const import (
    ENTRYDATA_ENCRYPTED_WEBSOCKET,
    ENTRYDATA_LEGACY,
    ENTRYDATA_WEBSOCKET,
    SAMPLE_DEVICE_INFO_WIFI,
)

ENTITY_ID = f"{MP_DOMAIN}.mock_title"
MOCK_CONFIGWS = {
    CONF_HOST: "fake_host",
    CONF_NAME: "fake",
    CONF_PORT: 8001,
    CONF_TOKEN: "123456789",
    CONF_METHOD: METHOD_WEBSOCKET,
}
MOCK_CALLS_WS = {
    CONF_HOST: "fake_host",
    CONF_PORT: 8001,
    CONF_TOKEN: "123456789",
    CONF_TIMEOUT: TIMEOUT_WEBSOCKET,
    CONF_NAME: "HomeAssistant",
}

MOCK_ENTRY_WS = {
    CONF_HOST: "fake_host",
    CONF_METHOD: "websocket",
    CONF_NAME: "fake",
    CONF_PORT: 8001,
    CONF_TOKEN: "123456789",
    CONF_SSDP_RENDERING_CONTROL_LOCATION: "https://any",
}


@pytest.mark.usefixtures("remote_legacy")
async def test_setup(hass: HomeAssistant) -> None:
    """Test setup of platform."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)
    assert hass.states.get(ENTITY_ID)


@pytest.mark.usefixtures("remote_websocket", "rest_api")
async def test_setup_websocket(hass: HomeAssistant) -> None:
    """Test setup of platform."""
    with patch(
        "homeassistant.components.samsungtv.bridge.SamsungTVWSAsyncRemote"
    ) as remote_class:
        remote = Mock(SamsungTVWSAsyncRemote)
        remote.__aenter__ = AsyncMock(return_value=remote)
        remote.__aexit__ = AsyncMock()
        remote.token = "123456789"
        remote_class.return_value = remote

        await setup_samsungtv_entry(hass, MOCK_CONFIGWS)

        assert remote_class.call_count == 1
        assert remote_class.call_args_list == [call(**MOCK_CALLS_WS)]
        assert hass.states.get(ENTITY_ID)

        await hass.async_block_till_done()

        config_entries = hass.config_entries.async_entries(DOMAIN)
        assert len(config_entries) == 1
        assert config_entries[0].data[CONF_MAC] == "aa:bb:aa:aa:aa:aa"


@pytest.mark.usefixtures("rest_api")
async def test_setup_websocket_2(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test setup of platform from config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_ENTRY_WS,
    )
    entry.add_to_hass(hass)

    config_entries = hass.config_entries.async_entries(DOMAIN)
    assert len(config_entries) == 1
    assert entry is config_entries[0]

    with patch(
        "homeassistant.components.samsungtv.bridge.SamsungTVWSAsyncRemote"
    ) as remote_class:
        remote = Mock(SamsungTVWSAsyncRemote)
        remote.__aenter__ = AsyncMock(return_value=remote)
        remote.__aexit__ = AsyncMock()
        remote.token = "987654321"
        remote_class.return_value = remote
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert config_entries[0].data[CONF_MAC] == "aa:bb:aa:aa:aa:aa"

        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(ENTITY_ID)
    assert state
    remote_class.assert_called_once_with(**MOCK_CALLS_WS)


@pytest.mark.usefixtures("rest_api")
async def test_setup_encrypted_websocket(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test setup of platform from config entry."""
    with patch(
        "homeassistant.components.samsungtv.bridge.SamsungTVEncryptedWSAsyncRemote"
    ) as remote_class:
        remote = Mock(SamsungTVEncryptedWSAsyncRemote)
        remote.__aenter__ = AsyncMock(return_value=remote)
        remote.__aexit__ = AsyncMock()
        remote_class.return_value = remote

        await setup_samsungtv_entry(hass, ENTRYDATA_ENCRYPTED_WEBSOCKET)

        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(ENTITY_ID)
    assert state
    remote_class.assert_called_once()


@pytest.mark.usefixtures("remote_legacy")
async def test_update_on(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Testing update tv on."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)

    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON


async def test_update_off(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, remote_legacy: Mock
) -> None:
    """Testing update tv off."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)

    with patch.object(
        remote_legacy, "open", side_effect=[ConnectionFailure("Boom"), DEFAULT_MOCK]
    ):
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

        state = hass.states.get(ENTITY_ID)
        assert state.state == STATE_UNAVAILABLE


async def test_update_off_ws_no_power_state(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    remote_websocket: Mock,
    rest_api: Mock,
) -> None:
    """Testing update tv off."""
    await setup_samsungtv_entry(hass, MOCK_CONFIGWS)
    # device_info should only get called once, as part of the setup
    rest_api.rest_device_info.assert_called_once()
    rest_api.rest_device_info.reset_mock()

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON

    remote_websocket.start_listening = Mock(side_effect=WebSocketException("Boom"))
    remote_websocket.is_alive.return_value = False

    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_OFF
    rest_api.rest_device_info.assert_not_called()


@pytest.mark.usefixtures("remote_websocket")
async def test_update_off_ws_with_power_state(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    remote_websocket: Mock,
    rest_api: Mock,
) -> None:
    """Testing update tv off."""
    with (
        patch.object(
            rest_api, "rest_device_info", side_effect=HttpApiError
        ) as mock_device_info,
        patch.object(
            remote_websocket, "start_listening", side_effect=WebSocketException("Boom")
        ) as mock_start_listening,
    ):
        await setup_samsungtv_entry(hass, MOCK_CONFIGWS)

        # Once for the MAC lookup, once by the power check before the websocket
        assert mock_device_info.call_count == 2
        mock_start_listening.assert_called_once()

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_UNAVAILABLE

    # First update initialises device_info, then refreshes PowerState
    device_info = deepcopy(SAMPLE_DEVICE_INFO_WIFI)
    device_info["device"]["PowerState"] = "on"
    rest_api.rest_device_info.return_value = device_info

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    remote_websocket.start_listening.assert_called_once()
    assert rest_api.rest_device_info.call_count == 2

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON

    # After initial update, start_listening shouldn't be called
    remote_websocket.start_listening.reset_mock()

    # Second update uses device_info(ON)
    rest_api.rest_device_info.reset_mock()

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    rest_api.rest_device_info.assert_called_once()

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON

    # Third update uses device_info (OFF)
    rest_api.rest_device_info.reset_mock()
    device_info["device"]["PowerState"] = "off"

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    rest_api.rest_device_info.assert_called_once()

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_UNAVAILABLE

    remote_websocket.start_listening.assert_not_called()


@pytest.mark.parametrize(
    ("power_state", "expected_state", "start_listening_calls"),
    [
        pytest.param("standby", STATE_OFF, 0, id="standby"),
        pytest.param("on", STATE_ON, 1, id="on"),
    ],
)
async def test_setup_ws_with_power_state(
    hass: HomeAssistant,
    remote_websocket: Mock,
    rest_api: Mock,
    power_state: str,
    expected_state: str,
    start_listening_calls: int,
) -> None:
    """Test the first power check on an existing entry uses PowerState."""
    device_info = deepcopy(SAMPLE_DEVICE_INFO_WIFI)
    device_info["device"]["PowerState"] = power_state
    rest_api.rest_device_info.return_value = device_info
    # Some TVs accept the websocket connection while in standby
    remote_websocket.is_alive.return_value = True

    await setup_samsungtv_entry(hass, ENTRYDATA_WEBSOCKET)

    state = hass.states.get(ENTITY_ID)
    assert state.state == expected_state
    assert remote_websocket.start_listening.call_count == start_listening_calls


async def test_update_off_encryptedws(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    remote_encrypted_websocket: Mock,
    rest_api: Mock,
) -> None:
    """Testing update tv off."""
    await setup_samsungtv_entry(hass, ENTRYDATA_ENCRYPTED_WEBSOCKET)

    rest_api.rest_device_info.assert_called_once()

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON

    remote_encrypted_websocket.start_listening = Mock(
        side_effect=WebSocketException("Boom")
    )
    remote_encrypted_websocket.is_alive.return_value = False

    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_OFF
    rest_api.rest_device_info.assert_called_once()


async def test_update_access_denied(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, remote_legacy: Mock
) -> None:
    """Testing update tv access denied exception."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)

    with patch.object(remote_legacy, "open", side_effect=UnauthorizedError("Boom")):
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == "reauth"
    ]
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("rest_api")
async def test_update_ws_connection_failure_channel_timeout(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    remote_websocket: Mock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Testing update tv connection failure exception."""
    await setup_samsungtv_entry(hass, MOCK_CONFIGWS)

    with (
        patch.object(
            remote_websocket,
            "start_listening",
            side_effect=ConnectionFailure({"event": "ms.channel.timeOut"}),
        ),
        patch.object(remote_websocket, "is_alive", return_value=False),
    ):
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        "Channel timeout occurred trying to get remote for fake_host: "
        "ConnectionFailure({'event': 'ms.channel.timeOut'})" in caplog.text
    )

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_OFF


@pytest.mark.parametrize(
    ("error", "message"),
    [
        pytest.param(
            ConnectionFailure({"event": "ms.voiceApp.hide"}),
            "Unexpected ConnectionFailure trying to get remote for fake_host, please "
            "report this issue: ConnectionFailure({'event': 'ms.voiceApp.hide'})",
            id="connection_failure",
        ),
        pytest.param(
            ConnectionClosedError(None, None),
            "Failed to get remote for fake_host: ConnectionClosedError(None, None)",
            id="connection_closed",
        ),
    ],
)
@pytest.mark.usefixtures("rest_api")
async def test_update_ws_connection_failure(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    remote_websocket: Mock,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    message: str,
) -> None:
    """Test connection failures are logged once until the connection is restored."""
    await setup_samsungtv_entry(hass, MOCK_CONFIGWS)

    with (
        patch.object(remote_websocket, "start_listening", side_effect=error),
        patch.object(remote_websocket, "is_alive", return_value=False),
    ):
        for _ in range(2):
            freezer.tick(timedelta(minutes=5))
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)

    assert [
        record.levelname for record in caplog.records if record.message == message
    ] == ["WARNING", "DEBUG"]
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_OFF

    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert "Connection to fake_host restored" in caplog.text
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON


@pytest.mark.usefixtures("rest_api")
async def test_update_ws_unauthorized_error(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, remote_websocket: Mock
) -> None:
    """Testing update tv unauthorized failure exception."""
    await setup_samsungtv_entry(hass, MOCK_CONFIGWS)

    with (
        patch.object(
            remote_websocket, "start_listening", side_effect=UnauthorizedError
        ),
        patch.object(remote_websocket, "is_alive", return_value=False),
    ):
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == "reauth"
    ]
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_UNAVAILABLE


async def test_update_unhandled_response(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, remote_legacy: Mock
) -> None:
    """Testing update tv unhandled response exception."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)

    with patch.object(
        remote_legacy, "open", side_effect=[ResponseError("Boom"), DEFAULT_MOCK]
    ):
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

        state = hass.states.get(ENTITY_ID)
        assert state.state == STATE_ON


async def test_connection_closed_during_update_can_recover(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, remote_legacy: Mock
) -> None:
    """Testing update tv connection closed exception can recover."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)

    with patch.object(
        remote_legacy, "open", side_effect=[ConnectionFailure(), DEFAULT_MOCK]
    ):
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

        state = hass.states.get(ENTITY_ID)
        assert state.state == STATE_UNAVAILABLE

        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

        state = hass.states.get(ENTITY_ID)
        assert state.state == STATE_ON


async def test_send_key(hass: HomeAssistant, remote_legacy: Mock) -> None:
    """Test for send key."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)
    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.VOLUME_UP, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )
    state = hass.states.get(ENTITY_ID)
    # key called
    assert remote_legacy.control.call_count == 1
    assert remote_legacy.control.call_args_list == [call("KEY_VOLUP")]
    assert state.state == STATE_ON


async def test_send_key_connection_failure(
    hass: HomeAssistant, remote_legacy: Mock
) -> None:
    """Testing connection failure exception."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)
    remote_legacy.control.side_effect = ConnectionFailure("Boom")
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.VOLUME_UP,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            True,
        )
    assert err.value.translation_key == "send_command_failed"
    assert remote_legacy.control.call_count == 2
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON


async def test_send_key_connection_closed_retry_succeed(
    hass: HomeAssistant, remote_legacy: Mock
) -> None:
    """Test retry on connection closed."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)
    remote_legacy.control.side_effect = [
        ConnectionFailure("Boom"),
        DEFAULT_MOCK,
        DEFAULT_MOCK,
    ]
    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.VOLUME_UP, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )
    state = hass.states.get(ENTITY_ID)
    # key because of retry two times
    assert remote_legacy.control.call_count == 2
    assert remote_legacy.control.call_args_list == [
        call("KEY_VOLUP"),
        call("KEY_VOLUP"),
    ]
    assert state.state == STATE_ON


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(ResponseError("Boom"), id="unhandled_response"),
        pytest.param(UnauthorizedError("Boom"), id="access_denied"),
    ],
)
async def test_send_key_error_response(
    hass: HomeAssistant, remote_legacy: Mock, error: Exception
) -> None:
    """Testing error responses to a key are raised."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)
    remote_legacy.control.side_effect = error
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.VOLUME_UP,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            True,
        )
    assert err.value.translation_key == "error_sending_command"
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON


@pytest.mark.parametrize(
    ("error", "call_count"),
    [
        pytest.param(WebSocketException("Boom"), 2, id="websocket_exception"),
        pytest.param(OSError("Boom"), 1, id="os_error"),
    ],
)
@pytest.mark.usefixtures("rest_api")
async def test_send_key_failure_ws(
    hass: HomeAssistant,
    remote_websocket: Mock,
    error: Exception,
    call_count: int,
) -> None:
    """Testing send key failure on websocket."""
    await setup_samsungtv_entry(hass, MOCK_CONFIGWS)
    remote_websocket.send_commands = Mock(side_effect=error)
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.VOLUME_UP,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            True,
        )
    assert err.value.translation_key == "send_command_failed"
    assert remote_websocket.send_commands.call_count == call_count
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON


@pytest.mark.parametrize(
    ("error", "call_count"),
    [
        pytest.param(WebSocketException("Boom"), 2, id="websocket_exception"),
        pytest.param(OSError("Boom"), 1, id="os_error"),
    ],
)
@pytest.mark.usefixtures("rest_api")
async def test_send_key_failure_ws_encrypted(
    hass: HomeAssistant,
    remote_encrypted_websocket: Mock,
    error: Exception,
    call_count: int,
) -> None:
    """Testing send key failure on encrypted websocket."""
    await setup_samsungtv_entry(hass, ENTRYDATA_ENCRYPTED_WEBSOCKET)
    remote_encrypted_websocket.send_commands = Mock(side_effect=error)
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.VOLUME_UP,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            True,
        )
    assert err.value.translation_key == "send_command_failed"
    assert remote_encrypted_websocket.send_commands.call_count == call_count
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON


@pytest.mark.usefixtures("remote_legacy")
async def test_name(hass: HomeAssistant) -> None:
    """Test for name property."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == "Mock Title"


async def test_state(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, remote_legacy: Mock
) -> None:
    """Test for state property."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)
    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.VOLUME_UP, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON
    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.TURN_OFF, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )
    state = hass.states.get(ENTITY_ID)
    # Should be STATE_UNAVAILABLE after the timer expires
    assert state.state == STATE_OFF

    with patch.object(remote_legacy, "open", side_effect=ConnectionFailure):
        freezer.tick(timedelta(seconds=20))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(ENTITY_ID)
    # Should be STATE_UNAVAILABLE since there is no way to turn it back on
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("remote_legacy")
async def test_supported_features(hass: HomeAssistant) -> None:
    """Test for supported_features property."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)
    state = hass.states.get(ENTITY_ID)
    assert (
        state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == SUPPORT_SAMSUNGTV
    )
    assert not (
        state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        & MediaPlayerEntityFeature.VOLUME_SET
    )


@pytest.mark.usefixtures("remote_websocket", "rest_api")
async def test_supported_features_upnp(
    hass: HomeAssistant,
    dmr_device: Mock,
    upnp_notify_server: Mock,
) -> None:
    """Test for supported_features property when Upnp rendering control is present."""
    await setup_samsungtv_entry(hass, MOCK_ENTRY_WS)
    state = hass.states.get(ENTITY_ID)
    assert (
        state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        == SUPPORT_SAMSUNGTV | MediaPlayerEntityFeature.VOLUME_SET
    )


@pytest.mark.usefixtures("remote_legacy")
async def test_device_class(hass: HomeAssistant) -> None:
    """Test for device_class property."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)
    state = hass.states.get(ENTITY_ID)
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS] == MediaPlayerDeviceClass.TV
    )


@pytest.mark.usefixtures("rest_api")
async def test_turn_off_websocket(
    hass: HomeAssistant, remote_websocket: Mock, caplog: pytest.LogCaptureFixture
) -> None:
    """Test for turn_off."""
    remote_websocket.app_list_data = await async_load_json_object_fixture(
        hass, "ws_installed_app_event.json", DOMAIN
    )
    with patch(
        "homeassistant.components.samsungtv.bridge.SamsungTVLegacyAsyncRemote.open",
        side_effect=[ConnectionFailure("Boom"), DEFAULT_MOCK],
    ):
        await setup_samsungtv_entry(hass, MOCK_CONFIGWS)

    remote_websocket.send_commands.reset_mock()

    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.TURN_OFF, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )
    # key called
    assert remote_websocket.send_commands.call_count == 1
    commands = remote_websocket.send_commands.call_args_list[0].args[0]
    assert len(commands) == 1
    assert isinstance(commands[0], SendRemoteKey)
    assert commands[0].params["DataOfCmd"] == "KEY_POWER"

    # commands not sent : power off in progress
    remote_websocket.send_commands.reset_mock()
    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.VOLUME_UP, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )
    assert "TV is powering off, not sending keys: ['KEY_VOLUP']" in caplog.text
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {TargetKey.ENTITY_ID: ENTITY_ID, MediaPlayerServiceArgument.SOURCE: "Deezer"},
        True,
    )
    assert "TV is powering off, not sending launch_app command" in caplog.text
    remote_websocket.send_commands.assert_not_called()


@pytest.mark.usefixtures("rest_api")
async def test_turn_off_websocket_already_off(
    hass: HomeAssistant, remote_websocket: Mock, freezer: FrozenDateTimeFactory
) -> None:
    """Test turn_off is a no-op when the TV is already known to be off."""
    await setup_samsungtv_entry(hass, MOCK_CONFIGWS)

    with patch.object(remote_websocket, "is_alive", return_value=False):
        freezer.tick(timedelta(seconds=20))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

        state = hass.states.get(ENTITY_ID)
        assert state.state == STATE_OFF

        remote_websocket.send_commands.reset_mock()

        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.TURN_OFF,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            True,
        )

    # KEY_POWER toggles the TV, so it must not be sent when already off
    remote_websocket.send_commands.assert_not_called()
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_OFF


@pytest.mark.usefixtures("rest_api")
async def test_turn_off_websocket_stale_off_state(
    hass: HomeAssistant, remote_websocket: Mock, freezer: FrozenDateTimeFactory
) -> None:
    """Test turn_off refreshes a cached off state and sends KEY_POWER if the TV is on."""
    await setup_samsungtv_entry(hass, MOCK_CONFIGWS)

    with patch.object(remote_websocket, "is_alive", return_value=False):
        freezer.tick(timedelta(seconds=20))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    # The TV was turned on outside Home Assistant since the last poll
    assert hass.states.get(ENTITY_ID).state == STATE_OFF
    remote_websocket.send_commands.reset_mock()

    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.TURN_OFF, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )

    assert remote_websocket.send_commands.call_count == 1
    commands = remote_websocket.send_commands.call_args_list[0].args[0]
    assert commands[0].params["DataOfCmd"] == "KEY_POWER"


@pytest.mark.usefixtures("rest_api")
async def test_turn_off_websocket_retry_after_send_failure(
    hass: HomeAssistant, remote_websocket: Mock
) -> None:
    """Test a failed power off does not block the next turn_off."""
    await setup_samsungtv_entry(hass, MOCK_CONFIGWS)
    remote_websocket.send_commands.reset_mock()

    with (
        patch.object(
            remote_websocket,
            "send_commands",
            side_effect=WebSocketException("Boom"),
        ),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.TURN_OFF,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            True,
        )

    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.TURN_OFF, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )

    assert remote_websocket.send_commands.call_count == 1
    commands = remote_websocket.send_commands.call_args_list[0].args[0]
    assert commands[0].params["DataOfCmd"] == "KEY_POWER"


async def test_turn_off_websocket_retry_after_connection_failure(
    hass: HomeAssistant, remote_websocket: Mock, rest_api: Mock
) -> None:
    """Test a power off which was not sent does not block the next turn_off."""
    device_info = await async_load_json_object_fixture(
        hass, "device_info_UE43LS003.json", DOMAIN
    )
    # The TV reports on through the REST API while the websocket is unavailable
    device_info["device"]["PowerState"] = "on"
    rest_api.rest_device_info.return_value = device_info
    await setup_samsungtv_entry(hass, MOCK_CONFIGWS)
    remote_websocket.send_commands.reset_mock()

    with (
        patch.object(remote_websocket, "is_alive", return_value=False),
        patch.object(
            remote_websocket, "start_listening", side_effect=WebSocketException("Boom")
        ),
    ):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.TURN_OFF,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            True,
        )
    remote_websocket.send_commands.assert_not_called()
    assert hass.states.get(ENTITY_ID).state == STATE_ON

    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.TURN_OFF, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )
    assert remote_websocket.send_commands.call_count == 1
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


@pytest.mark.usefixtures("rest_api")
async def test_turn_off_websocket_while_powering_off(
    hass: HomeAssistant, remote_websocket: Mock
) -> None:
    """Test turn_off is a no-op while a previous power off is still being sent."""
    await setup_samsungtv_entry(hass, MOCK_CONFIGWS)
    remote_websocket.send_commands.reset_mock()

    async def _turn_off_again(*args: Any, **kwargs: Any) -> None:
        # State is still on, so only power_off_in_progress can block this
        remote_websocket.send_commands.side_effect = None
        assert hass.states.get(ENTITY_ID).state == STATE_ON
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.TURN_OFF,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            True,
        )

    remote_websocket.send_commands.side_effect = _turn_off_again

    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.TURN_OFF, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )

    assert remote_websocket.send_commands.call_count == 1
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def _setup_turn_on_automation(hass: HomeAssistant, entity_id: str) -> None:
    """Set up an automation which makes turn_on available."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "trigger": {
                    "platform": "samsungtv.turn_on",
                    "entity_id": entity_id,
                },
                "action": {"event": "test_turn_on"},
            }
        },
    )


@pytest.mark.usefixtures("rest_api")
async def test_turn_off_websocket_after_turn_on_while_sending(
    hass: HomeAssistant, remote_websocket: Mock
) -> None:
    """Test turn_on does not let a turn_off through while a power off is being sent."""
    await setup_samsungtv_entry(hass, MOCK_CONFIGWS)
    await _setup_turn_on_automation(hass, ENTITY_ID)
    remote_websocket.send_commands.reset_mock()

    async def _turn_on_and_off(*args: Any, **kwargs: Any) -> None:
        remote_websocket.send_commands.side_effect = None
        for service in (MediaPlayerService.TURN_ON, MediaPlayerService.TURN_OFF):
            await hass.services.async_call(
                MP_DOMAIN, service, {TargetKey.ENTITY_ID: ENTITY_ID}, True
            )

    remote_websocket.send_commands.side_effect = _turn_on_and_off

    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.TURN_OFF, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )
    assert remote_websocket.send_commands.call_count == 1

    # The first power off has been sent and turn_on cleared the deadline
    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.TURN_OFF, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )
    assert remote_websocket.send_commands.call_count == 2


@pytest.mark.usefixtures("rest_api")
@pytest.mark.parametrize("turn_on_domain", [MP_DOMAIN, REMOTE_DOMAIN])
async def test_turn_off_websocket_after_turn_on(
    hass: HomeAssistant,
    remote_websocket: Mock,
    freezer: FrozenDateTimeFactory,
    turn_on_domain: str,
) -> None:
    """Test turn_on during the power off window lets the next turn_off through."""
    await setup_samsungtv_entry(hass, MOCK_CONFIGWS)
    turn_on_entity_id = f"{turn_on_domain}.mock_title"
    await _setup_turn_on_automation(hass, turn_on_entity_id)
    remote_websocket.send_commands.reset_mock()

    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.TURN_OFF, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )
    assert remote_websocket.send_commands.call_count == 1

    freezer.tick(timedelta(seconds=5))
    await hass.services.async_call(
        turn_on_domain,
        SERVICE_TURN_ON,
        {TargetKey.ENTITY_ID: turn_on_entity_id},
        True,
    )

    freezer.tick(timedelta(seconds=5))
    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.TURN_OFF, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )

    assert remote_websocket.send_commands.call_count == 2
    commands = remote_websocket.send_commands.call_args_list[1].args[0]
    assert commands[0].params["DataOfCmd"] == "KEY_POWER"


async def test_turn_off_websocket_frame(
    hass: HomeAssistant, remote_websocket: Mock, rest_api: Mock
) -> None:
    """Test for turn_off."""
    rest_api.rest_device_info.return_value = await async_load_json_object_fixture(
        hass, "device_info_UE43LS003.json", DOMAIN
    )
    with patch(
        "homeassistant.components.samsungtv.bridge.SamsungTVLegacyAsyncRemote.open",
        side_effect=[ConnectionFailure("Boom"), DEFAULT_MOCK],
    ):
        await setup_samsungtv_entry(hass, MOCK_CONFIGWS)

    remote_websocket.send_commands.reset_mock()

    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.TURN_OFF, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )
    # key called
    assert remote_websocket.send_commands.call_count == 1
    call_args = remote_websocket.send_commands.call_args_list[0]
    commands = call_args.args[0]
    # Repeated presses must not be slowed down by the default key delay
    assert call_args.kwargs["key_press_delay"] == 0
    assert len(commands) == 81
    presses = commands[0:-1:2]
    sleeps = commands[1:-1:2]
    assert all(isinstance(command, SendRemoteKey) for command in presses)
    assert {command.params["Cmd"] for command in presses} == {"Press"}
    assert {command.params["DataOfCmd"] for command in presses} == {"KEY_POWER"}
    assert all(isinstance(command, SamsungTVSleepCommand) for command in sleeps)
    assert {command.delay for command in sleeps} == {0.1}
    assert isinstance(commands[-1], SendRemoteKey)
    assert commands[-1].params["Cmd"] == "Release"
    assert commands[-1].params["DataOfCmd"] == "KEY_POWER"


@pytest.mark.parametrize(
    ("power_state", "expected_send_calls"),
    [
        # Art mode reports PowerState "on"
        pytest.param("on", 1, id="art_mode"),
        pytest.param("standby", 0, id="standby"),
    ],
)
async def test_turn_off_websocket_frame_power_state(
    hass: HomeAssistant,
    remote_websocket: Mock,
    rest_api: Mock,
    power_state: str,
    expected_send_calls: int,
) -> None:
    """Test turn_off on a Frame only sends the power off sequence when not in standby."""
    device_info = await async_load_json_object_fixture(
        hass, "device_info_UE43LS003.json", DOMAIN
    )
    device_info["device"]["PowerState"] = power_state
    rest_api.rest_device_info.return_value = device_info
    await setup_samsungtv_entry(hass, MOCK_CONFIGWS)
    remote_websocket.send_commands.reset_mock()

    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.TURN_OFF, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )

    assert remote_websocket.send_commands.call_count == expected_send_calls


async def test_turn_off_encrypted_websocket(
    hass: HomeAssistant,
    remote_encrypted_websocket: Mock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test for turn_off."""
    entry_data = deepcopy(ENTRYDATA_ENCRYPTED_WEBSOCKET)
    entry_data[CONF_MODEL] = "UE48UNKNOWN"
    await setup_samsungtv_entry(hass, entry_data)

    remote_encrypted_websocket.send_commands.reset_mock()

    caplog.clear()
    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.TURN_OFF, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )
    # key called
    assert remote_encrypted_websocket.send_commands.call_count == 1
    commands = remote_encrypted_websocket.send_commands.call_args_list[0].args[0]
    assert len(commands) == 2
    assert isinstance(command := commands[0], SamsungTVEncryptedCommand)
    assert command.body["param3"] == "KEY_POWEROFF"
    assert isinstance(command := commands[1], SamsungTVEncryptedCommand)
    assert command.body["param3"] == "KEY_POWER"
    assert "Unknown power_off command for UE48UNKNOWN (10.10.12.34)" in caplog.text

    # commands not sent : power off in progress
    remote_encrypted_websocket.send_commands.reset_mock()
    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.VOLUME_UP, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )
    assert "TV is powering off, not sending keys: ['KEY_VOLUP']" in caplog.text
    remote_encrypted_websocket.send_commands.assert_not_called()


@pytest.mark.parametrize(
    ("model", "expected_key_type"),
    [("UE50H6400", "KEY_POWEROFF"), ("UN75JU641D", "KEY_POWER")],
)
async def test_turn_off_encrypted_websocket_key_type(
    hass: HomeAssistant,
    remote_encrypted_websocket: Mock,
    caplog: pytest.LogCaptureFixture,
    model: str,
    expected_key_type: str,
) -> None:
    """Test for turn_off."""
    entry_data = deepcopy(ENTRYDATA_ENCRYPTED_WEBSOCKET)
    entry_data[CONF_MODEL] = model
    await setup_samsungtv_entry(hass, entry_data)

    remote_encrypted_websocket.send_commands.reset_mock()

    caplog.clear()
    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.TURN_OFF, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )
    # key called
    assert remote_encrypted_websocket.send_commands.call_count == 1
    commands = remote_encrypted_websocket.send_commands.call_args_list[0].args[0]
    assert len(commands) == 1
    assert isinstance(command := commands[0], SamsungTVEncryptedCommand)
    assert command.body["param3"] == expected_key_type
    assert "Unknown power_off command for" not in caplog.text


async def test_turn_off_legacy(hass: HomeAssistant, remote_legacy: Mock) -> None:
    """Test for turn_off."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)
    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.TURN_OFF, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )
    # key called
    assert remote_legacy.control.call_count == 1
    assert remote_legacy.control.call_args_list == [call("KEY_POWEROFF")]


@pytest.mark.usefixtures("rest_api")
async def test_turn_off_ws_os_error(
    hass: HomeAssistant, remote_websocket: Mock, caplog: pytest.LogCaptureFixture
) -> None:
    """Test for turn_off with OSError."""
    await setup_samsungtv_entry(hass, MOCK_CONFIGWS)
    remote_websocket.close = Mock(side_effect=OSError("BOOM"))
    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.TURN_OFF, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )
    assert "Error closing connection" in caplog.text


@pytest.mark.usefixtures("rest_api")
async def test_turn_off_encryptedws_os_error(
    hass: HomeAssistant,
    remote_encrypted_websocket: Mock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test for turn_off with OSError."""
    await setup_samsungtv_entry(hass, ENTRYDATA_ENCRYPTED_WEBSOCKET)
    remote_encrypted_websocket.close = Mock(side_effect=OSError("BOOM"))
    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.TURN_OFF, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )
    assert "Error closing connection" in caplog.text


async def test_volume_up(hass: HomeAssistant, remote_legacy: Mock) -> None:
    """Test for volume_up."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)
    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.VOLUME_UP, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )
    # key called
    assert remote_legacy.control.call_count == 1
    assert remote_legacy.control.call_args_list == [call("KEY_VOLUP")]


async def test_volume_down(hass: HomeAssistant, remote_legacy: Mock) -> None:
    """Test for volume_down."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_DOWN,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        True,
    )
    # key called
    assert remote_legacy.control.call_count == 1
    assert remote_legacy.control.call_args_list == [call("KEY_VOLDOWN")]


async def test_mute_volume(hass: HomeAssistant, remote_legacy: Mock) -> None:
    """Test for mute_volume."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_MUTE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            MediaPlayerServiceArgument.IS_VOLUME_MUTED: True,
        },
        True,
    )
    # key called
    assert remote_legacy.control.call_count == 1
    assert remote_legacy.control.call_args_list == [call("KEY_MUTE")]


async def test_media_play(hass: HomeAssistant, remote_legacy: Mock) -> None:
    """Test for media_play."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)
    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.MEDIA_PLAY, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )
    # key called
    assert remote_legacy.control.call_count == 1
    assert remote_legacy.control.call_args_list == [call("KEY_PLAY")]

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.MEDIA_PLAY_PAUSE,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        True,
    )
    # key called
    assert remote_legacy.control.call_count == 2
    assert remote_legacy.control.call_args_list == [call("KEY_PLAY"), call("KEY_PAUSE")]


async def test_media_pause(hass: HomeAssistant, remote_legacy: Mock) -> None:
    """Test for media_pause."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.MEDIA_PAUSE,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        True,
    )
    # key called
    assert remote_legacy.control.call_count == 1
    assert remote_legacy.control.call_args_list == [call("KEY_PAUSE")]

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.MEDIA_PLAY_PAUSE,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        True,
    )
    # key called
    assert remote_legacy.control.call_count == 2
    assert remote_legacy.control.call_args_list == [call("KEY_PAUSE"), call("KEY_PLAY")]


async def test_media_next_track(hass: HomeAssistant, remote_legacy: Mock) -> None:
    """Test for media_next_track."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.MEDIA_NEXT_TRACK,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        True,
    )
    # key  called
    assert remote_legacy.control.call_count == 1
    assert remote_legacy.control.call_args_list == [call("KEY_CHUP")]


async def test_media_previous_track(hass: HomeAssistant, remote_legacy: Mock) -> None:
    """Test for media_previous_track."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.MEDIA_PREVIOUS_TRACK,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        True,
    )
    # key called
    assert remote_legacy.control.call_count == 1
    assert remote_legacy.control.call_args_list == [call("KEY_CHDOWN")]


@pytest.mark.usefixtures("remote_websocket", "rest_api")
async def test_turn_on_without_turnon_with_mac(hass: HomeAssistant) -> None:
    """Test turn on is not supported even when a MAC address is configured."""
    await async_setup_component(hass, "homeassistant", {})
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=ENTRYDATA_WEBSOCKET,
        unique_id="be9554b9-c9fb-41f4-8920-22da015376a4",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    with pytest.raises(ServiceNotSupported, match="does not support action"):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            True,
        )


async def test_turn_on_without_turnon(hass: HomeAssistant, remote_legacy: Mock) -> None:
    """Test turn on."""
    await async_setup_component(hass, "homeassistant", {})
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)
    with pytest.raises(ServiceNotSupported, match="does not support action"):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            True,
        )
    # nothing called as not supported feature
    assert remote_legacy.control.call_count == 0


async def test_play_media(hass: HomeAssistant, remote_legacy: Mock) -> None:
    """Test for play_media."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)
    with patch("homeassistant.components.samsungtv.bridge.asyncio.sleep") as sleep:
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.CHANNEL,
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "576",
            },
            True,
        )
    # keys and update called
    assert remote_legacy.control.call_count == 4
    assert remote_legacy.control.call_args_list == [
        call("KEY_5"),
        call("KEY_7"),
        call("KEY_6"),
        call("KEY_ENTER"),
    ]
    assert sleep.call_count == 3


async def test_play_media_invalid_type(hass: HomeAssistant) -> None:
    """Test for play_media with invalid media type."""
    with patch(
        "homeassistant.components.samsungtv.bridge.SamsungTVLegacyAsyncRemote",
        autospec=True,
    ) as remote:
        url = "https://example.com"
        await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)
        remote.reset_mock()
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.URL,
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: url,
            },
            True,
        )
        # control not called
        assert remote.return_value.control.call_count == 0


@pytest.mark.parametrize(
    ("content_id"),
    [
        "https://example.com",
        "-4",
    ],
)
async def test_play_media_content_invalid_id(
    hass: HomeAssistant, content_id: str
) -> None:
    """Test for play_media with invalid channel as string."""
    with patch(
        "homeassistant.components.samsungtv.bridge.SamsungTVLegacyAsyncRemote",
        autospec=True,
    ) as remote:
        await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)
        remote.reset_mock()
        with pytest.raises(HomeAssistantError) as err:
            await hass.services.async_call(
                MP_DOMAIN,
                MediaPlayerService.PLAY_MEDIA,
                {
                    TargetKey.ENTITY_ID: ENTITY_ID,
                    MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.CHANNEL,
                    MediaPlayerServiceArgument.MEDIA_CONTENT_ID: content_id,
                },
                True,
            )
        # control not called
        assert remote.return_value.control.call_count == 0
        assert err.value.translation_domain == DOMAIN
        assert err.value.translation_key == "media_id_invalid"


async def test_select_source(hass: HomeAssistant, remote_legacy: Mock) -> None:
    """Test for select_source."""
    await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {TargetKey.ENTITY_ID: ENTITY_ID, MediaPlayerServiceArgument.SOURCE: "HDMI"},
        True,
    )
    # key called
    assert remote_legacy.control.call_count == 1
    assert remote_legacy.control.call_args_list == [call("KEY_HDMI")]


async def test_select_source_invalid_source(hass: HomeAssistant) -> None:
    """Test for select_source with invalid source."""

    source = "INVALID"

    with patch(
        "homeassistant.components.samsungtv.bridge.SamsungTVLegacyAsyncRemote",
        autospec=True,
    ) as remote:
        await setup_samsungtv_entry(hass, ENTRYDATA_LEGACY)
        remote.reset_mock()
        with pytest.raises(HomeAssistantError) as exc_info:
            await hass.services.async_call(
                MP_DOMAIN,
                MediaPlayerService.SELECT_SOURCE,
                {
                    TargetKey.ENTITY_ID: ENTITY_ID,
                    MediaPlayerServiceArgument.SOURCE: source,
                },
                True,
            )
        # control not called
        assert remote.return_value.control.call_count == 0
        assert exc_info.value.translation_domain == DOMAIN
        assert exc_info.value.translation_key == "source_unsupported"
        assert exc_info.value.translation_placeholders == {
            "entity": ENTITY_ID,
            "source": source,
        }


@pytest.mark.usefixtures("rest_api")
async def test_play_media_app(hass: HomeAssistant, remote_websocket: Mock) -> None:
    """Test for play_media."""
    await setup_samsungtv_entry(hass, MOCK_CONFIGWS)
    remote_websocket.send_commands.reset_mock()

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.APP,
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "3201608010191",
        },
        True,
    )
    assert remote_websocket.send_commands.call_count == 1
    commands = remote_websocket.send_commands.call_args_list[0].args[0]
    assert len(commands) == 1
    assert isinstance(commands[0], ChannelEmitCommand)
    assert commands[0].params["data"]["appId"] == "3201608010191"


@pytest.mark.usefixtures("rest_api")
async def test_select_source_app(hass: HomeAssistant, remote_websocket: Mock) -> None:
    """Test for select_source."""
    remote_websocket.app_list_data = await async_load_json_object_fixture(
        hass, "ws_installed_app_event.json", DOMAIN
    )
    await setup_samsungtv_entry(hass, MOCK_CONFIGWS)
    remote_websocket.send_commands.reset_mock()

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {TargetKey.ENTITY_ID: ENTITY_ID, MediaPlayerServiceArgument.SOURCE: "Deezer"},
        True,
    )
    assert remote_websocket.send_commands.call_count == 1
    commands = remote_websocket.send_commands.call_args_list[0].args[0]
    assert len(commands) == 1
    assert isinstance(commands[0], ChannelEmitCommand)
    assert commands[0].params["data"]["appId"] == "3201608010191"


@pytest.mark.usefixtures("rest_api")
async def test_websocket_unsupported_remote_control(
    hass: HomeAssistant,
    remote_websocket: Mock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test for turn_off."""
    entry = await setup_samsungtv_entry(hass, MOCK_ENTRY_WS)

    assert entry.data[CONF_METHOD] == METHOD_WEBSOCKET
    assert entry.data[CONF_PORT] == 8001

    remote_websocket.send_commands.reset_mock()

    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.TURN_OFF, {TargetKey.ENTITY_ID: ENTITY_ID}, True
    )
    remote_websocket.raise_mock_ws_event_callback(
        "ms.error",
        {
            "event": "ms.error",
            "data": {"message": "unrecognized method value : ms.remote.control"},
        },
    )

    # key called
    assert remote_websocket.send_commands.call_count == 1
    commands = remote_websocket.send_commands.call_args_list[0].args[0]
    assert len(commands) == 1
    assert isinstance(commands[0], SendRemoteKey)
    assert commands[0].params["DataOfCmd"] == "KEY_POWER"

    # error logged
    assert (
        "Your TV seems to be unsupported by SamsungTVWSBridge and needs a PIN: "
        "'unrecognized method value : ms.remote.control'" in caplog.text
    )

    # Wait config_entry reload
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=ENTRY_RELOAD_COOLDOWN))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # ensure reauth triggered, and method/port updated
    assert [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == "reauth"
    ]
    assert entry.data[CONF_METHOD] == METHOD_ENCRYPTED_WEBSOCKET
    assert entry.data[CONF_PORT] == ENCRYPTED_WEBSOCKET_PORT
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("remote_websocket", "rest_api", "upnp_notify_server")
async def test_volume_control_upnp(hass: HomeAssistant, dmr_device: Mock) -> None:
    """Test for Upnp volume control."""
    await setup_samsungtv_entry(hass, MOCK_ENTRY_WS)

    state = hass.states.get(ENTITY_ID)
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL] == 0.44
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED] is False

    # Upnp action succeeds
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_SET,
        {TargetKey.ENTITY_ID: ENTITY_ID, MediaPlayerServiceArgument.VOLUME_LEVEL: 0.5},
        True,
    )
    dmr_device.async_set_volume_level.assert_called_once_with(0.5)

    # Upnp action failed
    dmr_device.async_set_volume_level.reset_mock()
    dmr_device.async_set_volume_level.side_effect = UpnpActionResponseError(
        status=500, error_code=501, error_desc="Action Failed"
    )
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.VOLUME_SET,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                MediaPlayerServiceArgument.VOLUME_LEVEL: 0.6,
            },
            True,
        )
    assert err.value.translation_key == "error_set_volume"
    dmr_device.async_set_volume_level.assert_called_once_with(0.6)


@pytest.mark.usefixtures("remote_websocket", "rest_api")
async def test_upnp_not_available(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test for volume control when Upnp is not available."""
    await setup_samsungtv_entry(hass, MOCK_ENTRY_WS)
    assert "Unable to create Upnp DMR device" in caplog.text

    # Upnp action fails
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.VOLUME_SET,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                MediaPlayerServiceArgument.VOLUME_LEVEL: 0.6,
            },
            True,
        )
    assert err.value.translation_key == "upnp_not_available"


@pytest.mark.usefixtures("remote_websocket", "rest_api")
async def test_upnp_missing_service(hass: HomeAssistant) -> None:
    """Test for volume control when the TV has no Upnp rendering control."""
    await setup_samsungtv_entry(hass, MOCK_CONFIGWS)

    # Upnp action is not supported when rendering control is unavailable
    with pytest.raises(ServiceNotSupported, match="does not support action"):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.VOLUME_SET,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                MediaPlayerServiceArgument.VOLUME_LEVEL: 0.6,
            },
            True,
        )


@pytest.mark.usefixtures("remote_websocket", "rest_api")
async def test_upnp_shutdown(
    hass: HomeAssistant,
    dmr_device: Mock,
    upnp_notify_server: Mock,
) -> None:
    """Ensure that Upnp cleanup takes effect."""
    entry = await setup_samsungtv_entry(hass, MOCK_ENTRY_WS)

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON

    assert await hass.config_entries.async_unload(entry.entry_id)

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_UNAVAILABLE

    dmr_device.async_unsubscribe_services.assert_called_once()
    upnp_notify_server.async_stop_server.assert_called_once()


@pytest.mark.usefixtures("remote_websocket", "rest_api", "upnp_notify_server")
async def test_upnp_subscribe_events(hass: HomeAssistant, dmr_device: Mock) -> None:
    """Test for Upnp event feedback."""
    await setup_samsungtv_entry(hass, MOCK_ENTRY_WS)

    state = hass.states.get(ENTITY_ID)
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL] == 0.44
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED] is False

    # DMR Devices gets updated, and raise event
    dmr_device.volume_level = 0
    dmr_device.is_volume_muted = True
    dmr_device.raise_event(None, None)

    # State gets updated without the need to wait for next update
    state = hass.states.get(ENTITY_ID)
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL] == 0
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED] is True


@pytest.mark.usefixtures("remote_websocket", "rest_api")
async def test_upnp_subscribe_events_upnperror(
    hass: HomeAssistant,
    dmr_device: Mock,
    upnp_notify_server: Mock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test for failure to subscribe Upnp services."""
    with patch.object(dmr_device, "async_subscribe_services", side_effect=UpnpError):
        await setup_samsungtv_entry(hass, MOCK_ENTRY_WS)

    upnp_notify_server.async_stop_server.assert_called_once()
    assert "Error while subscribing during device connect" in caplog.text


@pytest.mark.usefixtures("remote_websocket", "rest_api")
async def test_upnp_subscribe_events_upnpresponseerror(
    hass: HomeAssistant,
    dmr_device: Mock,
    upnp_notify_server: Mock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test for failure to subscribe Upnp services."""
    with patch.object(
        dmr_device,
        "async_subscribe_services",
        side_effect=UpnpResponseError(status=501),
    ):
        await setup_samsungtv_entry(hass, MOCK_ENTRY_WS)

    upnp_notify_server.async_stop_server.assert_not_called()
    assert "Device rejected subscription" in caplog.text


@pytest.mark.usefixtures("remote_websocket", "rest_api", "upnp_notify_server")
async def test_upnp_keeps_existing_subscription(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    dmr_device: Mock,
) -> None:
    """Test an active Upnp subscription is not renewed on update."""
    await setup_samsungtv_entry(hass, MOCK_ENTRY_WS)
    assert dmr_device.async_subscribe_services.call_count == 1

    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get(ENTITY_ID).state == STATE_ON
    assert dmr_device.async_subscribe_services.call_count == 1


@pytest.mark.usefixtures("rest_api", "upnp_notify_server")
async def test_upnp_re_subscribe_events(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    remote_websocket: Mock,
    dmr_device: Mock,
) -> None:
    """Test for Upnp event feedback."""
    await setup_samsungtv_entry(hass, MOCK_ENTRY_WS)

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON
    assert dmr_device.async_subscribe_services.call_count == 1
    assert dmr_device.async_unsubscribe_services.call_count == 0

    with (
        patch.object(
            remote_websocket, "start_listening", side_effect=WebSocketException("Boom")
        ),
        patch.object(remote_websocket, "is_alive", return_value=False),
    ):
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_OFF
    assert dmr_device.async_subscribe_services.call_count == 1
    assert dmr_device.async_unsubscribe_services.call_count == 1

    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON
    assert dmr_device.async_subscribe_services.call_count == 2
    assert dmr_device.async_unsubscribe_services.call_count == 1


@pytest.mark.usefixtures("rest_api", "upnp_notify_server")
@pytest.mark.parametrize(
    "error",
    {UpnpConnectionError(), UpnpCommunicationError(), UpnpResponseError(status=400)},
)
async def test_upnp_failed_re_subscribe_events(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    remote_websocket: Mock,
    dmr_device: Mock,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
) -> None:
    """Test for Upnp event feedback."""
    await setup_samsungtv_entry(hass, MOCK_ENTRY_WS)

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON
    assert dmr_device.async_subscribe_services.call_count == 1
    assert dmr_device.async_unsubscribe_services.call_count == 0

    with (
        patch.object(
            remote_websocket, "start_listening", side_effect=WebSocketException("Boom")
        ),
        patch.object(remote_websocket, "is_alive", return_value=False),
    ):
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_OFF
    assert dmr_device.async_subscribe_services.call_count == 1
    assert dmr_device.async_unsubscribe_services.call_count == 1

    with patch.object(dmr_device, "async_subscribe_services", side_effect=error):
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON
    assert "Device rejected re-subscription" in caplog.text


@pytest.mark.usefixtures("rest_api", "upnp_notify_server", "remote_websocket")
async def test_upnp_re_subscribe_failure_logged_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    dmr_device: Mock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test repeated re-subscription failures only log one warning."""
    await setup_samsungtv_entry(hass, MOCK_ENTRY_WS)
    assert hass.states.get(ENTITY_ID).state == STATE_ON
    assert dmr_device.async_subscribe_services.call_count == 1

    async def _tick() -> None:
        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    def _messages(level: int) -> list[str]:
        return [
            record.getMessage()
            for record in caplog.records
            if record.levelno == level and "DMR events" in record.getMessage()
        ]

    # The subscription is lost while the TV stays on, and the TV refuses it
    dmr_device.is_subscribed = False
    dmr_device.async_subscribe_services.side_effect = UpnpCommunicationError

    for _ in range(3):
        await _tick()
    assert dmr_device.async_subscribe_services.call_count == 4
    assert len(_messages(logging.WARNING)) == 1
    assert "Device rejected re-subscription" in _messages(logging.WARNING)[0]
    assert not _messages(logging.INFO)

    # A successful re-subscription is logged once
    def _subscribe(auto_resubscribe: bool = False) -> None:
        dmr_device.is_subscribed = True

    dmr_device.async_subscribe_services.side_effect = _subscribe
    await _tick()
    await _tick()
    assert dmr_device.async_subscribe_services.call_count == 5
    assert len(_messages(logging.WARNING)) == 1
    assert len(_messages(logging.INFO)) == 1
    assert "re-subscribed" in _messages(logging.INFO)[0]


@pytest.mark.usefixtures("rest_api", "upnp_notify_server")
async def test_upnp_re_subscribe_failure_logged_again_after_off(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    remote_websocket: Mock,
    dmr_device: Mock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a re-subscription failure is warned about again after the TV was off."""
    await setup_samsungtv_entry(hass, MOCK_ENTRY_WS)
    assert hass.states.get(ENTITY_ID).state == STATE_ON

    async def _tick(delta: timedelta) -> None:
        freezer.tick(delta)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    def _warnings() -> list[str]:
        return [
            record.getMessage()
            for record in caplog.records
            if record.levelno == logging.WARNING
            and "Device rejected re-subscription" in record.getMessage()
        ]

    # The subscription is lost while the TV stays on, and the TV refuses it
    dmr_device.is_subscribed = False
    dmr_device.async_subscribe_services.side_effect = UpnpCommunicationError
    await _tick(timedelta(seconds=10))
    await _tick(timedelta(seconds=10))
    assert len(_warnings()) == 1

    # The TV turns off
    with (
        patch.object(
            remote_websocket, "start_listening", side_effect=WebSocketException("Boom")
        ),
        patch.object(remote_websocket, "is_alive", return_value=False),
    ):
        await _tick(timedelta(minutes=5))
    assert hass.states.get(ENTITY_ID).state == STATE_OFF

    # The TV is back on and still refuses: the first failure is logged again
    calls = dmr_device.async_subscribe_services.call_count
    await _tick(timedelta(minutes=5))
    assert hass.states.get(ENTITY_ID).state == STATE_ON
    assert dmr_device.async_subscribe_services.call_count == calls + 1
    assert len(_warnings()) == 2

    # Repeated failures do not warn again
    await _tick(timedelta(seconds=10))
    assert dmr_device.async_subscribe_services.call_count == calls + 2
    assert len(_warnings()) == 2
