"""Tests for arcam fmj receivers."""

from collections.abc import Generator
import logging
from math import isclose
from unittest.mock import Mock, PropertyMock, patch

from arcam.fmj.codecs import DecodeMode2CH, DecodeModeMCH, SourceCodes
from arcam.fmj.errors import (
    CommandInvalidAtThisTime,
    CommandNotRecognised,
    ConnectionFailed,
    NotConnectedException,
    ResponseException,
    UnsupportedCommand,
    UnsupportedZone,
)
from arcam.fmj.state import State
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.arcam_fmj.media_player import ArcamFmj
from homeassistant.components.homeassistant import (
    DOMAIN as HA_DOMAIN,
    HomeAssistantService,
)
from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerEntityCapabilityAttribute,
    MediaPlayerEntityFeature,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaPlayerState,
    MediaType,
)
from homeassistant.const import (
    STATE_UNAVAILABLE,
    CommonServiceArgument,
    EntityStateAttribute,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant, State as CoreState
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .conftest import MOCK_ENTITY_ID


@pytest.fixture(autouse=True)
def platform_fixture() -> Generator[None]:
    """Only test single platform."""
    with patch("homeassistant.components.arcam_fmj.PLATFORMS", [Platform.MEDIA_PLAYER]):
        yield


@pytest.mark.usefixtures("player_setup")
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_setup(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test setup creates expected entities."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("player_setup")
async def test_browse_media_without_presets(
    hass: HomeAssistant, state_1: State
) -> None:
    """Test browsing when the receiver has no preset details."""
    state_1.get_preset_details.return_value = None
    response = await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.BROWSE_MEDIA,
        service_data={TargetKey.ENTITY_ID: MOCK_ENTITY_ID},
        blocking=True,
        return_response=True,
    )
    media = response[MOCK_ENTITY_ID]

    assert media.media_content_id == "root"
    assert media.children == []


@pytest.mark.usefixtures("player_setup")
async def test_disconnect(hass: HomeAssistant, client: Mock) -> None:
    """Test a disconnection is detected."""
    data = hass.states.get(MOCK_ENTITY_ID)
    assert data
    assert data.state != STATE_UNAVAILABLE

    client.notify_connection(ConnectionFailed())
    await hass.async_block_till_done()

    data = hass.states.get(MOCK_ENTITY_ID)
    assert data
    assert data.state == STATE_UNAVAILABLE


async def update(hass: HomeAssistant, client: Mock, entity_id: str) -> CoreState:
    """Force a update of player and return current state data."""
    client.notify_data_updated()
    await hass.async_block_till_done()
    data = hass.states.get(entity_id)
    assert data
    return data


@pytest.mark.usefixtures("player_setup")
async def test_powered_off(hass: HomeAssistant, client: Mock, state_1: State) -> None:
    """Test properties in powered off state."""
    state_1.get_source.return_value = None
    state_1.get_power.return_value = False

    data = await update(hass, client, MOCK_ENTITY_ID)
    assert "source" not in data.attributes
    assert data.state == "off"


@pytest.mark.usefixtures("player_setup")
async def test_power_unknown(hass: HomeAssistant, client: Mock, state_1: State) -> None:
    """Test that an unreported power state surfaces as unknown, not off."""
    state_1.get_source.return_value = None
    state_1.get_power.return_value = None

    data = await update(hass, client, MOCK_ENTITY_ID)
    assert data.state == "unknown"


@pytest.mark.parametrize(
    ("source", "expected_state"),
    [
        pytest.param(SourceCodes.PVR, MediaPlayerState.ON, id="pvr"),
        pytest.param(SourceCodes.FM, MediaPlayerState.PLAYING, id="fm"),
        pytest.param(SourceCodes.DAB, MediaPlayerState.PLAYING, id="dab"),
    ],
)
@pytest.mark.usefixtures("player_setup")
async def test_powered_on(
    hass: HomeAssistant,
    client: Mock,
    state_1: State,
    source: SourceCodes,
    expected_state: MediaPlayerState,
) -> None:
    """Test properties in powered on state."""
    state_1.get_source.return_value = source
    state_1.get_power.return_value = True

    data = await update(hass, client, MOCK_ENTITY_ID)
    assert data.attributes["source"] == source.name
    assert data.state == expected_state


@pytest.mark.usefixtures("player_setup")
async def test_turn_on(hass: HomeAssistant, state_1: State) -> None:
    """Test turn on service."""
    state_1.get_power.return_value = None
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.TURN_ON,
        service_data={TargetKey.ENTITY_ID: MOCK_ENTITY_ID},
        blocking=True,
    )
    state_1.set_power.assert_not_called()

    state_1.get_power.return_value = False
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.TURN_ON,
        service_data={TargetKey.ENTITY_ID: MOCK_ENTITY_ID},
        blocking=True,
    )
    state_1.set_power.assert_called_with(True)


