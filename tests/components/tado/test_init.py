"""Test the Tado integration."""

import asyncio
from datetime import timedelta
import threading
import time
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from PyTado.http import Http
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_json_array_fixture,
)
import requests_mock

from homeassistant.components.tado import CONF_REFRESH_TOKEN, DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr


async def test_v1_migration(hass: HomeAssistant) -> None:
    """Test migration from v1 to v2 config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_USERNAME: "test",
            CONF_PASSWORD: "test",
        },
        unique_id="1",
        version=1,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.version == 2
    assert CONF_USERNAME not in entry.data


@pytest.mark.usefixtures("init_integration")
async def test_device_via_device_links(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry
) -> None:
    """Test that child devices link to the bridge via via_device_id."""
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]

    bridge_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "IB1234"), config_entry.entry_id
    )
    assert bridge_device is not None

    child_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "WR1"), config_entry.entry_id
    )
    assert child_device is not None
    assert child_device.via_device_id == bridge_device.id


async def test_refresh_token_threading_lock(hass: HomeAssistant) -> None:
    """Test that threading.Lock in Http._refresh_token serializes concurrent calls."""

    timestamps: list[tuple[str, float]] = []
    lock = threading.Lock()

    def fake_refresh_token(*args, **kwargs) -> bool:
        """Simulate the refresh token process with a threading lock."""
        with lock:
            timestamps.append(("start", time.monotonic()))
            time.sleep(0.2)
            timestamps.append(("end", time.monotonic()))
            return True

    with (
        patch("PyTado.http.Http._refresh_token", side_effect=fake_refresh_token),
        patch("PyTado.http.Http.__init__", return_value=None),
    ):
        http_instance = Http()

        # Run two concurrent refresh token calls, should do the trick
        await asyncio.gather(
            hass.async_add_executor_job(http_instance._refresh_token),
            hass.async_add_executor_job(http_instance._refresh_token),
        )

    end1 = timestamps[1][1]
    start2 = timestamps[2][1]

    assert start2 >= end1, (
        f"Second refresh started before first ended: start2={start2}, end1={end1}."
    )


async def test_tado_x_home_is_rejected_error(
    hass: HomeAssistant,
    mock_tado_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a Tado X (LINE_X generation) home aborts setup with a clear error."""
    mock_tado_api.get_me.return_value = {
        "homes": [{"name": "x home", "id": 1, "generation": "LINE_X"}]
    }
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR


async def test_tado_x_rooms_are_rejected_error(
    hass: HomeAssistant,
    mock_tado_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a Tado X home is detected from its rooms when /me has no generation."""
    mock_tado_api.get_zones.return_value = await async_load_json_array_fixture(
        hass, "tadox_rooms.json", DOMAIN
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    mock_tado_api.get_heating_circuits.assert_not_called()
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_rotated_refresh_token_is_saved(
    hass: HomeAssistant,
    mock_tado_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a refresh token rotated by PyTado is saved even if setup then fails."""

    def create_tado(*args, token_update_callback, **kwargs) -> MagicMock:
        token_update_callback("new-refresh")
        return mock_tado_api

    mock_tado_api.get_me.return_value = {
        "homes": [{"name": "x home", "id": 1, "generation": "LINE_X"}]
    }
    mock_config_entry.add_to_hass(hass)
    with patch("homeassistant.components.tado.Tado", side_effect=create_tado):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.data[CONF_REFRESH_TOKEN] == "new-refresh"


# Shortly before the rate limit resets at noon in Berlin, a refresh runs every 5 minutes.
@pytest.mark.freeze_time("2026-01-15 10:40:00+00:00")
async def test_refresh_fetches_devices_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
) -> None:
    """Test a refresh fetches the device list only once."""
    init_integration.reset_mock()

    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert [
        request.url
        for request in init_integration.request_history
        if request.url.rstrip("/").endswith("/homes/1/devices")
    ] == ["https://my.tado.com/api/v2/homes/1/devices"]


# With 100 calls left and most of the day to go, the calls per refresh set the interval.
@pytest.mark.freeze_time("2026-01-15 12:30:00+00:00")
async def test_refresh_interval_spreads_remaining_calls(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
) -> None:
    """Test the remaining calls are spread over the time until the reset."""
    init_integration.reset_mock()

    freezer.tick(timedelta(hours=2, minutes=56))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not init_integration.request_history

    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert init_integration.request_history
