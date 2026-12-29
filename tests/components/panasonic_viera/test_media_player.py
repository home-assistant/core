"""Test the Panasonic Viera media player entity."""

from datetime import timedelta
from http.client import RemoteDisconnected
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from panasonic_viera import EncryptionRequired, Keys, SOAPError
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerEntityCapabilityAttribute,
    MediaPlayerEntityFeature,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
)
from homeassistant.components.panasonic_viera.const import ATTR_UDN, DOMAIN
from homeassistant.const import (
    CONF_HOST,
    CONF_PORT,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.util.dt import utcnow

from .conftest import (
    MOCK_CONFIG_DATA,
    MOCK_DEVICE_INFO,
    MOCK_ENCRYPTION_DATA,
    MOCK_INPUTS,
    get_mock_remote,
)

ENTITY_ID = "media_player.panasonic_viera_tv"


async def test_media_player_handle_URLerror(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_remote: Mock
) -> None:
    """Test remote handle URLError as Unavailable."""

    state_tv = hass.states.get("media_player.panasonic_viera_tv")
    assert state_tv.state == STATE_ON

    # simulate timeout error
    mock_remote.get_mute = Mock(side_effect=URLError(None, None))

    async_fire_time_changed(hass, utcnow() + timedelta(minutes=2))
    await hass.async_block_till_done(wait_background_tasks=True)

    state_tv = hass.states.get("media_player.panasonic_viera_tv")
    assert state_tv.state == STATE_UNAVAILABLE


async def test_media_player_handle_HTTPError(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_remote: Mock
) -> None:
    """Test remote handle HTTPError as Off."""

    state_tv = hass.states.get("media_player.panasonic_viera_tv")
    assert state_tv.state == STATE_ON

    # simulate http badrequest
    mock_remote.get_mute = Mock(side_effect=HTTPError(None, 400, None, None, None))

    async_fire_time_changed(hass, utcnow() + timedelta(minutes=2))
    await hass.async_block_till_done(wait_background_tasks=True)

    state_tv = hass.states.get("media_player.panasonic_viera_tv")
    assert state_tv.state == STATE_OFF


async def test_media_player_select_source(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_remote: Mock
) -> None:
    """Test the input sources are exposed and can be selected."""

    state_tv = hass.states.get(ENTITY_ID)
    assert (
        state_tv.attributes[MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST]
        == MOCK_INPUTS
    )
    assert (
        state_tv.attributes[MediaPlayerEntityStateAttribute.INPUT_SOURCE]
        == MOCK_INPUTS[0]
    )
    assert (
        state_tv.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        & MediaPlayerEntityFeature.SELECT_SOURCE
    )

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {TargetKey.ENTITY_ID: ENTITY_ID, MediaPlayerServiceArgument.SOURCE: "HDMI2"},
        blocking=True,
    )

    mock_remote.set_input.assert_called_once_with("HDMI2")
    state_tv = hass.states.get(ENTITY_ID)
    assert state_tv.attributes[MediaPlayerEntityStateAttribute.INPUT_SOURCE] == "HDMI2"


@pytest.mark.parametrize(
    "probe_error",
    [
        pytest.param(SOAPError(), id="soap_error"),
        pytest.param(HTTPError(None, 404, None, None, None), id="http_not_found"),
        pytest.param(HTTPError(None, 500, None, None, None), id="http_soap_fault"),
    ],
)
async def test_media_player_select_source_unsupported(
    hass: HomeAssistant, mock_remote: Mock, probe_error: Exception
) -> None:
    """Test a TV without the PAC service does not offer source selection."""
    mock_remote.list_inputs = Mock(side_effect=probe_error)

    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_DEVICE_INFO[ATTR_UDN],
        data={**MOCK_CONFIG_DATA, **MOCK_DEVICE_INFO},
    )
    mock_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    state_tv = hass.states.get(ENTITY_ID)
    assert state_tv.state == STATE_ON
    assert (
        MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST
        not in state_tv.attributes
    )
    assert not (
        state_tv.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
        & MediaPlayerEntityFeature.SELECT_SOURCE
    )
    # The PAC service is only probed once
    mock_remote.list_inputs.assert_called_once()
    async_fire_time_changed(hass, utcnow() + timedelta(minutes=2))
    await hass.async_block_till_done(wait_background_tasks=True)
    mock_remote.list_inputs.assert_called_once()
    mock_remote.get_input.assert_not_called()


async def test_media_player_volume_set(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_remote: Mock
) -> None:
    """Test the volume can be set."""

    state_tv = hass.states.get(ENTITY_ID)
    assert (
        state_tv.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL] == 1.0
    )

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.VOLUME_SET,
        {TargetKey.ENTITY_ID: ENTITY_ID, MediaPlayerServiceArgument.VOLUME_LEVEL: 0.25},
        blocking=True,
    )

    mock_remote.set_volume.assert_called_once_with(25)