@pytest.mark.usefixtures("player_setup")
async def test_turn_off(hass: HomeAssistant, state_1: State) -> None:
    """Test command to turn off."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.TURN_OFF,
        service_data={TargetKey.ENTITY_ID: MOCK_ENTITY_ID},
        blocking=True,
    )
    state_1.set_power.assert_called_with(False)


@pytest.mark.parametrize("mute", [True, False])
@pytest.mark.usefixtures("player_setup")
async def test_mute_volume(hass: HomeAssistant, state_1: State, mute: bool) -> None:
    """Test mute functionality."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.VOLUME_MUTE,
        service_data={
            TargetKey.ENTITY_ID: MOCK_ENTITY_ID,
            MediaPlayerServiceArgument.IS_VOLUME_MUTED: mute,
        },
        blocking=True,
    )
    state_1.set_mute.assert_called_with(mute)


@pytest.mark.usefixtures("player_setup")
async def test_update(hass: HomeAssistant, state_1: State) -> None:
    """Test update."""
    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        service_data={CommonServiceArgument.ENTITY_ID: MOCK_ENTITY_ID},
        blocking=True,
    )
    state_1.update.assert_called_with()


@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(ConnectionFailed(), id="connection_failed"),
        pytest.param(NotConnectedException(), id="not_connected"),
    ],
)
@pytest.mark.usefixtures("player_setup")
async def test_update_unreachable(
    hass: HomeAssistant,
    state_1: State,
    caplog: pytest.LogCaptureFixture,
    exception: Exception,
) -> None:
    """Test a lost connection marks the entity unavailable and logs at info."""
    state_1.update.side_effect = exception

    await hass.services.async_call(
        HA_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        service_data={CommonServiceArgument.ENTITY_ID: MOCK_ENTITY_ID},
        blocking=True,
    )

    assert hass.states.get(MOCK_ENTITY_ID).state == STATE_UNAVAILABLE
    assert (
        "homeassistant.components.arcam_fmj.coordinator",
        logging.INFO,
        "Arcam FMJ zone 1 is unavailable: Connection failed to the device",
    ) in caplog.record_tuples


@pytest.mark.parametrize(
    ("source", "value"),
    [("PVR", SourceCodes.PVR), ("BD", SourceCodes.BD)],
)
@pytest.mark.usefixtures("player_setup")
async def test_select_valid_source(
    hass: HomeAssistant,
    state_1: State,
    source: str,
    value: SourceCodes,
) -> None:
    """Test selection of source."""
    await hass.services.async_call(
        "media_player",
        MediaPlayerService.SELECT_SOURCE,
        service_data={
            TargetKey.ENTITY_ID: MOCK_ENTITY_ID,
            MediaPlayerServiceArgument.SOURCE: source,
        },
        blocking=True,
    )

    state_1.set_source.assert_called_with(value)


@pytest.mark.usefixtures("player_setup")
async def test_select_invalid_source(
    hass: HomeAssistant,
    state_1: State,
) -> None:
    """Test selection of source."""
    with pytest.raises(
        ServiceValidationError,
        check=lambda e: (
            e.translation_domain == "arcam_fmj"
            and e.translation_key == "unsupported_source"
        ),
    ):
        await hass.services.async_call(
            "media_player",
            MediaPlayerService.SELECT_SOURCE,
            service_data={
                TargetKey.ENTITY_ID: MOCK_ENTITY_ID,
                MediaPlayerServiceArgument.SOURCE: "INVALID",
            },
            blocking=True,
        )
    state_1.set_source.assert_not_called()


@pytest.mark.usefixtures("player_setup")
async def test_source_list(hass: HomeAssistant, client: Mock, state_1: State) -> None:
    """Test source list."""
    state_1.get_source_list.return_value = [SourceCodes.BD]
    data = await update(hass, client, MOCK_ENTITY_ID)
    assert data.attributes["source_list"] == ["BD"]


