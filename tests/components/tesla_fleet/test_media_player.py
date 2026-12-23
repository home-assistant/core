"""Test the Tesla Fleet media player platform."""

from copy import deepcopy
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion
from tesla_fleet_api.exceptions import VehicleOffline

from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaPlayerState,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import assert_entities, assert_entities_alt, setup_platform
from .const import COMMAND_OK, VEHICLE_DATA, VEHICLE_DATA_ALT


async def test_media_player(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    normal_config_entry: MockConfigEntry,
) -> None:
    """Tests that the media player entities are correct."""

    await setup_platform(hass, normal_config_entry, [Platform.MEDIA_PLAYER])
    assert_entities(hass, normal_config_entry.entry_id, entity_registry, snapshot)


async def test_media_player_volume_step(
    hass: HomeAssistant,
    normal_config_entry: MockConfigEntry,
) -> None:
    """Test volume_up raises the level by exactly one Tesla notch."""

    await setup_platform(hass, normal_config_entry, [Platform.MEDIA_PLAYER])

    entity_id = "media_player.test_media_player"

    with patch(
        "tesla_fleet_api.tesla.VehicleFleet.adjust_volume",
        return_value=COMMAND_OK,
    ):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.VOLUME_UP,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )

    # One notch up from the vehicle_data fixture's audio_volume of 1.6667 in a
    # 10.333333 range: (1.6667 + 0.333333) / 10.333333.
    state = hass.states.get(entity_id)
    assert state.attributes[
        MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
    ] == pytest.approx(0.1935516, abs=1e-4)


async def test_media_player_alt(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_vehicle_data: AsyncMock,
    normal_config_entry: MockConfigEntry,
) -> None:
    """Tests that the media player entities are correct."""

    mock_vehicle_data.return_value = VEHICLE_DATA_ALT
    await setup_platform(hass, normal_config_entry, [Platform.MEDIA_PLAYER])
    assert_entities_alt(hass, normal_config_entry.entry_id, entity_registry, snapshot)


async def test_media_player_offline(
    hass: HomeAssistant,
    mock_vehicle_data: AsyncMock,
    normal_config_entry: MockConfigEntry,
) -> None:
    """Tests that the media player entities are correct when offline."""

    mock_vehicle_data.side_effect = VehicleOffline
    await setup_platform(hass, normal_config_entry, [Platform.MEDIA_PLAYER])
    state = hass.states.get("media_player.test_media_player")
    assert state.state == MediaPlayerState.OFF


async def test_media_player_noscope(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    readonly_config_entry: MockConfigEntry,
) -> None:
    """Tests that the media player entities are correct without required scope."""

    await setup_platform(hass, readonly_config_entry, [Platform.MEDIA_PLAYER])
    assert_entities(hass, readonly_config_entry.entry_id, entity_registry, snapshot)


async def test_media_player_services(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    normal_config_entry: MockConfigEntry,
) -> None:
    """Tests that the media player services work."""

    await setup_platform(hass, normal_config_entry, [Platform.MEDIA_PLAYER])

    entity_id = "media_player.test_media_player"

    with patch(
        "tesla_fleet_api.tesla.VehicleFleet.adjust_volume",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.VOLUME_SET,
            {
                TargetKey.ENTITY_ID: entity_id,
                MediaPlayerServiceArgument.VOLUME_LEVEL: 0.5,
            },
            blocking=True,
        )
        state = hass.states.get(entity_id)
        assert (
            state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL] == 0.5
        )
        call.assert_called_once()

    with patch(
        "tesla_fleet_api.tesla.VehicleFleet.media_toggle_playback",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.MEDIA_PAUSE,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        state = hass.states.get(entity_id)
        assert state.state == MediaPlayerState.PAUSED
        call.assert_called_once()

    # This test will fail without the previous call to pause playback
    with patch(
        "tesla_fleet_api.tesla.VehicleFleet.media_toggle_playback",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.MEDIA_PLAY,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        state = hass.states.get(entity_id)
        assert state.state == MediaPlayerState.PLAYING
        call.assert_called_once()

    with patch(
        "tesla_fleet_api.tesla.VehicleFleet.media_next_track",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.MEDIA_NEXT_TRACK,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        state = hass.states.get(entity_id)
        call.assert_called_once()

    with patch(
        "tesla_fleet_api.tesla.VehicleFleet.media_prev_track",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.MEDIA_PREVIOUS_TRACK,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
        state = hass.states.get(entity_id)
        call.assert_called_once()


async def test_media_player_zero_values(
    hass: HomeAssistant,
    mock_vehicle_data: AsyncMock,
    normal_config_entry: MockConfigEntry,
) -> None:
    """Test a muted volume and a track start are reported as 0, not unknown."""

    vehicle_data = deepcopy(VEHICLE_DATA)
    media_info = vehicle_data["response"]["vehicle_state"]["media_info"]
    media_info["audio_volume"] = 0
    media_info["now_playing_elapsed"] = 0
    mock_vehicle_data.return_value = vehicle_data

    await setup_platform(hass, normal_config_entry, [Platform.MEDIA_PLAYER])

    entity_id = "media_player.test_media_player"
    state = hass.states.get(entity_id)
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL] == 0
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION] == 0

    # Raising the volume from muted must send a non-zero volume to the car,
    # i.e. a single step must not be truncated back to 0
    with patch(
        "tesla_fleet_api.tesla.VehicleFleet.adjust_volume",
        return_value=COMMAND_OK,
    ) as call:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.VOLUME_UP,
            {TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
    # One step up from 0 is exactly one increment (in notches) on the car's scale
    call.assert_called_once_with(pytest.approx(media_info["audio_volume_increment"]))
