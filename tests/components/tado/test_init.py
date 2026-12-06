"""Test the Tado integration."""

import asyncio
from datetime import datetime, timedelta
import threading
import time
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

from freezegun.api import FrozenDateTimeFactory
from PyTado.http import Http
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_fixture,
    async_load_json_array_fixture,
)
from requests import HTTPError
import requests_mock

from homeassistant.components.tado import CONF_REFRESH_TOKEN, DOMAIN
from homeassistant.components.tado.coordinator import SCAN_INTERVAL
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


@pytest.mark.parametrize(
    ("get_me_response", "get_me_side_effect"),
    [
        pytest.param({}, None, id="missing-homes"),
        pytest.param({"homes": []}, None, id="empty-homes"),
        pytest.param(None, HTTPError("Too many requests"), id="rate-limit-error"),
    ],
)
async def test_exhausted_quota_is_retried_after_reset(
    hass: HomeAssistant,
    mock_tado_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    get_me_response: dict[str, list[dict[str, int | str]]] | None,
    get_me_side_effect: HTTPError | None,
) -> None:
    """Test that an exhausted quota delays config entry setup."""
    mock_tado_api.get_me.return_value = get_me_response
    mock_tado_api.get_me.side_effect = get_me_side_effect
    mock_tado_api.rate_limit_info.return_value = {
        "per-day": "1000",
        "window-seconds": "86400",
        "remaining": "0",
    }
    mock_config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.tado.coordinator.dt_util.now",
            return_value=datetime(2025, 1, 1, 7, 0, tzinfo=ZoneInfo("Europe/Berlin")),
        ),
        patch("homeassistant.config_entries.async_call_later") as mock_call,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)

    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert len(mock_call.mock_calls) == 1
    _, retry_after, _ = mock_call.mock_calls[0][1]
    assert (
        timedelta(hours=5).total_seconds()
        <= retry_after
        < timedelta(hours=5, milliseconds=500).total_seconds()
    )