@pytest.mark.parametrize(
    "mode",
    [
        "STEREO",
        "DOLBY_PL",
    ],
)
@pytest.mark.usefixtures("player_setup")
async def test_select_sound_mode(
    hass: HomeAssistant, state_1: State, mode: str
) -> None:
    """Test selection sound mode."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.SELECT_SOUND_MODE,
        service_data={
            TargetKey.ENTITY_ID: MOCK_ENTITY_ID,
            MediaPlayerServiceArgument.SOUND_MODE: mode,
        },
        blocking=True,
    )
    state_1.set_decode_mode.assert_called_with(mode)


@pytest.mark.usefixtures("player_setup")
async def test_select_invalid_sound_mode(
    hass: HomeAssistant,
    state_1: State,
) -> None:
    """Test selection of source."""
    state_1.set_decode_mode.side_effect = KeyError()
    with pytest.raises(
        ServiceValidationError,
        check=lambda e: (
            e.translation_domain == "arcam_fmj"
            and e.translation_key == "unsupported_sound_mode"
        ),
    ):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.SELECT_SOUND_MODE,
            service_data={
                TargetKey.ENTITY_ID: MOCK_ENTITY_ID,
                MediaPlayerServiceArgument.SOUND_MODE: "INVALID",
            },
            blocking=True,
        )


@pytest.mark.usefixtures("player_setup")
async def test_volume_up(hass: HomeAssistant, state_1: State) -> None:
    """Test mute functionality."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.VOLUME_UP,
        service_data={TargetKey.ENTITY_ID: MOCK_ENTITY_ID},
        blocking=True,
    )
    state_1.inc_volume.assert_called_with()


@pytest.mark.usefixtures("player_setup")
async def test_volume_down(hass: HomeAssistant, state_1: State) -> None:
    """Test mute functionality."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.VOLUME_DOWN,
        service_data={TargetKey.ENTITY_ID: MOCK_ENTITY_ID},
        blocking=True,
    )
    state_1.dec_volume.assert_called_with()


@pytest.mark.parametrize(
    ("source", "supported"),
    [
        pytest.param(SourceCodes.FM, True, id="fm"),
        pytest.param(SourceCodes.DAB, False, id="dab"),
        pytest.param(None, False, id="unknown"),
    ],
)
@pytest.mark.usefixtures("player_setup")
async def test_track_features(
    hass: HomeAssistant,
    client: Mock,
    state_1: State,
    source: SourceCodes | None,
    supported: bool,
) -> None:
    """Test next/previous track are only supported on FM."""
    state_1.get_source.return_value = source
    data = await update(hass, client, MOCK_ENTITY_ID)
    features = MediaPlayerEntityFeature(
        data.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
    )
    assert (MediaPlayerEntityFeature.NEXT_TRACK in features) is supported
    assert (MediaPlayerEntityFeature.PREVIOUS_TRACK in features) is supported


@pytest.mark.parametrize(
    ("service", "up"),
    [
        pytest.param(MediaPlayerService.MEDIA_NEXT_TRACK, True, id="next"),
        pytest.param(MediaPlayerService.MEDIA_PREVIOUS_TRACK, False, id="previous"),
    ],
)
@pytest.mark.usefixtures("player_setup")
async def test_fm_scan(
    hass: HomeAssistant,
    client: Mock,
    state_1: State,
    service: MediaPlayerService,
    up: bool,
) -> None:
    """Test next/previous track seek the FM tuner."""
    state_1.get_source.return_value = SourceCodes.FM
    await update(hass, client, MOCK_ENTITY_ID)
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        service,
        service_data={TargetKey.ENTITY_ID: MOCK_ENTITY_ID},
        blocking=True,
    )
    state_1.fm_scan.assert_called_once_with(up=up)


@pytest.mark.usefixtures("player_setup")
async def test_fm_scan_rejected(
    hass: HomeAssistant, client: Mock, state_1: State
) -> None:
    """Test a rejected FM scan raises a translated error."""
    state_1.get_source.return_value = SourceCodes.FM
    await update(hass, client, MOCK_ENTITY_ID)
    state_1.fm_scan.side_effect = CommandInvalidAtThisTime
    with pytest.raises(
        HomeAssistantError,
        check=lambda e: (
            e.translation_domain == "arcam_fmj"
            and e.translation_key == "command_rejected"
        ),
    ):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.MEDIA_NEXT_TRACK,
            service_data={TargetKey.ENTITY_ID: MOCK_ENTITY_ID},
            blocking=True,
        )


@pytest.mark.usefixtures("player_setup")
async def test_play_media(hass: HomeAssistant, state_1: State) -> None:
    """Test mute functionality."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        service_data={
            TargetKey.ENTITY_ID: MOCK_ENTITY_ID,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MUSIC,
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "preset:1",
        },
        blocking=True,
    )
    state_1.set_tuner_preset.assert_called_with(1)


