"""Tests for the Lektrico integration."""

from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
import httpx2
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.lektrico.const import DOMAIN
from homeassistant.components.lektrico.coordinator import SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from . import setup_integration


async def test_device_info(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_device: AsyncMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test device registry integration."""
    await setup_integration(hass, mock_config_entry)
    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_config_entry.unique_id), mock_config_entry.entry_id
    )
    assert device_entry is not None
    assert device_entry == snapshot


async def test_update_timeout(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_device: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a read timeout is handled as a failed update."""
    await setup_integration(hass, mock_config_entry)

    mock_device.device_info.side_effect = httpx2.ReadTimeout("timed out")
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert "Error fetching 1p7k_500006 data: timed out" in caplog.text
    assert "Unexpected error" not in caplog.text
