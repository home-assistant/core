"""Tests for the Sony Infrared media player platform."""

from infrared_protocols.codes.sony.bluray import (
    SONY_BLURAY_ADDRESS,
    SONY_BLURAY_ADDRESS_BITS,
    SonyBlurayCode,
)
from infrared_protocols.codes.sony.tv import (
    SONY_TV_ADDRESS,
    SONY_TV_ADDRESS_BITS,
    SonyTVCode,
)
from infrared_protocols.commands.sony import SonyCommand
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from pytest_homeassistant.components.common import (
    assert_availability_follows_source_entity,
)
from pytest_homeassistant.components.infrared import EMITTER_ENTITY_ID
from pytest_homeassistant.components.infrared.common import MockInfraredEmitterEntity
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerService,
    MediaPlayerState,
)
from homeassistant.components.sony_infrared.const import (
    DEFAULT_SIRC_REPEAT_COUNT,
    SonyDeviceType,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

TV_ENTITY_ID = "media_player.sony_tv"
BLURAY_ENTITY_ID = "media_player.sony_blu_ray"


@pytest.fixture
def platforms() -> list[Platform]:
    """Return platforms to set up."""
    return [Platform.MEDIA_PLAYER]


@pytest.mark.parametrize(
    "device_type",
    [
        pytest.param(SonyDeviceType.TV, id="tv"),
        pytest.param(SonyDeviceType.BLURAY, id="bluray"),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the media player entity is created with the expected attributes."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)

    device_entry = device_registry.async_get_device_by_identifier(
        ("sony_infrared", mock_config_entry.entry_id), mock_config_entry.entry_id
    )
    assert device_entry
    assert device_entry.manufacturer == "Sony"


DEVICE_CONFIG: dict[SonyDeviceType, tuple[str, int, int]] = {
    SonyDeviceType.TV: (TV_ENTITY_ID, SONY_TV_ADDRESS, SONY_TV_ADDRESS_BITS),
    SonyDeviceType.BLURAY: (
        BLURAY_ENTITY_ID,
        SONY_BLURAY_ADDRESS,
        SONY_BLURAY_ADDRESS_BITS,
    ),
}


# @pytest.mark.parametrize("device_type", [SonyDeviceType.BLURAY])
@pytest.mark.parametrize(
    ("device_type", "service", "service_data", "expected_code"),
    [
        (SonyDeviceType.TV, MediaPlayerService.TURN_ON, {}, SonyTVCode.POWER),
        (SonyDeviceType.TV, MediaPlayerService.TURN_OFF, {}, SonyTVCode.POWER),
        (SonyDeviceType.TV, MediaPlayerService.VOLUME_UP, {}, SonyTVCode.VOLUME_UP),
        (SonyDeviceType.TV, MediaPlayerService.VOLUME_DOWN, {}, SonyTVCode.VOLUME_DOWN),
        (
            SonyDeviceType.TV,
            MediaPlayerService.VOLUME_MUTE,
            {"is_volume_muted": True},
            SonyTVCode.MUTE,
        ),
        (
            SonyDeviceType.TV,
            MediaPlayerService.MEDIA_NEXT_TRACK,
            {},
            SonyTVCode.CHANNEL_UP,
        ),
        (
            SonyDeviceType.TV,
            MediaPlayerService.MEDIA_PREVIOUS_TRACK,
            {},
            SonyTVCode.CHANNEL_DOWN,
        ),
        (SonyDeviceType.BLURAY, MediaPlayerService.MEDIA_PLAY, {}, SonyBlurayCode.PLAY),
        (
            SonyDeviceType.BLURAY,
            MediaPlayerService.MEDIA_PAUSE,
            {},
            SonyBlurayCode.PAUSE,
        ),
        (SonyDeviceType.BLURAY, MediaPlayerService.MEDIA_STOP, {}, SonyBlurayCode.STOP),
        (
            SonyDeviceType.BLURAY,
            MediaPlayerService.MEDIA_NEXT_TRACK,
            {},
            SonyBlurayCode.NEXT,
        ),
        (
            SonyDeviceType.BLURAY,
            MediaPlayerService.MEDIA_PREVIOUS_TRACK,
            {},
            SonyBlurayCode.PREVIOUS,
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_action_sends_correct_code(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    device_type: SonyDeviceType,
    service: MediaPlayerService,
    service_data: dict[str, bool],
    expected_code: SonyTVCode | SonyBlurayCode,
) -> None:
    """Test each media player action sends a three-frame key press."""
    entity_id, address, address_bits = DEVICE_CONFIG[device_type]
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: entity_id, **service_data},
        blocking=True,
    )

    assert len(mock_infrared_emitter_entity.send_command_calls) == 1
    command = mock_infrared_emitter_entity.send_command_calls[0]
    assert isinstance(command, SonyCommand)
    assert command.address == address
    assert command.address_bits == address_bits
    assert command.command == expected_code
    assert command.repeat_count == DEFAULT_SIRC_REPEAT_COUNT


@pytest.mark.parametrize("device_type", [SonyDeviceType.BLURAY])
@pytest.mark.parametrize(
    ("service", "expected_state"),
    [
        (MediaPlayerService.MEDIA_PLAY, MediaPlayerState.PLAYING),
        (MediaPlayerService.MEDIA_PAUSE, MediaPlayerState.PAUSED),
        (MediaPlayerService.MEDIA_STOP, MediaPlayerState.IDLE),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_bluray_state_change(
    hass: HomeAssistant, service: str, expected_state: MediaPlayerState
) -> None:
    """Test playback actions change the assumed state of the device."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: BLURAY_ENTITY_ID},
        blocking=True,
    )

    assert (state := hass.states.get(BLURAY_ENTITY_ID))
    assert state.state == expected_state


@pytest.mark.parametrize(
    ("device_type", "entity_id"),
    [
        pytest.param(SonyDeviceType.TV, TV_ENTITY_ID, id="tv"),
        pytest.param(SonyDeviceType.BLURAY, BLURAY_ENTITY_ID, id="bluray"),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_media_player_availability_follows_ir_entity(
    hass: HomeAssistant, entity_id: str
) -> None:
    """Test the media player becomes unavailable when the emitter is unavailable."""
    await assert_availability_follows_source_entity(
        hass, entity_id, [EMITTER_ENTITY_ID]
    )