_SOURCE_FAILURES = [
    pytest.param(SOAPError("Input did not change"), id="soap"),
    pytest.param(HTTPError(None, 500, None, None, None), id="http"),
    pytest.param(URLError("No response"), id="url"),
    pytest.param(RemoteDisconnected(), id="disconnect"),
    pytest.param(EncryptionRequired(), id="encryption"),
]


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize("failure", _SOURCE_FAILURES)
async def test_select_source_failure(
    hass: HomeAssistant, mock_remote: Mock, failure: Exception
) -> None:
    """A failed switch must not claim success or change power state."""
    mock_remote.set_input.side_effect = failure
    with pytest.raises(HomeAssistantError, match="command|encrypted"):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.SELECT_SOURCE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                MediaPlayerServiceArgument.SOURCE: "HDMI2",
            },
            blocking=True,
        )

    mock_remote.set_input.assert_called_once_with("HDMI2")
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.INPUT_SOURCE] == MOCK_INPUTS[0]
    )

    mock_remote.get_input.return_value = "HDMI1"
    async_fire_time_changed(hass, utcnow() + timedelta(minutes=2))
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON
    assert state.attributes[MediaPlayerEntityStateAttribute.INPUT_SOURCE] == "HDMI1"
    mock_remote.set_input.assert_called_once()


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("service", "arguments", "method"),
    [
        (
            MediaPlayerService.VOLUME_SET,
            {MediaPlayerServiceArgument.VOLUME_LEVEL: 0.5},
            "set_volume",
        ),
        (
            MediaPlayerService.VOLUME_MUTE,
            {MediaPlayerServiceArgument.IS_VOLUME_MUTED: True},
            "set_mute",
        ),
        (MediaPlayerService.VOLUME_UP, {}, "send_key"),
        (
            MediaPlayerService.PLAY_MEDIA,
            {
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "url",
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "https://example.org/",
            },
            "open_webpage",
        ),
    ],
)
async def test_command_failure(
    hass: HomeAssistant,
    mock_remote: Mock,
    service: MediaPlayerService,
    arguments: dict[str, float | bool | str],
    method: str,
) -> None:
    """An unsuccessful command is not evidence of standby."""
    command = getattr(mock_remote, method)
    command.side_effect = SOAPError()
    with pytest.raises(HomeAssistantError, match="command"):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: ENTITY_ID, **arguments},
            blocking=True,
        )
    command.assert_called_once()
    assert hass.states.get(ENTITY_ID).state == STATE_ON


@pytest.mark.usefixtures("init_integration")
async def test_turn_off_closed_connection(
    hass: HomeAssistant, mock_remote: Mock
) -> None:
    """A power key can close the connection as the TV enters standby."""
    mock_remote.send_key.side_effect = ConnectionResetError()
    mock_remote.get_mute.side_effect = SOAPError()
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_remote.send_key.assert_called_once()
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


@pytest.mark.usefixtures("init_integration")
async def test_unknown_source(hass: HomeAssistant, mock_remote: Mock) -> None:
    """Report invalid input names as validation errors."""
    mock_remote.set_input.side_effect = ValueError("Unknown input")
    with pytest.raises(ServiceValidationError, match="HDMI5"):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.SELECT_SOURCE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                MediaPlayerServiceArgument.SOURCE: "HDMI5",
            },
            blocking=True,
        )
    assert hass.states.get(ENTITY_ID).state == STATE_ON


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize("failure", _SOURCE_FAILURES)
async def test_turn_off_after_failed_source(
    hass: HomeAssistant, mock_remote: Mock, failure: Exception
) -> None:
    """A failed input must not suppress the next real power request."""
    mock_remote.set_input.side_effect = failure
    with pytest.raises(HomeAssistantError, match="command|encrypted"):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.SELECT_SOURCE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                MediaPlayerServiceArgument.SOURCE: "HDMI2",
            },
            blocking=True,
        )
    mock_remote.get_mute.side_effect = SOAPError()
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_remote.send_key.assert_called_once_with(Keys.POWER.value)
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


@pytest.mark.usefixtures("init_integration")
async def test_refresh_command_session(hass: HomeAssistant, mock_remote: Mock) -> None:
    """A rejected key refreshes the paired session for the next key only."""
    mock_remote.send_key.side_effect = SOAPError()
    replacement = get_mock_remote(encrypted=True)
    target = {TargetKey.ENTITY_ID: ENTITY_ID}

    with (
        patch(
            "homeassistant.components.panasonic_viera.RemoteControl",
            return_value=replacement,
        ) as connect,
        pytest.raises(HomeAssistantError, match="command"),
    ):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN, MediaPlayerService.VOLUME_UP, target, blocking=True
        )

    connect.assert_called_once_with(
        MOCK_CONFIG_DATA[CONF_HOST], MOCK_CONFIG_DATA[CONF_PORT], **MOCK_ENCRYPTION_DATA
    )
    mock_remote.send_key.assert_called_once_with(Keys.VOLUME_UP.value)
    replacement.send_key.assert_not_called()
    assert hass.states.get(ENTITY_ID).state == STATE_ON

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN, MediaPlayerService.VOLUME_UP, target, blocking=True
    )
    replacement.send_key.assert_called_once_with(Keys.VOLUME_UP.value)


@pytest.mark.usefixtures("init_integration")
async def test_failed_session_refresh(hass: HomeAssistant, mock_remote: Mock) -> None:
    """A failed reconnect preserves the command error, cached state and client."""
    error = SOAPError()
    mock_remote.set_input.side_effect = error
    with (
        patch(
            "homeassistant.components.panasonic_viera.RemoteControl",
            side_effect=URLError("timeout"),
        ) as connect,
        pytest.raises(HomeAssistantError, match="command") as exc,
    ):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.SELECT_SOURCE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                MediaPlayerServiceArgument.SOURCE: "HDMI2",
            },
            blocking=True,
        )

    connect.assert_called_once()
    assert exc.value.__cause__ is error
    mock_remote.set_input.assert_called_once_with("HDMI2")
    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_ON
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.INPUT_SOURCE] == MOCK_INPUTS[0]
    )

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.VOLUME_UP,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_remote.send_key.assert_called_once_with(Keys.VOLUME_UP.value)
