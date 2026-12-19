"""Tests for the media player module."""

from datetime import timedelta
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
from openwebif.api import OpenWebIfServiceEvent, OpenWebIfStatus
from openwebif.enums import PowerState, RemoteControlCodes, SetVolumeOption
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_object_fixture,
)

from homeassistant.components.enigma2.const import CONF_DEEP_STANDBY, DOMAIN
from homeassistant.components.enigma2.media_player import ATTR_MEDIA_CURRENTLY_RECORDING
from homeassistant.components.media_player import (
    ATTR_MEDIA_VOLUME_LEVEL,
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaPlayerState,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_MEDIA_NEXT_TRACK,
    SERVICE_MEDIA_PAUSE,
    SERVICE_MEDIA_PLAY,
    SERVICE_MEDIA_PREVIOUS_TRACK,
    SERVICE_MEDIA_STOP,
    TargetKey,
)
from homeassistant.core import HomeAssistant


@pytest.mark.parametrize(
    ("deep_standby", "powerstate"),
    [(False, PowerState.STANDBY), (True, PowerState.DEEP_STANDBY)],
)
async def test_turn_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    openwebif_device_mock: AsyncMock,
    deep_standby: bool,
    powerstate: PowerState,
) -> None:
    """Test turning off the media player."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={CONF_DEEP_STANDBY: deep_standby}
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.TURN_OFF,
        {TargetKey.ENTITY_ID: "media_player.1_1_1_1"},
    )

    openwebif_device_mock.set_powerstate.assert_awaited_once_with(powerstate)


async def test_turn_on(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    openwebif_device_mock: AsyncMock,
) -> None:
    """Test turning on the media player."""
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.TURN_ON,
        {TargetKey.ENTITY_ID: "media_player.1_1_1_1"},
    )

    openwebif_device_mock.turn_on.assert_awaited_once()


async def test_set_volume_level(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    openwebif_device_mock: AsyncMock,
) -> None:
    """Test setting the volume of the media player."""
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.VOLUME_SET,
        {
            TargetKey.ENTITY_ID: "media_player.1_1_1_1",
            MediaPlayerServiceArgument.VOLUME_LEVEL: 0.2,
        },
    )

    openwebif_device_mock.set_volume.assert_awaited_once_with(20)


async def test_volume_up(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    openwebif_device_mock: AsyncMock,
) -> None:
    """Test increasing the volume of the media player."""
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.VOLUME_UP,
        {TargetKey.ENTITY_ID: "media_player.1_1_1_1"},
    )

    openwebif_device_mock.set_volume.assert_awaited_once_with(SetVolumeOption.UP)


async def test_volume_down(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    openwebif_device_mock: AsyncMock,
) -> None:
    """Test decreasing the volume of the media player."""
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.VOLUME_DOWN,
        {TargetKey.ENTITY_ID: "media_player.1_1_1_1"},
    )

    openwebif_device_mock.set_volume.assert_awaited_once_with(SetVolumeOption.DOWN)


@pytest.mark.parametrize(
    ("service", "remote_code"),
    [
        (SERVICE_MEDIA_STOP, RemoteControlCodes.STOP),
        (SERVICE_MEDIA_PLAY, RemoteControlCodes.PLAY),
        (SERVICE_MEDIA_PAUSE, RemoteControlCodes.PAUSE),
        (SERVICE_MEDIA_NEXT_TRACK, RemoteControlCodes.CHANNEL_UP),
        (SERVICE_MEDIA_PREVIOUS_TRACK, RemoteControlCodes.CHANNEL_DOWN),
    ],
)
async def test_remote_control_actions(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    openwebif_device_mock: AsyncMock,
    service: str,
    remote_code: RemoteControlCodes,
) -> None:
    """Test media stop."""
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        service,
        {ATTR_ENTITY_ID: "media_player.1_1_1_1"},
    )

    openwebif_device_mock.send_remote_control_action.assert_awaited_once_with(
        remote_code
    )


@pytest.mark.parametrize("mute", [False, True])
async def test_volume_mute(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    openwebif_device_mock: AsyncMock,
    mute: bool,
) -> None:
    """Test mute."""
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.VOLUME_MUTE,
        {
            TargetKey.ENTITY_ID: "media_player.1_1_1_1",
            MediaPlayerServiceArgument.IS_VOLUME_MUTED: mute,
        },
    )

    openwebif_device_mock.toggle_mute.assert_awaited_once()


async def test_select_source(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    openwebif_device_mock: AsyncMock,
) -> None:
    """Test media previous track."""
    openwebif_device_mock.return_value.sources = {"Test": "1"}

    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {
            TargetKey.ENTITY_ID: "media_player.1_1_1_1",
            MediaPlayerServiceArgument.SOURCE: "Test",
        },
    )

    openwebif_device_mock.zap.assert_awaited_once_with("1")


async def test_update_data_standby(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    openwebif_device_mock: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test data handling."""

    openwebif_device_mock.get_status_info.return_value = (
        await async_load_json_object_fixture(
            hass, "device_statusinfo_standby.json", DOMAIN
        )
    )
    openwebif_device_mock.status = OpenWebIfStatus(
        currservice=OpenWebIfServiceEvent(), in_standby=True
    )

    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (
        ATTR_MEDIA_CURRENTLY_RECORDING
        not in hass.states.get("media_player.1_1_1_1").attributes
    )
    assert hass.states.get("media_player.1_1_1_1").state == MediaPlayerState.OFF


async def test_update_volume(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    openwebif_device_mock: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test volume data handling."""

    openwebif_device_mock.status = OpenWebIfStatus(
        currservice=OpenWebIfServiceEvent(), in_standby=False, volume=100
    )

    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (
        hass.states.get("media_player.1_1_1_1").attributes[ATTR_MEDIA_VOLUME_LEVEL]
        > 0.99
    )


async def test_update_volume_none(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    openwebif_device_mock: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test volume data handling."""

    openwebif_device_mock.status = OpenWebIfStatus(
        currservice=OpenWebIfServiceEvent(), in_standby=False, volume=None
    )

    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (
        ATTR_MEDIA_VOLUME_LEVEL
        not in hass.states.get("media_player.1_1_1_1").attributes
    )
