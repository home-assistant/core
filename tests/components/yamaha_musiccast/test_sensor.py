"""Test the MusicCast sensor entities."""

from unittest.mock import MagicMock, patch

from aiomusiccast.features import DeviceFeature, ZoneFeature
from aiomusiccast.musiccast_data import MusicCastSignalInfo
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.yamaha_musiccast.const import DEFAULT_ZONE
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er


@pytest.fixture
def sensor_device(mock_musiccast_device: MagicMock) -> MagicMock:
    """Give the device a Wi-Fi connection and its main zone signal info."""
    mock_musiccast_device.features |= DeviceFeature.WIRELESS_LAN
    mock_musiccast_device.data.wlan_strength = 74
    main_zone = mock_musiccast_device.data.zones[DEFAULT_ZONE]
    main_zone.features |= ZoneFeature.SIGNAL_INFO
    main_zone.signal_info = MusicCastSignalInfo(format="PCM", sample_rate="48 kHz")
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
