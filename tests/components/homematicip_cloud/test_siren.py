"""Tests for HomematicIP Cloud siren."""

import json

from homeassistant.components.siren import (
    SirenEntityCapabilityAttribute,
    SirenEntityFeature,
    SirenServiceArgument,
)
from homeassistant.const import STATE_OFF, EntityStateAttribute
from homeassistant.core import HomeAssistant

from .helper import (
    FIXTURE_DATA,
    HomeFactory,
    async_manipulate_test_data,
    get_and_check_entity_basics,
)


async def test_hmip_mp3_siren(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipMP3Siren (HmIP-MP3P)."""
    entity_id = "siren.kombisignalmelder_siren"
    entity_name = "Kombisignalmelder Siren"
    device_model = "HmIP-MP3P"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Kombisignalmelder"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    # Fixture has playingFileActive=false
    assert ha_state.state == STATE_OFF
    assert ha_state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] == (
        SirenEntityFeature.TURN_ON
        | SirenEntityFeature.TURN_OFF
        | SirenEntityFeature.TONES
        | SirenEntityFeature.VOLUME_SET
    )
    assert (
        len(ha_state.attributes[SirenEntityCapabilityAttribute.AVAILABLE_TONES]) == 253
    )

    functional_channel = hmip_device.functionalChannels[1]
    service_call_counter = len(functional_channel.mock_calls)

    # Test turn_on with tone and volume
    await hass.services.async_call(
        "siren",
        "turn_on",
        {
            "entity_id": entity_id,
            SirenServiceArgument.TONE: 5,
            SirenServiceArgument.VOLUME_LEVEL: 0.6,
        },
        blocking=True,
    )
    assert functional_channel.mock_calls[-1][0] == "set_sound_file_volume_level_async"
    assert functional_channel.mock_calls[-1][2] == {
        "sound_file": "SOUNDFILE_005",
        "volume_level": 0.6,
    }
    assert len(functional_channel.mock_calls) == service_call_counter + 1

    # Test turn_on with internal sound (tone=0)
    await hass.services.async_call(
        "siren",
        "turn_on",
        {"entity_id": entity_id, SirenServiceArgument.TONE: 0},
        blocking=True,
    )
    assert functional_channel.mock_calls[-1][2] == {
        "sound_file": "INTERNAL_SOUNDFILE",
        "volume_level": 1.0,
    }
    assert len(functional_channel.mock_calls) == service_call_counter + 2

    # Test turn_off
    await hass.services.async_call(
        "siren",
        "turn_off",
        {"entity_id": entity_id},
        blocking=True,
    )
    assert functional_channel.mock_calls[-1][0] == "stop_sound_async"
    assert len(functional_channel.mock_calls) == service_call_counter + 3

    # Test state update when playing
    await async_manipulate_test_data(
        hass, hmip_device, "playingFileActive", True, channel=1
    )
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == "on"


async def test_hmip_mp3_siren_unknown_device_type(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test a device type the library does not know gets the siren of its channel."""
    device_data = json.loads(FIXTURE_DATA)["devices"]["3014F7110000000000000MP3"]
    device_data.update(id="3014F711000000000000UNKN", label="Unknown", type="NEW")
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Unknown"], extra_devices=[device_data]
    )
    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, "siren.unknown_siren", "Unknown Siren", "HmIP-MP3P"
    )
    assert ha_state.state == STATE_OFF

    await async_manipulate_test_data(
        hass, hmip_device, "playingFileActive", True, channel=1
    )
    assert hass.states.get("siren.unknown_siren").state == "on"
