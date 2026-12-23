"""Tests for the Samsung ExLink media player platform."""

from pathlib import Path
from unittest.mock import call

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from samsung_exlink import MODELS, CommandRejected, InputSource, SamsungTVError, TVState
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.media_player import (
    DOMAIN as MP_DOMAIN,
    MediaPlayerEntityCapabilityAttribute,
    MediaPlayerEntityFeature,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
)
from homeassistant.components.samsung_exlink.const import DOMAIN
from homeassistant.components.samsung_exlink.coordinator import SCAN_INTERVAL
from homeassistant.components.samsung_exlink.media_player import (
    INPUT_SOURCE_SAMSUNG_TO_HA,
    SOURCE_ART_MODE,
)
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
    EntityStateAttribute,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util.json import load_json

from .conftest import MockSamsungTV, _default_state

ENTITY_ID = "media_player.samsung_tv"


@pytest.fixture(autouse=True)
async def auto_init_components(init_components: None) -> None:
    """Set up the component."""


@pytest.fixture
def samsung_exlink_platforms() -> list[Platform]:
    """Load only the media player platform."""
    return [Platform.MEDIA_PLAYER]


async def test_entities_created(
    hass: HomeAssistant,
    mock_samsung_tv: MockSamsungTV,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the media player entity is created through config entry setup."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_device_model(
    hass: HomeAssistant,
    mock_samsung_tv: MockSamsungTV,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the configured TV model is reflected on the device."""
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_config_entry.entry_id), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.model == "Frame (2022)"


async def test_polling_updates_state(
    hass: HomeAssistant,
    mock_samsung_tv: MockSamsungTV,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the entity polls the TV on the scan interval and reflects changes."""
    assert hass.states.get(ENTITY_ID).state == STATE_ON

    off_state = _default_state()
    off_state.power = False
    mock_samsung_tv.refresh.side_effect = lambda: mock_samsung_tv.mock_state(off_state)

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_samsung_tv.refresh.assert_awaited()
    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def test_state_updates(
    hass: HomeAssistant, mock_samsung_tv: MockSamsungTV
) -> None:
    """Test the entity updates from TV state pushes."""
    assert hass.states.get(ENTITY_ID).state == STATE_ON

    state = _default_state()
    state.power = False
    mock_samsung_tv.mock_state(state)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_OFF


async def test_state_unknown_when_not_queried(
    hass: HomeAssistant, mock_samsung_tv: MockSamsungTV
) -> None:
    """Test attributes are cleared when the TV reports no state."""
    mock_samsung_tv.mock_state(TVState())
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.state == STATE_UNKNOWN
    assert (
        state.attributes.get(MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL) is None
    )


async def test_power_controls(
    hass: HomeAssistant, mock_samsung_tv: MockSamsungTV
) -> None:
    """Test power services call the right methods."""
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.TURN_ON,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_samsung_tv.power_on.assert_awaited_once()

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.TURN_OFF,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    mock_samsung_tv.power_off.assert_awaited_once()


async def test_volume_controls(
    hass: HomeAssistant, mock_samsung_tv: MockSamsungTV
) -> None:
    """Test volume state and controls."""
    assert (
        hass.states.get(ENTITY_ID).attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
        ]
        == 0.2
    )

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_SET,
        {TargetKey.ENTITY_ID: ENTITY_ID, MediaPlayerServiceArgument.VOLUME_LEVEL: 0.5},
        blocking=True,
    )
    assert mock_samsung_tv.set_volume.await_args == call(50)

    # Volume up/down use the media player base class default step.
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_UP,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    assert mock_samsung_tv.set_volume.await_args == call(30)

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_DOWN,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    assert mock_samsung_tv.set_volume.await_args == call(10)


async def test_mute_controls(
    hass: HomeAssistant, mock_samsung_tv: MockSamsungTV
) -> None:
    """Test mute state and controls."""
    assert (
        hass.states.get(ENTITY_ID).attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED
        ]
        is False
    )

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_MUTE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            MediaPlayerServiceArgument.IS_VOLUME_MUTED: True,
        },
        blocking=True,
    )
    assert mock_samsung_tv.set_mute.await_args == call(True)

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_MUTE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            MediaPlayerServiceArgument.IS_VOLUME_MUTED: False,
        },
        blocking=True,
    )
    assert mock_samsung_tv.set_mute.await_args == call(False)


async def test_volume_features_depend_on_reported_state(
    hass: HomeAssistant, mock_samsung_tv: MockSamsungTV
) -> None:
    """Test volume features drop when the TV does not report volume/mute.

    A powered-off TV does not answer status queries, so volume and mute are
    unknown; their controls and attributes are withheld until known.
    """
    features = hass.states.get(ENTITY_ID).attributes[
        EntityStateAttribute.SUPPORTED_FEATURES
    ]
    assert features & MediaPlayerEntityFeature.VOLUME_SET
    assert features & MediaPlayerEntityFeature.VOLUME_STEP
    assert features & MediaPlayerEntityFeature.VOLUME_MUTE

    state = _default_state()
    state.volume = None
    state.mute = None
    mock_samsung_tv.mock_state(state)
    await hass.async_block_till_done()

    entity_state = hass.states.get(ENTITY_ID)
    features = entity_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
    assert not features & MediaPlayerEntityFeature.VOLUME_SET
    assert not features & MediaPlayerEntityFeature.VOLUME_STEP
    assert not features & MediaPlayerEntityFeature.VOLUME_MUTE
    assert features & MediaPlayerEntityFeature.SELECT_SOURCE

    # The volume attributes are dropped along with the controls.
    assert (
        MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
        not in entity_state.attributes
    )
    assert (
        MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED
        not in entity_state.attributes
    )


