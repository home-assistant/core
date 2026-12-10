"""Test different accessory types: Media Players."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.common import async_mock_service

from homeassistant.components.homekit.accessories import HomeDriver, get_accessory
from homeassistant.components.homekit.const import (
    ATTR_KEY_NAME,
    ATTR_VALUE,
    CHAR_CONFIGURED_NAME,
    CHAR_INPUT_SOURCE_TYPE,
    CHAR_NAME,
    CHAR_REMOTE_KEY,
    CONF_FEATURE_LIST,
    EVENT_HOMEKIT_TV_REMOTE_KEY_PRESSED,
    FEATURE_ON_OFF,
    FEATURE_PLAY_PAUSE,
    FEATURE_PLAY_STOP,
    FEATURE_TOGGLE_MUTE,
    KEY_ARROW_RIGHT,
    SERV_INPUT_SOURCE,
    SERV_SWITCH,
    TYPE_SET_TOP_BOX,
    TYPE_STREAMING_STICK,
    TYPE_TELEVISION,
)
from homeassistant.components.homekit.type_media_players import (
    MediaPlayer,
    ReceiverMediaPlayer,
    SetTopBoxMediaPlayer,
    StreamingStickMediaPlayer,
    TelevisionMediaPlayer,
)
from homeassistant.components.homekit.util import validate_entity_config
from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerDeviceClass,
    MediaPlayerEntityCapabilityAttribute,
    MediaPlayerEntityStateAttribute,
    MediaPlayerServiceArgument,
)
from homeassistant.const import (
    CONF_TYPE,
    EVENT_HOMEASSISTANT_START,
    STATE_IDLE,
    STATE_OFF,
    STATE_ON,
    STATE_PAUSED,
    STATE_PLAYING,
    STATE_STANDBY,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import CoreState, Event, HomeAssistant
from homeassistant.helpers import entity_registry as er


async def test_media_player_set_state(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test if accessory and HA are updated accordingly."""
    config = {
        CONF_FEATURE_LIST: {
            FEATURE_ON_OFF: None,
            FEATURE_PLAY_PAUSE: None,
            FEATURE_PLAY_STOP: None,
            FEATURE_TOGGLE_MUTE: None,
        }
    }
    entity_id = "media_player.test"
    base_attrs = {
        EntityStateAttribute.SUPPORTED_FEATURES: 20873,
        MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED: False,
    }

    hass.states.async_set(
        entity_id,
        None,
        base_attrs,
    )
    await hass.async_block_till_done()
    acc = MediaPlayer(hass, hk_driver, "MediaPlayer", entity_id, 2, config)
    acc.run()
    await hass.async_block_till_done()

    assert acc.aid == 2
    assert acc.category == 8  # Switch

    switch_service = acc.get_service(SERV_SWITCH)
    configured_name_char = switch_service.get_characteristic(CHAR_CONFIGURED_NAME)
    assert configured_name_char.value == "Power"

    assert acc.chars[FEATURE_ON_OFF].value is False
    assert acc.chars[FEATURE_PLAY_PAUSE].value is False
    assert acc.chars[FEATURE_PLAY_STOP].value is False
    assert acc.chars[FEATURE_TOGGLE_MUTE].value is False

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {**base_attrs, MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED: True},
    )
    await hass.async_block_till_done()
    assert acc.chars[FEATURE_ON_OFF].value is True
    assert acc.chars[FEATURE_TOGGLE_MUTE].value is True

    hass.states.async_set(entity_id, STATE_OFF, base_attrs)
    await hass.async_block_till_done()
    assert acc.chars[FEATURE_ON_OFF].value is False

    hass.states.async_set(entity_id, STATE_ON, base_attrs)
    await hass.async_block_till_done()
    assert acc.chars[FEATURE_ON_OFF].value is True

    hass.states.async_set(entity_id, STATE_STANDBY, base_attrs)
    await hass.async_block_till_done()
    assert acc.chars[FEATURE_ON_OFF].value is False

    hass.states.async_set(entity_id, STATE_PLAYING, base_attrs)
    await hass.async_block_till_done()
    assert acc.chars[FEATURE_PLAY_PAUSE].value is True
    assert acc.chars[FEATURE_PLAY_STOP].value is True

    hass.states.async_set(entity_id, STATE_PAUSED, base_attrs)
    await hass.async_block_till_done()
    assert acc.chars[FEATURE_PLAY_PAUSE].value is False

    hass.states.async_set(entity_id, STATE_IDLE, base_attrs)
    await hass.async_block_till_done()
    assert acc.chars[FEATURE_PLAY_STOP].value is False

    # Set from HomeKit
    call_turn_on = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, "turn_on")
    call_turn_off = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, "turn_off")
    call_media_play = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, "media_play")
    call_media_pause = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, "media_pause")
    call_media_stop = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, "media_stop")
    call_toggle_mute = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, "volume_mute")

    acc.chars[FEATURE_ON_OFF].client_update_value(True)
    await hass.async_block_till_done()
    assert call_turn_on
    assert call_turn_on[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] is None

    acc.chars[FEATURE_ON_OFF].client_update_value(False)
    await hass.async_block_till_done()
    assert call_turn_off
    assert call_turn_off[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] is None

    acc.chars[FEATURE_PLAY_PAUSE].client_update_value(True)
    await hass.async_block_till_done()
    assert call_media_play
    assert call_media_play[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 3
    assert events[-1].data[ATTR_VALUE] is None

    acc.chars[FEATURE_PLAY_PAUSE].client_update_value(False)
    await hass.async_block_till_done()
    assert call_media_pause
    assert call_media_pause[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 4
    assert events[-1].data[ATTR_VALUE] is None

    acc.chars[FEATURE_PLAY_STOP].client_update_value(True)
    await hass.async_block_till_done()
    assert call_media_play
    assert call_media_play[1].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 5
    assert events[-1].data[ATTR_VALUE] is None

    acc.chars[FEATURE_PLAY_STOP].client_update_value(False)
    await hass.async_block_till_done()
    assert call_media_stop
    assert call_media_stop[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 6
    assert events[-1].data[ATTR_VALUE] is None

    acc.chars[FEATURE_TOGGLE_MUTE].client_update_value(True)
    await hass.async_block_till_done()
    assert call_toggle_mute
    assert call_toggle_mute[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_toggle_mute[0].data[MediaPlayerServiceArgument.IS_VOLUME_MUTED] is True
    assert len(events) == 7
    assert events[-1].data[ATTR_VALUE] is None

    acc.chars[FEATURE_TOGGLE_MUTE].client_update_value(False)
    await hass.async_block_till_done()
    assert call_toggle_mute
    assert call_toggle_mute[1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_toggle_mute[1].data[MediaPlayerServiceArgument.IS_VOLUME_MUTED] is False
    assert len(events) == 8
    assert events[-1].data[ATTR_VALUE] is None


async def test_media_player_television(
    hass: HomeAssistant,
    hk_driver,
    events: list[Event],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test if television accessory and HA are updated accordingly."""
    entity_id = "media_player.television"

    # Supports 'select_source', 'volume_step', 'turn_on', 'turn_off',
    #       'volume_mute', 'volume_set', 'pause'
    base_attrs = {
        EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.TV,
        EntityStateAttribute.SUPPORTED_FEATURES: 3469,
        MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED: False,
        MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST: [
            "HDMI 1",
            "HDMI 2",
            "HDMI 3",
            "HDMI 4",
        ],
    }
    hass.states.async_set(
        entity_id,
        None,
        base_attrs,
    )
    await hass.async_block_till_done()
    acc = TelevisionMediaPlayer(hass, hk_driver, "MediaPlayer", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    assert acc.aid == 2
    assert acc.category == 31  # Television

    assert acc.char_active.value == 0
    assert acc.char_remote_key.value == 0
    assert acc.char_input_source.value == 0
    assert acc.char_mute.value is False

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {**base_attrs, MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED: True},
    )
    await hass.async_block_till_done()
    assert acc.char_active.value == 1
    assert acc.char_mute.value is True

    hass.states.async_set(entity_id, STATE_OFF, base_attrs)
    await hass.async_block_till_done()
    assert acc.char_active.value == 0

    hass.states.async_set(entity_id, STATE_ON, base_attrs)
    await hass.async_block_till_done()
    assert acc.char_active.value == 1

    hass.states.async_set(entity_id, STATE_STANDBY, base_attrs)
    await hass.async_block_till_done()
    assert acc.char_active.value == 0

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {**base_attrs, MediaPlayerEntityStateAttribute.INPUT_SOURCE: "HDMI 2"},
    )
    await hass.async_block_till_done()
    assert acc.char_input_source.value == 1

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {**base_attrs, MediaPlayerEntityStateAttribute.INPUT_SOURCE: "HDMI 3"},
    )
    await hass.async_block_till_done()
    assert acc.char_input_source.value == 2

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {**base_attrs, MediaPlayerEntityStateAttribute.INPUT_SOURCE: "HDMI 5"},
    )
    await hass.async_block_till_done()
    assert acc.char_input_source.value == 0
    assert caplog.records[-2].levelname == "DEBUG"

    # Set from HomeKit
    call_turn_on = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, "turn_on")
    call_turn_off = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, "turn_off")
    call_media_play = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, "media_play")
    call_media_pause = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, "media_pause")
    call_media_play_pause = async_mock_service(
        hass, MEDIA_PLAYER_DOMAIN, "media_play_pause"
    )
    call_toggle_mute = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, "volume_mute")
    call_select_source = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, "select_source")
    call_volume_up = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, "volume_up")
    call_volume_down = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, "volume_down")
    call_volume_set = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, "volume_set")

    acc.char_active.client_update_value(1)
    await hass.async_block_till_done()
    assert call_turn_on
    assert call_turn_on[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] is None

    acc.char_active.client_update_value(0)
    await hass.async_block_till_done()
    assert call_turn_off
    assert call_turn_off[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] is None

    acc.char_remote_key.client_update_value(11)
    await hass.async_block_till_done()
    assert call_media_play_pause
    assert call_media_play_pause[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 3
    assert events[-1].data[ATTR_VALUE] is None

    hass.states.async_set(entity_id, STATE_PLAYING)
    await hass.async_block_till_done()
    acc.char_remote_key.client_update_value(11)
    await hass.async_block_till_done()
    assert call_media_pause
    assert call_media_pause[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 4
    assert events[-1].data[ATTR_VALUE] is None

    acc.char_remote_key.client_update_value(10)
    await hass.async_block_till_done()
    assert len(events) == 4
    assert events[-1].data[ATTR_VALUE] is None

    hass.states.async_set(entity_id, STATE_PAUSED)
    await hass.async_block_till_done()
    acc.char_remote_key.client_update_value(11)
    await hass.async_block_till_done()
    assert call_media_play
    assert call_media_play[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 5
    assert events[-1].data[ATTR_VALUE] is None

    acc.char_mute.client_update_value(True)
    await hass.async_block_till_done()
    assert call_toggle_mute
    assert call_toggle_mute[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_toggle_mute[0].data[MediaPlayerServiceArgument.IS_VOLUME_MUTED] is True
    assert len(events) == 6
    assert events[-1].data[ATTR_VALUE] is None

    acc.char_mute.client_update_value(False)
    await hass.async_block_till_done()
    assert call_toggle_mute
    assert call_toggle_mute[1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_toggle_mute[1].data[MediaPlayerServiceArgument.IS_VOLUME_MUTED] is False
    assert len(events) == 7
    assert events[-1].data[ATTR_VALUE] is None

    acc.char_input_source.client_update_value(1)
    await hass.async_block_till_done()
    assert call_select_source
    assert call_select_source[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_select_source[0].data[MediaPlayerServiceArgument.SOURCE] == "HDMI 2"
    assert len(events) == 8
    assert events[-1].data[ATTR_VALUE] is None

    acc.char_volume_selector.client_update_value(0)
    await hass.async_block_till_done()
    assert call_volume_up
    assert call_volume_up[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 9
    assert events[-1].data[ATTR_VALUE] is None

    acc.char_volume_selector.client_update_value(1)
    await hass.async_block_till_done()
    assert call_volume_down
    assert call_volume_down[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 10
    assert events[-1].data[ATTR_VALUE] is None

    acc.char_volume.client_update_value(20)
    await hass.async_block_till_done()
    assert call_volume_set[0]
    assert call_volume_set[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_volume_set[0].data[MediaPlayerServiceArgument.VOLUME_LEVEL] == 20
    assert len(events) == 11
    assert events[-1].data[ATTR_VALUE] is None

    events = []

    def listener(event):
        events.append(event)

    hass.bus.async_listen(EVENT_HOMEKIT_TV_REMOTE_KEY_PRESSED, listener)

    with pytest.raises(ValueError):
        acc.char_remote_key.client_update_value(20)

    acc.char_remote_key.client_update_value(7)
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data[ATTR_KEY_NAME] == KEY_ARROW_RIGHT


async def test_media_player_television_basic(
    hass: HomeAssistant, hk_driver, caplog: pytest.LogCaptureFixture
) -> None:
    """Test if basic television accessory and HA are updated accordingly."""
    entity_id = "media_player.television"
    base_attrs = {
        EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.TV,
        EntityStateAttribute.SUPPORTED_FEATURES: 384,
    }
    # Supports turn_on', 'turn_off'
    hass.states.async_set(
        entity_id,
        None,
        base_attrs,
    )
    await hass.async_block_till_done()
    acc = TelevisionMediaPlayer(hass, hk_driver, "MediaPlayer", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    assert acc.chars_tv == [CHAR_REMOTE_KEY]
    assert acc.chars_speaker == []
    assert acc.support_select_source is False

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {**base_attrs, MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED: True},
    )
    await hass.async_block_till_done()
    assert acc.char_active.value == 1

    hass.states.async_set(entity_id, STATE_OFF, base_attrs)
    await hass.async_block_till_done()
    assert acc.char_active.value == 0

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {**base_attrs, MediaPlayerEntityStateAttribute.INPUT_SOURCE: "HDMI 3"},
    )
    await hass.async_block_till_done()
    assert acc.char_active.value == 1

    assert not caplog.messages or "Error" not in caplog.messages[-1]


async def test_media_player_television_supports_source_select_no_sources(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test if basic tv that supports source select but is missing a source list."""
    entity_id = "media_player.television"

    # Supports turn_on', 'turn_off'
    hass.states.async_set(
        entity_id,
        None,
        {
            EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.TV,
            EntityStateAttribute.SUPPORTED_FEATURES: 3469,
        },
    )
    await hass.async_block_till_done()
    acc = TelevisionMediaPlayer(hass, hk_driver, "MediaPlayer", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    assert acc.support_select_source is False


async def test_tv_restore(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, hk_driver
) -> None:
    """Test setting up an entity from state in the event registry."""
    hass.set_state(CoreState.not_running)

    entity_registry.async_get_or_create(
        "media_player",
        "generic",
        "1234",
        suggested_object_id="simple",
        original_device_class=MediaPlayerDeviceClass.TV,
    )
    entity_registry.async_get_or_create(
        "media_player",
        "generic",
        "9012",
        suggested_object_id="all_info_set",
        capabilities={
            MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST: [
                "HDMI 1",
                "HDMI 2",
                "HDMI 3",
                "HDMI 4",
            ],
        },
        supported_features=3469,
        original_device_class=MediaPlayerDeviceClass.TV,
    )

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START, {})
    await hass.async_block_till_done()

    acc = TelevisionMediaPlayer(
        hass, hk_driver, "MediaPlayer", "media_player.simple", 2, None
    )
    assert acc.category == 31
    assert acc.chars_tv == [CHAR_REMOTE_KEY]
    assert acc.chars_speaker == []
    assert acc.support_select_source is False
    assert not hasattr(acc, "char_input_source")

    acc = TelevisionMediaPlayer(
        hass, hk_driver, "MediaPlayer", "media_player.all_info_set", 3, None
    )
    assert acc.category == 31
    assert acc.chars_tv == [CHAR_REMOTE_KEY]
    assert acc.chars_speaker == [
        "Name",
        "Active",
        "VolumeControlType",
        "VolumeSelector",
        "Volume",
    ]
    assert acc.support_select_source is True
    assert acc.char_input_source is not None


async def test_media_player_television_max_sources(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test if television accessory that reaches the maximum number of sources."""
    entity_id = "media_player.television"
    sources = [f"HDMI {i}" for i in range(1, 101)]
    hass.states.async_set(
        entity_id,
        None,
        {
            EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.TV,
            EntityStateAttribute.SUPPORTED_FEATURES: 3469,
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED: False,
            MediaPlayerEntityStateAttribute.INPUT_SOURCE: "HDMI 3",
            MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST: sources,
        },
    )
    await hass.async_block_till_done()
    acc = TelevisionMediaPlayer(hass, hk_driver, "MediaPlayer", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    assert acc.aid == 2
    assert acc.category == 31  # Television

    assert acc.char_active.value == 0
    assert acc.char_remote_key.value == 0
    assert acc.char_input_source.value == 2
    assert acc.char_mute.value is False

    hass.states.async_set(
        entity_id,
        None,
        {
            EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.TV,
            EntityStateAttribute.SUPPORTED_FEATURES: 3469,
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED: False,
            MediaPlayerEntityStateAttribute.INPUT_SOURCE: "HDMI 90",
            MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST: sources,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_input_source.value == 89

    hass.states.async_set(
        entity_id,
        None,
        {
            EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.TV,
            EntityStateAttribute.SUPPORTED_FEATURES: 3469,
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED: False,
            MediaPlayerEntityStateAttribute.INPUT_SOURCE: "HDMI 91",
            MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST: sources,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_input_source.value == 0


async def test_media_player_television_duplicate_sources(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test if television accessory with duplicate sources."""
    entity_id = "media_player.television"
    sources = ["MUSIC", "HDMI", "SCREEN MIRRORING", "HDMI", "MUSIC"]
    hass.states.async_set(
        entity_id,
        None,
        {
            EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.TV,
            EntityStateAttribute.SUPPORTED_FEATURES: 3469,
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED: False,
            MediaPlayerEntityStateAttribute.INPUT_SOURCE: "HDMI",
            MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST: sources,
        },
    )
    await hass.async_block_till_done()
    acc = TelevisionMediaPlayer(hass, hk_driver, "MediaPlayer", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    assert acc.aid == 2
    assert acc.category == 31  # Television

    assert acc.char_active.value == 0
    assert acc.char_remote_key.value == 0
    assert acc.char_input_source.value == 1
    assert acc.char_mute.value is False

    hass.states.async_set(
        entity_id,
        None,
        {
            EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.TV,
            EntityStateAttribute.SUPPORTED_FEATURES: 3469,
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED: False,
            MediaPlayerEntityStateAttribute.INPUT_SOURCE: "MUSIC",
            MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST: sources,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_input_source.value == 0


async def test_media_player_television_unsafe_chars(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test if television accessory with unsafe characters."""
    entity_id = "media_player.television"
    sources = ["MUSIC", "HDMI 3/ARC", "SCREEN MIRRORING", "HDMI 2/MHL", "HDMI", "MUSIC"]
    hass.states.async_set(
        entity_id,
        None,
        {
            EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.TV,
            EntityStateAttribute.SUPPORTED_FEATURES: 3469,
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED: False,
            MediaPlayerEntityStateAttribute.INPUT_SOURCE: "HDMI 2/MHL",
            MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST: sources,
        },
    )
    await hass.async_block_till_done()
    acc = TelevisionMediaPlayer(hass, hk_driver, "MediaPlayer", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    assert acc.aid == 2
    assert acc.category == 31  # Television

    assert acc.char_active.value == 0
    assert acc.char_remote_key.value == 0
    assert acc.char_input_source.value == 3
    assert acc.char_mute.value is False

    hass.states.async_set(
        entity_id,
        None,
        {
            EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.TV,
            EntityStateAttribute.SUPPORTED_FEATURES: 3469,
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED: False,
            MediaPlayerEntityStateAttribute.INPUT_SOURCE: "HDMI 3/ARC",
            MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST: sources,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_input_source.value == 1

    call_select_source = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, "select_source")

    acc.char_input_source.client_update_value(3)
    await hass.async_block_till_done()
    assert call_select_source
    assert call_select_source[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_select_source[0].data[MediaPlayerServiceArgument.SOURCE] == "HDMI 2/MHL"
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] is None

    assert acc.char_input_source.value == 3

    acc.char_input_source.client_update_value(4)
    await hass.async_block_till_done()
    assert call_select_source
    assert call_select_source[1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_select_source[1].data[MediaPlayerServiceArgument.SOURCE] == "HDMI"
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] is None

    assert acc.char_input_source.value == 4


async def test_media_player_receiver(
    hass: HomeAssistant, hk_driver: HomeDriver, caplog: pytest.LogCaptureFixture
) -> None:
    """Test if television accessory with unsafe characters."""
    entity_id = "media_player.receiver"
    sources = ["MUSIC", "HDMI 3/ARC", "SCREEN MIRRORING", "HDMI 2/MHL", "HDMI", "MUSIC"]
    hass.states.async_set(
        entity_id,
        None,
        {
            EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.TV,
            EntityStateAttribute.SUPPORTED_FEATURES: 3469,
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED: False,
            MediaPlayerEntityStateAttribute.INPUT_SOURCE: "HDMI 2/MHL",
            MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST: sources,
        },
    )
    await hass.async_block_till_done()
    acc = ReceiverMediaPlayer(hass, hk_driver, "MediaPlayer", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    assert acc.aid == 2
    assert acc.category == 34  # Receiver


@pytest.mark.parametrize(
    ("device_class", "entity_config", "accessory_type", "category"),
    [
        (MediaPlayerDeviceClass.TV, {}, TelevisionMediaPlayer, 31),
        (
            MediaPlayerDeviceClass.TV,
            {CONF_TYPE: TYPE_TELEVISION},
            TelevisionMediaPlayer,
            31,
        ),
        (
            MediaPlayerDeviceClass.TV,
            {CONF_TYPE: TYPE_SET_TOP_BOX},
            SetTopBoxMediaPlayer,
            35,  # TV Set-Top Box
        ),
        (
            MediaPlayerDeviceClass.PROJECTOR,
            {CONF_TYPE: TYPE_SET_TOP_BOX},
            SetTopBoxMediaPlayer,
            35,
        ),
        (
            MediaPlayerDeviceClass.TV,
            {CONF_TYPE: TYPE_STREAMING_STICK},
            StreamingStickMediaPlayer,
            36,  # TV Streaming Stick
        ),
        (
            MediaPlayerDeviceClass.RECEIVER,
            {CONF_TYPE: TYPE_SET_TOP_BOX},
            ReceiverMediaPlayer,
            34,  # Receiver, the type is ignored
        ),
    ],
)
async def test_media_player_type_sets_category(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    device_class: MediaPlayerDeviceClass,
    entity_config: dict[str, str],
    accessory_type: type[TelevisionMediaPlayer],
    category: int,
) -> None:
    """Test the type option sets the category of a television accessory."""
    entity_id = "media_player.living_room"
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            EntityStateAttribute.DEVICE_CLASS: device_class,
            EntityStateAttribute.SUPPORTED_FEATURES: 3469,
            MediaPlayerEntityStateAttribute.INPUT_SOURCE: "HDMI 2",
            MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST: [
                "HDMI 1",
                "HDMI 2",
            ],
        },
    )
    await hass.async_block_till_done()
    config = validate_entity_config({entity_id: entity_config})[entity_id]
    acc = get_accessory(hass, hk_driver, hass.states.get(entity_id), 2, config)
    acc.run()
    await hass.async_block_till_done()

    assert type(acc) is accessory_type
    assert acc.category == category
    assert acc.char_active.value == 1
    assert acc.char_input_source.value == 1


def _television_attrs(sources: list[str], source: str) -> dict[str, object]:
    """Return the attributes of a television with the given sources."""
    return {
        EntityStateAttribute.DEVICE_CLASS: MediaPlayerDeviceClass.TV,
        EntityStateAttribute.SUPPORTED_FEATURES: 3469,
        MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST: sources,
        MediaPlayerEntityStateAttribute.INPUT_SOURCE: source,
    }


async def _create_television(
    hass: HomeAssistant, hk_driver: HomeDriver, sources: list[str], source: str
) -> TelevisionMediaPlayer:
    """Create and start a television with the given sources."""
    entity_id = "media_player.game_console"
    hass.states.async_set(entity_id, STATE_ON, _television_attrs(sources, source))
    await hass.async_block_till_done()
    acc = TelevisionMediaPlayer(hass, hk_driver, "MediaPlayer", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()
    return acc


def _set_sources(
    hass: HomeAssistant,
    acc: TelevisionMediaPlayer,
    sources: list[str],
    source: str,
    state: str = STATE_ON,
) -> None:
    """Set the source list and current source of the television."""
    hass.states.async_set(acc.entity_id, state, _television_attrs(sources, source))


def _input_chars(acc: TelevisionMediaPlayer, char: str) -> list[object]:
    """Return a characteristic value of each Input Source service, in order."""
    return [
        serv.get_characteristic(char).value
        for serv in acc.services
        if serv.display_name == SERV_INPUT_SOURCE
    ]


def _input_iids(acc: TelevisionMediaPlayer) -> list[list[int]]:
    """Return the IIDs of each Input Source service and its characteristics, in order."""
    return [
        [acc.iid_manager.get_iid(serv)]
        + [acc.iid_manager.get_iid(char) for char in serv.characteristics]
        for serv in acc.services
        if serv.display_name == SERV_INPUT_SOURCE
    ]


@pytest.mark.parametrize(
    "sources",
    [["HDMI 1", "Game B"], ["Game A", "HDMI 1"]],
    ids=["renamed", "reordered"],
)
async def test_media_player_television_input_iids_kept_after_rebuild(
    hass: HomeAssistant, hk_driver: HomeDriver, sources: list[str]
) -> None:
    """Test inputs updated in place keep their IIDs when the accessory is rebuilt."""
    acc = await _create_television(hass, hk_driver, ["HDMI 1", "Game A"], "Game A")
    iids = dict(zip(acc.sources, _input_iids(acc), strict=True))

    _set_sources(hass, acc, sources, sources[-1])
    await hass.async_block_till_done()
    rebuilt = TelevisionMediaPlayer(
        hass, hk_driver, "MediaPlayer", acc.entity_id, 2, None
    )

    # A source keeps its input; a renamed source takes over the input it replaced
    expected = {source: iids.get(source, iids["Game A"]) for source in sources}
    assert dict(zip(acc.sources, _input_iids(acc), strict=True)) == expected
    assert dict(zip(rebuilt.sources, _input_iids(rebuilt), strict=True)) == expected


async def test_media_player_television_sources_renamed_in_place(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a renamed source renames its input instead of rebuilding the accessory."""
    acc = await _create_television(hass, hk_driver, ["HDMI 1", "Game A"], "Game A")

    with patch.object(acc, "async_reload") as mock_reload:
        _set_sources(hass, acc, ["HDMI 1", "Game B"], "Game B")
        await hass.async_block_till_done()

    assert not mock_reload.called
    assert _input_chars(acc, CHAR_CONFIGURED_NAME) == ["HDMI 1", "Game B"]
    assert _input_chars(acc, CHAR_NAME) == ["HDMI 1", "Game B"]
    assert acc.char_input_source.value == 1

    call_select_source = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, "select_source")
    acc.char_input_source.client_update_value(1)
    await hass.async_block_till_done()
    assert call_select_source[-1].data[MediaPlayerServiceArgument.SOURCE] == "Game B"


async def test_media_player_television_renamed_source_type(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test the input source type follows the new name of a source."""
    acc = await _create_television(hass, hk_driver, ["HDMI 1", "Game"], "Game")
    assert _input_chars(acc, CHAR_INPUT_SOURCE_TYPE) == [3, 0]

    _set_sources(hass, acc, ["Netflix", "HDMI 2"], "HDMI 2")
    await hass.async_block_till_done()

    assert _input_chars(acc, CHAR_INPUT_SOURCE_TYPE) == [0, 3]


async def test_media_player_television_sources_count_changed(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a new number of sources rebuilds the accessory once.

    Until it is rebuilt, the accessory keeps its current input.
    """
    acc = await _create_television(hass, hk_driver, ["HDMI 1", "Game A"], "Game A")

    with patch.object(acc, "async_reload") as mock_reload:
        _set_sources(hass, acc, ["HDMI 1", "Game A", "Game B"], "Game B")
        await hass.async_block_till_done()
        assert acc.char_input_source.value == 1
        _set_sources(hass, acc, ["HDMI 1", "Game A", "Game B"], "Game A")
        await hass.async_block_till_done()

    assert mock_reload.call_count == 1


async def test_media_player_television_sources_renamed_while_unavailable(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test sources renamed while the television was unavailable are renamed."""
    acc = await _create_television(hass, hk_driver, ["HDMI 1", "Game A"], "Game A")

    _set_sources(hass, acc, ["HDMI 1", "Game A"], "Game A", state=STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    with patch.object(acc, "async_reload") as mock_reload:
        _set_sources(hass, acc, ["HDMI 1", "Game B"], "Game B")
        await hass.async_block_till_done()

    assert not mock_reload.called
    assert _input_chars(acc, CHAR_CONFIGURED_NAME) == ["HDMI 1", "Game B"]
    assert acc.char_input_source.value == 1


async def test_media_player_television_sources_added_to_tv_without_sources(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a television that starts without sources rebuilds once it has some."""
    acc = await _create_television(hass, hk_driver, [], "")
    assert acc.support_select_source is False

    with patch.object(acc, "async_reload") as mock_reload:
        _set_sources(hass, acc, ["HDMI 1"], "HDMI 1")
        await hass.async_block_till_done()

    assert mock_reload.called


async def test_media_player_television_select_source_while_rebuild_pending(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test selecting a shown input still works until the accessory is rebuilt."""
    acc = await _create_television(hass, hk_driver, ["HDMI 1", "Game A"], "Game A")
    call_select_source = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, "select_source")

    with patch.object(acc, "async_reload"):
        _set_sources(hass, acc, ["HDMI 1", "Game C", "Game D"], "Game C")
        await hass.async_block_till_done()
        acc.char_input_source.client_update_value(1)
        await hass.async_block_till_done()

    assert call_select_source[-1].data[MediaPlayerServiceArgument.SOURCE] == "Game A"


async def test_media_player_television_sources_reordered(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test reordered sources keep their inputs."""
    acc = await _create_television(hass, hk_driver, ["HDMI 1", "Game A"], "Game A")

    with patch.object(acc, "async_reload") as mock_reload:
        _set_sources(hass, acc, ["Game A", "HDMI 1"], "HDMI 1")
        await hass.async_block_till_done()

    assert not mock_reload.called
    assert _input_chars(acc, CHAR_CONFIGURED_NAME) == ["HDMI 1", "Game A"]
    assert _input_chars(acc, CHAR_INPUT_SOURCE_TYPE) == [3, 0]
    assert acc.char_input_source.value == 0


async def test_media_player_television_sources_renamed_in_list_order(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test new sources take over the inputs of the sources that are gone, in order."""
    acc = await _create_television(
        hass, hk_driver, ["HDMI 1", "Game A", "Game B"], "HDMI 1"
    )

    with patch.object(acc, "async_reload") as mock_reload:
        _set_sources(hass, acc, ["Game D", "HDMI 1", "Game C"], "Game C")
        await hass.async_block_till_done()

    assert not mock_reload.called
    assert _input_chars(acc, CHAR_CONFIGURED_NAME) == ["HDMI 1", "Game D", "Game C"]
    assert acc.char_input_source.value == 2


async def test_media_player_television_current_source_renamed_away(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a current source missing from the renamed sources selects input 0."""
    acc = await _create_television(hass, hk_driver, ["HDMI 1", "Game A"], "Game A")

    _set_sources(hass, acc, ["HDMI 1", "Game B"], "Game C")
    await hass.async_block_till_done()

    assert _input_chars(acc, CHAR_CONFIGURED_NAME) == ["HDMI 1", "Game B"]
    assert acc.char_input_source.value == 0


@pytest.mark.parametrize(
    "sources",
    [
        pytest.param([], id="no_sources"),
        pytest.param(["HDMI 1", "Game A", "Game B"], id="more_sources"),
    ],
)
async def test_media_player_television_sources_count_changed_while_unavailable(
    hass: HomeAssistant, hk_driver: HomeDriver, sources: list[str]
) -> None:
    """Test a new number of sources seen after unavailable rebuilds the accessory."""
    acc = await _create_television(hass, hk_driver, ["HDMI 1", "Game A"], "Game A")

    _set_sources(hass, acc, ["HDMI 1", "Game A"], "Game A", state=STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    with patch.object(acc, "async_reload") as mock_reload:
        _set_sources(hass, acc, sources, "")
        await hass.async_block_till_done()

    assert mock_reload.call_count == 1
