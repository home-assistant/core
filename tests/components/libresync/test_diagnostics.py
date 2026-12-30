"""Tests for the LibreSync diagnostics."""

from unittest.mock import MagicMock, patch

from aiolibresync import NotConnectedError, PlayState
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from . import setup_integration

# What `LibreSyncClient.diagnostics()` returns, host, serial and track
# metadata already redacted by the library, with one unknown media frame.
CLIENT_DIAGNOSTICS = {
    "host": "<redacted>",
    "connected": {"control": True, "media": True},
    "state": {
        "available": True,
        "power": True,
        "volume": 28,
        "muted": False,
        "source": {"index": 0, "name": "Streaming"},
        "sources": (
            {"index": 1, "name": "USB"},
            {"index": 6, "name": "HDMI"},
            {"index": 0, "name": "Streaming"},
        ),
        "play_state": PlayState.PAUSED,
        "audio_state": PlayState.PAUSED,
        "position_ms": None,
        "speakers_active": None,
        "now_playing": {
            "title": True,
            "artist": True,
            "album": False,
            "app": True,
            "artwork_url_scheme": "https",
            "duration_ms": 200000,
        },
        "room_correction": True,
        "manual_eq": False,
        "eq_preset": 2,
        "model": "Stereo Hub",
        "serial": "<redacted>",
    },
    "counters": {
        "control_frames": 412,
        "media_frames": 96,
        "media_refused": 0,
        "media_not_registered": 0,
        "control_unknown": 0,
        "media_unknown": 1,
        "control_resyncs": 0,
        "media_resyncs": 0,
    },
    "unknown_frames": {"control": [], "media": ["00 00 02 00 70 00 00 00 00 02 ab cd"]},
    "unknown_signatures": {"control": {}, "media": {"0070": 1}},
}


async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the diagnostics hide the address, the name, the UDN and raw frames."""
    mock_client.diagnostics.return_value = CLIENT_DIAGNOSTICS
    await setup_integration(hass, mock_config_entry)

    assert (
        await get_diagnostics_for_config_entry(hass, hass_client, mock_config_entry)
        == snapshot
    )


async def test_diagnostics_not_loaded(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
) -> None:
    """Test the diagnostics of an entry whose setup failed."""
    mock_client.async_connect.side_effect = NotConnectedError("no answer")
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )
    assert diagnostics["client"] is None


async def test_diagnostics_setup_failed_after_connecting(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
) -> None:
    """Test a client left behind by a failed setup is not asked."""
    mock_client.diagnostics.return_value = CLIENT_DIAGNOSTICS
    with patch.object(
        hass.config_entries, "async_forward_entry_setups", side_effect=ValueError
    ):
        await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.runtime_data is mock_client

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )
    assert diagnostics["client"] is None
    mock_client.diagnostics.assert_not_called()
