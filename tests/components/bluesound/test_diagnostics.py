"""Tests for the Bluesound diagnostics."""

import dataclasses

from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import props

from homeassistant.core import HomeAssistant

from .conftest import PlayerMocks


async def test_entry_diagnostics(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    player_mocks: PlayerMocks,
    hass_client: ClientSessionGenerator,
    snapshot: SnapshotAssertion,
) -> None:
    """Test config entry diagnostics."""
    status_mock = player_mocks.player_data.status_long_polling_mock
    status_mock.set(
        dataclasses.replace(
            status_mock.get(),
            stream_url="http://homeassistant.local:8123/api/media_source/local_source/media/song.mp3?authSig=secret",
        )
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await get_diagnostics_for_config_entry(hass, hass_client, config_entry)

    assert result == snapshot(exclude=props("entry_id", "created_at", "modified_at"))
