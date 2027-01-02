"""Test the MusicCast sensor entities."""

from unittest.mock import MagicMock, patch

from aiomusiccast.features import DeviceFeature, ZoneFeature
from aiomusiccast.musiccast_data import MusicCastSignalInfo
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.yamaha_musiccast.const import DEFAULT_ZONE
from homeassistant.components.yamaha_musiccast.coordinator import SCAN_INTERVAL
from homeassistant.const import STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import TEST_ZONE


@pytest.fixture
def sensor_device(mock_musiccast_device: MagicMock) -> MagicMock:
    """Give the device a Wi-Fi connection and both zones signal info."""
    mock_musiccast_device.features |= DeviceFeature.WIRELESS_LAN
    mock_musiccast_device.data.wlan_strength = 74
    main_zone = mock_musiccast_device.data.zones[DEFAULT_ZONE]
    main_zone.features |= ZoneFeature.SIGNAL_INFO
    main_zone.signal_info = MusicCastSignalInfo(
        format="PCM", sample_rate="48 kHz", bit_depth="24 bit", bitrate=0
    )
    sub_zone = mock_musiccast_device.data.zones[TEST_ZONE]
    sub_zone.features |= ZoneFeature.SIGNAL_INFO
    sub_zone.signal_info = MusicCastSignalInfo(
        format="MP3", sample_rate="44.1 kHz", bitrate=128
    )
    return mock_musiccast_device


@pytest.mark.usefixtures("sensor_device", "entity_registry_enabled_by_default")
async def test_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the sensor entities."""
    mock_config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.yamaha_musiccast.PLATFORMS", [Platform.SENSOR]
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("mock_musiccast_device")
async def test_no_sensors_without_features(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a wired device without signal info has no sensors."""
    mock_config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.yamaha_musiccast.PLATFORMS", [Platform.SENSOR]
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert not er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )


@pytest.mark.parametrize(
    "signal_info",
    [
        pytest.param(None, id="no_signal_info"),
        pytest.param(MusicCastSignalInfo(format=None), id="no_format"),
        pytest.param(MusicCastSignalInfo(format="---"), id="no_signal"),
    ],
)
async def test_audio_format_unknown(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    sensor_device: MagicMock,
    mock_config_entry: MockConfigEntry,
    signal_info: MusicCastSignalInfo | None,
) -> None:
    """Test the audio format becomes unknown when the signal is gone."""
    mock_config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.yamaha_musiccast.PLATFORMS", [Platform.SENSOR]
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    entity_id = "sensor.main_audio_format"
    assert (state := hass.states.get(entity_id))
    assert state.state == "PCM"

    sensor_device.data.zones[DEFAULT_ZONE].signal_info = signal_info
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("signal_info", "sample_rate", "bit_depth", "bitrate"),
    [
        pytest.param(
            MusicCastSignalInfo(
                format="PCM", sample_rate="44.1 kHz", bit_depth="16 bit", bitrate=1411
            ),
            "44.1",
            "16",
            "1411",
            id="all_values",
        ),
        pytest.param(
            MusicCastSignalInfo(format="DSD", sample_rate="2.8 MHz"),
            "2800.0",
            STATE_UNKNOWN,
            STATE_UNKNOWN,
            id="other_unit",
        ),
        pytest.param(
            None, STATE_UNKNOWN, STATE_UNKNOWN, STATE_UNKNOWN, id="no_signal_info"
        ),
        pytest.param(
            MusicCastSignalInfo(
                format="---", sample_rate="---", bit_depth="---", bitrate=0
            ),
            STATE_UNKNOWN,
            STATE_UNKNOWN,
            STATE_UNKNOWN,
            id="no_signal",
        ),
        pytest.param(
            MusicCastSignalInfo(sample_rate="44.1 kilo"),
            STATE_UNKNOWN,
            STATE_UNKNOWN,
            STATE_UNKNOWN,
            id="unknown_unit",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_signal_values(
    hass: HomeAssistant,
    sensor_device: MagicMock,
    mock_config_entry: MockConfigEntry,
    signal_info: MusicCastSignalInfo | None,
    sample_rate: str,
    bit_depth: str,
    bitrate: str,
) -> None:
    """Test the numeric values of the signal info."""
    sensor_device.data.zones[DEFAULT_ZONE].signal_info = signal_info
    mock_config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.yamaha_musiccast.PLATFORMS", [Platform.SENSOR]
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    for entity_id, value in (
        ("sensor.main_sample_rate", sample_rate),
        ("sensor.main_bit_depth", bit_depth),
        ("sensor.main_bitrate", bitrate),
    ):
        assert (state := hass.states.get(entity_id))
        assert state.state == value
