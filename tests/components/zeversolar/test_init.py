"""Test the init file code."""

from datetime import timedelta
import logging
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from zeversolar.exceptions import (
    ZeverSolarConnectionError,
    ZeverSolarError,
    ZeverSolarTimeout,
)

from homeassistant.components.zeversolar.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant


async def test_async_setup_entry_fails(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_zeversolar_client: MagicMock,
) -> None:
    """Test to load/unload the integration."""
    config_entry.add_to_hass(hass)

    mock_zeversolar_client.get_data.side_effect = ZeverSolarTimeout
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert config_entry.reason == "Error communicating with Zeversolar inverter"
    assert config_entry.error_reason_translation_domain == DOMAIN
    assert config_entry.error_reason_translation_key == "update_failed"

    mock_zeversolar_client.get_data.side_effect = None
    with patch("homeassistant.components.zeversolar.PLATFORMS", []):
        hass.config_entries.async_schedule_reload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.LOADED

    with patch("homeassistant.components.zeversolar.PLATFORMS", []):
        result = await hass.config_entries.async_unload(config_entry.entry_id)
    assert result is True
    assert config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    "error",
    [ZeverSolarConnectionError, ZeverSolarTimeout],
)
async def test_log_when_unavailable(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_zeversolar_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    error: type[ZeverSolarError],
) -> None:
    """Test unreachable errors are logged once at info level and recovery at info."""
    caplog.set_level(logging.INFO, logger="homeassistant.components.zeversolar")
    caplog.clear()

    mock_zeversolar_client.get_data.side_effect = error("offline")
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    unavailable_records = [
        r for r in caplog.records if "zeversolar is unavailable" in r.message
    ]
    assert len(unavailable_records) == 1
    assert unavailable_records[0].levelno == logging.INFO
    assert not any(r.levelno >= logging.ERROR for r in caplog.records)

    caplog.clear()
    mock_zeversolar_client.get_data.side_effect = None
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    recovered_records = [
        r for r in caplog.records if "Fetching zeversolar data recovered" in r.message
    ]
    assert len(recovered_records) == 1
    assert recovered_records[0].levelno == logging.INFO