async def test_constructor_rate_limit_is_retried_after_reset(
    hass: HomeAssistant,
) -> None:
    """Test that an HTTP 429 during Tado construction retries at the next reset."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_REFRESH_TOKEN: "mock-token"},
        unique_id="1",
        version=2,
    )
    entry.add_to_hass(hass)
    token = await async_load_fixture(hass, "token.json", DOMAIN)

    with (
        requests_mock.mock() as mock,
        patch(
            "homeassistant.components.tado.coordinator.dt_util.now",
            return_value=datetime(2025, 1, 1, 7, 0, tzinfo=ZoneInfo("Europe/Berlin")),
        ),
        patch("homeassistant.config_entries.async_call_later") as mock_call,
    ):
        mock.post("https://auth.tado.com/oauth/token", text=token)
        mock.post("https://login.tado.com/oauth2/token", text=token)
        mock.get(
            "https://my.tado.com/api/v2/me",
            status_code=429,
            text="",
            headers={
                "RateLimit-Policy": '"perday";q=1000;w=86400',
                "RateLimit": '"perday";r=0',
            },
        )
        await hass.config_entries.async_setup(entry.entry_id)

    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert len(mock_call.mock_calls) == 1
    _, retry_after, _ = mock_call.mock_calls[0][1]
    assert (
        timedelta(hours=5).total_seconds()
        <= retry_after
        < timedelta(hours=5, milliseconds=500).total_seconds()
    )


@pytest.mark.parametrize(
    ("now", "min_interval", "max_interval"),
    [
        pytest.param(
            datetime(2025, 1, 1, 7, 0, tzinfo=ZoneInfo("Europe/Berlin")),
            timedelta(hours=5),
            timedelta(hours=5),
            id="before-reset",
        ),
        pytest.param(
            datetime(2025, 1, 1, 12, 30, tzinfo=ZoneInfo("Europe/Berlin")),
            SCAN_INTERVAL,
            timedelta(minutes=30),
            id="during-reset-window",
        ),
    ],
)
async def test_empty_response_updates_backoff(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
    now: datetime,
    min_interval: timedelta,
    max_interval: timedelta,
) -> None:
    """Test that an empty response backs off on an existing coordinator."""
    coordinator = hass.config_entries.async_entries(DOMAIN)[0].runtime_data
    init_integration.get("https://my.tado.com/api/v2/me", json={})

    with (
        patch(
            "PyTado.interface.Tado.rate_limit_info",
            return_value={"per-day": 1000, "remaining": 0},
        ),
        patch(
            "homeassistant.components.tado.coordinator.dt_util.now",
            return_value=now,
        ),
    ):
        freezer.tick(coordinator.update_interval + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert not coordinator.last_update_success
    assert min_interval <= coordinator.update_interval <= max_interval


@pytest.mark.parametrize("mock_rate_limit", [False])
@pytest.mark.usefixtures("mock_rate_limit")
async def test_empty_rate_limit_response_updates_backoff(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    init_integration: requests_mock.Mocker,
) -> None:
    """Test backoff using rate-limit headers from an empty HTTP 429 response."""
    coordinator = hass.config_entries.async_entries(DOMAIN)[0].runtime_data
    assert int(coordinator.get_rate_limit()["remaining"]) > 0
    init_integration.get(
        "https://my.tado.com/api/v2/me",
        status_code=429,
        text="",
        headers={
            "RateLimit-Policy": '"perday";q=1000;w=86400',
            "RateLimit": '"perday";r=0',
        },
    )

    with patch(
        "homeassistant.components.tado.coordinator.dt_util.now",
        return_value=datetime(2025, 1, 1, 7, 0, tzinfo=ZoneInfo("Europe/Berlin")),
    ):
        freezer.tick(coordinator.update_interval + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert not coordinator.last_update_success
    assert coordinator.get_rate_limit()["remaining"] == "0"
    assert coordinator.update_interval == timedelta(hours=5)


@pytest.mark.usefixtures("init_integration")
async def test_remaining_rate_limit_during_reset_window(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test that the remaining budget is spread over the next reset window."""
    coordinator = hass.config_entries.async_entries(DOMAIN)[0].runtime_data

    with (
        patch(
            "PyTado.interface.Tado.rate_limit_info",
            return_value={"per-day": 1000, "remaining": 100},
        ),
        patch(
            "homeassistant.components.tado.coordinator.dt_util.now",
            return_value=datetime(2025, 1, 1, 12, 30, tzinfo=ZoneInfo("Europe/Berlin")),
        ),
    ):
        freezer.tick(coordinator.update_interval + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert coordinator.last_update_success
    assert coordinator.update_interval > timedelta(minutes=30)


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("now", "expected_interval"),
    [
        pytest.param(
            datetime(2025, 1, 1, 7, 0, tzinfo=ZoneInfo("Europe/Berlin")),
            timedelta(hours=5),
            id="before-reset",
        ),
        pytest.param(
            datetime(2026, 3, 28, 14, 0, tzinfo=ZoneInfo("Europe/Berlin")),
            timedelta(hours=21),
            id="spring-forward",
        ),
        pytest.param(
            datetime(2026, 10, 24, 14, 0, tzinfo=ZoneInfo("Europe/Berlin")),
            timedelta(hours=23),
            id="fall-back",
        ),
    ],
)
async def test_depleted_rate_limit_waits_for_reset(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    now: datetime,
    expected_interval: timedelta,
) -> None:
    """Test that a depleted rate limit backs off until the limit resets."""
    coordinator = hass.config_entries.async_entries(DOMAIN)[0].runtime_data

    with (
        patch(
            "PyTado.interface.Tado.rate_limit_info",
            return_value={"per-day": 1000, "remaining": 0},
        ),
        patch(
            "homeassistant.components.tado.coordinator.dt_util.now",
            return_value=now,
        ),
    ):
        freezer.tick(coordinator.update_interval + timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert coordinator.update_interval == expected_interval
    assert coordinator.update_interval > SCAN_INTERVAL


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
