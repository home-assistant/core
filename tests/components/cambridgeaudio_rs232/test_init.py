"""Tests for the Cambridge Audio RS-232 integration's setup/unload."""

from unittest.mock import patch

from cambridgeaudio_rs232 import AzurState
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_DEVICE
from homeassistant.core import HomeAssistant

from .conftest import MockReceiver


async def test_setup_and_unload(
    hass: HomeAssistant,
    mock_receiver: MockReceiver,
    mock_config_entry: MockConfigEntry,
    init_components: None,
) -> None:
    """The entry loads, and unloading it disconnects the receiver."""
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_receiver.connect.await_count == 1

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    assert mock_receiver.disconnect.await_count == 1


async def test_setup_retry_hides_device_secret(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """A connect failure retries setup.

    Never leaks a secret that may be embedded in an ESPHome proxy URL's
    query string.
    """
    mock_config_entry.add_to_hass(hass)
    proxy_url = "esphome-hass://proxy.local:6053/?port_name=RS-232+Port+1&key=SECRET"
    hass.config_entries.async_update_entry(
        mock_config_entry, data={CONF_DEVICE: proxy_url}
    )

    mock_receiver = MockReceiver(AzurState())
    mock_receiver.connect.side_effect = ConnectionError

    with patch(
        "homeassistant.components.cambridgeaudio_rs232.AzurReceiver",
        return_value=mock_receiver,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert "SECRET" not in (mock_config_entry.reason or "")


async def test_remove_entry_while_loaded_does_not_reload(
    hass: HomeAssistant,
    mock_receiver: MockReceiver,
    mock_config_entry: MockConfigEntry,
    init_components: None,
) -> None:
    """Removing a loaded entry disconnects cleanly.

    The disconnect callback must not trigger a spurious reload.
    """
    with patch(
        "homeassistant.config_entries.ConfigEntries.async_schedule_reload"
    ) as mock_reload:
        await hass.config_entries.async_remove(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    mock_reload.assert_not_called()
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.usefixtures("init_components")
async def test_disconnect_reloads_entry(
    hass: HomeAssistant,
    mock_receiver: MockReceiver,
    mock_config_entry: MockConfigEntry,
) -> None:
    """A mid-session disconnect reloads the config entry."""
    with patch(
        "homeassistant.config_entries.ConfigEntries.async_schedule_reload"
    ) as mock_reload:
        mock_receiver.mock_state(None)
        await hass.async_block_till_done()

    mock_reload.assert_called_once_with(mock_config_entry.entry_id)