@pytest.mark.usefixtures("player_setup")
async def test_play_media_invalid(hass: HomeAssistant, state_1: State) -> None:
    """Test mute functionality."""
    with pytest.raises(
        ServiceValidationError,
        check=lambda e: (
            e.translation_domain == "arcam_fmj"
            and e.translation_key == "unsupported_media"
        ),
    ):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            service_data={
                TargetKey.ENTITY_ID: MOCK_ENTITY_ID,
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MUSIC,
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "invalid",
            },
            blocking=True,
        )
    state_1.set_tuner_preset.assert_not_called()


@pytest.mark.parametrize(
    ("mode", "mode_enum"),
    [
        ("STEREO", DecodeMode2CH.STEREO),
        ("STEREO_DOWNMIX", DecodeModeMCH.STEREO_DOWNMIX),
        (None, None),
    ],
)
@pytest.mark.usefixtures("player_setup")
async def test_sound_mode(
    hass: HomeAssistant,
    client: Mock,
    state_1: State,
    mode: str | None,
    mode_enum: DecodeMode2CH | DecodeModeMCH | None,
) -> None:
    """Test selection sound mode."""
    state_1.get_decode_mode.return_value = mode_enum
    data = await update(hass, client, MOCK_ENTITY_ID)
    assert data.attributes.get(MediaPlayerEntityStateAttribute.SOUND_MODE) == mode


@pytest.mark.parametrize(
    ("modes", "modes_enum"),
    [
        (["STEREO", "DOLBY_PL"], [DecodeMode2CH.STEREO, DecodeMode2CH.DOLBY_PL]),
        (["STEREO_DOWNMIX"], [DecodeModeMCH.STEREO_DOWNMIX]),
        (None, None),
    ],
)
@pytest.mark.usefixtures("player_setup")
async def test_sound_mode_list(
    hass: HomeAssistant,
    client: Mock,
    state_1: State,
    modes: list[str] | None,
    modes_enum: list[DecodeMode2CH] | list[DecodeModeMCH] | None,
) -> None:
    """Test sound mode list."""
    state_1.get_decode_modes.return_value = modes_enum
    data = await update(hass, client, MOCK_ENTITY_ID)
    assert (
        data.attributes.get(MediaPlayerEntityCapabilityAttribute.SOUND_MODE_LIST)
        == modes
    )


@pytest.mark.usefixtures("player_setup")
async def test_is_volume_muted(
    hass: HomeAssistant, client: Mock, state_1: State
) -> None:
    """Test muted."""
    state_1.get_mute.return_value = True
    data = await update(hass, client, MOCK_ENTITY_ID)
    assert (
        data.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED) is True
    )

    state_1.get_mute.return_value = False
    data = await update(hass, client, MOCK_ENTITY_ID)
    assert (
        data.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED) is False
    )

    state_1.get_mute.return_value = None
    data = await update(hass, client, MOCK_ENTITY_ID)
    assert (
        data.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED) is None
    )


@pytest.mark.usefixtures("player_setup")
async def test_volume_level(hass: HomeAssistant, client: Mock, state_1: State) -> None:
    """Test volume."""
    state_1.get_volume.return_value = 0
    data = await update(hass, client, MOCK_ENTITY_ID)
    assert isclose(
        data.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL], 0.0
    )

    state_1.get_volume.return_value = 50
    data = await update(hass, client, MOCK_ENTITY_ID)
    assert isclose(
        data.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL], 50.0 / 99
    )

    state_1.get_volume.return_value = 99
    data = await update(hass, client, MOCK_ENTITY_ID)
    assert isclose(
        data.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL], 1.0
    )

    state_1.get_volume.return_value = None
    data = await update(hass, client, MOCK_ENTITY_ID)
    assert MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL not in data.attributes


@pytest.mark.parametrize(("volume", "call"), [(0.0, 0), (0.5, 50), (1.0, 99)])
@pytest.mark.usefixtures("player_setup")
async def test_set_volume_level(
    hass: HomeAssistant, state_1: State, volume: float, call: int
) -> None:
    """Test setting volume."""
    await hass.services.async_call(
        "media_player",
        MediaPlayerService.VOLUME_SET,
        service_data={
            TargetKey.ENTITY_ID: MOCK_ENTITY_ID,
            MediaPlayerServiceArgument.VOLUME_LEVEL: volume,
        },
        blocking=True,
    )

    state_1.set_volume.assert_called_with(call)