async def test_no_source_or_volume_controls_when_off(
    hass: HomeAssistant, mock_samsung_tv: MockSamsungTV
) -> None:
    """Test source/volume/mute controls are withheld while the TV is off.

    A standby TV only accepts power-on over RS-232, so offering the other
    controls would only produce failed commands.
    """
    off_state = _default_state()
    off_state.power = False
    mock_samsung_tv.mock_state(off_state)
    await hass.async_block_till_done()

    entity_state = hass.states.get(ENTITY_ID)
    features = entity_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES]
    assert features & MediaPlayerEntityFeature.TURN_ON
    assert features & MediaPlayerEntityFeature.TURN_OFF
    assert not features & MediaPlayerEntityFeature.SELECT_SOURCE
    assert not features & MediaPlayerEntityFeature.VOLUME_SET
    assert not features & MediaPlayerEntityFeature.VOLUME_STEP
    assert not features & MediaPlayerEntityFeature.VOLUME_MUTE

    # Stale source/volume/mute attributes are cleared while off.
    assert MediaPlayerEntityStateAttribute.INPUT_SOURCE not in entity_state.attributes
    assert (
        MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
        not in entity_state.attributes
    )
    assert (
        MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED
        not in entity_state.attributes
    )


async def test_source_state_and_controls(
    hass: HomeAssistant, mock_samsung_tv: MockSamsungTV
) -> None:
    """Test source state and selection."""
    entity_state = hass.states.get(ENTITY_ID)
    assert (
        entity_state.attributes[MediaPlayerEntityStateAttribute.INPUT_SOURCE] == "hdmi1"
    )

    source_list = entity_state.attributes[
        MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST
    ]
    assert "hdmi1" in source_list
    assert "tv" in source_list
    assert source_list == sorted(source_list)

    state = _default_state()
    state.input_source = InputSource.HDMI2
    mock_samsung_tv.mock_state(state)
    await hass.async_block_till_done()

    assert (
        hass.states.get(ENTITY_ID).attributes[
            MediaPlayerEntityStateAttribute.INPUT_SOURCE
        ]
        == "hdmi2"
    )

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {TargetKey.ENTITY_ID: ENTITY_ID, MediaPlayerServiceArgument.SOURCE: "hdmi3"},
        blocking=True,
    )
    assert mock_samsung_tv.select_input_source.await_args == call(InputSource.HDMI3)


async def test_art_mode_source(
    hass: HomeAssistant, mock_samsung_tv: MockSamsungTV
) -> None:
    """Test Art Mode is exposed as a source on a Frame TV."""
    assert (
        "art_mode"
        in hass.states.get(ENTITY_ID).attributes[
            MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST
        ]
    )

    # The TV keeps reporting the last input source while in Art Mode.
    state = _default_state()
    state.art_mode = True
    mock_samsung_tv.mock_state(state)
    await hass.async_block_till_done()

    assert (
        hass.states.get(ENTITY_ID).attributes[
            MediaPlayerEntityStateAttribute.INPUT_SOURCE
        ]
        == "art_mode"
    )

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {TargetKey.ENTITY_ID: ENTITY_ID, MediaPlayerServiceArgument.SOURCE: "art_mode"},
        blocking=True,
    )
    assert mock_samsung_tv.set_art_mode.await_args == call(True)
    mock_samsung_tv.select_input_source.assert_not_awaited()


@pytest.mark.parametrize(
    "tv_model",
    [
        pytest.param(MODELS["h_series_2016"], id="h_series_2016"),
        pytest.param(None, id="no_model"),
    ],
)
async def test_no_art_mode_source_without_art_mode_model(hass: HomeAssistant) -> None:
    """Test Art Mode is not offered as a source on TVs without Art Mode."""
    assert (
        "art_mode"
        not in hass.states.get(ENTITY_ID).attributes[
            MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST
        ]
    )


@pytest.mark.parametrize(
    "exception",
    [
        CommandRejected("rejected"),
        SamsungTVError("unexpected response"),
        ConnectionError("connection lost"),
        TimeoutError,
    ],
)
async def test_command_error_raises(
    hass: HomeAssistant, mock_samsung_tv: MockSamsungTV, exception: Exception
) -> None:
    """Test library errors raised during an action surface as HomeAssistantError."""
    mock_samsung_tv.power_on.side_effect = exception

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.TURN_ON,
            {TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )


def test_input_source_translation_keys_cover_all_enum_members() -> None:
    """Test all input sources have a declared translation key."""
    assert set(INPUT_SOURCE_SAMSUNG_TO_HA) == set(InputSource)

    strings = load_json(Path("homeassistant/components/samsung_exlink/strings.json"))
    assert {*INPUT_SOURCE_SAMSUNG_TO_HA.values(), SOURCE_ART_MODE} == set(
        strings["entity"]["media_player"]["tv"]["state_attributes"]["source"]["state"]
    )
