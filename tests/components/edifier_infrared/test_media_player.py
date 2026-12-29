"""Tests for the Edifier Infrared media player platform."""

from infrared_protocols.codes.edifier.models import EdifierCommandSet, EdifierModel
from infrared_protocols.codes.edifier.r1700bts import EdifierR1700BTsCode
from infrared_protocols.codes.edifier.rc20g import EdifierRC20GCode
from infrared_protocols.codes.edifier.s1000w import EdifierS1000WCode
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from pytest_homeassistant.components.common import (
    assert_availability_follows_source_entity,
)
from pytest_homeassistant.components.infrared import EMITTER_ENTITY_ID
from pytest_homeassistant.components.infrared.common import MockInfraredEmitterEntity
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.edifier_infrared.const import (
    CONF_COMMAND_SET,
    CONF_INFRARED_ENTITY_ID,
    DOMAIN,
    SUPPORTED_COMMAND_SETS,
)
from homeassistant.components.edifier_infrared.media_player import COMMAND_SET_COMMANDS
from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerService,
)
from homeassistant.const import CONF_MODEL, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import slugify

MEDIA_PLAYER_ENTITY_ID = "media_player.edifier_r1700bts"


@pytest.fixture
def platforms() -> list[Platform]:
    """Return platforms to set up."""
    return [Platform.MEDIA_PLAYER]


@pytest.mark.usefixtures("init_integration")
async def test_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the media player entity is created with correct attributes."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("model", "service", "service_data", "expected_code"),
    [
        (
            EdifierModel.R1700BTS,
            MediaPlayerService.TURN_ON,
            {},
            EdifierR1700BTsCode.POWER,
        ),
        (
            EdifierModel.R1700BTS,
            MediaPlayerService.TURN_OFF,
            {},
            EdifierR1700BTsCode.POWER,
        ),
        (
            EdifierModel.R1700BTS,
            MediaPlayerService.VOLUME_UP,
            {},
            EdifierR1700BTsCode.VOLUME_UP,
        ),
        (
            EdifierModel.R1700BTS,
            MediaPlayerService.VOLUME_DOWN,
            {},
            EdifierR1700BTsCode.VOLUME_DOWN,
        ),
        (
            EdifierModel.R1700BTS,
            MediaPlayerService.VOLUME_MUTE,
            {"is_volume_muted": True},
            EdifierR1700BTsCode.MUTE,
        ),
        (
            EdifierModel.R1700BTS,
            MediaPlayerService.MEDIA_PLAY,
            {},
            EdifierR1700BTsCode.PLAY_PAUSE,
        ),
        (
            EdifierModel.R1700BTS,
            MediaPlayerService.MEDIA_PAUSE,
            {},
            EdifierR1700BTsCode.PLAY_PAUSE,
        ),
        (
            EdifierModel.R1700BTS,
            MediaPlayerService.MEDIA_NEXT_TRACK,
            {},
            EdifierR1700BTsCode.FORWARD,
        ),
        (
            EdifierModel.R1700BTS,
            MediaPlayerService.MEDIA_PREVIOUS_TRACK,
            {},
            EdifierR1700BTsCode.BACK,
        ),
        (EdifierModel.S1000W, MediaPlayerService.TURN_ON, {}, EdifierS1000WCode.POWER),
        (EdifierModel.S1000W, MediaPlayerService.TURN_OFF, {}, EdifierS1000WCode.POWER),
        (
            EdifierModel.S1000W,
            MediaPlayerService.VOLUME_UP,
            {},
            EdifierS1000WCode.VOLUME_UP,
        ),
        (
            EdifierModel.S1000W,
            MediaPlayerService.VOLUME_DOWN,
            {},
            EdifierS1000WCode.VOLUME_DOWN,
        ),
        (
            EdifierModel.S1000W,
            MediaPlayerService.VOLUME_MUTE,
            {"is_volume_muted": True},
            EdifierS1000WCode.MUTE,
        ),
        (
            EdifierModel.S1000W,
            MediaPlayerService.MEDIA_PLAY,
            {},
            EdifierS1000WCode.PLAY_PAUSE,
        ),
        (
            EdifierModel.S1000W,
            MediaPlayerService.MEDIA_PAUSE,
            {},
            EdifierS1000WCode.PLAY_PAUSE,
        ),
        (
            EdifierModel.S1000W,
            MediaPlayerService.MEDIA_NEXT_TRACK,
            {},
            EdifierS1000WCode.NEXT,
        ),
        (
            EdifierModel.S1000W,
            MediaPlayerService.MEDIA_PREVIOUS_TRACK,
            {},
            EdifierS1000WCode.PREVIOUS,
        ),
    ],
    indirect=["model"],
)
@pytest.mark.usefixtures("init_integration")
async def test_media_player_action_sends_correct_code(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    model: EdifierModel,
    service: str,
    service_data: dict[str, bool],
    expected_code: EdifierR1700BTsCode | EdifierS1000WCode,
) -> None:
    """Test each media player action sends the correct IR code."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: f"media_player.edifier_{slugify(model)}", **service_data},
        blocking=True,
    )

    assert len(mock_infrared_emitter_entity.send_command_calls) == 1
    assert mock_infrared_emitter_entity.send_command_calls[0] == expected_code


@pytest.mark.parametrize(
    "mock_config_entry",
    [
        MockConfigEntry(
            domain=DOMAIN,
            entry_id="01JTEST0000000000000000001",
            title="Edifier RC20G via Test IR emitter",
            data={
                CONF_INFRARED_ENTITY_ID: EMITTER_ENTITY_ID,
                CONF_MODEL: EdifierModel.RC20G.value,
                CONF_COMMAND_SET: EdifierCommandSet.RC20G.value,
            },
            unique_id=f"rc20g_{EMITTER_ENTITY_ID}",
        )
    ],
)
@pytest.mark.parametrize(
    ("service", "expected_codes"),
    [
        (
            MediaPlayerService.VOLUME_UP,
            (EdifierRC20GCode.VOLUME_UP_LEFT, EdifierRC20GCode.VOLUME_UP_RIGHT),
        ),
        (
            MediaPlayerService.VOLUME_DOWN,
            (EdifierRC20GCode.VOLUME_DOWN_LEFT, EdifierRC20GCode.VOLUME_DOWN_RIGHT),
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_rc20g_volume_sends_left_and_right_codes(
    hass: HomeAssistant,
    mock_infrared_emitter_entity: MockInfraredEmitterEntity,
    service: str,
    expected_codes: tuple[EdifierRC20GCode, ...],
) -> None:
    """Test that RC20G volume up/down send both left and right channel codes."""
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: "media_player.edifier_rc20g"},
        blocking=True,
    )

    assert tuple(mock_infrared_emitter_entity.send_command_calls) == expected_codes


@pytest.mark.usefixtures("init_integration")
async def test_media_player_availability_follows_ir_entity(
    hass: HomeAssistant,
) -> None:
    """Test media player becomes unavailable when IR entity is unavailable."""
    await assert_availability_follows_source_entity(
        hass, MEDIA_PLAYER_ENTITY_ID, [EMITTER_ENTITY_ID]
    )


def test_command_sets_match_supported_command_sets() -> None:
    """Test that the media player implements every supported command set."""
    assert set(COMMAND_SET_COMMANDS) == set(SUPPORTED_COMMAND_SETS)
