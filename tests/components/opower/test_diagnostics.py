"""Tests for the diagnostics data provided by the Opower integration."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import props

from homeassistant.components.recorder import Recorder
from homeassistant.core import HomeAssistant


@pytest.mark.freeze_time("2026-03-07T23:00:00+00:00")
async def test_diagnostics(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test diagnostics."""
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    ) == snapshot(exclude=props("entry_id"))


@pytest.mark.usefixtures("recorder_mock")
async def test_diagnostics_before_statistics_refresh(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_opower_api: AsyncMock,
) -> None:
    """Test diagnostics work before the background statistics refresh finishes."""
    release_stats = asyncio.Event()

    async def slow_cost_reads(*args, **kwargs):
        await release_stats.wait()
        return []

    mock_opower_api.async_get_cost_reads.side_effect = slow_cost_reads

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )
    assert all(
        item["last_changed"] is None and item["last_updated"] is None
        for item in diagnostics["data"]
    )
    release_stats.set()
    await hass.async_block_till_done(wait_background_tasks=True)