@pytest.mark.parametrize(
    ("exception", "translation_key"),
    [
        pytest.param(ConnectionFailed(), "connection_failed", id="connection_failed"),
        pytest.param(NotConnectedException(), "connection_failed", id="not_connected"),
        pytest.param(TimeoutError(), "connection_failed", id="timeout"),
        pytest.param(
            UnsupportedCommand(), "command_not_supported", id="unsupported_command"
        ),
        pytest.param(UnsupportedZone(), "command_not_supported", id="unsupported_zone"),
        pytest.param(
            CommandNotRecognised(), "command_not_supported", id="not_recognised"
        ),
        pytest.param(
            CommandInvalidAtThisTime(), "command_rejected", id="invalid_at_this_time"
        ),
        pytest.param(ResponseException(), "command_rejected", id="response_exception"),
    ],
)
@pytest.mark.usefixtures("player_setup")
async def test_set_volume_level_error(
    hass: HomeAssistant,
    state_1: State,
    exception: Exception,
    translation_key: str,
) -> None:
    """Test library errors are converted to translated errors."""

    state_1.set_volume.side_effect = exception

    with pytest.raises(
        HomeAssistantError,
        check=lambda e: (
            e.translation_domain == "arcam_fmj" and e.translation_key == translation_key
        ),
    ):
        await hass.services.async_call(
            "media_player",
            MediaPlayerService.VOLUME_SET,
            service_data={
                TargetKey.ENTITY_ID: MOCK_ENTITY_ID,
                MediaPlayerServiceArgument.VOLUME_LEVEL: 0.0,
            },
            blocking=True,
        )


@pytest.mark.parametrize(
    ("source", "media_content_type"),
    [
        (SourceCodes.DAB, MediaType.MUSIC),
        (SourceCodes.FM, MediaType.MUSIC),
        (SourceCodes.PVR, None),
        (None, None),
    ],
)
@pytest.mark.usefixtures("player_setup")
async def test_media_content_type(
    hass: HomeAssistant,
    client: Mock,
    state_1: State,
    source: SourceCodes | None,
    media_content_type: MediaType | None,
) -> None:
    """Test content type deduction."""
    state_1.get_source.return_value = source
    data = await update(hass, client, MOCK_ENTITY_ID)
    assert (
        data.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_CONTENT_TYPE)
        == media_content_type
    )


@pytest.mark.parametrize(
    ("source", "dab", "rds", "frequency", "channel"),
    [
        (SourceCodes.DAB, "dab", "rds", 105500, "dab"),
        (SourceCodes.DAB, None, None, None, None),
        (SourceCodes.FM, "dab", "rds", None, "rds"),
        (SourceCodes.FM, "dab", "rds", 105500, "105.50 MHz - rds"),
        (SourceCodes.FM, None, None, 87600, "87.60 MHz"),
        (SourceCodes.FM, None, None, None, None),
        (SourceCodes.PVR, "dab", "rds", 105500, None),
    ],
)
@pytest.mark.usefixtures("player_setup")
async def test_media_channel(
    hass: HomeAssistant,
    client: Mock,
    state_1: State,
    source: SourceCodes,
    dab: str | None,
    rds: str | None,
    frequency: int | None,
    channel: str | None,
) -> None:
    """Test media channel."""
    state_1.get_dab_station.return_value = dab
    state_1.get_rds_information.return_value = rds
    state_1.get_tuner_frequency_khz.return_value = frequency
    state_1.get_source.return_value = source
    data = await update(hass, client, MOCK_ENTITY_ID)
    assert data.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_CHANNEL) == channel


@pytest.mark.parametrize(
    ("source", "dls", "artist"),
    [
        (SourceCodes.DAB, "dls", "dls"),
        (SourceCodes.FM, "dls", None),
        (SourceCodes.DAB, None, None),
    ],
)
@pytest.mark.usefixtures("player_setup")
async def test_media_artist(
    hass: HomeAssistant,
    client: Mock,
    state_1: State,
    source: SourceCodes,
    dls: str | None,
    artist: str | None,
) -> None:
    """Test media artist."""
    state_1.get_dls_pdt.return_value = dls
    state_1.get_source.return_value = source
    data = await update(hass, client, MOCK_ENTITY_ID)
    assert data.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_ARTIST) == artist


@pytest.mark.parametrize(
    ("source", "channel", "title"),
    [
        (SourceCodes.DAB, "channel", "DAB - channel"),
        (SourceCodes.DAB, None, "DAB"),
        (None, None, None),
    ],
)
@pytest.mark.usefixtures("player_setup")
async def test_media_title(
    hass: HomeAssistant,
    client: Mock,
    state_1: State,
    source: SourceCodes | None,
    channel: str | None,
    title: str | None,
) -> None:
    """Test media title."""
    state_1.get_source.return_value = source
    with patch.object(
        ArcamFmj, "media_channel", new_callable=PropertyMock
    ) as media_channel:
        media_channel.return_value = channel
        data = await update(hass, client, MOCK_ENTITY_ID)
        assert data.attributes.get("media_title") == title
