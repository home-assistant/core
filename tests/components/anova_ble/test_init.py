"""Test setting up and unloading the Anova BLE integration."""

from unittest.mock import MagicMock

from pyanova_ble import AnovaBLEError
import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from . import ANOVA_DISCOVERY_INFO, setup_integration


async def test_setup_and_unload(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_anova: MagicMock
) -> None:
    """Test unloading closes the connection."""
    assert config_entry.state is ConfigEntryState.LOADED
    mock_anova.async_disconnect.reset_mock()

    await hass.config_entries.async_unload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.NOT_LOADED
    mock_anova.async_disconnect.assert_awaited_once()


async def test_stop_disconnects(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_anova: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test stopping Home Assistant closes the connection."""
    mock_anova.async_disconnect.reset_mock()
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    mock_anova.async_disconnect.assert_awaited_once()

    # The stop listener already fired, so unloading must not remove it again.
    await hass.config_entries.async_unload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.NOT_LOADED
    assert "Unable to remove unknown job listener" not in caplog.text


async def test_setup_device_not_found(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_anova: MagicMock
) -> None:
    """Test setup is retried when the cooker has not been seen."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_anova.async_get_state.assert_not_called()


@pytest.mark.parametrize(
    "method", ["async_get_device_info", "async_get_state"], ids=["info", "state"]
)
async def test_setup_first_poll_fails(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_anova: MagicMock,
    method: str,
) -> None:
    """Test setup is retried when the cooker does not answer."""
    getattr(mock_anova, method).side_effect = AnovaBLEError("boom")
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_device(
    config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the device has the firmware version and serial number."""
    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_BLUETOOTH, dr.format_mac(ANOVA_DISCOVERY_INFO.address)),
        config_entry.entry_id,
    )
    assert device == snapshot
